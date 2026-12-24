/**
 * runtime/channel-gateway/tests/local-api-client-real-http.test.js
 *
 * TD-219 + NB1: Real HTTP loopback regression tests for local-api-client.js.
 * - Happy path exercises the default http.request transport against a real LocalApiServer
 *   (D4 reverse-check & A1 kill target: fails with SOCKET_MISMATCH on Base 5347c91c).
 * - Proxy negative control keeps one persistent upstream keep-alive connection to LocalApiServer
 *   while returning Connection: close on /v1/hello to the client (NB1 & A2 kill target:
 *   all HMAC signatures and server-side session binding remain valid; only the client TCP socket differs).
 */

'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const { Writable } = require('node:stream');
const { LocalApiServer } = require('../core/local-api-server');
const { runClient } = require('../bin/local-api-client');

const SYNTHETIC_SECRET_TEXT = 'synthetic-local-api-real-http-secret-32b';

function createMemoryStream() {
  let buf = '';
  return {
    stream: new Writable({
      write(chunk, _enc, cb) {
        buf += chunk.toString('utf8');
        cb();
      },
    }),
    text: () => buf,
  };
}

function createFakeSecretProvider() {
  return {
    async getSecret() {
      return Buffer.from(SYNTHETIC_SECRET_TEXT, 'utf8');
    },
  };
}

function startForwardingProxy(upstreamPort, upstreamAgent) {
  return new Promise((resolve, reject) => {
    const proxy = http.createServer((req, res) => {
      const reqChunks = [];
      req.on('data', (c) => reqChunks.push(c));
      req.on('end', () => {
        const body = Buffer.concat(reqChunks);
        const fwdHeaders = { ...req.headers, host: `127.0.0.1:${upstreamPort}` };
        const upReq = http.request(
          {
            hostname: '127.0.0.1',
            port: upstreamPort,
            path: req.url,
            method: req.method,
            agent: upstreamAgent,
            headers: fwdHeaders,
          },
          (upRes) => {
            const respChunks = [];
            upRes.on('data', (c) => respChunks.push(c));
            upRes.on('end', () => {
              const respBody = Buffer.concat(respChunks);
              const outHeaders = { ...upRes.headers };
              delete outHeaders.connection;
              delete outHeaders['keep-alive'];
              outHeaders['content-length'] = String(respBody.length);
              if (req.url === '/v1/hello') {
                outHeaders.connection = 'close';
              }
              res.writeHead(upRes.statusCode, outHeaders);
              res.end(respBody);
            });
          }
        );
        upReq.on('error', (err) => {
          if (!res.headersSent) {
            res.writeHead(502, { 'Content-Length': '0', Connection: 'close' });
          }
          res.end();
        });
        if (body.length > 0) {
          upReq.write(body);
        }
        upReq.end();
      });
    });
    proxy.on('error', reject);
    proxy.listen(0, '127.0.0.1', () => {
      const addr = proxy.address();
      resolve({ proxy, port: addr.port });
    });
  });
}

function closeHttpServer(srv) {
  return new Promise((resolve) => {
    srv.close(() => resolve());
    if (typeof srv.closeAllConnections === 'function') {
      srv.closeAllConnections();
    }
  });
}

test('TD-219: runClient default HTTP transport succeeds against real LocalApiServer on keep-alive socket', { timeout: 10000 }, async () => {
  let dispatched = 0;
  const server = new LocalApiServer({
    secret: Buffer.from(SYNTHETIC_SECRET_TEXT, 'utf8'),
    allowTestPort: true,
    port: 0,
    dispatcher: {
      dispatch(reqPath, _body) {
        if (reqPath === '/v1/status') {
          dispatched += 1;
          return { status: 200, body: { ok: true, code: 'OK' } };
        }
        return { status: 404, body: { ok: false, code: 'NOT_FOUND' } };
      },
    },
  });
  const clientAgent = new http.Agent({ keepAlive: true, maxSockets: 1 });
  const stdout = createMemoryStream();
  const stderr = createMemoryStream();

  const { port } = await server.start();
  try {
    const code = await runClient('status', JSON.stringify({ channel_id: 'telegram' }), {
      secretProvider: createFakeSecretProvider(),
      port,
      agent: clientAgent,
      stdout: stdout.stream,
      stderr: stderr.stream,
    });
    assert.strictEqual(stderr.text(), '', `unexpected stderr: ${stderr.text()}`);
    assert.strictEqual(code, 0);
    assert.deepStrictEqual(JSON.parse(stdout.text()), { ok: true, code: 'OK' });
    assert.strictEqual(dispatched, 1);
  } finally {
    clientAgent.destroy();
    server.closeAllConnections();
    await server.stop();
  }
});

test('TD-219 NB1: runClient rejects client-side socket change with SOCKET_MISMATCH even when upstream session is valid', { timeout: 10000 }, async () => {
  let dispatched = 0;
  const server = new LocalApiServer({
    secret: Buffer.from(SYNTHETIC_SECRET_TEXT, 'utf8'),
    allowTestPort: true,
    port: 0,
    dispatcher: {
      dispatch(reqPath, _body) {
        if (reqPath === '/v1/status') {
          dispatched += 1;
          return { status: 200, body: { ok: true, code: 'OK' } };
        }
        return { status: 404, body: { ok: false, code: 'NOT_FOUND' } };
      },
    },
  });
  const upstreamAgent = new http.Agent({ keepAlive: true, maxSockets: 1 });
  const clientAgent = new http.Agent({ keepAlive: true, maxSockets: 1 });
  const stdout = createMemoryStream();
  const stderr = createMemoryStream();

  const { port: serverPort } = await server.start();
  const { proxy, port: proxyPort } = await startForwardingProxy(serverPort, upstreamAgent);
  try {
    const code = await runClient('status', JSON.stringify({ channel_id: 'telegram' }), {
      secretProvider: createFakeSecretProvider(),
      port: proxyPort,
      agent: clientAgent,
      stdout: stdout.stream,
      stderr: stderr.stream,
    });
    assert.strictEqual(code, 3);
    assert.strictEqual(stderr.text().trim(), 'SOCKET_MISMATCH');
    assert.strictEqual(stdout.text(), '');
    assert.strictEqual(dispatched, 1);
  } finally {
    clientAgent.destroy();
    upstreamAgent.destroy();
    await closeHttpServer(proxy);
    server.closeAllConnections();
    await server.stop();
  }
});

/**
 * runtime/channel-gateway/tests/setup-cli.test.js
 *
 * SEC-03 INC-1: Pure DI deterministic unit tests for bin/setup-cli.js.
 * Zero child_process imports, zero local ./ helper imports, zero skips on Linux & Windows.
 */

'use strict';

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const {
  MAX_STDIN_SECRET_BYTES,
  runSetupCli,
} = require('../bin/setup-cli');
const {
  normalizeSafeErrorCode,
} = require('../core/setup-engine');

function makeStream() {
  let text = '';
  return {
    write(chunk) { text += String(chunk); },
    getText() { return text; },
  };
}

function makeFakeAccess() {
  const store = new Map();
  const calls = [];
  const keyOf = (ref) => `${ref.inventoryId}:${ref.accountId || ''}`;
  return {
    store,
    calls,
    isPresent(ref) {
      calls.push({ op: 'isPresent', ref });
      return store.has(keyOf(ref));
    },
    createNew(ref, blob) {
      calls.push({ op: 'createNew', ref, blob });
      store.set(keyOf(ref), Buffer.from(blob));
      return true;
    },
    deleteExact(ref) {
      calls.push({ op: 'deleteExact', ref });
      return store.delete(keyOf(ref));
    },
  };
}

test('SetupCLI #5 & #20: rejects secret-bearing flags case-insensitively and --flag=value before touching access', () => {
  const badArgvs = [
    ['set-secret', '--token', '123456:AAAA'],
    ['set-secret', '--Token=abc'],
    ['set-secret', '--SECRET=xyz'],
    ['set-secret', '--bot-token=123'],
    ['init', '--value', 'abc'],
    ['status', '--hmac=deadbeef'],
    ['init', '--password=pw'],
    ['init', '--api-key=ak'],
  ];
  for (const argv of badArgvs) {
    const access = makeFakeAccess();
    const stdout = makeStream();
    const stderr = makeStream();
    const res = runSetupCli({ argv, access, stdout, stderr });
    assert.strictEqual(res.ok, false);
    assert.strictEqual(res.code, 'SECRET_IN_ARGV_FORBIDDEN');
    assert.strictEqual(access.calls.length, 0);
    assert.strictEqual(stderr.getText().includes('123456'), false);
    assert.strictEqual(stderr.getText().includes('abc'), false);
  }
});

test('SetupCLI #19: stdin accepts single trailing CRLF/LF and rejects double newline, embedded newline, and oversize (N4)', () => {
  // Single CRLF accepted
  const accessOk1 = makeFakeAccess();
  const bufOk1 = Buffer.from('tok\r\n', 'utf8');
  const resOk1 = runSetupCli({
    argv: ['set-secret', '--kind', 'telegram-bot-token', '--account-id', 'bot-1'],
    stdinBuffer: bufOk1,
    access: accessOk1,
    stdout: makeStream(),
    stderr: makeStream(),
  });
  assert.strictEqual(resOk1.ok, true);
  assert.strictEqual(resOk1.result.action, 'CREATED');
  assert.strictEqual(resOk1.result.clipboard.historyCleared, false);
  assert.strictEqual(resOk1.result.clipboard.reminderCode, 'CLIPBOARD_HISTORY_MANUAL_CHECK_REQUIRED');

  // Single LF accepted
  const accessOk2 = makeFakeAccess();
  const resOk2 = runSetupCli({
    argv: ['set-secret', '--kind', 'telegram-bot-token', '--account-id', 'bot-2'],
    stdinBuffer: Buffer.from('tok\n', 'utf8'),
    access: accessOk2,
    stdout: makeStream(),
    stderr: makeStream(),
  });
  assert.strictEqual(resOk2.ok, true);

  // Double CRLF, embedded LF, oversize rejected with zero access calls
  const badBufs = [
    Buffer.from('tok\r\n\r\n', 'utf8'),
    Buffer.from('to\nk', 'utf8'),
    Buffer.from('a'.repeat(MAX_STDIN_SECRET_BYTES + 1), 'utf8'),
  ];
  for (const buf of badBufs) {
    const accessBad = makeFakeAccess();
    const resBad = runSetupCli({
      argv: ['set-secret', '--kind', 'telegram-bot-token', '--account-id', 'bot-bad'],
      stdinBuffer: buf,
      access: accessBad,
      stdout: makeStream(),
      stderr: makeStream(),
    });
    assert.strictEqual(resBad.ok, false);
    assert.strictEqual(resBad.code, 'SECRET_ENCODING_INVALID');
    assert.strictEqual(accessBad.calls.length, 0);
  }
});

test('SetupCLI #11: normalizes dirty error codes/messages without leaking secrets or user paths', () => {
  // Direct unit check on normalizeSafeErrorCode (so defense-in-depth cannot mask A10b)
  assert.strictEqual(normalizeSafeErrorCode({ code: '123456:AAAA_DIRTY_CODE' }), 'UNKNOWN_ERROR');
  assert.strictEqual(normalizeSafeErrorCode({ code: 'https://api.telegram.org/bot123456:AAAA' }), 'UNKNOWN_ERROR');
  assert.strictEqual(normalizeSafeErrorCode({ code: 'VALID_ERROR_CODE_1' }), 'VALID_ERROR_CODE_1');

  const dirtyAccess = {
    isPresent() {
      const err = new Error('https://api.telegram.org/bot123456:AAAA_SECRET C:\\Users\\Alice\\secret');
      err.code = '123456:AAAA_DIRTY_CODE';
      throw err;
    },
  };
  const stderr = makeStream();
  const res = runSetupCli({
    argv: ['status'],
    access: dirtyAccess,
    stdout: makeStream(),
    stderr,
  });
  assert.strictEqual(res.ok, false);
  assert.strictEqual(res.code, 'UNKNOWN_ERROR');
  const out = stderr.getText();
  assert.strictEqual(out.includes('123456:AAAA'), false);
  assert.strictEqual(out.includes('api.telegram.org'), false);
  assert.strictEqual(out.includes('Alice'), false);

  // Direct CLI-level raw-error injection via loadConfig (bypasses SetupEngineError constructor)
  const rawStderr = makeStream();
  const rawRes = runSetupCli({
    argv: ['status', '--config', 'synthetic-cfg.json'],
    loadConfig() {
      const err = new Error('https://api.telegram.org/bot123456:AAAA C:\\Users\\Alice\\x');
      err.code = '123456:AAAA_LOAD_DIRTY';
      throw err;
    },
    access: makeFakeAccess(),
    stdout: makeStream(),
    stderr: rawStderr,
  });
  assert.strictEqual(rawRes.ok, false);
  assert.strictEqual(rawRes.code, 'UNKNOWN_ERROR');
  const rawOut = rawStderr.getText();
  assert.strictEqual(rawOut.includes('123456:AAAA'), false);
  assert.strictEqual(rawOut.includes('api.telegram.org'), false);
  assert.strictEqual(rawOut.includes('Alice'), false);
});

test('SetupCLI end-to-end init, status, write-launcher with redacted output', () => {
  const baseDir = fs.mkdtempSync(path.join(os.tmpdir(), 's3cli-'));
  try {
    const repoRoot = path.join(baseDir, 'r');
    const shortRoot = process.platform === 'win32' ? 'C:\\s3' : '/s3';
    const localAppData = path.join(baseDir, 'l');
    const desktopDir = path.join(shortRoot, 'd');
    const cfgPath = path.join(localAppData, 'cfg.json');
    const launcherPath = path.join(baseDir, 'gw.cmd');
    fs.mkdirSync(repoRoot, { recursive: true });
    fs.mkdirSync(localAppData, { recursive: true });
    const access = makeFakeAccess();
    const envHints = { localApplicationData: localAppData, userProfile: baseDir };

    const initOut = makeStream();
    const initRes = runSetupCli({
      argv: ['init', '--config', cfgPath, '--account-id', 'test-bot', '--ensure-hmac', '--no-create-dirs'],
      repoRoot,
      knownFolders: { desktopDirectory: desktopDir, localApplicationData: path.join(shortRoot, 'l') },
      access,
      envHints,
      stdout: initOut,
      stderr: makeStream(),
    });
    assert.strictEqual(initRes.ok, true);
    assert.strictEqual(initRes.result.localApiHmac.action, 'CREATED');
    assert.strictEqual(initOut.getText().includes(localAppData), false);
    assert.ok(initOut.getText().includes('%LOCALAPPDATA%'));
    assert.strictEqual(fs.existsSync(cfgPath), true);

    const statusRes = runSetupCli({
      argv: ['status', '--config', cfgPath],
      repoRoot,
      access,
      envHints,
      stdout: makeStream(),
      stderr: makeStream(),
    });
    assert.strictEqual(statusRes.ok, true);
    assert.strictEqual(statusRes.result.localApiHmac.present, true);
    assert.deepStrictEqual(statusRes.result.telegramAccounts, [{ accountId: 'test-bot', present: false }]);

    const launchRes = runSetupCli({
      argv: ['write-launcher', '--config', cfgPath, '--launcher', launcherPath],
      repoRoot,
      envHints,
      stdout: makeStream(),
      stderr: makeStream(),
    });
    assert.strictEqual(launchRes.ok, true);
    assert.strictEqual(fs.existsSync(launcherPath), true);
  } finally {
    fs.rmSync(baseDir, { recursive: true, force: true });
  }
});

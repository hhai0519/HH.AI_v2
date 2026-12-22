/**
 * runtime/channel-gateway/tests/mcp-launcher.test.js
 *
 * SEC-04 INC-1: Unit and CLI tests for MCP Launcher (0 skip cross-platform).
 * Zero child_process imports, zero local ./ requires (native budget guard compliant).
 */

'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { EventEmitter } = require('node:events');
const path = require('node:path');
const {
  PINNED_NOTION_MCP_PACKAGE,
  PINNED_NPM_BEFORE,
  PINNED_GITHUB_MCP_IMAGE,
  GH_CMD_TIMEOUT_MS,
  ISOLATED_BASE_ENV_KEYS,
  FORWARDED_SIGNALS,
  assertAllowedServer,
  buildIsolatedBaseEnv,
  validateEphemeralSecretBuffer,
  resolveGithubToken,
  resolveNotionLaunchSpec,
  resolveGithubLaunchSpec,
  launchMcpServer,
  setNotionToken,
  rotateNotionToken,
  removeNotionToken,
  PINNED_NOTION_MCP_VERSION,
  inspectNpxCacheForNotion,
  runMcpDoctor,
  evaluateLegacyEnvCleanupPlan,
  executeLegacyEnvCleanup,
  buildNonSecretMcpConfigSnippet,
} = require('../core/mcp-launcher');
const { runMcpLauncherCli } = require('../bin/mcp-launcher-cli');

function makeStream() {
  const chunks = [];
  return {
    write(chunk) {
      chunks.push(String(chunk));
    },
    text() {
      return chunks.join('');
    },
  };
}

function makeFs(existingPaths) {
  const set = new Set(existingPaths.map((p) => path.normalize(p)));
  return {
    existsSync(p) {
      return set.has(path.normalize(p));
    },
  };
}

function makeFakeChild(exitCode = 0, signal = null) {
  const child = new EventEmitter();
  child.killedSignals = [];
  child.kill = (sig) => {
    child.killedSignals.push(sig);
    return true;
  };
  setImmediate(() => child.emit('exit', exitCode, signal));
  return child;
}

const FAKE_NODE = path.join('C:', 'node', 'node.exe');
const FAKE_NPX = path.join('C:', 'node', 'node_modules', 'npm', 'bin', 'npx-cli.js');
const FAKE_GH = path.join('C:', 'Program Files', 'GitHub CLI', 'gh.exe');
const FAKE_DOCKER = path.join('C:', 'Program Files', 'Docker', 'Docker', 'resources', 'bin', 'docker.exe');

test('McpLauncher - #1/#2 retired Jules rejected and unknown server rejected before any lookup', () => {
  for (const retired of ['jules', 'JULES', 'google-jules', ' Google-Jules ']) {
    assert.throws(
      () => assertAllowedServer(retired),
      { code: 'RETIRED_SERVER_FORBIDDEN' }
    );
  }
  for (const bad of ['unknown', '', null, undefined, 'notion-extra']) {
    assert.throws(
      () => assertAllowedServer(bad),
      { code: 'UNSUPPORTED_MCP_SERVER' }
    );
  }
  assert.strictEqual(assertAllowedServer('Notion'), 'notion');
  assert.strictEqual(assertAllowedServer('GITHUB'), 'github');
});

test('McpLauncher - #1 launch jules never invokes provider, spawnSync, or spawn', async () => {
  let touched = false;
  const stdout = makeStream();
  const stderr = makeStream();
  const res = await runMcpLauncherCli({
    argv: ['launch', '--server', 'jules'],
    stdout,
    stderr,
    provider: { getManagedSecret() { touched = true; return Buffer.from('x'); } },
    spawnSync() { touched = true; return { status: 0, stdout: Buffer.from('x') }; },
    spawn() { touched = true; return makeFakeChild(); },
  });
  assert.strictEqual(touched, false);
  assert.strictEqual(res.ok, false);
  assert.strictEqual(res.exitCode, 1);
  assert.strictEqual(res.code, 'RETIRED_SERVER_FORBIDDEN');
  assert.strictEqual(stdout.text(), '');
  assert.deepStrictEqual(JSON.parse(stderr.text().trim()), { ok: false, code: 'RETIRED_SERVER_FORBIDDEN' });
});

test('McpLauncher - #5/#7 N1 Notion injects ONLY NOTION_TOKEN, strips NODE_OPTIONS & legacy env, CLI rejects --notion-version', async () => {
  const dirtyEnv = {
    APPDATA: 'C:\\Users\\synuser\\AppData\\Roaming',
    LOCALAPPDATA: 'C:\\Users\\synuser\\AppData\\Local',
    USERPROFILE: 'C:\\Users\\synuser',
    PATH: 'C:\\Windows\\System32',
    NODE_OPTIONS: '--require evil.js',
    NOTION_API_TOKEN: 'old-notion-api-tok',
    OPENAPI_MCP_HEADERS: '{"Authorization":"Bearer old"}',
    GITHUB_PERSONAL_ACCESS_TOKEN: 'old-gh-pat',
    GITHUB_TOKEN: 'old-gh-tok',
    GH_TOKEN: 'old-gh-env',
    GITHUB_ENTERPRISE_TOKEN: 'old-gh-ent',
    GH_ENTERPRISE_TOKEN: 'old-gh-ent-2',
    GH_HOST: 'ghe.example.com',
    GH_CONFIG_DIR: 'C:\\evil-gh',
    XDG_CONFIG_HOME: 'C:\\evil-xdg',
    JULES_API_KEY: 'old-jules',
    GEMINI_API_KEY: 'old-gemini',
  };
  const secretBuf = Buffer.from('synthetic-notion-tok-001', 'utf8');
  const spec = resolveNotionLaunchSpec({
    provider: { getManagedSecret: () => secretBuf },
    sourceEnv: dirtyEnv,
    nodeExecPath: FAKE_NODE,
    npxCliPath: FAKE_NPX,
    platform: 'win32',
    fsOps: makeFs([FAKE_NODE, FAKE_NPX]),
  });
  try {
    assert.strictEqual(spec.command, FAKE_NODE);
    assert.deepStrictEqual(spec.args, [FAKE_NPX, '-y', PINNED_NOTION_MCP_PACKAGE]);
    assert.strictEqual(spec.env.NOTION_TOKEN, 'synthetic-notion-tok-001');
    assert.strictEqual('NOTION_API_TOKEN' in spec.env, false);
    assert.strictEqual('OPENAPI_MCP_HEADERS' in spec.env, false);
    assert.strictEqual('NODE_OPTIONS' in spec.env, false);
    assert.strictEqual('GITHUB_PERSONAL_ACCESS_TOKEN' in spec.env, false);
    assert.strictEqual('GITHUB_TOKEN' in spec.env, false);
    assert.strictEqual('GH_TOKEN' in spec.env, false);
    assert.strictEqual('JULES_API_KEY' in spec.env, false);
    assert.strictEqual('GEMINI_API_KEY' in spec.env, false);
    assert.strictEqual(spec.env.APPDATA, dirtyEnv.APPDATA);
  } finally {
    spec.secretBuf.fill(0);
  }

  // CLI rejects --notion-version and --headers flags (N1)
  const stderr = makeStream();
  const stdout = makeStream();
  const cliRes = await runMcpLauncherCli({
    argv: ['launch', '--server', 'notion', '--notion-version', '2022-06-28'],
    stdout,
    stderr,
  });
  assert.strictEqual(cliRes.exitCode, 1);
  assert.strictEqual(cliRes.code, 'INVALID_ARGUMENT');
  assert.strictEqual(stdout.text(), '');
  assert.deepStrictEqual(JSON.parse(stderr.text().trim()), { ok: false, code: 'INVALID_ARGUMENT' });
});

test('McpLauncher - #6 invalid Notion token rejected fail-closed without echoing secret', () => {
  for (const bad of ['has space', 'line1\nline2', 'bad\x00nul', 'tab\there', '']) {
    const buf = Buffer.from(bad, 'utf8');
    assert.throws(
      () => resolveNotionLaunchSpec({
        provider: { getManagedSecret: () => buf },
        nodeExecPath: FAKE_NODE,
        npxCliPath: FAKE_NPX,
        fsOps: makeFs([FAKE_NODE, FAKE_NPX]),
      }),
      (err) => err.code === 'SECRET_ENCODING_INVALID' && !err.message.includes('has') && !err.message.includes('line1')
    );
  }
  assert.throws(() => validateEphemeralSecretBuffer(Buffer.from([0xFF, 0xFE])), { code: 'SECRET_ENCODING_INVALID' });
});

test('McpLauncher - #8/#9/#10 N2 GitHub gh allowlist (8 keys absent + APPDATA kept + --hostname github.com) and name-only -e', () => {
  const dirtyEnv = {
    APPDATA: 'C:\\Users\\synuser\\AppData\\Roaming',
    LOCALAPPDATA: 'C:\\Users\\synuser\\AppData\\Local',
    PATH: 'C:\\Program Files\\GitHub CLI',
    DOCKER_HOST: 'npipe:////./pipe/docker_engine',
    NODE_OPTIONS: '--inspect',
    GH_TOKEN: 'old-gh-1',
    GITHUB_TOKEN: 'old-gh-2',
    GITHUB_PERSONAL_ACCESS_TOKEN: 'old-gh-3',
    GITHUB_ENTERPRISE_TOKEN: 'old-gh-4',
    GH_ENTERPRISE_TOKEN: 'old-gh-5',
    GH_HOST: 'ghe.internal',
    GH_CONFIG_DIR: 'C:\\custom-gh',
    XDG_CONFIG_HOME: 'C:\\custom-xdg',
    UNRELATED_SECRET: 'must-not-pass',
  };
  let capturedCmd = null;
  let capturedArgs = null;
  let capturedEnv = null;
  let capturedOpts = null;
  const mockSpawnSync = (cmd, args, opts) => {
    capturedCmd = cmd;
    capturedArgs = args;
    capturedEnv = opts.env;
    capturedOpts = opts;
    return { status: 0, stdout: Buffer.from('synthetic-gh-tok-001\r\n', 'utf8'), stderr: Buffer.alloc(0) };
  };

  const spec = resolveGithubLaunchSpec({
    ghPath: FAKE_GH,
    dockerPath: FAKE_DOCKER,
    sourceEnv: dirtyEnv,
    spawnSync: mockSpawnSync,
    platform: 'win32',
    fsOps: makeFs([FAKE_GH, FAKE_DOCKER]),
  });
  try {
    assert.strictEqual(capturedCmd, FAKE_GH);
    assert.deepStrictEqual(capturedArgs, ['auth', 'token', '--hostname', 'github.com']);
    assert.strictEqual(capturedOpts.shell, false);
    assert.strictEqual(capturedEnv.GH_PROMPT_DISABLED, '1');
    assert.strictEqual(capturedEnv.NO_COLOR, '1');
    assert.strictEqual(capturedEnv.APPDATA, dirtyEnv.APPDATA);
    assert.strictEqual(capturedEnv.DOCKER_HOST, dirtyEnv.DOCKER_HOST);
    for (const forbidden of [
      'GH_TOKEN',
      'GITHUB_TOKEN',
      'GITHUB_PERSONAL_ACCESS_TOKEN',
      'GITHUB_ENTERPRISE_TOKEN',
      'GH_ENTERPRISE_TOKEN',
      'GH_HOST',
      'GH_CONFIG_DIR',
      'XDG_CONFIG_HOME',
      'NODE_OPTIONS',
      'UNRELATED_SECRET',
    ]) {
      assert.strictEqual(forbidden in capturedEnv, false, `gh env leaked ${forbidden}`);
    }
    assert.strictEqual(spec.command, FAKE_DOCKER);
    assert.deepStrictEqual(spec.args, [
      'run', '-i', '--rm', '-e', 'GITHUB_PERSONAL_ACCESS_TOKEN', PINNED_GITHUB_MCP_IMAGE,
    ]);
    assert.strictEqual(spec.args.every((a) => !a.includes('=') && !a.includes('synthetic-gh-tok-001')), true);
    assert.strictEqual(spec.env.GITHUB_PERSONAL_ACCESS_TOKEN, 'synthetic-gh-tok-001');
    assert.strictEqual('GH_TOKEN' in spec.env, false);
    assert.strictEqual('UNRELATED_SECRET' in spec.env, false);
  } finally {
    spec.secretBuf.fill(0);
  }

  // #9 gh auth token error / empty / multiline / control char
  assert.throws(
    () => resolveGithubToken({
      ghPath: FAKE_GH,
      fsOps: makeFs([FAKE_GH]),
      spawnSync: () => ({ status: 1, stdout: Buffer.alloc(0), stderr: Buffer.from('secret-stderr') }),
    }),
    (err) => err.code === 'GH_AUTH_UNAVAILABLE' && !err.message.includes('secret-stderr')
  );
  for (const badOut of ['', '\n', 'line1\nline2', 'has space']) {
    assert.throws(
      () => resolveGithubToken({
        ghPath: FAKE_GH,
        fsOps: makeFs([FAKE_GH]),
        spawnSync: () => ({ status: 0, stdout: Buffer.from(badOut, 'utf8'), stderr: Buffer.alloc(0) }),
      }),
      { code: 'SECRET_ENCODING_INVALID' }
    );
  }
});

test('McpLauncher - #17 N3 pinned upstream versions/digests are exact and exclude latest/unversioned', () => {
  assert.match(PINNED_NOTION_MCP_PACKAGE, /^@notionhq\/notion-mcp-server@\d+\.\d+\.\d+$/);
  assert.match(PINNED_GITHUB_MCP_IMAGE, /^ghcr\.io\/github\/github-mcp-server:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$/);
  assert.strictEqual(PINNED_NOTION_MCP_PACKAGE.includes('latest'), false);
  assert.strictEqual(PINNED_GITHUB_MCP_IMAGE.includes(':latest'), false);
  for (const k of ISOLATED_BASE_ENV_KEYS) {
    assert.strictEqual(/^(GH_|GITHUB_|XDG_CONFIG_HOME$|NODE_OPTIONS$|NOTION_|OPENAPI_MCP_HEADERS$|JULES_|GEMINI_)/i.test(k), false, `Forbidden key in allowlist: ${k}`);
  }
});

test('McpLauncher - #11/#18 NB1 launch stdout pure, zeroizes secretBuf, forwards SIGINT/SIGTERM/SIGBREAK and cleans listeners', async () => {
  const proc = new EventEmitter();
  const secretBuf = Buffer.from('synthetic-notion-tok-002', 'utf8');
  let childRef = null;
  let capturedStdio = null;

  const stdout = makeStream();
  const stderr = makeStream();
  const resPromise = runMcpLauncherCli({
    argv: ['launch', '--server', 'notion'],
    stdout,
    stderr,
    provider: { getManagedSecret: () => secretBuf },
    nodeExecPath: FAKE_NODE,
    npxCliPath: FAKE_NPX,
    platform: 'win32',
    fsOps: makeFs([FAKE_NODE, FAKE_NPX]),
    proc,
    spawn(_cmd, _args, opts) {
      capturedStdio = opts.stdio;
      assert.strictEqual(opts.shell, false);
      const child = new EventEmitter();
      child.killedSignals = [];
      child.kill = (sig) => {
        child.killedSignals.push(sig);
        return true;
      };
      childRef = child;
      return child;
    },
  });

  // Allow microtask to run spawn
  await new Promise((r) => setImmediate(r));
  assert.strictEqual(capturedStdio, 'inherit');
  assert.strictEqual(secretBuf.every((b) => b === 0), true, 'secretBuf must be zeroized right after spawn');

  for (const sig of FORWARDED_SIGNALS) {
    assert.strictEqual(proc.listenerCount(sig), 1, `Expected listener registered for ${sig}`);
    proc.emit(sig);
  }
  assert.deepStrictEqual(childRef.killedSignals, ['SIGINT', 'SIGTERM', undefined]);

  childRef.emit('exit', 0, null);
  const res = await resPromise;
  assert.strictEqual(res.ok, true);
  assert.strictEqual(res.exitCode, 0);
  assert.strictEqual(stdout.text(), '');
  assert.strictEqual(stderr.text(), '');
  for (const sig of FORWARDED_SIGNALS) {
    assert.strictEqual(proc.listenerCount(sig), 0, `Listener leaked for ${sig}`);
  }
});

test('McpLauncher - #12/#13 Notion token lifecycle argv guards and validate-before-delete rotation', async () => {
  const stdout = makeStream();
  const stderr = makeStream();
  let accessTouched = false;
  const badArgv = await runMcpLauncherCli({
    argv: ['set-notion-token', '--api-key=secret'],
    stdout,
    stderr,
    access: { isPresent() { accessTouched = true; return false; }, createNew() { accessTouched = true; } },
  });
  assert.strictEqual(badArgv.code, 'SECRET_IN_ARGV_FORBIDDEN');
  assert.strictEqual(accessTouched, false);
  assert.strictEqual(stderr.text().includes('secret'), false);

  // rotate invalid new value -> deleteExact called 0 times
  let deleteCalls = 0;
  assert.throws(
    () => rotateNotionToken({
      deleteExact() { deleteCalls++; },
      createNew() {},
    }, Buffer.from('bad token', 'utf8')),
    { code: 'SECRET_ENCODING_INVALID' }
  );
  assert.strictEqual(deleteCalls, 0);

  // rotate createNew fails after deleteExact -> DELETED_NOT_RECREATED & Buffer zeroized
  const order = [];
  const goodTok = Buffer.from('synthetic-notion-rot-001', 'utf8');
  assert.throws(
    () => rotateNotionToken({
      deleteExact() { order.push('delete'); return true; },
      createNew(_ref, blob) {
        order.push('create');
        throw Object.assign(new Error('raw-fail'), { code: 'PROVIDER_ACCESS_DENIED' });
      },
    }, goodTok),
    (err) => err.code === 'PROVIDER_ACCESS_DENIED' && err.state === 'DELETED_NOT_RECREATED'
  );
  assert.deepStrictEqual(order, ['delete', 'create']);

  // set/remove happy paths
  let stored = false;
  assert.deepStrictEqual(setNotionToken({
    isPresent: () => stored,
    createNew: () => { stored = true; return true; },
  }, Buffer.from('synthetic-notion-set-001', 'utf8')), { action: 'CREATED', present: true });
  assert.deepStrictEqual(removeNotionToken({
    deleteExact: () => { const prev = stored; stored = false; return prev; },
  }), { action: 'DELETED', present: false });
});

test('McpLauncher - #14/#15/#16 doctor redaction/presence-only, cleanup gates, and print-config zero env', () => {
  const dirtyEnv = {
    USERPROFILE: 'C:\\Users\\RealAlice',
    LOCALAPPDATA: 'C:\\Users\\RealAlice\\AppData\\Local',
    APPDATA: 'C:\\Users\\RealAlice\\AppData\\Roaming',
    NOTION_API_TOKEN: 'secret-notion-value-xyz',
    GITHUB_TOKEN: 'secret-gh-value-xyz',
    GEMINI_API_KEY: 'secret-gemini-value-xyz',
    GH_TOKEN: 'must-strip-in-doctor',
  };
  let statusArgs = null;
  let statusEnv = null;
  const doc = runMcpDoctor({
    access: { isPresent: () => true },
    sourceEnv: dirtyEnv,
    envHints: dirtyEnv,
    nodeExecPath: FAKE_NODE,
    npxCliPath: FAKE_NPX,
    ghPath: FAKE_GH,
    dockerPath: FAKE_DOCKER,
    platform: 'win32',
    fsOps: makeFs([FAKE_NODE, FAKE_NPX, FAKE_GH, FAKE_DOCKER]),
    spawnSync(_cmd, args, opts) {
      statusArgs = args;
      statusEnv = opts.env;
      return { status: 0, stdout: Buffer.alloc(0), stderr: Buffer.alloc(0) };
    },
  });
  assert.deepStrictEqual(statusArgs, ['auth', 'status', '--hostname', 'github.com']);
  assert.strictEqual('GH_TOKEN' in statusEnv, false);
  const serialized = JSON.stringify(doc);
  assert.strictEqual(serialized.includes('secret-notion-value-xyz'), false);
  assert.strictEqual(serialized.includes('secret-gh-value-xyz'), false);
  assert.strictEqual(serialized.includes('secret-gemini-value-xyz'), false);
  assert.strictEqual(serialized.includes('RealAlice'), false);
  assert.strictEqual(doc.legacyEnvPresence.NOTION_API_TOKEN, 'PRESENT');
  assert.strictEqual(doc.legacyEnvPresence.OPENAPI_MCP_HEADERS, 'ABSENT');
  assert.strictEqual(doc.legacyEnvPresence.GEMINI_API_KEY, 'PRESENT');

  // #15 cleanup plan gates & GEMINI_API_KEY always protected
  const plan = evaluateLegacyEnvCleanupPlan(doc, { confirmJulesRetired: false });
  assert.deepStrictEqual(plan.eligibleNames, ['NOTION_API_TOKEN', 'GITHUB_TOKEN']);
  const geminiItem = plan.items.find((i) => i.name === 'GEMINI_API_KEY');
  assert.strictEqual(geminiItem.eligible, false);
  assert.strictEqual(geminiItem.reason, 'OWNER_SEC05_DEFERRED');

  assert.throws(
    () => executeLegacyEnvCleanup({ doctorResult: doc, confirmed: false, removeEnvVarFn: () => {} }),
    { code: 'CLEANUP_CONFIRMATION_REQUIRED' }
  );
  const removed = [];
  const execRes = executeLegacyEnvCleanup({
    doctorResult: doc,
    confirmed: true,
    removeEnvVarFn: (name) => removed.push(name),
  });
  assert.deepStrictEqual(removed, ['NOTION_API_TOKEN', 'GITHUB_TOKEN']);
  assert.strictEqual(execRes.skipped.includes('GEMINI_API_KEY'), true);

  // When Notion credential absent, Notion keys are NOT eligible
  const docNoCred = JSON.parse(JSON.stringify(doc));
  docNoCred.notion.credentialPresent = false;
  const planNoCred = evaluateLegacyEnvCleanupPlan(docNoCred);
  assert.strictEqual(planNoCred.eligibleNames.includes('NOTION_API_TOKEN'), false);

  // #16 print-config has zero env blocks or secret values
  const cfg = buildNonSecretMcpConfigSnippet({ repoRoot: 'C:\\repo' });
  const cfgText = JSON.stringify(cfg);
  assert.strictEqual(cfgText.includes('"env"'), false);
  assert.strictEqual(cfg.mcpServers['notion-mcp-server'].args.includes('notion'), true);
  assert.strictEqual(cfg.mcpServers['github-mcp-server'].args.includes('github'), true);
});

test('McpLauncher - NB1 J17/J24/J23/J20/J21 spawnSync limits, stdout zeroization, literal signals, Windows case-insensitive env', async () => {
  // J17/J24: resolveGithubToken & runMcpDoctor pass timeout=15000 and maxBuffer=65536
  const tokenOpts = [];
  const rawTokenBuf = Buffer.from('synthetic-j23-tok-001\n', 'utf8');
  const got = resolveGithubToken({
    ghPath: FAKE_GH,
    fsOps: makeFs([FAKE_GH]),
    spawnSync(_cmd, _args, opts) {
      tokenOpts.push(opts);
      return { status: 0, stdout: rawTokenBuf, stderr: Buffer.alloc(0) };
    },
  });
  try {
    assert.strictEqual(tokenOpts[0].timeout, GH_CMD_TIMEOUT_MS);
    assert.strictEqual(tokenOpts[0].timeout, 15000);
    assert.strictEqual(tokenOpts[0].maxBuffer, 65536);
    assert.strictEqual(rawTokenBuf.every((b) => b === 0), true, 'J23 rawStdout must be zeroized on success');
  } finally {
    got.fill(0);
  }

  // J23 failure path zeroization
  const rawFailBuf = Buffer.from('synthetic-j23-fail-secret', 'utf8');
  assert.throws(
    () => resolveGithubToken({
      ghPath: FAKE_GH,
      fsOps: makeFs([FAKE_GH]),
      spawnSync: () => ({ status: 1, stdout: rawFailBuf, stderr: Buffer.alloc(0) }),
    }),
    { code: 'GH_AUTH_UNAVAILABLE' }
  );
  assert.strictEqual(rawFailBuf.every((b) => b === 0), true, 'J23 rawStdout must be zeroized on failure');

  // J17/J24 on runMcpDoctor
  let docOpts = null;
  runMcpDoctor({
    access: { isPresent: () => false },
    ghPath: FAKE_GH,
    dockerPath: FAKE_DOCKER,
    nodeExecPath: FAKE_NODE,
    npxCliPath: FAKE_NPX,
    platform: 'win32',
    fsOps: makeFs([FAKE_GH, FAKE_DOCKER, FAKE_NODE, FAKE_NPX]),
    spawnSync(_cmd, _args, opts) {
      docOpts = opts;
      return { status: 0, stdout: Buffer.alloc(0), stderr: Buffer.alloc(0) };
    },
  });
  assert.strictEqual(docOpts.timeout, 15000);
  assert.strictEqual(docOpts.maxBuffer, 65536);

  // J20 literal signal names registered once each and removed on exit
  const proc = new EventEmitter();
  const sBuf = Buffer.from('synthetic-j20-tok', 'utf8');
  let childRef = null;
  const p = launchMcpServer({
    server: 'notion',
    provider: { getManagedSecret: () => sBuf },
    nodeExecPath: FAKE_NODE,
    npxCliPath: FAKE_NPX,
    platform: 'win32',
    fsOps: makeFs([FAKE_NODE, FAKE_NPX]),
    proc,
    spawn() {
      const c = new EventEmitter();
      c.kill = () => true;
      childRef = c;
      return c;
    },
  });
  await new Promise((r) => setImmediate(r));
  for (const sig of ['SIGINT', 'SIGTERM', 'SIGBREAK']) {
    assert.strictEqual(proc.listenerCount(sig), 1, `J20 listener count mismatch for ${sig}`);
  }
  childRef.emit('exit', 0, null);
  await p;
  for (const sig of ['SIGINT', 'SIGTERM', 'SIGBREAK']) {
    assert.strictEqual(proc.listenerCount(sig), 0, `J20 listener leaked for ${sig}`);
  }

  // J21 mixed-case Windows keys kept cleanly and forbidden keys stripped
  const mixedWinEnv = {
    Path: 'C:\\Windows\\System32',
    SYSTEMROOT: 'C:\\Windows',
    appdata: 'C:\\Users\\syn\\AppData\\Roaming',
    node_options: '--require evil',
    Gh_Token: 'old-gh',
  };
  const isolated = buildIsolatedBaseEnv(mixedWinEnv, 'win32');
  assert.strictEqual(isolated.PATH, 'C:\\Windows\\System32');
  assert.strictEqual(isolated.SystemRoot, 'C:\\Windows');
  assert.strictEqual(isolated.APPDATA, 'C:\\Users\\syn\\AppData\\Roaming');
  assert.strictEqual('NODE_OPTIONS' in isolated, false);
  assert.strictEqual('node_options' in isolated, false);
  assert.strictEqual('GH_TOKEN' in isolated, false);
  assert.strictEqual('Gh_Token' in isolated, false);
});

test('McpLauncher - NB2 linux keeps SIGBREAK arg and kill() error/false falls back to no-arg kill()', async () => {
  // Linux keeps explicit SIGBREAK
  const procLinux = new EventEmitter();
  let childLinux = null;
  const pLinux = launchMcpServer({
    server: 'notion',
    provider: { getManagedSecret: () => Buffer.from('syn-nb2-lnx', 'utf8') },
    nodeExecPath: FAKE_NODE,
    npxCliPath: FAKE_NPX,
    platform: 'linux',
    fsOps: makeFs([FAKE_NODE, FAKE_NPX]),
    proc: procLinux,
    spawn() {
      const c = new EventEmitter();
      c.killedSignals = [];
      c.kill = (sig) => { c.killedSignals.push(sig); return true; };
      childLinux = c;
      return c;
    },
  });
  await new Promise((r) => setImmediate(r));
  procLinux.emit('SIGBREAK');
  assert.deepStrictEqual(childLinux.killedSignals, ['SIGBREAK']);
  childLinux.emit('exit', 0, null);
  await pLinux;

  // ENOSYS throw fallback and false return fallback
  for (const mode of ['throw', 'false']) {
    const proc = new EventEmitter();
    let child = null;
    const p = launchMcpServer({
      server: 'notion',
      provider: { getManagedSecret: () => Buffer.from('syn-nb2-fb', 'utf8') },
      nodeExecPath: FAKE_NODE,
      npxCliPath: FAKE_NPX,
      platform: 'win32',
      fsOps: makeFs([FAKE_NODE, FAKE_NPX]),
      proc,
      spawn() {
        const c = new EventEmitter();
        c.killedSignals = [];
        c.kill = (sig) => {
          c.killedSignals.push(sig);
          if (sig !== undefined) {
            if (mode === 'throw') {
              throw Object.assign(new Error('ENOSYS'), { code: 'ENOSYS' });
            }
            return false;
          }
          return true;
        };
        child = c;
        return c;
      },
    });
    await new Promise((r) => setImmediate(r));
    proc.emit('SIGTERM');
    assert.deepStrictEqual(child.killedSignals, ['SIGTERM', undefined]);
    child.emit('exit', 0, null);
    await p;
  }
});

test('McpLauncher - N1(a)/(b)/(d)/(f) & NB2 pinned 2.6.2 + npm_config_before + v2.3.0 + npxCache deps', () => {
  assert.strictEqual(PINNED_NOTION_MCP_PACKAGE, '@notionhq/notion-mcp-server@2.6.2');
  assert.strictEqual(PINNED_NPM_BEFORE, '2026-12-14T00:00:00Z');
  assert.match(PINNED_NPM_BEFORE, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/);
  assert.strictEqual(Number.isNaN(Date.parse(PINNED_NPM_BEFORE)), false);
  assert.strictEqual(PINNED_GITHUB_MCP_IMAGE, 'ghcr.io/github/github-mcp-server:v2.3.0@sha256:f8ee4dedc7d5c8cb32854ab91cc92a31c55a8a5510708cf8742e9f9427588ca6');

  const spec = resolveNotionLaunchSpec({
    provider: { getManagedSecret: () => Buffer.from('syn-n1-tok', 'utf8') },
    nodeExecPath: FAKE_NODE,
    npxCliPath: FAKE_NPX,
    platform: 'win32',
    fsOps: makeFs([FAKE_NODE, FAKE_NPX]),
  });
  try {
    assert.strictEqual(spec.env.npm_config_ignore_scripts, 'true');
    assert.strictEqual(spec.env.npm_config_before, PINNED_NPM_BEFORE);
  } finally {
    spec.secretBuf.fill(0);
  }

  // Mock npx _npx cache inspection (N1(f))
  const fakeCache = path.join('C:', 'Users', 'RealAlice', 'AppData', 'Local', 'npm-cache', '_npx');
  const hashDir = path.join(fakeCache, 'deadbeef');
  const nm = path.join(hashDir, 'node_modules');
  const files = new Map([
    [path.normalize(path.join(nm, '@notionhq', 'notion-mcp-server', 'package.json')), JSON.stringify({ version: '2.6.2' })],
    [path.normalize(path.join(nm, '@modelcontextprotocol', 'sdk', 'package.json')), JSON.stringify({ version: '1.12.0' })],
    [path.normalize(path.join(nm, 'zod', 'package.json')), JSON.stringify({ version: '3.24.0' })],
  ]);
  const dirs = new Map([
    [path.normalize(fakeCache), ['deadbeef']],
    [path.normalize(nm), ['.bin', '@modelcontextprotocol', '@notionhq', 'zod']],
    [path.normalize(path.join(nm, '@modelcontextprotocol')), ['sdk']],
    [path.normalize(path.join(nm, '@notionhq')), ['notion-mcp-server']],
  ]);
  const mockFs = {
    existsSync: (p) => {
      const np = path.normalize(p);
      return files.has(np) || dirs.has(np) || np === path.normalize(FAKE_NODE) || np === path.normalize(FAKE_NPX);
    },
    readdirSync: (p) => dirs.get(path.normalize(p)) || [],
    readFileSync: (p) => files.get(path.normalize(p)),
  };
  const doc = runMcpDoctor({
    access: { isPresent: () => true },
    sourceEnv: { USERPROFILE: 'C:\\Users\\RealAlice', LOCALAPPDATA: 'C:\\Users\\RealAlice\\AppData\\Local' },
    npxCacheDir: fakeCache,
    nodeExecPath: FAKE_NODE,
    npxCliPath: FAKE_NPX,
    platform: 'win32',
    fsOps: mockFs,
  });
  assert.strictEqual(doc.pinned.npmBefore, PINNED_NPM_BEFORE);
  assert.strictEqual(doc.npxCache.installedInNpxCache, true);
  assert.strictEqual(doc.npxCache.packageVersion, '2.6.2');
  assert.strictEqual(doc.npxCache.cacheDir.includes('RealAlice'), false);
  assert.deepStrictEqual(doc.npxCache.dependencies, {
    '@modelcontextprotocol/sdk': '1.12.0',
    '@notionhq/notion-mcp-server': '2.6.2',
    zod: '3.24.0',
  });

  // Absent cache returns installedInNpxCache=false cleanly
  const docEmpty = runMcpDoctor({
    access: { isPresent: () => false },
    npxCacheDir: path.join('C:', 'missing-npx'),
    nodeExecPath: FAKE_NODE,
    npxCliPath: FAKE_NPX,
    platform: 'win32',
    fsOps: makeFs([FAKE_NODE, FAKE_NPX]),
  });
  assert.deepStrictEqual(docEmpty.npxCache.dependencies, {});
  assert.strictEqual(docEmpty.npxCache.installedInNpxCache, false);
  assert.strictEqual(docEmpty.npxCache.packageVersion, null);
});

test('McpLauncher - NB1 3-scope presence reporting, User-vs-Machine cleanup plan, and CLI allowlist validation', async () => {
  const doc = runMcpDoctor({
    access: { isPresent: () => true },
    sourceEnv: { NOTION_API_TOKEN: 'syn-proc-only', GITHUB_TOKEN: 'syn-gh-proc' },
    userPresentKeys: ['NOTION_TOKEN', 'NOTION_API_TOKEN'],
    machinePresentKeys: ['GITHUB_TOKEN'],
    nodeExecPath: FAKE_NODE,
    npxCliPath: FAKE_NPX,
    ghPath: FAKE_GH,
    dockerPath: FAKE_DOCKER,
    platform: 'win32',
    fsOps: makeFs([FAKE_NODE, FAKE_NPX, FAKE_GH, FAKE_DOCKER]),
    spawnSync: () => ({ status: 0, stdout: Buffer.alloc(0), stderr: Buffer.alloc(0) }),
  });
  assert.strictEqual(doc.legacyEnvPresenceByScope.process.NOTION_API_TOKEN, 'PRESENT');
  assert.strictEqual(doc.legacyEnvPresenceByScope.process.NOTION_TOKEN, 'ABSENT');
  assert.strictEqual(doc.legacyEnvPresenceByScope.user.NOTION_TOKEN, 'PRESENT');
  assert.strictEqual(doc.legacyEnvPresenceByScope.user.GITHUB_TOKEN, 'ABSENT');
  assert.strictEqual(doc.legacyEnvPresenceByScope.machine.GITHUB_TOKEN, 'PRESENT');

  const plan = evaluateLegacyEnvCleanupPlan(doc);
  assert.deepStrictEqual(plan.eligibleNames, ['NOTION_API_TOKEN', 'NOTION_TOKEN']);
  assert.deepStrictEqual(plan.machinePresentNames, ['GITHUB_TOKEN']);

  // CLI doctor & cleanup-plan accept allowlisted keys
  const stdout = makeStream();
  const stderr = makeStream();
  const cliOk = await runMcpLauncherCli({
    argv: ['cleanup-plan', '--user-env-present=NOTION_TOKEN', '--machine-env-present=GITHUB_TOKEN'],
    stdout,
    stderr,
    access: { isPresent: () => true },
    sourceEnv: {},
    nodeExecPath: FAKE_NODE,
    npxCliPath: FAKE_NPX,
    ghPath: FAKE_GH,
    dockerPath: FAKE_DOCKER,
    platform: 'win32',
    fsOps: makeFs([FAKE_NODE, FAKE_NPX, FAKE_GH, FAKE_DOCKER]),
    spawnSync: () => ({ status: 0, stdout: Buffer.alloc(0), stderr: Buffer.alloc(0) }),
  });
  assert.strictEqual(cliOk.exitCode, 0);
  assert.deepStrictEqual(cliOk.result.eligibleNames, ['NOTION_TOKEN']);
  assert.deepStrictEqual(cliOk.result.machinePresentNames, ['GITHUB_TOKEN']);

  // CLI rejects unknown/non-allowlisted key name without echoing it
  const errStream = makeStream();
  const cliBad = await runMcpLauncherCli({
    argv: ['doctor', '--user-env-present=NOT_A_LEGACY_SECRET_NAME'],
    stdout: makeStream(),
    stderr: errStream,
  });
  assert.strictEqual(cliBad.exitCode, 1);
  assert.strictEqual(cliBad.code, 'INVALID_ARGUMENT');
  assert.strictEqual(errStream.text().includes('NOT_A_LEGACY_SECRET_NAME'), false);
});

test('McpLauncher - INC-3 NB1 skips non-Notion _npx subdir before Notion subdir (kills K18)', () => {
  const cacheRoot = 'C:\\Users\\alice\\AppData\\Local\\npm-cache\\_npx';
  const dirOther = path.join(cacheRoot, 'aaa-non-notion', 'node_modules');
  const dirPinned = path.join(cacheRoot, 'bbb-notion-pinned', 'node_modules');
  const files = new Map([
    [path.join(dirOther, 'other-pkg', 'package.json'), JSON.stringify({ name: 'other-pkg', version: '9.9.9' })],
    [path.join(dirPinned, '@notionhq', 'notion-mcp-server', 'package.json'), JSON.stringify({ name: '@notionhq/notion-mcp-server', version: PINNED_NOTION_MCP_VERSION })],
    [path.join(dirPinned, 'zod', 'package.json'), JSON.stringify({ name: 'zod', version: '3.23.8' })],
  ]);
  const dirs = new Map([
    [cacheRoot, ['aaa-non-notion', 'bbb-notion-pinned']],
    [dirOther, ['other-pkg']],
    [dirPinned, ['@notionhq', 'zod']],
    [path.join(dirPinned, '@notionhq'), ['notion-mcp-server']],
  ]);
  const res = inspectNpxCacheForNotion({
    npxCacheDir: cacheRoot,
    sourceEnv: { LOCALAPPDATA: 'C:\\Users\\alice\\AppData\\Local', USERPROFILE: 'C:\\Users\\alice' },
    platform: 'win32',
    fsOps: {
      existsSync: (p) => files.has(p) || dirs.has(p),
      readdirSync: (p) => dirs.get(p) || [],
      readFileSync: (p) => files.get(p),
    },
  });
  assert.strictEqual(res.installedInNpxCache, true);
  assert.strictEqual(res.packageVersion, '2.6.2');
  assert.deepStrictEqual(res.dependencies, { '@notionhq/notion-mcp-server': '2.6.2', zod: '3.23.8' });
  assert.strictEqual(res.entries.length, 1);
  assert.strictEqual(res.entries[0].isActivePinnedVersion, true);
  assert.strictEqual(JSON.stringify(res).includes('alice'), false);
});

test('McpLauncher - INC-3 NB1 prefers pinned 2.6.2 over stale 2.7.0 when both exist in _npx', () => {
  const cacheRoot = 'C:\\Users\\alice\\AppData\\Local\\npm-cache\\_npx';
  const dirStale = path.join(cacheRoot, '000-stale-270', 'node_modules');
  const dirPinned = path.join(cacheRoot, '999-pinned-262', 'node_modules');
  const files = new Map([
    [path.join(dirStale, '@notionhq', 'notion-mcp-server', 'package.json'), JSON.stringify({ version: '2.7.0' })],
    [path.join(dirStale, 'stale-dep', 'package.json'), JSON.stringify({ version: '1.0.0' })],
    [path.join(dirPinned, '@notionhq', 'notion-mcp-server', 'package.json'), JSON.stringify({ version: '2.6.2' })],
    [path.join(dirPinned, 'pinned-dep', 'package.json'), JSON.stringify({ version: '2.0.0' })],
  ]);
  const dirs = new Map([
    [cacheRoot, ['000-stale-270', '999-pinned-262']],
    [dirStale, ['@notionhq', 'stale-dep']],
    [path.join(dirStale, '@notionhq'), ['notion-mcp-server']],
    [dirPinned, ['@notionhq', 'pinned-dep']],
    [path.join(dirPinned, '@notionhq'), ['notion-mcp-server']],
  ]);
  const res = inspectNpxCacheForNotion({
    npxCacheDir: cacheRoot,
    sourceEnv: { LOCALAPPDATA: 'C:\\Users\\alice\\AppData\\Local', USERPROFILE: 'C:\\Users\\alice' },
    platform: 'win32',
    fsOps: {
      existsSync: (p) => files.has(p) || dirs.has(p),
      readdirSync: (p) => dirs.get(p) || [],
      readFileSync: (p) => files.get(p),
    },
  });
  assert.strictEqual(res.installedInNpxCache, true);
  assert.strictEqual(res.packageVersion, '2.6.2');
  assert.deepStrictEqual(res.dependencies, { '@notionhq/notion-mcp-server': '2.6.2', 'pinned-dep': '2.0.0' });
  assert.strictEqual(res.entries.length, 2);
  assert.strictEqual(res.entries[0].packageVersion, '2.6.2');
  assert.strictEqual(res.entries[0].isActivePinnedVersion, true);
  assert.strictEqual(res.entries[1].packageVersion, '2.7.0');
  assert.strictEqual(res.entries[1].isActivePinnedVersion, false);
});

test('McpLauncher - INC-3 NB1 reports top-level absent when only non-pinned 2.7.0 exists', () => {
  const cacheRoot = 'C:\\Users\\alice\\AppData\\Local\\npm-cache\\_npx';
  const dirStale = path.join(cacheRoot, 'only-stale-270', 'node_modules');
  const files = new Map([
    [path.join(dirStale, '@notionhq', 'notion-mcp-server', 'package.json'), JSON.stringify({ version: '2.7.0' })],
  ]);
  const dirs = new Map([
    [cacheRoot, ['only-stale-270']],
    [dirStale, ['@notionhq']],
    [path.join(dirStale, '@notionhq'), ['notion-mcp-server']],
  ]);
  const res = inspectNpxCacheForNotion({
    npxCacheDir: cacheRoot,
    sourceEnv: { LOCALAPPDATA: 'C:\\Users\\alice\\AppData\\Local', USERPROFILE: 'C:\\Users\\alice' },
    platform: 'win32',
    fsOps: {
      existsSync: (p) => files.has(p) || dirs.has(p),
      readdirSync: (p) => dirs.get(p) || [],
      readFileSync: (p) => files.get(p),
    },
  });
  assert.strictEqual(res.installedInNpxCache, false);
  assert.strictEqual(res.packageVersion, null);
  assert.deepStrictEqual(res.dependencies, {});
  assert.strictEqual(res.entries.length, 1);
  assert.strictEqual(res.entries[0].packageVersion, '2.7.0');
  assert.strictEqual(res.entries[0].isActivePinnedVersion, false);
});

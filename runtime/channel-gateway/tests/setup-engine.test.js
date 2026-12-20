/**
 * runtime/channel-gateway/tests/setup-engine.test.js
 *
 * SEC-03 INC-1: Pure DI deterministic unit tests for setup-engine.js.
 * Zero child_process imports, zero local ./ helper imports, zero skips on Linux & Windows.
 */

'use strict';

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const {
  CLIPBOARD_HISTORY_REMINDER_CODE,
  SetupEngineError,
  encodeSecretUtf8BufferToUtf16le,
  detectSyncedPathSegment,
  redactUserPath,
  resolveSetupLocations,
  inspectSetupStatus,
  ensureLocalApiHmac,
  rotateLocalApiHmac,
  setTelegramBotToken,
  rotateTelegramBotToken,
  removeTelegramBotToken,
  buildOrUpdateSetupConfig,
  writeFileAtomic,
  writeSetupConfigAtomic,
  buildManualGatewayLauncher,
  writeManualGatewayLauncher,
  clearCurrentClipboardIfConsented,
} = require('../core/setup-engine');
const {
  CredentialManagerError,
} = require('../core/managed-credential-target');
const {
  MAX_BLOB_SIZE,
} = require('../core/windows-credential-manager-access');

function makeShortTmp(prefix) {
  return fs.mkdtempSync(path.join(os.tmpdir(), prefix));
}

function shortSyntheticRoot() {
  return process.platform === 'win32' ? 'C:\\s3' : '/s3';
}

function makeFakeAccess(initial = {}) {
  const store = new Map(Object.entries(initial));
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
      const k = keyOf(ref);
      if (store.has(k)) {
        throw new CredentialManagerError('Already exists', 'CREDENTIAL_ALREADY_EXISTS');
      }
      store.set(k, Buffer.from(blob));
      return true;
    },
    deleteExact(ref) {
      calls.push({ op: 'deleteExact', ref });
      return store.delete(keyOf(ref));
    },
    read() {
      throw new Error('FORBIDDEN_READ_CALL');
    },
    list() {
      throw new Error('FORBIDDEN_LIST_CALL');
    },
    enumerate() {
      throw new Error('FORBIDDEN_ENUMERATE_CALL');
    },
  };
}

test('SetupEngine #2 & #3: setTelegramBotToken never overwrites; ensureLocalApiHmac is idempotent', () => {
  const access = makeFakeAccess({
    'gateway-local-api-hmac:': Buffer.from('existing-hmac', 'utf16le'),
    'gateway-telegram-bot-token:bot-a': Buffer.from('existing-tok', 'utf16le'),
  });

  // #3: existing HMAC -> UNCHANGED, createNew not called
  const hmacRes = ensureLocalApiHmac(access);
  assert.deepStrictEqual(hmacRes, { action: 'UNCHANGED', present: true });
  assert.strictEqual(access.calls.filter((c) => c.op === 'createNew').length, 0);

  // #2: existing Telegram token -> CREDENTIAL_ALREADY_EXISTS, no delete/create
  const secret = Buffer.from('new-bot-token', 'utf8');
  assert.throws(
    () => setTelegramBotToken(access, 'bot-a', secret),
    (err) => err instanceof SetupEngineError && err.code === 'CREDENTIAL_ALREADY_EXISTS'
  );
  assert.strictEqual(access.calls.filter((c) => c.op === 'deleteExact').length, 0);
  assert.strictEqual(access.calls.filter((c) => c.op === 'createNew').length, 0);

  // Positive create paths
  const accessEmpty = makeFakeAccess();
  const createdHmac = ensureLocalApiHmac(accessEmpty);
  assert.deepStrictEqual(createdHmac, { action: 'CREATED', present: true });
  const hmacCall = accessEmpty.calls.find((c) => c.op === 'createNew');
  assert.ok(hmacCall.blob.every((b) => b === 0), 'HMAC temp blob must be zeroized');

  const createdTok = setTelegramBotToken(accessEmpty, 'bot-b', Buffer.from('tok-123', 'utf8'));
  assert.deepStrictEqual(createdTok, { action: 'CREATED', present: true, accountId: 'bot-b' });
  const tokCall = accessEmpty.calls.filter((c) => c.op === 'createNew')[1];
  assert.ok(tokCall.blob.every((b) => b === 0), 'Token temp blob must be zeroized');
});

test('SetupEngine #4: encodeSecretUtf8BufferToUtf16le & setTelegramBotToken reject empty, control chars, BOM, and oversize', () => {
  const access = makeFakeAccess();
  const badInputs = [
    Buffer.alloc(0),
    Buffer.from('bad\ntok', 'utf8'),
    Buffer.from('bad\rtok', 'utf8'),
    Buffer.from('bad\x00tok', 'utf8'),
    Buffer.from('\uFEFFtok', 'utf8'),
    Buffer.from('x'.repeat(MAX_BLOB_SIZE / 2 + 1), 'utf8'),
    Buffer.from([0xFF, 0xFE, 0xFD]),
  ];
  for (const buf of badInputs) {
    assert.throws(
      () => setTelegramBotToken(access, 'bot-x', buf),
      (err) => err instanceof SetupEngineError && err.code === 'SECRET_ENCODING_INVALID'
    );
  }
  assert.strictEqual(access.calls.length, 0);
  assert.throws(
    () => encodeSecretUtf8BufferToUtf16le('not-a-buffer'),
    (err) => err instanceof SetupEngineError && err.code === 'SECRET_ENCODING_INVALID'
  );
});

test('SetupEngine #6: writeSetupConfigAtomic rejects configPath inside repoRoot and symlink into repoRoot', () => {
  const baseDir = makeShortTmp('s3c6-');
  try {
    const repoRoot = path.join(baseDir, 'repo');
    const extDir = path.join(baseDir, 'ext');
    fs.mkdirSync(repoRoot, { recursive: true });
    fs.mkdirSync(extDir, { recursive: true });

    const sRoot = shortSyntheticRoot();
    const locations = resolveSetupLocations({
      repoRoot,
      knownFolders: {
        desktopDirectory: path.join(sRoot, 'd'),
        localApplicationData: path.join(sRoot, 'l'),
      },
    });
    const config = buildOrUpdateSetupConfig({ locations });

    // Direct inside repoRoot
    assert.throws(
      () => writeSetupConfigAtomic({
        configPath: path.join(repoRoot, 'cfg.json'),
        repoRoot,
        config,
      }),
      (err) => err instanceof SetupEngineError && err.code === 'CONFIG_PATH_IN_REPO'
    );
    assert.strictEqual(fs.existsSync(path.join(repoRoot, 'cfg.json')), false);

    // Symlink resolving into repoRoot (skip symlink test gracefully only if OS denies? NO: inject realpathSync!)
    const fakeFs = {
      ...fs,
      realpathSync(p) {
        if (p === path.join(extDir, 'link', 'cfg.json') || p === path.join(extDir, 'link')) {
          return path.join(repoRoot, 'cfg.json');
        }
        return fs.realpathSync(p);
      },
      mkdirSync() {
        throw new Error('MKDIR_MUST_NOT_RUN');
      },
    };
    assert.throws(
      () => writeSetupConfigAtomic({
        configPath: path.join(extDir, 'link', 'cfg.json'),
        repoRoot,
        config,
        fsOps: fakeFs,
      }),
      (err) => err instanceof SetupEngineError && err.code === 'CONFIG_PATH_IN_REPO'
    );
  } finally {
    fs.rmSync(baseDir, { recursive: true, force: true });
  }
});

test('SetupEngine #7: buildOrUpdateSetupConfig rejects secrets and synced stateRoot; preserves existing metadata', () => {
  const sRoot = shortSyntheticRoot();
  const repoRoot = path.join(sRoot, 'r');
  const extDir = path.join(sRoot, 'e');
  const locations = resolveSetupLocations({
    repoRoot,
    knownFolders: {
      desktopDirectory: path.join(extDir, 'd'),
      localApplicationData: path.join(extDir, 'l'),
    },
  });

  // Rejects secret field in account metadata
  assert.throws(
    () => buildOrUpdateSetupConfig({
      locations,
      accounts: { telegram: [{ id: 'a', label: 'A', botToken: '123456:SECRET' }] },
    }),
    (err) => err instanceof SetupEngineError && err.code === 'INVALID_CONFIG'
  );

  // Rejects synced stateRoot
  assert.throws(
    () => buildOrUpdateSetupConfig({
      locations: { ...locations, stateRoot: path.join(extDir, 'OneDrive', 'state') },
    }),
    (err) => err instanceof SetupEngineError && err.code === 'INVALID_CONFIG'
  );

  // Preserves existing accounts/backup on repeatable run
  const first = buildOrUpdateSetupConfig({
    locations,
    backup: { maxTotalBytes: 2000000, minKeepCount: 4 },
    accounts: { telegram: [{ id: 'acc1', label: 'Acc 1', enabled: true }] },
  });
  const second = buildOrUpdateSetupConfig({ existingConfig: first, locations });
  assert.deepStrictEqual(second.backup, { maxTotalBytes: 2000000, minKeepCount: 4 });
  assert.deepStrictEqual(second.accounts.telegram, [{ id: 'acc1', label: 'Acc 1', description: '', enabled: true }]);
});

test('SetupEngine #8: resolveSetupLocations detects OneDrive segment and envHints prefix and requires explicit choice', () => {
  const sRoot = shortSyntheticRoot();
  const repoRoot = path.join(sRoot, 'r');
  const syncedDesktop = path.join(sRoot, 'OneDrive', 'Desk');
  const localAppData = path.join(sRoot, 'l');

  assert.throws(
    () => resolveSetupLocations({
      repoRoot,
      knownFolders: { desktopDirectory: syncedDesktop, localApplicationData: localAppData },
    }),
    (err) => err instanceof SetupEngineError && err.code === 'ARCHIVE_ROOT_CHOICE_REQUIRED'
  );

  // Explicit local choice succeeds
  const localRes = resolveSetupLocations({
    repoRoot,
    knownFolders: { desktopDirectory: syncedDesktop, localApplicationData: localAppData },
    archiveRootChoice: 'local',
  });
  assert.strictEqual(localRes.archiveRootRedirected, true);
  assert.strictEqual(localRes.archiveRootChoice, 'local');
  assert.strictEqual(localRes.archiveRootPathBudgetOk, true);

  // Explicit desktop choice knowingly permitted
  const deskRes = resolveSetupLocations({
    repoRoot,
    knownFolders: { desktopDirectory: syncedDesktop, localApplicationData: localAppData },
    archiveRootChoice: 'desktop',
  });
  assert.strictEqual(deskRes.archiveRootRedirected, true);
  assert.strictEqual(deskRes.archiveRootChoice, 'desktop');

  // envHints OneDriveConsumer prefix detection even without 'onedrive' in segment name
  const cloudDir = path.join(sRoot, 'cdir');
  assert.strictEqual(
    detectSyncedPathSegment(path.join(cloudDir, 'Desk'), { OneDriveConsumer: cloudDir }),
    'env:onedriveconsumer'
  );
});

test('SetupEngine #9, #21 & #22: .cmd launcher enforces ASCII, metacharacter safety, repo-external, and CRLF', () => {
  const baseDir = makeShortTmp('s3c9-');
  try {
    const repoRoot = path.join(baseDir, 'r');
    const cfgPath = path.join(baseDir, 'cfg.json');
    const launcherPath = path.join(baseDir, 'start-gw.cmd');
    fs.mkdirSync(repoRoot, { recursive: true });

    // #9: metacharacters & inside repo
    for (const bad of ['&', '|', '>', '<', '%', '^', '"', '!']) {
      assert.throws(
        () => buildManualGatewayLauncher({
          repoRoot,
          configPath: path.join(baseDir, `cfg${bad}.json`),
          launcherPath,
        }),
        (err) => err instanceof SetupEngineError && err.code === 'LAUNCHER_PATH_UNSAFE'
      );
    }
    assert.throws(
      () => buildManualGatewayLauncher({
        repoRoot,
        configPath: path.join(repoRoot, 'cfg.json'),
        launcherPath,
      }),
      (err) => err instanceof SetupEngineError && err.code === 'CONFIG_PATH_IN_REPO'
    );
    assert.throws(
      () => buildManualGatewayLauncher({
        repoRoot,
        configPath: cfgPath,
        launcherPath: path.join(repoRoot, 'start.cmd'),
      }),
      (err) => err instanceof SetupEngineError && err.code === 'LAUNCHER_PATH_IN_REPO'
    );

    // #21: Chinese chars rejected with LAUNCHER_PATH_NON_ASCII and zero write
    const nonAsciiLauncher = path.join(baseDir, '啟動.cmd');
    assert.throws(
      () => writeManualGatewayLauncher({
        repoRoot,
        configPath: path.join(baseDir, '設定.json'),
        launcherPath,
      }),
      (err) => err instanceof SetupEngineError && err.code === 'LAUNCHER_PATH_NON_ASCII'
    );
    assert.strictEqual(fs.existsSync(launcherPath), false);
    assert.throws(
      () => writeManualGatewayLauncher({
        repoRoot,
        configPath: cfgPath,
        launcherPath: nonAsciiLauncher,
      }),
      (err) => err instanceof SetupEngineError && err.code === 'LAUNCHER_PATH_NON_ASCII'
    );
    assert.strictEqual(fs.existsSync(nonAsciiLauncher), false);

    // #22: valid output has every line ending in \r\n and every byte <= 0x7E
    writeManualGatewayLauncher({ repoRoot, configPath: cfgPath, launcherPath });
    const rawBuf = fs.readFileSync(launcherPath);
    for (const b of rawBuf) {
      assert.ok(b === 0x0D || b === 0x0A || (b >= 0x20 && b <= 0x7E), `Non-ASCII byte: ${b}`);
    }
    const text = rawBuf.toString('ascii');
    assert.ok(text.endsWith('\r\n'), 'Launcher must end with CRLF');
    const strippedCrlf = text.replace(/\r\n/g, '');
    assert.strictEqual(strippedCrlf.includes('\n'), false, 'Bare LF is forbidden');
    assert.strictEqual(strippedCrlf.includes('\r'), false, 'Bare CR is forbidden');
    assert.ok(text.includes('--config'), 'Launcher must pass --config');
  } finally {
    fs.rmSync(baseDir, { recursive: true, force: true });
  }
});

test('SetupEngine #10: clearCurrentClipboardIfConsented is opt-in and never claims history cleared', () => {
  let called = 0;
  const clearFn = () => { called += 1; return true; };

  const declined = clearCurrentClipboardIfConsented({ clearClipboard: false, clearClipboardFn: clearFn });
  assert.strictEqual(called, 0);
  assert.deepStrictEqual(declined, {
    cleared: false,
    historyCleared: false,
    reminderCode: CLIPBOARD_HISTORY_REMINDER_CODE,
  });

  const omitted = clearCurrentClipboardIfConsented({ clearClipboardFn: clearFn });
  assert.strictEqual(called, 0);
  assert.strictEqual(omitted.historyCleared, false);

  const consented = clearCurrentClipboardIfConsented({ clearClipboard: true, clearClipboardFn: clearFn });
  assert.strictEqual(called, 1);
  assert.deepStrictEqual(consented, {
    cleared: true,
    historyCleared: false,
    reminderCode: CLIPBOARD_HISTORY_REMINDER_CODE,
  });
});

test('SetupEngine #11 & #12: redactUserPath masks user prefixes; inspectSetupStatus uses isPresent only', () => {
  const winHints = {
    localApplicationData: 'C:\\Users\\Alice\\AppData\\Local',
    userProfile: 'C:\\Users\\Alice',
  };
  assert.strictEqual(
    redactUserPath('C:\\Users\\Alice\\AppData\\Local\\HH.AI_v2\\state', winHints, 'win32'),
    '%LOCALAPPDATA%\\HH.AI_v2\\state'
  );
  assert.strictEqual(
    redactUserPath('C:\\Users\\Alice\\Desktop\\cfg.json', winHints, 'win32'),
    '%USERPROFILE%\\Desktop\\cfg.json'
  );
  assert.strictEqual(
    redactUserPath('C:\\Users\\Alice\\AppData\\Local\\HH.AI_v2\\cfg.json', winHints, 'win32').includes('Alice'),
    false
  );

  // #12: inspectSetupStatus calls only isPresent
  const access = makeFakeAccess({
    'gateway-local-api-hmac:': Buffer.from('secret-hmac', 'utf16le'),
    'gateway-telegram-bot-token:bot-1': Buffer.from('secret-tok', 'utf16le'),
  });
  const status = inspectSetupStatus({
    access,
    config: { accounts: { telegram: [{ id: 'bot-1', label: 'Bot 1', enabled: true }] } },
    accountIds: ['bot-2'],
    configPath: 'C:\\Users\\Alice\\AppData\\Local\\HH.AI_v2\\cfg.json',
    envHints: winHints,
    platform: 'win32',
  });
  assert.ok(access.calls.every((c) => c.op === 'isPresent'));
  assert.deepStrictEqual(status, {
    localApiHmac: { present: true },
    telegramAccounts: [
      { accountId: 'bot-1', present: true },
      { accountId: 'bot-2', present: false },
    ],
    configPath: '%LOCALAPPDATA%\\HH.AI_v2\\cfg.json',
  });
  const jsonText = JSON.stringify(status);
  assert.strictEqual(jsonText.includes('Alice'), false);
  assert.strictEqual(jsonText.includes('secret-'), false);
});

test('SetupEngine #13 & #14: rotate validates before deleteExact and reports DELETED_NOT_RECREATED (N1)', () => {
  // #14: invalid new token -> deleteExact called 0 times
  const access14 = makeFakeAccess({
    'gateway-telegram-bot-token:bot-a': Buffer.from('old-tok', 'utf16le'),
  });
  assert.throws(
    () => rotateTelegramBotToken(access14, 'bot-a', Buffer.from('bad\ntok', 'utf8')),
    (err) => err instanceof SetupEngineError && err.code === 'SECRET_ENCODING_INVALID'
  );
  assert.strictEqual(access14.calls.filter((c) => c.op === 'deleteExact').length, 0);

  // #13: deleteExact succeeds, createNew throws -> order delete->create, state DELETED_NOT_RECREATED, buffers zeroed
  const order = [];
  let capturedTokBlob = null;
  const failingTokAccess = {
    deleteExact() { order.push('deleteExact'); return true; },
    createNew(_ref, blob) {
      order.push('createNew');
      capturedTokBlob = blob;
      throw new CredentialManagerError('LEAK_RAW_MSG_123456:AAAA', 'PROVIDER_UNAVAILABLE');
    },
  };
  assert.throws(
    () => rotateTelegramBotToken(failingTokAccess, 'bot-a', Buffer.from('valid-new-tok', 'utf8')),
    (err) => err instanceof SetupEngineError &&
      err.code === 'PROVIDER_UNAVAILABLE' &&
      err.state === 'DELETED_NOT_RECREATED' &&
      !err.message.includes('LEAK_RAW_MSG')
  );
  assert.deepStrictEqual(order, ['deleteExact', 'createNew']);
  assert.ok(capturedTokBlob && capturedTokBlob.every((b) => b === 0));

  // Same guarantee for rotateLocalApiHmac
  const hmacOrder = [];
  let capturedRaw = null;
  let capturedHmacBlob = null;
  const failingHmacAccess = {
    deleteExact() { hmacOrder.push('deleteExact'); return true; },
    createNew(_ref, blob) {
      hmacOrder.push('createNew');
      capturedHmacBlob = blob;
      throw new CredentialManagerError('LEAK_HMAC_RAW', 'PROVIDER_ACCESS_DENIED');
    },
  };
  assert.throws(
    () => rotateLocalApiHmac(failingHmacAccess, {
      randomBytes(n) {
        capturedRaw = Buffer.alloc(n, 0xAB);
        return capturedRaw;
      },
    }),
    (err) => err instanceof SetupEngineError &&
      err.code === 'PROVIDER_ACCESS_DENIED' &&
      err.state === 'DELETED_NOT_RECREATED'
  );
  assert.deepStrictEqual(hmacOrder, ['deleteExact', 'createNew']);
  assert.ok(capturedRaw && capturedRaw.every((b) => b === 0));
  assert.ok(capturedHmacBlob && capturedHmacBlob.every((b) => b === 0));

  // Remove path
  const rmAccess = makeFakeAccess({ 'gateway-telegram-bot-token:bot-a': Buffer.from('tok', 'utf16le') });
  assert.deepStrictEqual(removeTelegramBotToken(rmAccess, 'bot-a'), { action: 'DELETED', present: false, accountId: 'bot-a' });
  assert.deepStrictEqual(removeTelegramBotToken(rmAccess, 'bot-a'), { action: 'ABSENT', present: false, accountId: 'bot-a' });
});

test('SetupEngine #15 & #16: writeFileAtomic cleans temp file once on EPERM rename failure; validation fails before mkdir (N2)', () => {
  const baseDir = makeShortTmp('s3c15-');
  try {
    const target = path.join(baseDir, 'cfg.json');
    fs.writeFileSync(target, '{"orig":true}\n', 'utf8');

    let openedTmp = null;
    const unlinked = [];
    const sleeps = [];
    let nowMs = 0;
    const failingFs = {
      ...fs,
      openSync(p, flag, mode) {
        assert.strictEqual(flag, 'wx');
        openedTmp = p;
        return fs.openSync(p, flag, mode);
      },
      renameSync() {
        const err = new Error('LEAK_RENAME_MSG');
        err.code = 'EPERM';
        throw err;
      },
      unlinkSync(p) {
        unlinked.push(p);
        return fs.unlinkSync(p);
      },
    };
    assert.throws(
      () => writeFileAtomic(target, Buffer.from('{"new":true}\n'), {
        fsOps: failingFs,
        sleepSync(ms) { sleeps.push(ms); nowMs += ms; },
        clock() { return nowMs; },
      }),
      (err) => err instanceof SetupEngineError &&
        err.code === 'CONFIG_WRITE_FAILED' &&
        !err.message.includes('LEAK_RENAME_MSG')
    );
    assert.ok(openedTmp);
    assert.strictEqual(unlinked.length, 1);
    assert.strictEqual(unlinked[0], openedTmp);
    assert.strictEqual(fs.existsSync(openedTmp), false);
    assert.strictEqual(fs.readFileSync(target, 'utf8'), '{"orig":true}\n');
    const totalSleep = sleeps.reduce((a, b) => a + b, 0);
    assert.ok(totalSleep > 0 && totalSleep <= 1000, `Unexpected retry window: ${totalSleep}`);

    // #16: validation failure -> mkdirSync called 0 times
    let mkdirCalls = 0;
    const spyFs = {
      ...fs,
      mkdirSync() { mkdirCalls += 1; },
    };
    assert.throws(
      () => writeSetupConfigAtomic({
        configPath: target,
        repoRoot: path.join(baseDir, 'repo'),
        config: { schemaVersion: 99 },
        fsOps: spyFs,
      }),
      (err) => err instanceof SetupEngineError && err.code === 'INVALID_CONFIG'
    );
    assert.strictEqual(mkdirCalls, 0);
  } finally {
    fs.rmSync(baseDir, { recursive: true, force: true });
  }
});

test('SetupEngine #17 & #18: validatePathBudget applies to all 3 choices; custom rejects repo and OneDrive (N3)', () => {
  const baseDir = shortSyntheticRoot();
  const repoRoot = path.join(baseDir, 'r');
  const longSeg = 'a'.repeat(80);

  // #17: desktop over budget
  assert.throws(
    () => resolveSetupLocations({
      repoRoot,
      knownFolders: {
        desktopDirectory: path.join(baseDir, longSeg),
        localApplicationData: path.join(baseDir, 'l'),
      },
      archiveRootChoice: 'desktop',
    }),
    (err) => err instanceof SetupEngineError && err.code === 'ARCHIVE_PATH_BUDGET_EXCEEDED'
  );

  // #17: local over budget
  assert.throws(
    () => resolveSetupLocations({
      repoRoot,
      knownFolders: {
        desktopDirectory: path.join(baseDir, 'd'),
        localApplicationData: path.join(baseDir, longSeg),
      },
      archiveRootChoice: 'local',
    }),
    (err) => err instanceof SetupEngineError && err.code === 'ARCHIVE_PATH_BUDGET_EXCEEDED'
  );

  // #17: custom over budget
  assert.throws(
    () => resolveSetupLocations({
      repoRoot,
      knownFolders: {
        desktopDirectory: path.join(baseDir, 'd'),
        localApplicationData: path.join(baseDir, 'l'),
      },
      archiveRootChoice: 'custom',
      customArchiveRoot: path.join(baseDir, longSeg),
    }),
    (err) => err instanceof SetupEngineError && err.code === 'ARCHIVE_PATH_BUDGET_EXCEEDED'
  );

  // #18: custom inside repo or OneDrive rejected
  assert.throws(
    () => resolveSetupLocations({
      repoRoot,
      knownFolders: {
        desktopDirectory: path.join(baseDir, 'd'),
        localApplicationData: path.join(baseDir, 'l'),
      },
      archiveRootChoice: 'custom',
      customArchiveRoot: path.join(repoRoot, 'arch'),
    }),
    (err) => err instanceof SetupEngineError && err.code === 'ARCHIVE_ROOT_IN_REPO'
  );
  assert.throws(
    () => resolveSetupLocations({
      repoRoot,
      knownFolders: {
        desktopDirectory: path.join(baseDir, 'd'),
        localApplicationData: path.join(baseDir, 'l'),
      },
      archiveRootChoice: 'custom',
      customArchiveRoot: path.join(baseDir, 'OneDrive', 'arch'),
    }),
    (err) => err instanceof SetupEngineError && err.code === 'ARCHIVE_ROOT_SYNCED_FORBIDDEN'
  );
});
test('SetupEngine INC-2 i18n guard: setup.zh-TW.json has no BOM, valid keys, launch hint, and zero secrets', () => {
  const i18nPath = path.resolve(__dirname, '..', 'setup.zh-TW.json');
  assert.strictEqual(fs.existsSync(i18nPath), true);
  const raw = fs.readFileSync(i18nPath);
  assert.strictEqual(
    raw.length >= 3 && raw[0] === 0xEF && raw[1] === 0xBB && raw[2] === 0xBF,
    false,
    'setup.zh-TW.json must not start with UTF-8 BOM'
  );
  const text = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(raw);
  const data = JSON.parse(text);
  assert.strictEqual(data.schemaVersion, 1);
  assert.strictEqual(data.locale, 'zh-TW');
  for (const key of [
    'title', 'launch_hint', 'menu_header', 'menu_1', 'menu_2', 'menu_3', 'menu_4',
    'menu_5', 'menu_6', 'menu_7', 'menu_8', 'menu_9', 'menu_0',
    'prompt_clear_clipboard', 'prompt_clear_history', 'clipboard_reminder',
    'err_secret_in_argv', 'err_stdin_bom', 'err_i18n_load', 'winrt_unavailable',
  ]) {
    assert.strictEqual(typeof data[key], 'string', `Missing i18n key: ${key}`);
    assert.ok(data[key].trim().length > 0, `Empty i18n key: ${key}`);
  }
  assert.ok(data.launch_hint.includes('powershell.exe -NoProfile -ExecutionPolicy Bypass -File'));
  assert.strictEqual(/\d{5,}:[A-Za-z0-9_-]{20,}/.test(text), false);
});

test('SetupEngine N1 (J09): writeSetupConfigAtomic rejects any data root inside repoRoot with zero mkdir calls', () => {
  const shortRoot = shortSyntheticRoot();
  const repoRoot = path.join(shortRoot, 'r');
  for (const key of ['archiveRoot', 'attachmentTempRoot', 'stateRoot', 'logsRoot']) {
    const cfg = buildOrUpdateSetupConfig({
      locations: {
        archiveRoot: path.join(shortRoot, 'a'),
        attachmentTempRoot: path.join(shortRoot, 't'),
        stateRoot: path.join(shortRoot, 's'),
        logsRoot: path.join(shortRoot, 'l'),
        protectedRoots: [path.join(shortRoot, 'p')],
      },
    });
    cfg.dataLocations[key] = path.join(repoRoot, 'i-' + key);
    let mkdirCalls = 0;
    const fsOps = {
      ...fs,
      realpathSync(p) {
        return p;
      },
      mkdirSync() {
        mkdirCalls++;
      },
      openSync() {
        throw new Error('WRITE_MUST_NOT_RUN');
      },
    };
    assert.throws(
      () => writeSetupConfigAtomic({
        configPath: path.join(shortRoot, `cfg-${key}.json`),
        repoRoot,
        config: cfg,
        createDataRoots: true,
        fsOps,
      }),
      (err) => err instanceof SetupEngineError && err.code === 'DATA_ROOT_IN_REPO',
      `Expected DATA_ROOT_IN_REPO for ${key}`
    );
    assert.strictEqual(mkdirCalls, 0, `mkdir must not run when ${key} is inside repoRoot`);
  }
});

test('SetupEngine N2 (J06): redactUserPath is case-insensitive on win32', () => {
  const hints = {
    userProfile: 'C:\\Users\\Alice',
    localApplicationData: 'C:\\Users\\Alice\\AppData\\Local',
  };
  const r1 = redactUserPath('c:\\users\\alice\\AppData\\Local\\HH.AI_v2\\cfg.json', hints, 'win32');
  assert.strictEqual(r1, '%LOCALAPPDATA%\\HH.AI_v2\\cfg.json');
  assert.strictEqual(/alice/i.test(r1), false);
  const r2 = redactUserPath('C:\\USERS\\ALICE\\Desktop\\note.txt', hints, 'win32');
  assert.strictEqual(r2, '%USERPROFILE%\\Desktop\\note.txt');
  assert.strictEqual(/alice/i.test(r2), false);
});

test('SetupEngine N3 (J11): clearCurrentClipboardIfConsented reports cleared=false when clearClipboardFn returns false', () => {
  let called = 0;
  const res = clearCurrentClipboardIfConsented({
    clearClipboard: true,
    clearClipboardFn: () => {
      called++;
      return false;
    },
  });
  assert.strictEqual(called, 1);
  assert.strictEqual(res.cleared, false);
  assert.strictEqual(res.historyCleared, false);
  assert.strictEqual(res.reminderCode, 'CLIPBOARD_HISTORY_MANUAL_CHECK_REQUIRED');
});

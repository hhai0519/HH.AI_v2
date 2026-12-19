#!/usr/bin/env node
/**
 * runtime/channel-gateway/bin/setup-cli.js
 *
 * SEC-03 INC-1: Non-Interactive Setup CLI.
 *
 * Invariants:
 * - Safe to require() with ZERO side effects.
 * - Rejects secret-bearing argv flags (--token, --secret, --value, --hmac, --bot-token, --password, --api-key)
 *   case-insensitively and for both `--flag val` and `--flag=val` forms (N4).
 * - Reads secrets strictly from stdin Buffer with bounded max size (MAX_BLOB_SIZE / 2 * 4 + 2 = 5122 bytes).
 * - Strips at most ONE trailing CRLF or LF; any other control char fails closed with SECRET_ENCODING_INVALID.
 * - Zeroizes raw and stripped stdin Buffers in finally.
 * - Emits redacted JSON with closed ASCII error codes; never echoes raw err.message or secrets.
 */

'use strict';

const fs = require('node:fs');
const path = require('node:path');
const {
  MAX_BLOB_SIZE,
  WindowsCredentialManagerAccess,
} = require('../core/windows-credential-manager-access');
const {
  resolveWindowsKnownFolders,
  loadDataLocationConfigFromFile,
} = require('../core/local-config-loader');
const {
  SAFE_ERROR_CODE_RE,
  SetupEngineError,
  normalizeSafeErrorCode,
  resolveSetupLocations,
  inspectSetupStatus,
  ensureLocalApiHmac,
  rotateLocalApiHmac,
  setTelegramBotToken,
  rotateTelegramBotToken,
  removeTelegramBotToken,
  buildOrUpdateSetupConfig,
  writeSetupConfigAtomic,
  writeManualGatewayLauncher,
  clearCurrentClipboardIfConsented,
} = require('../core/setup-engine');

const MAX_STDIN_SECRET_BYTES = (MAX_BLOB_SIZE / 2) * 4 + 2;
const FORBIDDEN_SECRET_FLAGS = new Set([
  '--token',
  '--secret',
  '--value',
  '--hmac',
  '--bot-token',
  '--password',
  '--api-key',
]);

function deriveRepoRoot() {
  return path.resolve(__dirname, '..', '..', '..');
}

function defaultEnvHints() {
  return {
    localApplicationData: process.env.LOCALAPPDATA || '',
    userProfile: process.env.USERPROFILE || '',
    OneDrive: process.env.OneDrive || '',
    OneDriveConsumer: process.env.OneDriveConsumer || '',
    OneDriveCommercial: process.env.OneDriveCommercial || '',
  };
}

/**
 * Rejects secret-bearing flags case-insensitively in both `--flag` and `--flag=value` forms (N4).
 *
 * @param {string[]} argv
 */
function assertNoSecretFlagsInArgv(argv) {
  if (!Array.isArray(argv)) {
    throw new SetupEngineError('Invalid argv', 'INVALID_ARGUMENT');
  }
  for (const rawArg of argv) {
    if (typeof rawArg !== 'string') continue;
    const eqIdx = rawArg.indexOf('=');
    const flagName = (eqIdx >= 0 ? rawArg.slice(0, eqIdx) : rawArg).toLowerCase();
    if (FORBIDDEN_SECRET_FLAGS.has(flagName)) {
      throw new SetupEngineError('Secret flags are forbidden in argv', 'SECRET_IN_ARGV_FORBIDDEN');
    }
  }
}

/**
 * Strips at most one trailing CRLF or LF from a secret Buffer, returning a private copy.
 * Caller owns zeroizing both input and returned Buffers.
 *
 * @param {Buffer} rawBuf
 * @returns {Buffer}
 */
function stripSingleTrailingNewline(rawBuf) {
  if (!Buffer.isBuffer(rawBuf) || rawBuf.length === 0) {
    throw new SetupEngineError('Invalid secret encoding', 'SECRET_ENCODING_INVALID');
  }
  let end = rawBuf.length;
  if (end >= 2 && rawBuf[end - 2] === 0x0D && rawBuf[end - 1] === 0x0A) {
    end -= 2;
  } else if (end >= 1 && rawBuf[end - 1] === 0x0A) {
    end -= 1;
  }
  if (end <= 0) {
    throw new SetupEngineError('Invalid secret encoding', 'SECRET_ENCODING_INVALID');
  }
  const out = Buffer.alloc(end);
  rawBuf.copy(out, 0, 0, end);
  return out;
}

/**
 * Reads bounded secret bytes from an injected Buffer or stdin readSyncFn.
 *
 * @param {object} [params={}]
 * @returns {Buffer}
 */
function readSecretFromStdin(params = {}) {
  const maxBytes = Number.isInteger(params.maxBytes) && params.maxBytes > 0
    ? params.maxBytes
    : MAX_STDIN_SECRET_BYTES;

  if (params.stdinBuffer !== undefined) {
    if (!Buffer.isBuffer(params.stdinBuffer)) {
      throw new SetupEngineError('Invalid secret encoding', 'SECRET_ENCODING_INVALID');
    }
    if (params.stdinBuffer.length === 0 || params.stdinBuffer.length > maxBytes) {
      throw new SetupEngineError('Secret exceeds stdin size limit', 'SECRET_ENCODING_INVALID');
    }
    const copy = Buffer.alloc(params.stdinBuffer.length);
    params.stdinBuffer.copy(copy);
    return copy;
  }

  const readSyncFn = params.readSyncFn || fs.readSync;
  const fd = params.stdinFd !== undefined ? params.stdinFd : 0;
  const buf = Buffer.alloc(maxBytes + 1);
  let total = 0;
  try {
    for (;;) {
      const remaining = buf.length - total;
      if (remaining <= 0) {
        buf.fill(0);
        throw new SetupEngineError('Secret exceeds stdin size limit', 'SECRET_ENCODING_INVALID');
      }
      let n;
      try {
        n = readSyncFn(fd, buf, total, remaining, null);
      } catch (err) {
        if (err && (err.code === 'EAGAIN' || err.code === 'EINTR')) {
          continue;
        }
        buf.fill(0);
        throw new SetupEngineError('Failed reading secret from stdin', 'SECRET_ENCODING_INVALID');
      }
      if (n === 0) {
        break;
      }
      total += n;
      if (total > maxBytes) {
        buf.fill(0);
        throw new SetupEngineError('Secret exceeds stdin size limit', 'SECRET_ENCODING_INVALID');
      }
    }
    if (total === 0) {
      buf.fill(0);
      throw new SetupEngineError('Secret exceeds stdin size limit', 'SECRET_ENCODING_INVALID');
    }
    const out = Buffer.alloc(total);
    buf.copy(out, 0, 0, total);
    return out;
  } finally {
    buf.fill(0);
  }
}

function parseFlags(restArgs) {
  const flags = {};
  for (let i = 0; i < restArgs.length; i++) {
    const arg = restArgs[i];
    if (!arg.startsWith('--')) {
      throw new SetupEngineError('Unexpected positional argument', 'INVALID_ARGUMENT');
    }
    const eqIdx = arg.indexOf('=');
    let key;
    let val;
    if (eqIdx >= 0) {
      key = arg.slice(2, eqIdx);
      val = arg.slice(eqIdx + 1);
    } else {
      key = arg.slice(2);
      if (key === 'clear-clipboard' || key === 'ensure-hmac' || key === 'no-create-dirs') {
        val = 'true';
      } else {
        if (i + 1 >= restArgs.length) {
          throw new SetupEngineError('Missing flag value', 'INVALID_ARGUMENT');
        }
        val = restArgs[++i];
      }
    }
    flags[key] = val;
  }
  return flags;
}

function writeJsonLine(stream, obj) {
  if (stream && typeof stream.write === 'function') {
    stream.write(JSON.stringify(obj) + '\n');
  }
}

/**
 * Main non-interactive CLI entry point. Safe to call programmatically in tests.
 *
 * @param {object} [options={}]
 * @returns {{ ok: boolean, code?: string, state?: string, result?: object }}
 */
function runSetupCli(options = {}) {
  const argv = options.argv || process.argv.slice(2);
  const stdout = options.stdout || process.stdout;
  const stderr = options.stderr || process.stderr;
  const repoRoot = options.repoRoot || deriveRepoRoot();
  const envHints = options.envHints || defaultEnvHints();
  const fsOps = options.fsOps || fs;
  const platform = options.platform || process.platform;

  try {
    assertNoSecretFlagsInArgv(argv);
    if (argv.length === 0) {
      throw new SetupEngineError('Missing subcommand', 'INVALID_ARGUMENT');
    }
    const subcommand = argv[0];
    const flags = parseFlags(argv.slice(1));

    const getAccess = () => options.access || new WindowsCredentialManagerAccess();
    const loadExistingConfig = (cfgPath) => {
      if (!cfgPath) return null;
      if (typeof options.loadConfig === 'function') {
        return options.loadConfig(cfgPath, { repoRoot, validateStartupLocations: false });
      }
      if (fsOps.existsSync(cfgPath)) {
        return loadDataLocationConfigFromFile(cfgPath, { repoRoot, validateStartupLocations: false });
      }
      return null;
    };

    let result;
    if (subcommand === 'status') {
      const configPath = flags.config;
      const existingConfig = loadExistingConfig(configPath);
      const accountIds = flags['account-id'] ? [flags['account-id']] : [];
      result = inspectSetupStatus({
        access: getAccess(),
        config: existingConfig,
        accountIds,
        configPath,
        envHints,
        platform,
      });
    } else if (subcommand === 'init') {
      const configPath = flags.config;
      if (!configPath) {
        throw new SetupEngineError('Missing --config', 'INVALID_ARGUMENT');
      }
      const knownFolders = options.knownFolders || resolveWindowsKnownFolders();
      const locations = resolveSetupLocations({
        repoRoot,
        knownFolders,
        archiveRootChoice: flags['archive-root-choice'],
        customArchiveRoot: flags['custom-archive-root'],
        envHints,
        platform,
        fsOps,
      });
      const existingConfig = loadExistingConfig(configPath);
      let accounts;
      if (flags['account-id']) {
        const list = existingConfig ? existingConfig.accounts.telegram.slice() : [];
        if (!list.some((a) => a.id === flags['account-id'])) {
          list.push({
            id: flags['account-id'],
            label: flags['account-label'] || flags['account-id'],
            enabled: true,
          });
        }
        accounts = { telegram: list };
      }
      const cfg = buildOrUpdateSetupConfig({
        existingConfig,
        locations,
        accounts,
      });
      const writeRes = writeSetupConfigAtomic({
        configPath,
        repoRoot,
        config: cfg,
        createDataRoots: flags['no-create-dirs'] !== 'true',
        fsOps,
        sleepSync: options.sleepSync,
        clock: options.clock,
        envHints,
        platform,
      });
      const hmacRes = flags['ensure-hmac'] === 'true'
        ? ensureLocalApiHmac(getAccess(), { randomBytes: options.randomBytes })
        : undefined;
      result = {
        subcommand,
        ...writeRes,
        archiveRootRedirected: locations.archiveRootRedirected,
        archiveRootChoice: locations.archiveRootChoice,
        ...(hmacRes ? { localApiHmac: hmacRes } : {}),
      };
    } else if (subcommand === 'set-secret' || subcommand === 'rotate-secret') {
      const kind = flags.kind;
      const isRotate = subcommand === 'rotate-secret';
      const clearClipboard = flags['clear-clipboard'] === 'true';
      if (kind === 'hmac') {
        const access = getAccess();
        const opRes = isRotate
          ? rotateLocalApiHmac(access, { randomBytes: options.randomBytes })
          : ensureLocalApiHmac(access, { randomBytes: options.randomBytes });
        result = { subcommand, kind, ...opRes };
      } else if (kind === 'telegram-bot-token') {
        const accountId = flags['account-id'];
        if (!accountId) {
          throw new SetupEngineError('Missing --account-id', 'INVALID_ARGUMENT');
        }
        let rawBuf = null;
        let strippedBuf = null;
        try {
          rawBuf = readSecretFromStdin({
            stdinBuffer: options.stdinBuffer,
            readSyncFn: options.readSyncFn,
            stdinFd: options.stdinFd,
          });
          strippedBuf = stripSingleTrailingNewline(rawBuf);
          const access = getAccess();
          const opRes = isRotate
            ? rotateTelegramBotToken(access, accountId, strippedBuf)
            : setTelegramBotToken(access, accountId, strippedBuf);
          const clipRes = clearCurrentClipboardIfConsented({
            clearClipboard,
            clearClipboardFn: options.clearClipboardFn,
          });
          result = { subcommand, kind, ...opRes, clipboard: clipRes };
        } finally {
          if (rawBuf) rawBuf.fill(0);
          if (strippedBuf) strippedBuf.fill(0);
        }
      } else {
        throw new SetupEngineError('Invalid --kind', 'INVALID_ARGUMENT');
      }
    } else if (subcommand === 'remove-secret') {
      if (flags.kind !== 'telegram-bot-token' || !flags['account-id']) {
        throw new SetupEngineError('Invalid remove-secret arguments', 'INVALID_ARGUMENT');
      }
      const opRes = removeTelegramBotToken(getAccess(), flags['account-id']);
      result = { subcommand, kind: flags.kind, ...opRes };
    } else if (subcommand === 'write-launcher') {
      const configPath = flags.config;
      const launcherPath = flags.launcher;
      if (!configPath || !launcherPath) {
        throw new SetupEngineError('Missing --config or --launcher', 'INVALID_ARGUMENT');
      }
      const writeRes = writeManualGatewayLauncher({
        repoRoot,
        configPath,
        launcherPath,
        fsOps,
        sleepSync: options.sleepSync,
        clock: options.clock,
        envHints,
        platform,
      });
      result = { subcommand, ...writeRes };
    } else {
      throw new SetupEngineError('Unknown subcommand', 'INVALID_ARGUMENT');
    }

    const payload = { ok: true, result };
    writeJsonLine(stdout, payload);
    return payload;
  } catch (err) {
    const rawCode = normalizeSafeErrorCode(err);
    const code = SAFE_ERROR_CODE_RE.test(rawCode) ? rawCode : 'UNKNOWN_ERROR';
    const state = err && typeof err === 'object' && typeof err.state === 'string' && SAFE_ERROR_CODE_RE.test(err.state)
      ? err.state
      : undefined;
    const payload = state ? { ok: false, code, state } : { ok: false, code };
    writeJsonLine(stderr, payload);
    return payload;
  }
}

if (require.main === module) {
  const res = runSetupCli();
  if (!res.ok) {
    process.exit(1);
  }
}

module.exports = {
  MAX_STDIN_SECRET_BYTES,
  FORBIDDEN_SECRET_FLAGS,
  assertNoSecretFlagsInArgv,
  stripSingleTrailingNewline,
  readSecretFromStdin,
  runSetupCli,
};

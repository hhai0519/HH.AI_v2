#!/usr/bin/env node
/**
 * runtime/channel-gateway/bin/mcp-launcher-cli.js
 *
 * SEC-04 INC-1: MCP Launcher CLI.
 *
 * Invariants:
 * - Safe to require() with ZERO side effects.
 * - Rejects secret-bearing argv flags before dispatching (reuses setup-cli.js).
 * - `launch` writes ZERO bytes to stdout (MCP JSON-RPC transport purity).
 * - Pre-launch failures write one redacted JSON line `{ ok: false, code }` to stderr.
 * - Rejects unknown flags (including `--notion-version` and `--headers` per N1).
 */

'use strict';

const path = require('node:path');
const {
  SAFE_ERROR_CODE_RE,
  clearCurrentClipboardIfConsented,
} = require('../core/setup-engine');
const {
  WindowsCredentialManagerSecretProvider,
} = require('../core/windows-credential-manager-provider');
const {
  WindowsCredentialManagerAccess,
} = require('../core/windows-credential-manager-access');
const {
  assertNoSecretFlagsInArgv,
  readSecretFromStdin,
  stripSingleTrailingNewline,
} = require('./setup-cli');
const {
  ALL_LEGACY_ENV_NAMES,
  McpLauncherError,
  normalizeSafeErrorCode,
  launchMcpServer,
  setNotionToken,
  rotateNotionToken,
  removeNotionToken,
  runMcpDoctor,
  evaluateLegacyEnvCleanupPlan,
  buildNonSecretMcpConfigSnippet,
} = require('../core/mcp-launcher');

const BOOLEAN_FLAGS = new Set(['clear-clipboard', 'confirm-jules-retired']);
const ALLOWED_FLAGS_BY_CMD = Object.freeze({
  launch: new Set(['server']),
  doctor: new Set(['user-env-present', 'machine-env-present']),
  'set-notion-token': new Set(['clear-clipboard']),
  'rotate-notion-token': new Set(['clear-clipboard']),
  'remove-notion-token': new Set([]),
  'print-config': new Set([]),
  'cleanup-plan': new Set(['confirm-jules-retired', 'user-env-present', 'machine-env-present']),
});

function parseLauncherFlags(subcommand, restArgs) {
  const allowed = ALLOWED_FLAGS_BY_CMD[subcommand];
  if (!allowed) {
    throw new McpLauncherError('Unknown subcommand', 'INVALID_ARGUMENT');
  }
  const flags = {};
  for (let i = 0; i < restArgs.length; i++) {
    const arg = restArgs[i];
    if (typeof arg !== 'string' || !arg.startsWith('--')) {
      throw new McpLauncherError('Unexpected positional argument', 'INVALID_ARGUMENT');
    }
    const eqIdx = arg.indexOf('=');
    let key;
    let val;
    if (eqIdx >= 0) {
      key = arg.slice(2, eqIdx);
      val = arg.slice(eqIdx + 1);
    } else {
      key = arg.slice(2);
      if (BOOLEAN_FLAGS.has(key)) {
        val = 'true';
      } else {
        if (i + 1 >= restArgs.length) {
          throw new McpLauncherError('Missing flag value', 'INVALID_ARGUMENT');
        }
        val = restArgs[++i];
      }
    }
    if (!allowed.has(key)) {
      throw new McpLauncherError('Unknown flag', 'INVALID_ARGUMENT');
    }
    flags[key] = val;
  }
  return flags;
}

const ALLOWED_LEGACY_KEY_SET = new Set(ALL_LEGACY_ENV_NAMES);

function parseAllowlistedLegacyKeyList(raw) {
  if (raw === undefined) {
    return undefined;
  }
  if (typeof raw !== 'string') {
    throw new McpLauncherError('Invalid legacy env key list', 'INVALID_ARGUMENT');
  }
  const trimmed = raw.trim();
  if (!trimmed || trimmed === 'NONE') {
    return [];
  }
  const out = [];
  for (const part of trimmed.split(',')) {
    const key = part.trim();
    if (!key || !ALLOWED_LEGACY_KEY_SET.has(key)) {
      throw new McpLauncherError('Invalid legacy env key name', 'INVALID_ARGUMENT');
    }
    out.push(key);
  }
  return out;
}

function writeJsonLine(stream, obj) {
  if (stream && typeof stream.write === 'function') {
    stream.write(JSON.stringify(obj) + '\n');
  }
}

function formatErrorPayload(err) {
  const rawCode = normalizeSafeErrorCode(err);
  const code = SAFE_ERROR_CODE_RE.test(rawCode) ? rawCode : 'UNKNOWN_ERROR';
  const state = err && typeof err === 'object' && typeof err.state === 'string' && SAFE_ERROR_CODE_RE.test(err.state)
    ? err.state
    : undefined;
  return state ? { ok: false, code, state } : { ok: false, code };
}

/**
 * Programmatic CLI entry point. Returns a Promise resolving to the structured exit descriptor.
 *
 * @param {object} [options={}]
 * @returns {Promise<{ ok: boolean, exitCode: number, code?: string, state?: string, result?: object }>}
 */
async function runMcpLauncherCli(options = {}) {
  const argv = options.argv || process.argv.slice(2);
  const stdout = options.stdout || process.stdout;
  const stderr = options.stderr || process.stderr;
  const repoRoot = options.repoRoot || path.resolve(__dirname, '..', '..', '..');
  const sourceEnv = options.sourceEnv || process.env;
  const platform = options.platform || process.platform;

  try {
    assertNoSecretFlagsInArgv(argv);
    if (argv.length === 0) {
      throw new McpLauncherError('Missing subcommand', 'INVALID_ARGUMENT');
    }
    const subcommand = argv[0];
    const flags = parseLauncherFlags(subcommand, argv.slice(1));

    const getProvider = () => options.provider || new WindowsCredentialManagerSecretProvider();
    const getAccess = () => options.access || new WindowsCredentialManagerAccess();

    if (subcommand === 'launch') {
      if (!flags.server) {
        throw new McpLauncherError('Missing --server', 'INVALID_ARGUMENT');
      }
      const launchRes = await launchMcpServer({
        server: flags.server,
        provider: flags.server.trim().toLowerCase() === 'notion' ? getProvider() : undefined,
        sourceEnv,
        spawn: options.spawn,
        spawnSync: options.spawnSync,
        proc: options.proc,
        nodeExecPath: options.nodeExecPath,
        npxCliPath: options.npxCliPath,
        ghPath: options.ghPath,
        dockerPath: options.dockerPath,
        timeoutMs: options.timeoutMs,
        platform,
        fsOps: options.fsOps,
      });
      return {
        ok: launchRes.exitCode === 0,
        exitCode: launchRes.exitCode,
        signal: launchRes.signal,
      };
    }

    let result;
    if (subcommand === 'doctor') {
      const flagUserKeys = parseAllowlistedLegacyKeyList(flags['user-env-present']);
      const flagMachineKeys = parseAllowlistedLegacyKeyList(flags['machine-env-present']);
      let access = options.access;
      if (!access && platform === 'win32') {
        access = new WindowsCredentialManagerAccess();
      }
      result = runMcpDoctor({
        access,
        sourceEnv,
        userEnv: options.userEnv,
        machineEnv: options.machineEnv,
        userPresentKeys: flagUserKeys !== undefined ? flagUserKeys : options.userPresentKeys,
        machinePresentKeys: flagMachineKeys !== undefined ? flagMachineKeys : options.machinePresentKeys,
        npxCacheDir: options.npxCacheDir,
        spawnSync: options.spawnSync,
        nodeExecPath: options.nodeExecPath,
        npxCliPath: options.npxCliPath,
        ghPath: options.ghPath,
        dockerPath: options.dockerPath,
        envHints: options.envHints || sourceEnv,
        platform,
        fsOps: options.fsOps,
        timeoutMs: options.timeoutMs,
      });
    } else if (subcommand === 'set-notion-token' || subcommand === 'rotate-notion-token') {
      const isRotate = subcommand === 'rotate-notion-token';
      const clearClipboard = flags['clear-clipboard'] === 'true';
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
          ? rotateNotionToken(access, strippedBuf)
          : setNotionToken(access, strippedBuf);
        const clipRes = clearCurrentClipboardIfConsented({
          clearClipboard,
          clearClipboardFn: options.clearClipboardFn,
        });
        result = { subcommand, ...opRes, clipboard: clipRes };
      } finally {
        if (rawBuf) rawBuf.fill(0);
        if (strippedBuf) strippedBuf.fill(0);
      }
    } else if (subcommand === 'remove-notion-token') {
      const opRes = removeNotionToken(getAccess());
      result = { subcommand, ...opRes };
    } else if (subcommand === 'print-config') {
      result = buildNonSecretMcpConfigSnippet({
        repoRoot,
        nodeCommand: options.nodeCommand || 'node',
      });
    } else if (subcommand === 'cleanup-plan') {
      const flagUserKeys = parseAllowlistedLegacyKeyList(flags['user-env-present']);
      const flagMachineKeys = parseAllowlistedLegacyKeyList(flags['machine-env-present']);
      let access = options.access;
      if (!access && platform === 'win32') {
        access = new WindowsCredentialManagerAccess();
      }
      const doctorRes = runMcpDoctor({
        access,
        sourceEnv,
        userEnv: options.userEnv,
        machineEnv: options.machineEnv,
        userPresentKeys: flagUserKeys !== undefined ? flagUserKeys : options.userPresentKeys,
        machinePresentKeys: flagMachineKeys !== undefined ? flagMachineKeys : options.machinePresentKeys,
        npxCacheDir: options.npxCacheDir,
        spawnSync: options.spawnSync,
        nodeExecPath: options.nodeExecPath,
        npxCliPath: options.npxCliPath,
        ghPath: options.ghPath,
        dockerPath: options.dockerPath,
        envHints: options.envHints || sourceEnv,
        platform,
        fsOps: options.fsOps,
        timeoutMs: options.timeoutMs,
      });
      result = evaluateLegacyEnvCleanupPlan(doctorRes, {
        confirmJulesRetired: flags['confirm-jules-retired'] === 'true',
      });
    } else {
      throw new McpLauncherError('Unknown subcommand', 'INVALID_ARGUMENT');
    }

    const payload = { ok: true, result };
    writeJsonLine(stdout, payload);
    return { ok: true, exitCode: 0, result };
  } catch (err) {
    const payload = formatErrorPayload(err);
    writeJsonLine(stderr, payload);
    return { ...payload, exitCode: 1 };
  }
}

if (require.main === module) {
  runMcpLauncherCli().then((res) => {
    process.exit(res.exitCode);
  });
}

module.exports = {
  ALLOWED_FLAGS_BY_CMD,
  parseLauncherFlags,
  runMcpLauncherCli,
};

/**
 * runtime/channel-gateway/core/mcp-launcher.js
 *
 * SEC-04 INC-1 + INC-2: Isolated MCP Secret Launcher Core (N1-N3, NB1-NB2, M-261221-1941-SO-1).
 *
 * Invariants:
 * - Zero third-party dependencies (Node.js built-ins + core modules only).
 * - Closed MCP server allowlist: ['notion', 'github']. Jules is retired (RETIRED_SERVER_FORBIDDEN).
 * - Strict child environment isolation from closed non-secret OS/runtime allowlist (ISOLATED_BASE_ENV_KEYS).
 * - Explicitly excludes NODE_OPTIONS, GH_*, GITHUB_*, XDG_CONFIG_HOME, NOTION_*, OPENAPI_MCP_HEADERS,
 *   JULES_*, and GEMINI_*.
 * - N1: Notion launch injects ONLY NOTION_TOKEN (no OPENAPI_MCP_HEADERS, no NOTION_API_TOKEN, no notionVersion).
 * - N2: GitHub gh commands run with --hostname github.com and strict ISOLATED_BASE_ENV_KEYS + GH_PROMPT_DISABLED/NO_COLOR.
 * - N3: Exact pinned upstream versions/digests in single module constants (no unversioned npm or latest Docker tag).
 * - NB1: Signals (SIGINT, SIGTERM, SIGBREAK) are forwarded to spawned child with single-owner listener cleanup.
 * - NB2: Managed secrets resolved strictly via closed resolveManagedTarget / getManagedSecret (no TargetName override).
 * - Zero secrets written to stdout, argv, config snippets, or error messages.
 */

'use strict';

const fs = require('node:fs');
const path = require('node:path');
const child_process = require('node:child_process');
const { MANAGED_INVENTORY_ITEMS } = require('./managed-credential-target');
const {
  SAFE_ERROR_CODE_RE,
  encodeSecretUtf8BufferToUtf16le,
  redactUserPath,
} = require('./setup-engine');

const PINNED_NOTION_MCP_PACKAGE = '@notionhq/notion-mcp-server@2.6.2';
const PINNED_NOTION_MCP_VERSION = PINNED_NOTION_MCP_PACKAGE.slice(PINNED_NOTION_MCP_PACKAGE.lastIndexOf('@') + 1);
const PINNED_NPM_BEFORE = '2026-12-14T00:00:00Z';
const PINNED_GITHUB_MCP_IMAGE = 'ghcr.io/github/github-mcp-server:v2.3.0@sha256:f8ee4dedc7d5c8cb32854ab91cc92a31c55a8a5510708cf8742e9f9427588ca6';

const ALLOWED_MCP_SERVERS = Object.freeze(['notion', 'github']);
const RETIRED_MCP_SERVERS = Object.freeze(['jules', 'google-jules']);
const GH_CMD_TIMEOUT_MS = 15000;
const FORWARDED_SIGNALS = Object.freeze(['SIGINT', 'SIGTERM', 'SIGBREAK']);

const ISOLATED_BASE_ENV_KEYS = Object.freeze([
  'APPDATA',
  'LOCALAPPDATA',
  'USERPROFILE',
  'SystemRoot',
  'SystemDrive',
  'COMSPEC',
  'PATH',
  'PATHEXT',
  'TEMP',
  'TMP',
  'HOMEDRIVE',
  'HOMEPATH',
  'ProgramData',
  'ProgramFiles',
  'ProgramFiles(x86)',
  'CommonProgramFiles',
  'OS',
  'NUMBER_OF_PROCESSORS',
  'PROCESSOR_ARCHITECTURE',
  'LANG',
  'LC_ALL',
  'HOME',
  'DOCKER_HOST',
  'DOCKER_CONTEXT',
  'DOCKER_CONFIG',
  'HTTP_PROXY',
  'HTTPS_PROXY',
  'NO_PROXY',
  'http_proxy',
  'https_proxy',
  'no_proxy',
]);

const LEGACY_ENV_VARS = Object.freeze({
  notion: Object.freeze(['NOTION_API_TOKEN', 'NOTION_TOKEN', 'OPENAPI_MCP_HEADERS']),
  github: Object.freeze(['GITHUB_PERSONAL_ACCESS_TOKEN', 'GITHUB_TOKEN']),
  jules: Object.freeze(['JULES_API_KEY']),
  gemini: Object.freeze(['GEMINI_API_KEY']),
});

const ALL_LEGACY_ENV_NAMES = Object.freeze([
  ...LEGACY_ENV_VARS.notion,
  ...LEGACY_ENV_VARS.github,
  ...LEGACY_ENV_VARS.jules,
  ...LEGACY_ENV_VARS.gemini,
]);

class McpLauncherError extends Error {
  /**
   * @param {string} message - Non-secret fixed message
   * @param {string} code - Closed ASCII error code
   * @param {object} [options={}]
   * @param {string} [options.state]
   */
  constructor(message, code, options = {}) {
    const safeCode = (typeof code === 'string' && SAFE_ERROR_CODE_RE.test(code))
      ? code
      : 'UNKNOWN_ERROR';
    super(message);
    this.name = 'McpLauncherError';
    this.code = safeCode;
    if (options && typeof options.state === 'string' && SAFE_ERROR_CODE_RE.test(options.state)) {
      this.state = options.state;
    }
  }
}

function normalizeSafeErrorCode(err) {
  const raw = err && typeof err === 'object' ? err.code : undefined;
  if (typeof raw === 'string' && SAFE_ERROR_CODE_RE.test(raw)) {
    return raw;
  }
  return 'UNKNOWN_ERROR';
}

/**
 * Validates server identifier against retired and closed allowlists.
 *
 * @param {string} server
 * @returns {'notion'|'github'}
 */
function assertAllowedServer(server) {
  if (typeof server !== 'string') {
    throw new McpLauncherError('Unsupported MCP server', 'UNSUPPORTED_MCP_SERVER');
  }
  const normalized = server.trim().toLowerCase();
  if (!normalized) {
    throw new McpLauncherError('Unsupported MCP server', 'UNSUPPORTED_MCP_SERVER');
  }
  if (RETIRED_MCP_SERVERS.includes(normalized)) {
    throw new McpLauncherError('Retired MCP server is forbidden', 'RETIRED_SERVER_FORBIDDEN');
  }
  if (!ALLOWED_MCP_SERVERS.includes(normalized)) {
    throw new McpLauncherError('Unsupported MCP server', 'UNSUPPORTED_MCP_SERVER');
  }
  return normalized;
}

/**
 * Builds a minimal non-secret child environment strictly from ISOLATED_BASE_ENV_KEYS.
 * Explicitly excludes NODE_OPTIONS, GH_*, GITHUB_*, XDG_CONFIG_HOME, and all managed secret keys.
 *
 * @param {object} [sourceEnv=process.env]
 * @param {string} [platform=process.platform]
 * @returns {object}
 */
function buildIsolatedBaseEnv(sourceEnv = process.env, platform = process.platform) {
  const out = {};
  if (!sourceEnv || typeof sourceEnv !== 'object') {
    return out;
  }
  const isWin = platform === 'win32';
  const lookup = new Map();
  if (isWin) {
    for (const [k, v] of Object.entries(sourceEnv)) {
      if (typeof v === 'string') {
        const lower = k.toLowerCase();
        if (!lookup.has(lower)) {
          lookup.set(lower, v);
        }
      }
    }
  }
  for (const key of ISOLATED_BASE_ENV_KEYS) {
    const val = isWin ? lookup.get(key.toLowerCase()) : sourceEnv[key];
    if (typeof val === 'string') {
      out[key] = val;
    }
  }
  return out;
}

/**
 * Validates an ephemeral secret Buffer without altering its contents.
 * Rejects non-Buffer, empty, invalid UTF-8, ASCII controls/whitespace (<= 0x20), and DEL (0x7F).
 *
 * @param {Buffer} secretBuf
 * @returns {Buffer} Same reference when valid
 */
function validateEphemeralSecretBuffer(secretBuf) {
  if (!Buffer.isBuffer(secretBuf) || secretBuf.length === 0) {
    throw new McpLauncherError('Invalid ephemeral secret encoding', 'SECRET_ENCODING_INVALID');
  }
  for (let i = 0; i < secretBuf.length; i++) {
    const b = secretBuf[i];
    if (b <= 0x20 || b === 0x7F) {
      throw new McpLauncherError('Invalid ephemeral secret encoding', 'SECRET_ENCODING_INVALID');
    }
  }
  try {
    const decoder = new TextDecoder('utf-8', { fatal: true });
    decoder.decode(secretBuf);
  } catch {
    throw new McpLauncherError('Invalid ephemeral secret encoding', 'SECRET_ENCODING_INVALID');
  }
  return secretBuf;
}

function stripSingleTrailingLineEnding(rawBuf) {
  if (!Buffer.isBuffer(rawBuf) || rawBuf.length === 0) {
    throw new McpLauncherError('Invalid token output', 'SECRET_ENCODING_INVALID');
  }
  let end = rawBuf.length;
  if (end >= 2 && rawBuf[end - 2] === 0x0D && rawBuf[end - 1] === 0x0A) {
    end -= 2;
  } else if (end >= 1 && rawBuf[end - 1] === 0x0A) {
    end -= 1;
  }
  if (end <= 0) {
    throw new McpLauncherError('Invalid token output', 'SECRET_ENCODING_INVALID');
  }
  const copy = Buffer.alloc(end);
  rawBuf.copy(copy, 0, 0, end);
  return copy;
}

/**
 * Resolves npm's npx-cli.js relative to the running node executable to avoid Windows .cmd spawn issues.
 *
 * @param {object} [options={}]
 * @returns {string}
 */
function resolveNpxCliPath(options = {}) {
  const fsOps = options.fsOps || fs;
  const nodeExecPath = options.nodeExecPath || process.execPath;
  if (options.npxCliPath) {
    if (fsOps.existsSync(options.npxCliPath)) {
      return options.npxCliPath;
    }
    throw new McpLauncherError('npx-cli.js not found', 'NPX_CLI_NOT_FOUND');
  }
  const nodeDir = path.dirname(nodeExecPath);
  const candidates = [
    path.join(nodeDir, 'node_modules', 'npm', 'bin', 'npx-cli.js'),
    path.join(nodeDir, '..', 'lib', 'node_modules', 'npm', 'bin', 'npx-cli.js'),
  ];
  for (const candidate of candidates) {
    if (fsOps.existsSync(candidate)) {
      return candidate;
    }
  }
  throw new McpLauncherError('npx-cli.js not found', 'NPX_CLI_NOT_FOUND');
}

/**
 * Resolves an executable path without invoking a shell.
 *
 * @param {string} name
 * @param {object} [options={}]
 * @returns {string|null}
 */
function resolveExecutablePath(name, options = {}) {
  const fsOps = options.fsOps || fs;
  const platform = options.platform || process.platform;
  const env = options.env || process.env;
  const isWin = platform === 'win32';

  if (options.explicitPath) {
    return fsOps.existsSync(options.explicitPath) ? options.explicitPath : null;
  }

  const pathKey = isWin
    ? Object.keys(env || {}).find((k) => k.toLowerCase() === 'path')
    : 'PATH';
  const rawPath = (pathKey && env && typeof env[pathKey] === 'string') ? env[pathKey] : '';
  const delim = isWin ? ';' : ':';
  const exts = isWin
    ? (name.toLowerCase().endsWith('.exe') ? [''] : ['.exe', ''])
    : [''];

  for (const dir of rawPath.split(delim)) {
    const cleanDir = dir.trim();
    if (!cleanDir) continue;
    for (const ext of exts) {
      const candidate = path.join(cleanDir, name + ext);
      if (fsOps.existsSync(candidate)) {
        return candidate;
      }
    }
  }

  if (isWin && Array.isArray(options.standardWinPaths)) {
    for (const candidate of options.standardWinPaths) {
      if (candidate && fsOps.existsSync(candidate)) {
        return candidate;
      }
    }
  }
  return null;
}

function defaultGhWinPaths() {
  return ['C:\\Program Files\\GitHub CLI\\gh.exe'];
}

function defaultDockerWinPaths(env) {
  const out = ['C:\\Program Files\\Docker\\Docker\\resources\\bin\\docker.exe'];
  const localAppData = env && typeof env.LOCALAPPDATA === 'string' ? env.LOCALAPPDATA : '';
  if (localAppData) {
    out.push(path.join(localAppData, 'Programs', 'DockerDesktop', 'resources', 'bin', 'docker.exe'));
  }
  return out;
}

function buildGhChildEnv(sourceEnv = process.env, platform = process.platform) {
  const ghEnv = buildIsolatedBaseEnv(sourceEnv, platform);
  ghEnv.GH_PROMPT_DISABLED = '1';
  ghEnv.NO_COLOR = '1';
  return ghEnv;
}

/**
 * Obtains a GitHub token strictly from `gh auth token --hostname github.com` with isolated env (N2).
 *
 * @param {object} [options={}]
 * @returns {Buffer} Fresh UTF-8 Buffer (caller owns zeroizing)
 */
function resolveGithubToken(options = {}) {
  const platform = options.platform || process.platform;
  const fsOps = options.fsOps || fs;
  const sourceEnv = options.sourceEnv || process.env;
  const spawnSyncFn = options.spawnSync || child_process.spawnSync;
  const timeoutMs = Number.isInteger(options.timeoutMs) && options.timeoutMs > 0
    ? options.timeoutMs
    : GH_CMD_TIMEOUT_MS;

  const ghExe = resolveExecutablePath('gh', {
    explicitPath: options.ghPath,
    env: sourceEnv,
    platform,
    fsOps,
    standardWinPaths: defaultGhWinPaths(),
  });
  if (!ghExe) {
    throw new McpLauncherError('GitHub CLI not found', 'GH_CLI_NOT_FOUND');
  }

  const ghEnv = buildGhChildEnv(sourceEnv, platform);
  let res;
  try {
    res = spawnSyncFn(ghExe, ['auth', 'token', '--hostname', 'github.com'], {
      shell: false,
      stdio: ['ignore', 'pipe', 'pipe'],
      env: ghEnv,
      timeout: timeoutMs,
      windowsHide: true,
      maxBuffer: 65536,
    });
  } catch {
    throw new McpLauncherError('GitHub CLI invocation failed', 'GH_AUTH_UNAVAILABLE');
  }

  let rawStdout = res && Buffer.isBuffer(res.stdout)
    ? res.stdout
    : Buffer.from((res && res.stdout) || '');
  try {
    if (!res || res.error || res.signal || res.status !== 0) {
      throw new McpLauncherError('GitHub CLI auth unavailable', 'GH_AUTH_UNAVAILABLE');
    }
    const stripped = stripSingleTrailingLineEnding(rawStdout);
    try {
      validateEphemeralSecretBuffer(stripped);
      return stripped;
    } catch (err) {
      stripped.fill(0);
      throw err;
    }
  } finally {
    if (rawStdout.length > 0) {
      rawStdout.fill(0);
    }
  }
}

/**
 * Resolves the isolated Notion MCP launch spec (N1: NOTION_TOKEN only; N3: pinned package version).
 *
 * @param {object} options
 * @returns {{ command: string, args: string[], env: object, secretBuf: Buffer }}
 */
function resolveNotionLaunchSpec(options = {}) {
  const provider = options.provider;
  if (!provider || typeof provider.getManagedSecret !== 'function') {
    throw new McpLauncherError('Credential provider unavailable', 'PROVIDER_UNAVAILABLE');
  }
  const platform = options.platform || process.platform;
  const fsOps = options.fsOps || fs;
  const sourceEnv = options.sourceEnv || process.env;
  const nodeExecPath = options.nodeExecPath || process.execPath;

  const npxCli = resolveNpxCliPath({
    nodeExecPath,
    npxCliPath: options.npxCliPath,
    fsOps,
  });

  let tokenBuf;
  try {
    tokenBuf = provider.getManagedSecret({
      inventoryId: MANAGED_INVENTORY_ITEMS.MCP_NOTION_API_TOKEN,
    });
  } catch (err) {
    throw new McpLauncherError('Failed to retrieve Notion token', normalizeSafeErrorCode(err));
  }

  try {
    validateEphemeralSecretBuffer(tokenBuf);
    const childEnv = buildIsolatedBaseEnv(sourceEnv, platform);
    childEnv.NOTION_TOKEN = tokenBuf.toString('utf8');
    childEnv.npm_config_ignore_scripts = 'true';
    childEnv.npm_config_before = PINNED_NPM_BEFORE;
    return {
      command: nodeExecPath,
      args: [npxCli, '-y', PINNED_NOTION_MCP_PACKAGE],
      env: childEnv,
      secretBuf: tokenBuf,
    };
  } catch (err) {
    if (Buffer.isBuffer(tokenBuf)) {
      tokenBuf.fill(0);
    }
    throw err;
  }
}

/**
 * Resolves the isolated GitHub MCP launch spec (N2: gh allowlist; N3: pinned image digest; name-only -e).
 *
 * @param {object} [options={}]
 * @returns {{ command: string, args: string[], env: object, secretBuf: Buffer }}
 */
function resolveGithubLaunchSpec(options = {}) {
  const platform = options.platform || process.platform;
  const fsOps = options.fsOps || fs;
  const sourceEnv = options.sourceEnv || process.env;

  const dockerExe = resolveExecutablePath('docker', {
    explicitPath: options.dockerPath,
    env: sourceEnv,
    platform,
    fsOps,
    standardWinPaths: defaultDockerWinPaths(sourceEnv),
  });
  if (!dockerExe) {
    throw new McpLauncherError('Docker executable not found', 'DOCKER_NOT_FOUND');
  }

  const tokenBuf = resolveGithubToken({
    ghPath: options.ghPath,
    sourceEnv,
    spawnSync: options.spawnSync,
    timeoutMs: options.timeoutMs,
    platform,
    fsOps,
  });

  try {
    const childEnv = buildIsolatedBaseEnv(sourceEnv, platform);
    childEnv.GITHUB_PERSONAL_ACCESS_TOKEN = tokenBuf.toString('utf8');
    return {
      command: dockerExe,
      args: ['run', '-i', '--rm', '-e', 'GITHUB_PERSONAL_ACCESS_TOKEN', PINNED_GITHUB_MCP_IMAGE],
      env: childEnv,
      secretBuf: tokenBuf,
    };
  } catch (err) {
    if (Buffer.isBuffer(tokenBuf)) {
      tokenBuf.fill(0);
    }
    throw err;
  }
}

/**
 * Launches an approved MCP server with stdio inheritance, immediate Buffer zeroization,
 * and NB1 signal forwarding (SIGINT, SIGTERM, SIGBREAK) with single-owner listener cleanup.
 *
 * @param {object} options
 * @returns {Promise<{ exitCode: number, signal: string|null }>}
 */
function launchMcpServer(options = {}) {
  const server = assertAllowedServer(options.server);
  const platform = options.platform || process.platform;
  const spawnFn = options.spawn || child_process.spawn;
  const proc = options.proc || process;

  const spec = server === 'notion'
    ? resolveNotionLaunchSpec(options)
    : resolveGithubLaunchSpec(options);

  let child;
  try {
    child = spawnFn(spec.command, spec.args, {
      env: spec.env,
      stdio: 'inherit',
      shell: false,
      windowsHide: true,
    });
  } catch (err) {
    throw new McpLauncherError('Failed to spawn MCP server', normalizeSafeErrorCode(err));
  } finally {
    if (spec.secretBuf && Buffer.isBuffer(spec.secretBuf)) {
      spec.secretBuf.fill(0);
    }
  }

  return new Promise((resolve, reject) => {
    let cleaned = false;
    const handlers = new Map();

    const cleanupListeners = () => {
      if (cleaned) return;
      cleaned = true;
      for (const [sig, fn] of handlers.entries()) {
        if (proc && typeof proc.removeListener === 'function') {
          proc.removeListener(sig, fn);
        }
      }
      handlers.clear();
    };

    if (proc && typeof proc.on === 'function') {
      for (const sig of FORWARDED_SIGNALS) {
        const handler = () => {
          try {
            if (child && typeof child.kill === 'function') {
              if (platform === 'win32' && sig === 'SIGBREAK') {
                child.kill();
              } else {
                let ok = false;
                try {
                  ok = Boolean(child.kill(sig));
                } catch {
                  ok = false;
                }
                if (!ok) {
                  child.kill();
                }
              }
            }
          } catch {
            // Child may already have exited; ignore forwarding errors.
          }
        };
        handlers.set(sig, handler);
        proc.on(sig, handler);
      }
    }

    child.once('error', () => {
      cleanupListeners();
      reject(new McpLauncherError('MCP server process error', 'MCP_CHILD_SPAWN_ERROR'));
    });

    child.once('exit', (code, signal) => {
      cleanupListeners();
      const exitCode = typeof code === 'number' ? code : (signal ? 1 : 0);
      resolve({ exitCode, signal: signal || null });
    });
  });
}

function setNotionToken(access, secretBuf) {
  if (!access || typeof access.isPresent !== 'function' || typeof access.createNew !== 'function') {
    throw new McpLauncherError('Invalid access adapter', 'INVALID_ARGUMENT');
  }
  const ref = { inventoryId: MANAGED_INVENTORY_ITEMS.MCP_NOTION_API_TOKEN };
  validateEphemeralSecretBuffer(secretBuf);
  let blob = null;
  try {
    blob = encodeSecretUtf8BufferToUtf16le(secretBuf);
    let exists;
    try {
      exists = Boolean(access.isPresent(ref));
    } catch (err) {
      throw new McpLauncherError('Failed to check Notion token presence', normalizeSafeErrorCode(err));
    }
    if (exists) {
      throw new McpLauncherError('Notion token already exists', 'CREDENTIAL_ALREADY_EXISTS');
    }
    try {
      access.createNew(ref, blob);
    } catch (err) {
      throw new McpLauncherError('Failed to store Notion token', normalizeSafeErrorCode(err));
    }
    return { action: 'CREATED', present: true };
  } finally {
    if (blob) blob.fill(0);
  }
}

function rotateNotionToken(access, secretBuf) {
  if (!access || typeof access.deleteExact !== 'function' || typeof access.createNew !== 'function') {
    throw new McpLauncherError('Invalid access adapter', 'INVALID_ARGUMENT');
  }
  const ref = { inventoryId: MANAGED_INVENTORY_ITEMS.MCP_NOTION_API_TOKEN };
  let blob = null;
  try {
    validateEphemeralSecretBuffer(secretBuf);
    blob = encodeSecretUtf8BufferToUtf16le(secretBuf);
    try {
      access.deleteExact(ref);
    } catch (err) {
      throw new McpLauncherError('Failed to delete existing Notion token', normalizeSafeErrorCode(err));
    }
    try {
      access.createNew(ref, blob);
    } catch (err) {
      throw new McpLauncherError(
        'Credential deleted but recreate failed',
        normalizeSafeErrorCode(err),
        { state: 'DELETED_NOT_RECREATED' }
      );
    }
    return { action: 'ROTATED', present: true };
  } finally {
    if (blob) blob.fill(0);
  }
}

function removeNotionToken(access) {
  if (!access || typeof access.deleteExact !== 'function') {
    throw new McpLauncherError('Invalid access adapter', 'INVALID_ARGUMENT');
  }
  const ref = { inventoryId: MANAGED_INVENTORY_ITEMS.MCP_NOTION_API_TOKEN };
  try {
    const removed = Boolean(access.deleteExact(ref));
    return { action: removed ? 'DELETED' : 'ABSENT', present: false };
  } catch (err) {
    throw new McpLauncherError('Failed to remove Notion token', normalizeSafeErrorCode(err));
  }
}

function inspectLegacyEnvPresence(sourceEnv = process.env) {
  const out = {};
  for (const name of ALL_LEGACY_ENV_NAMES) {
    const present = Boolean(sourceEnv && Object.prototype.hasOwnProperty.call(sourceEnv, name) && typeof sourceEnv[name] === 'string' && sourceEnv[name].length > 0);
    out[name] = present ? 'PRESENT' : 'ABSENT';
  }
  return out;
}

function defaultNpxCacheDir(sourceEnv = process.env, platform = process.platform) {
  if (!sourceEnv || typeof sourceEnv !== 'object') return null;
  if (platform === 'win32') {
    if (typeof sourceEnv.LOCALAPPDATA === 'string' && sourceEnv.LOCALAPPDATA.length > 0) {
      return path.join(sourceEnv.LOCALAPPDATA, 'npm-cache', '_npx');
    }
    const winHome = sourceEnv.HOME || sourceEnv.USERPROFILE || '';
    return winHome ? path.join(winHome, '.npm', '_npx') : null;
  }
  const posixHome = sourceEnv.HOME || '';
  return posixHome ? path.join(posixHome, '.npm', '_npx') : null;
}

/**
 * Read-only inspection of npx _npx cache for @notionhq/notion-mcp-server and its installed deps (N1(f)).
 * Never writes, executes, or accesses the network; redacts user paths.
 *
 * @param {object} [options={}]
 * @returns {{ cacheDir: string|null, installedInNpxCache: boolean, packageVersion: string|null, dependencies: object }}
 */
function normalizeRedactionHints(envHints, sourceEnv) {
  const h = envHints && typeof envHints === 'object' ? envHints : {};
  const s = sourceEnv && typeof sourceEnv === 'object' ? sourceEnv : {};
  return {
    ...h,
    localApplicationData: h.localApplicationData || h.LOCALAPPDATA || s.LOCALAPPDATA || '',
    userProfile: h.userProfile || h.USERPROFILE || s.USERPROFILE || '',
  };
}

function inspectNpxCacheForNotion(options = {}) {
  const fsOps = options.fsOps || fs;
  const platform = options.platform || process.platform;
  const sourceEnv = options.sourceEnv || process.env;
  const envHints = normalizeRedactionHints(options.envHints, sourceEnv);
  const cacheDirRaw = options.npxCacheDir || defaultNpxCacheDir(sourceEnv, platform);
  const redactedDir = cacheDirRaw ? redactUserPath(cacheDirRaw, envHints, platform) : null;
  const empty = {
    cacheDir: redactedDir,
    installedInNpxCache: false,
    packageVersion: null,
    dependencies: {},
    entries: [],
  };
  if (!cacheDirRaw || typeof fsOps.readdirSync !== 'function' || typeof fsOps.readFileSync !== 'function') {
    return empty;
  }
  try {
    if (!fsOps.existsSync(cacheDirRaw)) {
      return empty;
    }
    const subdirs = [...fsOps.readdirSync(cacheDirRaw)]
      .filter((sub) => typeof sub === 'string' && sub && !sub.startsWith('.'))
      .sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
    const foundEntries = [];
    for (const sub of subdirs) {
      const nmDir = path.join(cacheDirRaw, sub, 'node_modules');
      const targetPkgJson = path.join(nmDir, '@notionhq', 'notion-mcp-server', 'package.json');
      if (!fsOps.existsSync(targetPkgJson)) continue;
      let pkgVersion = null;
      try {
        const parsed = JSON.parse(String(fsOps.readFileSync(targetPkgJson, 'utf8')));
        if (parsed && typeof parsed.version === 'string') {
          pkgVersion = parsed.version;
        }
      } catch {
        pkgVersion = null;
      }
      const depEntries = [];
      try {
        const topEntries = fsOps.readdirSync(nmDir);
        for (const entry of topEntries) {
          if (depEntries.length >= 500) break;
          if (typeof entry !== 'string' || !entry || entry.startsWith('.')) continue;
          if (entry.startsWith('@')) {
            const scopeDir = path.join(nmDir, entry);
            try {
              const scopedEntries = fsOps.readdirSync(scopeDir);
              for (const sc of scopedEntries) {
                if (depEntries.length >= 500) break;
                if (typeof sc !== 'string' || !sc || sc.startsWith('.')) continue;
                const pkgPath = path.join(scopeDir, sc, 'package.json');
                if (!fsOps.existsSync(pkgPath)) continue;
                try {
                  const sp = JSON.parse(String(fsOps.readFileSync(pkgPath, 'utf8')));
                  if (sp && typeof sp.version === 'string') {
                    depEntries.push([`${entry}/${sc}`, sp.version]);
                  }
                } catch {
                  // Ignore unreadable dependency metadata.
                }
              }
            } catch {
              // Ignore unreadable scope directory.
            }
          } else {
            const pkgPath = path.join(nmDir, entry, 'package.json');
            if (!fsOps.existsSync(pkgPath)) continue;
            try {
              const dp = JSON.parse(String(fsOps.readFileSync(pkgPath, 'utf8')));
              if (dp && typeof dp.version === 'string') {
                depEntries.push([entry, dp.version]);
              }
            } catch {
              // Ignore unreadable dependency metadata.
            }
          }
        }
      } catch {
        // Return target package version even if dependency enumeration fails.
      }
      depEntries.sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
      const dependencies = {};
      for (const [k, v] of depEntries) {
        dependencies[k] = v;
      }
      foundEntries.push({
        packageVersion: pkgVersion,
        isActivePinnedVersion: pkgVersion === PINNED_NOTION_MCP_VERSION,
        dependencies,
      });
    }
    if (foundEntries.length === 0) {
      return empty;
    }
    foundEntries.sort((a, b) => {
      if (a.isActivePinnedVersion !== b.isActivePinnedVersion) {
        return a.isActivePinnedVersion ? -1 : 1;
      }
      const va = a.packageVersion || '';
      const vb = b.packageVersion || '';
      if (va !== vb) {
        return va < vb ? -1 : 1;
      }
      const da = JSON.stringify(a.dependencies);
      const db = JSON.stringify(b.dependencies);
      return da < db ? -1 : da > db ? 1 : 0;
    });
    const active = foundEntries.find((e) => e.isActivePinnedVersion === true) || null;
    return {
      cacheDir: redactedDir,
      installedInNpxCache: active !== null,
      packageVersion: active ? active.packageVersion : null,
      dependencies: active ? active.dependencies : {},
      entries: foundEntries,
    };
  } catch {
    return empty;
  }
}

function buildScopePresenceMap(envObj, presentKeys) {
  if (envObj && typeof envObj === 'object') {
    return inspectLegacyEnvPresence(envObj);
  }
  if (Array.isArray(presentKeys) || presentKeys instanceof Set) {
    const allowed = new Set(ALL_LEGACY_ENV_NAMES);
    const presentSet = new Set();
    for (const k of presentKeys) {
      if (typeof k === 'string' && allowed.has(k)) {
        presentSet.add(k);
      }
    }
    const out = {};
    for (const name of ALL_LEGACY_ENV_NAMES) {
      out[name] = presentSet.has(name) ? 'PRESENT' : 'ABSENT';
    }
    return out;
  }
  const unknown = {};
  for (const name of ALL_LEGACY_ENV_NAMES) {
    unknown[name] = 'UNKNOWN';
  }
  return unknown;
}

/**
 * Reports presence-only legacy env var status across Process, User, and Machine scopes (NB1).
 * Never stores, logs, or returns values.
 *
 * @param {object} [options={}]
 * @returns {{ process: object, user: object, machine: object }}
 */
function inspectLegacyEnvPresenceByScope(options = {}) {
  const processEnv = options.processEnv || process.env;
  return {
    process: inspectLegacyEnvPresence(processEnv),
    user: buildScopePresenceMap(options.userEnv, options.userPresentKeys),
    machine: buildScopePresenceMap(options.machineEnv, options.machinePresentKeys),
  };
}


/**
 * Read-only diagnostic report for MCP launcher readiness. Never returns secret values, lengths, hashes, or fragments.
 *
 * @param {object} [options={}]
 * @returns {object}
 */
function runMcpDoctor(options = {}) {
  const platform = options.platform || process.platform;
  const fsOps = options.fsOps || fs;
  const sourceEnv = options.sourceEnv || process.env;
  const envHints = options.envHints || sourceEnv || {};
  const nodeExecPath = options.nodeExecPath || process.execPath;
  const spawnSyncFn = options.spawnSync || child_process.spawnSync;
  const timeoutMs = Number.isInteger(options.timeoutMs) && options.timeoutMs > 0
    ? options.timeoutMs
    : GH_CMD_TIMEOUT_MS;

  let npxPath = null;
  try {
    npxPath = resolveNpxCliPath({ nodeExecPath, npxCliPath: options.npxCliPath, fsOps });
  } catch {
    npxPath = null;
  }

  let credentialPresent = false;
  let credentialCheckStatus = 'UNAVAILABLE';
  if (options.access && typeof options.access.isPresent === 'function') {
    try {
      credentialPresent = Boolean(options.access.isPresent({
        inventoryId: MANAGED_INVENTORY_ITEMS.MCP_NOTION_API_TOKEN,
      }));
      credentialCheckStatus = 'OK';
    } catch (err) {
      credentialPresent = false;
      credentialCheckStatus = normalizeSafeErrorCode(err);
    }
  } else if (platform !== 'win32') {
    credentialCheckStatus = 'UNSUPPORTED_PLATFORM';
  }

  const ghExe = resolveExecutablePath('gh', {
    explicitPath: options.ghPath,
    env: sourceEnv,
    platform,
    fsOps,
    standardWinPaths: defaultGhWinPaths(),
  });
  const dockerExe = resolveExecutablePath('docker', {
    explicitPath: options.dockerPath,
    env: sourceEnv,
    platform,
    fsOps,
    standardWinPaths: defaultDockerWinPaths(sourceEnv),
  });

  let ghAuthReady = false;
  if (ghExe) {
    try {
      const res = spawnSyncFn(ghExe, ['auth', 'status', '--hostname', 'github.com'], {
        shell: false,
        stdio: ['ignore', 'pipe', 'pipe'],
        env: buildGhChildEnv(sourceEnv, platform),
        timeout: timeoutMs,
        windowsHide: true,
        maxBuffer: 65536,
      });
      ghAuthReady = Boolean(res && !res.error && !res.signal && res.status === 0);
    } catch {
      ghAuthReady = false;
    }
  }

  const redact = (p) => (p ? redactUserPath(p, normalizeRedactionHints(envHints, sourceEnv), platform) : null);
  const npxCache = inspectNpxCacheForNotion({
    npxCacheDir: options.npxCacheDir,
    sourceEnv,
    envHints,
    platform,
    fsOps,
  });
  const legacyEnvPresenceByScope = inspectLegacyEnvPresenceByScope({
    processEnv: sourceEnv,
    userEnv: options.userEnv,
    machineEnv: options.machineEnv,
    userPresentKeys: options.userPresentKeys,
    machinePresentKeys: options.machinePresentKeys,
  });

  return {
    pinned: {
      notionPackage: PINNED_NOTION_MCP_PACKAGE,
      npmBefore: PINNED_NPM_BEFORE,
      githubImage: PINNED_GITHUB_MCP_IMAGE,
    },
    npxCache,
    binaries: {
      node: { available: Boolean(nodeExecPath && fsOps.existsSync(nodeExecPath)), path: redact(nodeExecPath) },
      npxCli: { available: Boolean(npxPath), path: redact(npxPath) },
      gh: { available: Boolean(ghExe), path: redact(ghExe) },
      docker: { available: Boolean(dockerExe), path: redact(dockerExe) },
    },
    notion: {
      credentialCheckStatus,
      credentialPresent,
      ready: Boolean(credentialPresent && npxPath),
    },
    github: {
      ghAvailable: Boolean(ghExe),
      ghAuthReady,
      dockerAvailable: Boolean(dockerExe),
      ready: Boolean(ghExe && ghAuthReady && dockerExe),
    },
    legacyEnvPresence: legacyEnvPresenceByScope.process,
    legacyEnvPresenceByScope,
  };
}

/**
 * Evaluates which legacy persistent env vars are eligible for removal based strictly on doctor output.
 * GEMINI_API_KEY is NEVER automatically eligible (OWNER_SEC05_DEFERRED).
 *
 * @param {object} doctorResult
 * @param {object} [options={}]
 * @returns {object}
 */
function evaluateLegacyEnvCleanupPlan(doctorResult, options = {}) {
  const confirmJulesRetired = options && options.confirmJulesRetired === true;
  const presence = (doctorResult && doctorResult.legacyEnvPresence) || {};
  const byScope = (doctorResult && doctorResult.legacyEnvPresenceByScope) || null;
  const procScope = (byScope && byScope.process) || presence;
  const userScope = (byScope && byScope.user) || {};
  const machineScope = (byScope && byScope.machine) || {};
  const notionReady = Boolean(doctorResult && doctorResult.notion && doctorResult.notion.credentialPresent === true);
  const githubReady = Boolean(
    doctorResult &&
    doctorResult.github &&
    doctorResult.github.ghAuthReady === true &&
    doctorResult.github.dockerAvailable === true
  );

  const scopeFor = (name) => ({
    process: procScope[name] || 'ABSENT',
    user: userScope[name] || 'UNKNOWN',
    machine: machineScope[name] || 'UNKNOWN',
  });
  const isTargetPresent = (item) => {
    if (item.scopePresence.user === 'PRESENT') return true;
    if (item.scopePresence.user === 'ABSENT') return false;
    return item.presence === 'PRESENT';
  };

  const items = [];
  for (const name of LEGACY_ENV_VARS.notion) {
    items.push({
      name,
      group: 'notion',
      presence: presence[name] || 'ABSENT',
      scopePresence: scopeFor(name),
      eligible: notionReady,
      reason: notionReady ? 'READY' : 'NOTION_CREDENTIAL_ABSENT',
    });
  }
  for (const name of LEGACY_ENV_VARS.github) {
    items.push({
      name,
      group: 'github',
      presence: presence[name] || 'ABSENT',
      scopePresence: scopeFor(name),
      eligible: githubReady,
      reason: githubReady ? 'READY' : 'GITHUB_PREREQ_NOT_READY',
    });
  }
  for (const name of LEGACY_ENV_VARS.jules) {
    items.push({
      name,
      group: 'jules',
      presence: presence[name] || 'ABSENT',
      scopePresence: scopeFor(name),
      eligible: confirmJulesRetired,
      reason: confirmJulesRetired ? 'RETIRED_CONFIRMED' : 'JULES_RETIREMENT_CONFIRMATION_REQUIRED',
    });
  }
  for (const name of LEGACY_ENV_VARS.gemini) {
    items.push({
      name,
      group: 'gemini',
      presence: presence[name] || 'ABSENT',
      scopePresence: scopeFor(name),
      eligible: false,
      reason: 'OWNER_SEC05_DEFERRED',
    });
  }

  return {
    items,
    eligibleNames: items.filter((i) => i.eligible && isTargetPresent(i)).map((i) => i.name),
    machinePresentNames: items.filter((i) => i.scopePresence.machine === 'PRESENT').map((i) => i.name),
  };
}

/**
 * Executes legacy env cleanup strictly via injected removeEnvVarFn (INC-1 never mutates host registry).
 *
 * @param {object} options
 * @returns {{ removed: string[], skipped: string[] }}
 */
function executeLegacyEnvCleanup(options = {}) {
  if (!options || options.confirmed !== true) {
    throw new McpLauncherError('Explicit confirmation required for legacy cleanup', 'CLEANUP_CONFIRMATION_REQUIRED');
  }
  if (typeof options.removeEnvVarFn !== 'function') {
    throw new McpLauncherError('removeEnvVarFn is required', 'INVALID_ARGUMENT');
  }
  const plan = evaluateLegacyEnvCleanupPlan(options.doctorResult, {
    confirmJulesRetired: options.confirmJulesRetired === true,
  });
  const removed = [];
  const skipped = [];
  for (const item of plan.items) {
    if (item.eligible && item.presence === 'PRESENT') {
      options.removeEnvVarFn(item.name);
      removed.push(item.name);
    } else {
      skipped.push(item.name);
    }
  }
  return { removed, skipped };
}

/**
 * Generates a deterministic non-secret MCP config snippet containing zero env blocks or secrets.
 *
 * @param {object} options
 * @returns {object}
 */
function buildNonSecretMcpConfigSnippet(options = {}) {
  const repoRoot = options.repoRoot || path.resolve(__dirname, '..', '..', '..');
  const nodeCommand = options.nodeCommand || 'node';
  const launcherPath = path.join(repoRoot, 'runtime', 'channel-gateway', 'bin', 'mcp-launcher-cli.js');
  return {
    mcpServers: {
      'notion-mcp-server': {
        command: nodeCommand,
        args: [launcherPath, 'launch', '--server', 'notion'],
      },
      'github-mcp-server': {
        command: nodeCommand,
        args: [launcherPath, 'launch', '--server', 'github'],
      },
    },
  };
}

module.exports = {
  PINNED_NOTION_MCP_PACKAGE,
  PINNED_NOTION_MCP_VERSION,
  PINNED_NPM_BEFORE,
  PINNED_GITHUB_MCP_IMAGE,
  ALLOWED_MCP_SERVERS,
  RETIRED_MCP_SERVERS,
  GH_CMD_TIMEOUT_MS,
  FORWARDED_SIGNALS,
  ISOLATED_BASE_ENV_KEYS,
  LEGACY_ENV_VARS,
  ALL_LEGACY_ENV_NAMES,
  McpLauncherError,
  normalizeSafeErrorCode,
  assertAllowedServer,
  buildIsolatedBaseEnv,
  validateEphemeralSecretBuffer,
  resolveNpxCliPath,
  resolveExecutablePath,
  resolveGithubToken,
  resolveNotionLaunchSpec,
  resolveGithubLaunchSpec,
  launchMcpServer,
  setNotionToken,
  rotateNotionToken,
  removeNotionToken,
  inspectLegacyEnvPresence,
  inspectLegacyEnvPresenceByScope,
  inspectNpxCacheForNotion,
  runMcpDoctor,
  evaluateLegacyEnvCleanupPlan,
  executeLegacyEnvCleanup,
  buildNonSecretMcpConfigSnippet,
};

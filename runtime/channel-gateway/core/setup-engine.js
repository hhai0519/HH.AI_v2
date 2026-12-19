/**
 * runtime/channel-gateway/core/setup-engine.js
 *
 * SEC-03 INC-1: Pure Node.js Setup Core (Non-Secret Config, Data Roots,
 * Exact Inventory Presence Check, Secret Lifecycle, Redaction, Launcher & Clipboard Contract).
 *
 * Invariants:
 * - Zero third-party dependencies (node:crypto, node:fs, node:path + core modules only).
 * - Zero credential enumeration, zero credential read/echo/length/hash/prefix.
 * - Rotation validates/encodes/generates the new secret BEFORE calling deleteExact (N1).
 * - Failed recreate after deleteExact surfaces SetupEngineError with state='DELETED_NOT_RECREATED'.
 * - Atomic file writes use flag 'wx', fsync, bounded Windows EPERM/EACCES/EBUSY rename retry (<=1000ms),
 *   and unlink the temp file exactly once on failure (N2).
 * - Reuses topic-manager.js::validatePathBudget unconditionally for all archiveRoot choices (N3).
 * - Launcher .cmd is CRLF-terminated printable ASCII only (0x20-0x7E + CRLF) with shell metachar guards (N5).
 * - Clipboard clearing is opt-in only and never claims clipboard history was cleared.
 */

'use strict';

const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const {
  MANAGED_INVENTORY_ITEMS,
  resolveManagedTarget,
} = require('./managed-credential-target');
const {
  MAX_BLOB_SIZE,
} = require('./windows-credential-manager-access');
const {
  CURRENT_SCHEMA_VERSION,
  CANONICAL_GATEWAY_PORT,
  DEFAULT_MAX_TOTAL_BYTES,
  DEFAULT_MIN_KEEP_COUNT,
  assertSafeStateRootLocation,
  validateResolvedDataLocationConfig,
} = require('./data-location-config');
const {
  isPathInside,
} = require('./local-config-loader');
const {
  AccountRegistry,
} = require('./account-registry');
const {
  validatePathBudget,
} = require('./topic-manager');

const SAFE_ERROR_CODE_RE = /^[A-Z][A-Z0-9_]{1,63}$/;
const CONTROL_CHAR_REGEX = /[\x00-\x1F\x7F]/;
const LAUNCHER_UNSAFE_RE = /[&|><%^"!]/;
const MAX_RENAME_RETRY_WINDOW_MS = 1000;
const RETRYABLE_RENAME_CODES = new Set(['EPERM', 'EACCES', 'EBUSY']);
const RENAME_BACKOFF_MS = Object.freeze([50, 100, 200, 300, 350]);
const CLIPBOARD_HISTORY_REMINDER_CODE = 'CLIPBOARD_HISTORY_MANUAL_CHECK_REQUIRED';
const SYNCED_FOLDER_SEGMENTS = Object.freeze([
  'dropbox',
  'google drive',
  'googledrive',
  'iclouddrive',
]);
const ONE_DRIVE_ENV_KEYS = Object.freeze([
  'OneDrive',
  'OneDriveConsumer',
  'OneDriveCommercial',
  'oneDrive',
  'oneDriveConsumer',
  'oneDriveCommercial',
]);
const REQUIRED_DATA_ROOT_KEYS = Object.freeze([
  'archiveRoot',
  'attachmentTempRoot',
  'stateRoot',
  'logsRoot',
]);

class SetupEngineError extends Error {
  /**
   * @param {string} message - Non-secret fixed message
   * @param {string} code - Closed ASCII error code
   * @param {object} [options={}]
   * @param {string} [options.state] - Optional structured state marker
   */
  constructor(message, code, options = {}) {
    const safeCode = (typeof code === 'string' && SAFE_ERROR_CODE_RE.test(code))
      ? code
      : 'UNKNOWN_ERROR';
    super(message);
    this.name = 'SetupEngineError';
    this.code = safeCode;
    if (options && typeof options.state === 'string' && SAFE_ERROR_CODE_RE.test(options.state)) {
      this.state = options.state;
    }
  }
}

/**
 * Normalizes any error object into a closed uppercase ASCII error code.
 * Never reads or echoes err.message.
 *
 * @param {unknown} err
 * @returns {string}
 */
function normalizeSafeErrorCode(err) {
  const raw = err && typeof err === 'object' ? err.code : undefined;
  if (typeof raw === 'string' && SAFE_ERROR_CODE_RE.test(raw)) {
    return raw;
  }
  return 'UNKNOWN_ERROR';
}

/**
 * Validates well-formed UTF-16 code units (rejects unpaired surrogates).
 *
 * @param {string} str
 * @returns {boolean}
 */
function isWellFormedUtf16(str) {
  if (typeof str !== 'string') {
    return false;
  }
  for (let i = 0; i < str.length; i++) {
    const code = str.charCodeAt(i);
    if (code >= 0xD800 && code <= 0xDBFF) {
      if (i + 1 >= str.length) {
        return false;
      }
      const next = str.charCodeAt(i + 1);
      if (next < 0xDC00 || next > 0xDFFF) {
        return false;
      }
      i++;
    } else if (code >= 0xDC00 && code <= 0xDFFF) {
      return false;
    }
  }
  return true;
}

function isWindowsStylePath(p, platform) {
  if (platform === 'win32') {
    return true;
  }
  return typeof p === 'string' && (/^[A-Za-z]:[\\/]/.test(p) || p.startsWith('\\\\'));
}

function isAnyAbsolutePath(p) {
  if (typeof p !== 'string' || !p.trim()) {
    return false;
  }
  return path.win32.isAbsolute(p) || path.posix.isAbsolute(p);
}

/**
 * Encodes a UTF-8 secret Buffer into a newly allocated UTF-16LE Buffer.
 * Never mutates the caller buffer; caller owns zeroizing the returned buffer.
 *
 * @param {Buffer} secretBuf
 * @returns {Buffer}
 */
function encodeSecretUtf8BufferToUtf16le(secretBuf) {
  if (!Buffer.isBuffer(secretBuf) || secretBuf.length === 0) {
    throw new SetupEngineError('Invalid secret encoding', 'SECRET_ENCODING_INVALID');
  }
  let decoded;
  try {
    decoded = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(secretBuf);
  } catch {
    throw new SetupEngineError('Invalid secret encoding', 'SECRET_ENCODING_INVALID');
  }
  if (
    decoded.length === 0 ||
    CONTROL_CHAR_REGEX.test(decoded) ||
    !isWellFormedUtf16(decoded)
  ) {
    throw new SetupEngineError('Invalid secret encoding', 'SECRET_ENCODING_INVALID');
  }
  const firstCode = decoded.charCodeAt(0);
  if (firstCode === 0xFEFF || firstCode === 0xFFFE) {
    throw new SetupEngineError('Invalid secret encoding', 'SECRET_ENCODING_INVALID');
  }
  const utf16 = Buffer.from(decoded, 'utf16le');
  if (utf16.length === 0 || utf16.length % 2 !== 0 || utf16.length > MAX_BLOB_SIZE) {
    utf16.fill(0);
    throw new SetupEngineError('Invalid secret encoding', 'SECRET_ENCODING_INVALID');
  }
  return utf16;
}

/**
 * Checks whether a path resides under a synced folder by path segment name
 * or by OneDrive environment prefix hints.
 *
 * @param {string} targetPath
 * @param {object} [envHints={}]
 * @param {string} [platform]
 * @returns {string|null}
 */
function detectSyncedPathSegment(targetPath, envHints = {}, platform = process.platform) {
  if (typeof targetPath !== 'string' || !targetPath.trim()) {
    return null;
  }
  const trimmed = targetPath.trim();
  const winMode = isWindowsStylePath(trimmed, platform);
  const segments = trimmed.split(/[\\/]+/);
  for (const seg of segments) {
    const lower = seg.toLowerCase().trim();
    if (!lower) continue;
    if (lower.startsWith('onedrive') || SYNCED_FOLDER_SEGMENTS.includes(lower)) {
      return lower;
    }
  }
  if (envHints && typeof envHints === 'object') {
    const pathMod = winMode ? path.win32 : path.posix;
    const normTarget = winMode
      ? pathMod.normalize(trimmed).replace(/[\\/]+$/, '').toLowerCase()
      : pathMod.normalize(trimmed).replace(/\/+$/, '');
    const sep = winMode ? '\\' : '/';
    for (const key of ONE_DRIVE_ENV_KEYS) {
      const hintVal = envHints[key];
      if (typeof hintVal !== 'string' || !hintVal.trim()) continue;
      const normHint = winMode
        ? pathMod.normalize(hintVal.trim()).replace(/[\\/]+$/, '').toLowerCase()
        : pathMod.normalize(hintVal.trim()).replace(/\/+$/, '');
      if (!normHint) continue;
      if (normTarget === normHint || normTarget.startsWith(normHint + sep)) {
        return `env:${key.toLowerCase()}`;
      }
    }
  }
  return null;
}

/**
 * Replaces localApplicationData / userProfile prefixes with placeholder tokens
 * (%LOCALAPPDATA% / %USERPROFILE%) so raw usernames do not leak into output.
 *
 * @param {string} targetPath
 * @param {object} [envHints={}]
 * @param {string} [platform]
 * @returns {string}
 */
function redactUserPath(targetPath, envHints = {}, platform = process.platform) {
  if (typeof targetPath !== 'string' || !targetPath) {
    return '';
  }
  const hints = envHints && typeof envHints === 'object' ? envHints : {};
  const candidates = [];
  if (typeof hints.localApplicationData === 'string' && hints.localApplicationData.trim()) {
    candidates.push({ prefix: hints.localApplicationData.trim(), token: '%LOCALAPPDATA%' });
  }
  if (typeof hints.userProfile === 'string' && hints.userProfile.trim()) {
    candidates.push({ prefix: hints.userProfile.trim(), token: '%USERPROFILE%' });
  }
  candidates.sort((a, b) => b.prefix.length - a.prefix.length);

  const winMode = isWindowsStylePath(targetPath, platform);
  const pathMod = winMode ? path.win32 : path.posix;
  const cmp = (s) => (winMode ? s.toLowerCase() : s);
  const normTarget = pathMod.normalize(targetPath);

  for (const c of candidates) {
    const normPrefix = pathMod.normalize(c.prefix).replace(/[\\/]+$/, '');
    if (!normPrefix) continue;
    const tCmp = cmp(normTarget);
    const pCmp = cmp(normPrefix);
    if (tCmp === pCmp) {
      return c.token;
    }
    const nextChar = normTarget[normPrefix.length];
    if (tCmp.startsWith(pCmp) && (nextChar === '\\' || nextChar === '/')) {
      return c.token + normTarget.slice(normPrefix.length);
    }
  }
  return targetPath;
}

function resolveNearestExistingCanonical(targetPath, pathMod, fsOps) {
  let cursor = targetPath;
  const suffixParts = [];
  for (;;) {
    try {
      const real = fsOps.realpathSync(cursor);
      return suffixParts.length > 0 ? pathMod.join(real, ...suffixParts.reverse()) : real;
    } catch (err) {
      const code = err && err.code;
      if (code !== 'ENOENT' && code !== 'ENOTDIR') {
        throw err;
      }
      const parent = pathMod.dirname(cursor);
      if (parent === cursor) {
        return targetPath;
      }
      suffixParts.push(pathMod.basename(cursor));
      cursor = parent;
    }
  }
}

/**
 * Ensures targetPath is absolute and strictly outside repoRoot (nominal and canonical).
 *
 * @param {string} targetPath
 * @param {string} repoRoot
 * @param {string} [errorCode='CONFIG_PATH_IN_REPO']
 * @param {object} [fsOps=fs]
 * @returns {string}
 */
function assertRepoExternalPath(targetPath, repoRoot, errorCode = 'CONFIG_PATH_IN_REPO', fsOps = fs) {
  if (!isAnyAbsolutePath(targetPath) || !isAnyAbsolutePath(repoRoot)) {
    throw new SetupEngineError('Path must be absolute', 'INVALID_PATH');
  }
  const winMode = isWindowsStylePath(repoRoot) || isWindowsStylePath(targetPath);
  const pathMod = winMode ? path.win32 : path;
  const resolvedTarget = pathMod.resolve(targetPath);
  const resolvedRepoRoot = pathMod.resolve(repoRoot);
  let canonicalRepoRoot = resolvedRepoRoot;
  let canonicalTarget = resolvedTarget;
  try {
    canonicalRepoRoot = resolveNearestExistingCanonical(resolvedRepoRoot, pathMod, fsOps);
    canonicalTarget = resolveNearestExistingCanonical(resolvedTarget, pathMod, fsOps);
  } catch {
    throw new SetupEngineError('Failed to resolve canonical path', 'INVALID_PATH');
  }
  const insideNominal = isPathInside(resolvedTarget, resolvedRepoRoot) || isPathInside(resolvedTarget, canonicalRepoRoot);
  const insideCanonical = isPathInside(canonicalTarget, canonicalRepoRoot) || isPathInside(canonicalTarget, resolvedRepoRoot);
  if (insideNominal || insideCanonical) {
    throw new SetupEngineError('Path must reside outside repository root', errorCode);
  }
  return resolvedTarget;
}

/**
 * Resolves external data locations and validates archiveRoot choice and budget.
 * Reuses topic-manager.js::validatePathBudget unconditionally for all choices (N3).
 *
 * @param {object} params
 * @returns {object}
 */
function resolveSetupLocations(params) {
  if (!params || typeof params !== 'object') {
    throw new SetupEngineError('Invalid setup location parameters', 'INVALID_ARGUMENT');
  }
  const {
    repoRoot,
    knownFolders,
    archiveRootChoice,
    customArchiveRoot,
    protectedRoots,
    envHints = {},
    platform = process.platform,
    fsOps = fs,
  } = params;

  if (!knownFolders || typeof knownFolders !== 'object') {
    throw new SetupEngineError('Missing knownFolders', 'INVALID_ARGUMENT');
  }
  const desktopDir = knownFolders.desktopDirectory;
  const localAppData = knownFolders.localApplicationData;
  if (!isAnyAbsolutePath(desktopDir) || !isAnyAbsolutePath(localAppData)) {
    throw new SetupEngineError('Known folder paths must be absolute', 'INVALID_PATH');
  }
  if (!isAnyAbsolutePath(repoRoot)) {
    throw new SetupEngineError('repoRoot must be absolute', 'INVALID_PATH');
  }

  const winMode = isWindowsStylePath(localAppData, platform) || isWindowsStylePath(desktopDir, platform);
  const pathMod = winMode ? path.win32 : path.posix;

  const desktopCandidate = pathMod.join(desktopDir, 'HH.AI_v2_對話紀錄');
  const localCandidate = pathMod.join(localAppData, 'HH.AI_v2', 'channel-gateway', 'archive');
  const attachmentTempRoot = pathMod.join(localAppData, 'HH.AI_v2', 'channel-gateway', 'attachments');
  const stateRoot = pathMod.join(localAppData, 'HH.AI_v2', 'channel-gateway', 'state');
  const logsRoot = pathMod.join(localAppData, 'HH.AI_v2', 'channel-gateway', 'logs');

  const archiveRootRedirected = detectSyncedPathSegment(desktopDir, envHints, platform) !== null;

  let archiveRoot;
  let effectiveChoice;
  if (archiveRootChoice === undefined || archiveRootChoice === null) {
    if (archiveRootRedirected) {
      throw new SetupEngineError(
        'Explicit archiveRootChoice required when Desktop is redirected/synced',
        'ARCHIVE_ROOT_CHOICE_REQUIRED'
      );
    }
    archiveRoot = desktopCandidate;
    effectiveChoice = 'desktop';
  } else if (archiveRootChoice === 'desktop') {
    archiveRoot = desktopCandidate;
    effectiveChoice = 'desktop';
  } else if (archiveRootChoice === 'local') {
    archiveRoot = localCandidate;
    effectiveChoice = 'local';
  } else if (archiveRootChoice === 'custom') {
    if (typeof customArchiveRoot !== 'string' || !customArchiveRoot.trim() || !isAnyAbsolutePath(customArchiveRoot.trim())) {
      throw new SetupEngineError('customArchiveRoot must be an absolute path', 'INVALID_PATH');
    }
    const checkedCustom = assertRepoExternalPath(customArchiveRoot.trim(), repoRoot, 'ARCHIVE_ROOT_IN_REPO', fsOps);
    if (detectSyncedPathSegment(checkedCustom, envHints, platform) !== null) {
      throw new SetupEngineError('customArchiveRoot must not reside in a synced folder', 'ARCHIVE_ROOT_SYNCED_FORBIDDEN');
    }
    archiveRoot = checkedCustom;
    effectiveChoice = 'custom';
  } else {
    throw new SetupEngineError('Invalid archiveRootChoice', 'INVALID_ARGUMENT');
  }

  // N3: Unconditionally enforce topic-manager.js::validatePathBudget on the final archiveRoot
  try {
    validatePathBudget(archiveRoot);
  } catch (err) {
    throw new SetupEngineError('Archive root exceeds path budget', normalizeSafeErrorCode(err));
  }

  try {
    assertSafeStateRootLocation(stateRoot);
  } catch {
    throw new SetupEngineError('stateRoot is not in a safe location', 'STATE_ROOT_UNSAFE');
  }
  if (detectSyncedPathSegment(stateRoot, envHints, platform) !== null) {
    throw new SetupEngineError('stateRoot must not reside in a synced folder', 'STATE_ROOT_UNSAFE');
  }

  for (const [key, val] of [
    ['archiveRoot', archiveRoot],
    ['attachmentTempRoot', attachmentTempRoot],
    ['stateRoot', stateRoot],
    ['logsRoot', logsRoot],
  ]) {
    if (key !== 'archiveRoot' || effectiveChoice !== 'custom') {
      assertRepoExternalPath(val, repoRoot, 'DATA_ROOT_IN_REPO', fsOps);
    }
  }

  const finalProtectedRoots = (Array.isArray(protectedRoots) && protectedRoots.length > 0)
    ? protectedRoots.slice()
    : [pathMod.resolve(repoRoot)];

  return {
    archiveRoot,
    attachmentTempRoot,
    stateRoot,
    logsRoot,
    protectedRoots: finalProtectedRoots,
    archiveRootRedirected,
    archiveRootChoice: effectiveChoice,
    archiveRootCandidateLocal: localCandidate,
    archiveRootPathBudgetOk: true,
  };
}

/**
 * Queries ONLY exact managed inventory references via access.isPresent.
 * Zero credential enumeration, zero reads, zero lengths/hashes/prefixes.
 *
 * @param {object} params
 * @returns {object}
 */
function inspectSetupStatus(params) {
  if (!params || typeof params !== 'object' || !params.access || typeof params.access.isPresent !== 'function') {
    throw new SetupEngineError('Invalid access adapter', 'INVALID_ARGUMENT');
  }
  const {
    access,
    config = null,
    accountIds = [],
    configPath = null,
    envHints = {},
    platform = process.platform,
  } = params;

  const hmacRef = { inventoryId: MANAGED_INVENTORY_ITEMS.GATEWAY_LOCAL_API_HMAC };
  resolveManagedTarget(hmacRef);
  let hmacPresent;
  try {
    hmacPresent = Boolean(access.isPresent(hmacRef));
  } catch (err) {
    throw new SetupEngineError('Failed to check HMAC presence', normalizeSafeErrorCode(err));
  }

  const seenIds = new Set();
  if (config && config.accounts && Array.isArray(config.accounts.telegram)) {
    for (const acc of config.accounts.telegram) {
      if (acc && typeof acc.id === 'string' && acc.id.trim()) {
        seenIds.add(acc.id.trim());
      }
    }
  }
  if (Array.isArray(accountIds)) {
    for (const id of accountIds) {
      if (typeof id === 'string' && id.trim()) {
        seenIds.add(id.trim());
      }
    }
  }

  const telegramAccounts = [];
  for (const accountId of Array.from(seenIds).sort()) {
    const ref = {
      inventoryId: MANAGED_INVENTORY_ITEMS.GATEWAY_TELEGRAM_BOT_TOKEN,
      accountId,
    };
    resolveManagedTarget(ref);
    let present;
    try {
      present = Boolean(access.isPresent(ref));
    } catch (err) {
      throw new SetupEngineError('Failed to check Telegram bot token presence', normalizeSafeErrorCode(err));
    }
    telegramAccounts.push({ accountId, present });
  }

  const out = {
    localApiHmac: { present: hmacPresent },
    telegramAccounts,
  };
  if (typeof configPath === 'string' && configPath.trim()) {
    out.configPath = redactUserPath(configPath.trim(), envHints, platform);
  }
  return out;
}

/**
 * Ensures local API HMAC exists without overwriting an existing secret.
 *
 * @param {object} access
 * @param {object} [options={}]
 * @returns {{ action: 'UNCHANGED'|'CREATED', present: true }}
 */
function ensureLocalApiHmac(access, options = {}) {
  if (!access || typeof access.isPresent !== 'function' || typeof access.createNew !== 'function') {
    throw new SetupEngineError('Invalid access adapter', 'INVALID_ARGUMENT');
  }
  const ref = { inventoryId: MANAGED_INVENTORY_ITEMS.GATEWAY_LOCAL_API_HMAC };
  resolveManagedTarget(ref);

  let exists;
  try {
    exists = Boolean(access.isPresent(ref));
  } catch (err) {
    throw new SetupEngineError('Failed to check HMAC presence', normalizeSafeErrorCode(err));
  }
  if (exists) {
    return { action: 'UNCHANGED', present: true };
  }

  const rng = options.randomBytes || crypto.randomBytes;
  const rawBytes = rng(32);
  let utf8HexBuf = null;
  let blob = null;
  try {
    if (!Buffer.isBuffer(rawBytes) || rawBytes.length !== 32) {
      throw new SetupEngineError('Invalid random HMAC material', 'SECRET_ENCODING_INVALID');
    }
    utf8HexBuf = Buffer.from(rawBytes.toString('hex'), 'utf8');
    blob = encodeSecretUtf8BufferToUtf16le(utf8HexBuf);
    try {
      access.createNew(ref, blob);
    } catch (err) {
      throw new SetupEngineError('Failed to create HMAC credential', normalizeSafeErrorCode(err));
    }
    return { action: 'CREATED', present: true };
  } finally {
    if (Buffer.isBuffer(rawBytes)) rawBytes.fill(0);
    if (utf8HexBuf) utf8HexBuf.fill(0);
    if (blob) blob.fill(0);
  }
}

/**
 * Explicitly rotates local API HMAC.
 * N1: Generates & encodes new HMAC BEFORE calling deleteExact; surfaces DELETED_NOT_RECREATED on createNew failure.
 *
 * @param {object} access
 * @param {object} [options={}]
 * @returns {{ action: 'ROTATED', present: true }}
 */
function rotateLocalApiHmac(access, options = {}) {
  if (!access || typeof access.deleteExact !== 'function' || typeof access.createNew !== 'function') {
    throw new SetupEngineError('Invalid access adapter', 'INVALID_ARGUMENT');
  }
  const ref = { inventoryId: MANAGED_INVENTORY_ITEMS.GATEWAY_LOCAL_API_HMAC };
  resolveManagedTarget(ref);

  const rng = options.randomBytes || crypto.randomBytes;
  let rawBytes = null;
  let utf8HexBuf = null;
  let blob = null;
  try {
    rawBytes = rng(32);
    if (!Buffer.isBuffer(rawBytes) || rawBytes.length !== 32) {
      throw new SetupEngineError('Invalid random HMAC material', 'SECRET_ENCODING_INVALID');
    }
    utf8HexBuf = Buffer.from(rawBytes.toString('hex'), 'utf8');
    blob = encodeSecretUtf8BufferToUtf16le(utf8HexBuf);

    try {
      access.deleteExact(ref);
    } catch (err) {
      throw new SetupEngineError('Failed to delete existing HMAC credential', normalizeSafeErrorCode(err));
    }

    try {
      access.createNew(ref, blob);
    } catch (err) {
      throw new SetupEngineError(
        'Credential deleted but recreate failed',
        normalizeSafeErrorCode(err),
        { state: 'DELETED_NOT_RECREATED' }
      );
    }
    return { action: 'ROTATED', present: true };
  } finally {
    if (Buffer.isBuffer(rawBytes)) rawBytes.fill(0);
    if (utf8HexBuf) utf8HexBuf.fill(0);
    if (blob) blob.fill(0);
  }
}

/**
 * Sets a Telegram bot token (never overwrites an existing target).
 *
 * @param {object} access
 * @param {string} accountId
 * @param {Buffer} secretBuf
 * @returns {{ action: 'CREATED', present: true, accountId: string }}
 */
function setTelegramBotToken(access, accountId, secretBuf) {
  if (!access || typeof access.isPresent !== 'function' || typeof access.createNew !== 'function') {
    throw new SetupEngineError('Invalid access adapter', 'INVALID_ARGUMENT');
  }
  const ref = {
    inventoryId: MANAGED_INVENTORY_ITEMS.GATEWAY_TELEGRAM_BOT_TOKEN,
    accountId,
  };
  try {
    resolveManagedTarget(ref);
  } catch (err) {
    throw new SetupEngineError('Invalid credential reference', normalizeSafeErrorCode(err));
  }

  let blob = null;
  try {
    blob = encodeSecretUtf8BufferToUtf16le(secretBuf);
    let exists;
    try {
      exists = Boolean(access.isPresent(ref));
    } catch (err) {
      throw new SetupEngineError('Failed to check Telegram bot token presence', normalizeSafeErrorCode(err));
    }
    if (exists) {
      throw new SetupEngineError('Credential already exists', 'CREDENTIAL_ALREADY_EXISTS');
    }
    try {
      access.createNew(ref, blob);
    } catch (err) {
      throw new SetupEngineError('Failed to create Telegram bot token', normalizeSafeErrorCode(err));
    }
    return { action: 'CREATED', present: true, accountId };
  } finally {
    if (blob) blob.fill(0);
  }
}

/**
 * Explicitly rotates a Telegram bot token.
 * N1: Validates ref and encodes secret BEFORE calling deleteExact; surfaces DELETED_NOT_RECREATED on createNew failure.
 *
 * @param {object} access
 * @param {string} accountId
 * @param {Buffer} secretBuf
 * @returns {{ action: 'ROTATED', present: true, accountId: string }}
 */
function rotateTelegramBotToken(access, accountId, secretBuf) {
  if (!access || typeof access.deleteExact !== 'function' || typeof access.createNew !== 'function') {
    throw new SetupEngineError('Invalid access adapter', 'INVALID_ARGUMENT');
  }
  const ref = {
    inventoryId: MANAGED_INVENTORY_ITEMS.GATEWAY_TELEGRAM_BOT_TOKEN,
    accountId,
  };
  try {
    resolveManagedTarget(ref);
  } catch (err) {
    throw new SetupEngineError('Invalid credential reference', normalizeSafeErrorCode(err));
  }

  let blob = null;
  try {
    blob = encodeSecretUtf8BufferToUtf16le(secretBuf);
    try {
      access.deleteExact(ref);
    } catch (err) {
      throw new SetupEngineError('Failed to delete existing Telegram bot token', normalizeSafeErrorCode(err));
    }
    try {
      access.createNew(ref, blob);
    } catch (err) {
      throw new SetupEngineError(
        'Credential deleted but recreate failed',
        normalizeSafeErrorCode(err),
        { state: 'DELETED_NOT_RECREATED' }
      );
    }
    return { action: 'ROTATED', present: true, accountId };
  } finally {
    if (blob) blob.fill(0);
  }
}

/**
 * Explicitly removes a Telegram bot token.
 *
 * @param {object} access
 * @param {string} accountId
 * @returns {{ action: 'DELETED'|'ABSENT', present: false, accountId: string }}
 */
function removeTelegramBotToken(access, accountId) {
  if (!access || typeof access.deleteExact !== 'function') {
    throw new SetupEngineError('Invalid access adapter', 'INVALID_ARGUMENT');
  }
  const ref = {
    inventoryId: MANAGED_INVENTORY_ITEMS.GATEWAY_TELEGRAM_BOT_TOKEN,
    accountId,
  };
  try {
    resolveManagedTarget(ref);
  } catch (err) {
    throw new SetupEngineError('Invalid credential reference', normalizeSafeErrorCode(err));
  }
  let deleted;
  try {
    deleted = Boolean(access.deleteExact(ref));
  } catch (err) {
    throw new SetupEngineError('Failed to delete Telegram bot token', normalizeSafeErrorCode(err));
  }
  return { action: deleted ? 'DELETED' : 'ABSENT', present: false, accountId };
}

/**
 * Builds or updates a schemaVersion 4 non-secret config while preserving existing accounts/backup.
 *
 * @param {object} params
 * @returns {object}
 */
function buildOrUpdateSetupConfig(params) {
  if (!params || typeof params !== 'object') {
    throw new SetupEngineError('Invalid config build parameters', 'INVALID_ARGUMENT');
  }
  const {
    existingConfig = null,
    locations,
    localPort,
    backup,
    accounts,
  } = params;

  if (!locations || typeof locations !== 'object') {
    throw new SetupEngineError('Missing locations', 'INVALID_ARGUMENT');
  }

  let baseConfig = null;
  if (existingConfig !== null && existingConfig !== undefined) {
    try {
      baseConfig = validateResolvedDataLocationConfig(existingConfig);
    } catch {
      throw new SetupEngineError('Existing config is invalid', 'INVALID_CONFIG');
    }
  }

  const mergedPort = localPort !== undefined
    ? localPort
    : (baseConfig ? baseConfig.gateway.localPort : CANONICAL_GATEWAY_PORT);

  const mergedBackup = backup !== undefined
    ? { ...backup }
    : (baseConfig ? { ...baseConfig.backup } : {
      maxTotalBytes: DEFAULT_MAX_TOTAL_BYTES,
      minKeepCount: DEFAULT_MIN_KEEP_COUNT,
    });

  let mergedTelegramAccounts;
  if (accounts !== undefined) {
    if (!accounts || typeof accounts !== 'object' || Array.isArray(accounts)) {
      throw new SetupEngineError('Invalid accounts block', 'INVALID_CONFIG');
    }
    const keys = Object.keys(accounts);
    if (keys.some((k) => k !== 'telegram')) {
      throw new SetupEngineError('Unknown accounts channel', 'INVALID_CONFIG');
    }
    if (!Array.isArray(accounts.telegram)) {
      throw new SetupEngineError('accounts.telegram must be an array', 'INVALID_CONFIG');
    }
    try {
      mergedTelegramAccounts = accounts.telegram.map((acc) => {
        const cleaned = AccountRegistry.validateMetadata(acc);
        const entry = {
          id: cleaned.id,
          label: cleaned.label,
          enabled: cleaned.enabled,
        };
        if (cleaned.description !== undefined) {
          entry.description = cleaned.description;
        }
        return entry;
      });
    } catch {
      throw new SetupEngineError('Invalid Telegram account metadata', 'INVALID_CONFIG');
    }
  } else if (baseConfig) {
    mergedTelegramAccounts = baseConfig.accounts.telegram.map((acc) => ({ ...acc }));
  } else {
    mergedTelegramAccounts = [];
  }

  const candidate = {
    schemaVersion: CURRENT_SCHEMA_VERSION,
    dataLocations: {
      archiveRoot: locations.archiveRoot,
      attachmentTempRoot: locations.attachmentTempRoot,
      stateRoot: locations.stateRoot,
      logsRoot: locations.logsRoot,
      protectedRoots: Array.isArray(locations.protectedRoots)
        ? locations.protectedRoots.slice()
        : (baseConfig ? baseConfig.dataLocations.protectedRoots.slice() : []),
    },
    gateway: {
      localPort: mergedPort,
    },
    backup: mergedBackup,
    accounts: {
      telegram: mergedTelegramAccounts,
    },
  };

  let validated;
  try {
    validated = validateResolvedDataLocationConfig(candidate);
    assertSafeStateRootLocation(validated.dataLocations.stateRoot);
  } catch {
    throw new SetupEngineError('Configuration validation failed', 'INVALID_CONFIG');
  }
  return validated;
}

function defaultSleepSync(ms) {
  const sab = new SharedArrayBuffer(4);
  const ia = new Int32Array(sab);
  Atomics.wait(ia, 0, 0, Math.max(0, ms));
}

/**
 * Writes contentBuf atomically using flag 'wx', fsync, bounded Windows rename retry (<=1000ms),
 * and single temp-file cleanup on failure (N2).
 *
 * @param {string} targetPath
 * @param {Buffer} contentBuf
 * @param {object} [options={}]
 * @returns {string}
 */
function writeFileAtomic(targetPath, contentBuf, options = {}) {
  const fsOps = options.fsOps || fs;
  const sleepSync = options.sleepSync || defaultSleepSync;
  const clock = options.clock || Date.now;
  const errorCode = (typeof options.errorCode === 'string' && SAFE_ERROR_CODE_RE.test(options.errorCode))
    ? options.errorCode
    : 'CONFIG_WRITE_FAILED';

  if (typeof targetPath !== 'string' || !targetPath.trim() || !Buffer.isBuffer(contentBuf)) {
    throw new SetupEngineError('Invalid atomic write arguments', errorCode);
  }

  const winMode = isWindowsStylePath(targetPath);
  const pathMod = winMode ? path.win32 : path;
  const dir = pathMod.dirname(targetPath);
  const base = pathMod.basename(targetPath);
  const nonce = crypto.randomBytes(6).toString('hex');
  const tmpPath = pathMod.join(dir, `.${base}.${nonce}.tmp`);

  let fd = null;
  let tmpCreated = false;
  let tmpUnlinked = false;
  const unlinkTmpOnce = () => {
    if (!tmpCreated || tmpUnlinked) {
      return;
    }
    tmpUnlinked = true;
    try {
      fsOps.unlinkSync(tmpPath);
    } catch {
      // Preserve primary write failure code; never echo raw fs message.
    }
  };

  try {
    fd = fsOps.openSync(tmpPath, 'wx', 0o600);
    tmpCreated = true;

    let offset = 0;
    while (offset < contentBuf.length) {
      const written = fsOps.writeSync(fd, contentBuf, offset, contentBuf.length - offset);
      if (typeof written !== 'number' || written <= 0) {
        throw new Error('short_write');
      }
      offset += written;
    }
    fsOps.fsyncSync(fd);
    fsOps.closeSync(fd);
    fd = null;

    const startMs = clock();
    let attempt = 0;
    for (;;) {
      try {
        fsOps.renameSync(tmpPath, targetPath);
        tmpCreated = false;
        break;
      } catch (err) {
        const code = err && err.code;
        const elapsed = clock() - startMs;
        const remaining = MAX_RENAME_RETRY_WINDOW_MS - elapsed;
        if (!RETRYABLE_RENAME_CODES.has(code) || remaining <= 0 || attempt >= RENAME_BACKOFF_MS.length) {
          throw err;
        }
        const delayMs = Math.min(RENAME_BACKOFF_MS[attempt], remaining);
        attempt += 1;
        sleepSync(delayMs);
      }
    }
    return targetPath;
  } catch {
    if (fd !== null) {
      try {
        fsOps.closeSync(fd);
      } catch {
        // Ignore close error on failure path.
      }
      fd = null;
    }
    unlinkTmpOnce();
    throw new SetupEngineError('Atomic file write failed', errorCode);
  }
}

/**
 * Validates config + all roots BEFORE creating any directory, then writes config atomically (N2).
 *
 * @param {object} params
 * @returns {{ configPath: string, createdDirs: string[] }}
 */
function writeSetupConfigAtomic(params) {
  if (!params || typeof params !== 'object') {
    throw new SetupEngineError('Invalid writeSetupConfigAtomic arguments', 'INVALID_ARGUMENT');
  }
  const {
    configPath,
    repoRoot,
    config,
    createDataRoots = true,
    fsOps = fs,
    sleepSync,
    clock,
    envHints = {},
    platform = process.platform,
  } = params;

  const checkedConfigPath = assertRepoExternalPath(configPath, repoRoot, 'CONFIG_PATH_IN_REPO', fsOps);

  let validated;
  try {
    validated = validateResolvedDataLocationConfig(config);
    assertSafeStateRootLocation(validated.dataLocations.stateRoot);
  } catch {
    throw new SetupEngineError('Configuration validation failed', 'INVALID_CONFIG');
  }
  if (detectSyncedPathSegment(validated.dataLocations.stateRoot, envHints, platform) !== null) {
    throw new SetupEngineError('stateRoot must not reside in a synced folder', 'STATE_ROOT_UNSAFE');
  }

  // N3: validatePathBudget unconditionally on final archiveRoot before any mkdir/write
  try {
    validatePathBudget(validated.dataLocations.archiveRoot);
  } catch (err) {
    throw new SetupEngineError('Archive root exceeds path budget', normalizeSafeErrorCode(err));
  }

  for (const field of REQUIRED_DATA_ROOT_KEYS) {
    assertRepoExternalPath(validated.dataLocations[field], repoRoot, 'DATA_ROOT_IN_REPO', fsOps);
  }

  const winMode = isWindowsStylePath(checkedConfigPath, platform);
  const pathMod = winMode ? path.win32 : path;
  const createdDirs = [];
  if (createDataRoots) {
    for (const field of REQUIRED_DATA_ROOT_KEYS) {
      const dir = validated.dataLocations[field];
      fsOps.mkdirSync(dir, { recursive: true });
      createdDirs.push(dir);
    }
    const cfgDir = pathMod.dirname(checkedConfigPath);
    fsOps.mkdirSync(cfgDir, { recursive: true });
    createdDirs.push(cfgDir);
  }

  const payload = Buffer.from(JSON.stringify(validated, null, 2) + '\n', 'utf8');
  writeFileAtomic(checkedConfigPath, payload, {
    fsOps,
    sleepSync,
    clock,
    errorCode: 'CONFIG_WRITE_FAILED',
  });

  return {
    configPath: redactUserPath(checkedConfigPath, envHints, platform),
    createdDirs: createdDirs.map((d) => redactUserPath(d, envHints, platform)),
  };
}

function assertSafeAsciiLauncherPath(rawPath) {
  if (typeof rawPath !== 'string' || !rawPath.trim()) {
    throw new SetupEngineError('Launcher path must be a non-empty string', 'INVALID_PATH');
  }
  for (let i = 0; i < rawPath.length; i++) {
    const code = rawPath.charCodeAt(i);
    if (code > 0x7E) {
      throw new SetupEngineError('Launcher path must be printable ASCII', 'LAUNCHER_PATH_NON_ASCII');
    }
    if (code < 0x20 || code === 0x7F) {
      throw new SetupEngineError('Launcher path contains control characters', 'LAUNCHER_PATH_UNSAFE');
    }
  }
  if (LAUNCHER_UNSAFE_RE.test(rawPath)) {
    throw new SetupEngineError('Launcher path contains unsafe shell characters', 'LAUNCHER_PATH_UNSAFE');
  }
}

/**
 * Builds a CRLF-terminated pure-ASCII Windows .cmd manual Gateway launcher (N5).
 * Zero login auto-start.
 *
 * @param {object} params
 * @returns {string}
 */
function buildManualGatewayLauncher(params) {
  if (!params || typeof params !== 'object') {
    throw new SetupEngineError('Invalid launcher arguments', 'INVALID_ARGUMENT');
  }
  const { repoRoot, configPath, launcherPath, fsOps = fs } = params;

  assertSafeAsciiLauncherPath(repoRoot);
  assertSafeAsciiLauncherPath(configPath);
  if (launcherPath !== undefined && launcherPath !== null) {
    assertSafeAsciiLauncherPath(launcherPath);
  }

  const checkedConfigPath = assertRepoExternalPath(configPath, repoRoot, 'CONFIG_PATH_IN_REPO', fsOps);
  if (launcherPath !== undefined && launcherPath !== null) {
    assertRepoExternalPath(launcherPath, repoRoot, 'LAUNCHER_PATH_IN_REPO', fsOps);
  }

  const winMode = isWindowsStylePath(repoRoot);
  const pathMod = winMode ? path.win32 : path.posix;
  const gatewayEntry = pathMod.join(repoRoot, 'runtime', 'channel-gateway', 'bin', 'gateway.js');
  assertSafeAsciiLauncherPath(gatewayEntry);

  const lines = [
    '@echo off',
    'setlocal',
    `node "${gatewayEntry}" --config "${checkedConfigPath}"`,
  ];
  const content = lines.join('\r\n') + '\r\n';
  for (let i = 0; i < content.length; i++) {
    const code = content.charCodeAt(i);
    const isCrlf = code === 0x0D || code === 0x0A;
    if (!isCrlf && (code < 0x20 || code > 0x7E)) {
      throw new SetupEngineError('Launcher output must be printable ASCII with CRLF', 'LAUNCHER_PATH_NON_ASCII');
    }
  }
  return content;
}

/**
 * Writes the manual .cmd launcher atomically (reusing N2 atomic write & cleanup).
 *
 * @param {object} params
 * @returns {{ launcherPath: string }}
 */
function writeManualGatewayLauncher(params) {
  if (!params || typeof params !== 'object') {
    throw new SetupEngineError('Invalid launcher arguments', 'INVALID_ARGUMENT');
  }
  const {
    repoRoot,
    configPath,
    launcherPath,
    fsOps = fs,
    sleepSync,
    clock,
    envHints = {},
    platform = process.platform,
  } = params;

  const content = buildManualGatewayLauncher({ repoRoot, configPath, launcherPath, fsOps });
  const checkedLauncherPath = assertRepoExternalPath(launcherPath, repoRoot, 'LAUNCHER_PATH_IN_REPO', fsOps);
  const contentBuf = Buffer.from(content, 'ascii');
  writeFileAtomic(checkedLauncherPath, contentBuf, {
    fsOps,
    sleepSync,
    clock,
    errorCode: 'LAUNCHER_WRITE_FAILED',
  });
  return {
    launcherPath: redactUserPath(checkedLauncherPath, envHints, platform),
  };
}

/**
 * Opt-in current clipboard clearer. Never touches clipboard unless clearClipboard === true.
 * Always returns historyCleared: false with manual Win+V check reminder.
 *
 * @param {object} [params={}]
 * @returns {{ cleared: boolean, historyCleared: false, reminderCode: string }}
 */
function clearCurrentClipboardIfConsented(params = {}) {
  const clearClipboard = params && params.clearClipboard === true;
  const clearClipboardFn = params ? params.clearClipboardFn : undefined;
  let cleared = false;
  if (clearClipboard && typeof clearClipboardFn === 'function') {
    const res = clearClipboardFn();
    cleared = res !== false;
  }
  return {
    cleared,
    historyCleared: false,
    reminderCode: CLIPBOARD_HISTORY_REMINDER_CODE,
  };
}

module.exports = {
  SAFE_ERROR_CODE_RE,
  SYNCED_FOLDER_SEGMENTS,
  MAX_RENAME_RETRY_WINDOW_MS,
  CLIPBOARD_HISTORY_REMINDER_CODE,
  SetupEngineError,
  normalizeSafeErrorCode,
  encodeSecretUtf8BufferToUtf16le,
  detectSyncedPathSegment,
  redactUserPath,
  assertRepoExternalPath,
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
};

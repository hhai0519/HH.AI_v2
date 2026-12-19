/**
 * runtime/channel-gateway/core/local-api-dispatcher.js
 *
 * TG-MVP-11: Request Schema Validation, Endpoint Dispatcher & Synchronous Poll Critical Section.
 */

'use strict';

const {
  POLL_LIMIT_MIN,
  POLL_LIMIT_MAX,
  REPLY_TEXT_MAX_UTF16,
} = require('./local-api-codec');
const { computeCanonicalPayloadHash } = require('./outbox-delivery-policy');
const {
  normalizeTopicName,
  cleanDisplayName,
  formatAccountDirName,
  formatTopicDirName,
} = require('./topic-manager');

const ALLOWED_REPLY_REASONS = new Set([
  'NOT_CURRENT_HOLDER',
  'STALE_FENCING_TOKEN',
  'ACCOUNT_MISMATCH',
  'MESSAGE_NOT_FOUND',
  'MESSAGE_NOT_CLAIMED',
  'CLAIM_MISMATCH',
  'TOPIC_NOT_FOUND',
]);

/**
 * Checks if value is a plain JSON object (not Array, not null).
 */
function isJsonObject(val) {
  return typeof val === 'object' && val !== null && !Array.isArray(val);
}

/**
 * Checks if value is a non-empty string.
 */
function isNonEmptyString(val) {
  return typeof val === 'string' && val.trim().length > 0;
}

/**
 * Checks if value is a non-negative safe integer.
 */
function isNonNegativeSafeInteger(val) {
  return typeof val === 'number' && Number.isSafeInteger(val) && val >= 0;
}

/**
 * Checks if value is an integer within [min, max].
 */
function isBoundedInteger(val, min, max) {
  return typeof val === 'number' && Number.isSafeInteger(val) && val >= min && val <= max;
}

/**
 * Checks if value is a positive safe integer (> 0).
 */
function isPositiveSafeInteger(val) {
  return typeof val === 'number' && Number.isSafeInteger(val) && val > 0;
}

const SAFE_ERROR_CODE_RE = /^[A-Z][A-Z0-9_]{0,63}$/;

function normalizeDiagnosticErrorCode(raw) {
  if (typeof raw === 'string' && SAFE_ERROR_CODE_RE.test(raw)) {
    return raw;
  }
  return 'UNKNOWN_ERROR';
}

function normalizeOptionalDiagnosticCode(raw) {
  if (raw === null || raw === undefined) {
    return null;
  }
  return normalizeDiagnosticErrorCode(raw);
}

function normalizeOptionalNonNegInt(raw) {
  return typeof raw === 'number' && Number.isSafeInteger(raw) && raw >= 0 ? raw : null;
}

const UNAVAILABLE_DIAGNOSTIC = Object.freeze({
  available: false,
  reason_code: 'UNAVAILABLE',
});

class LocalApiDispatcher {
  /**
   * @param {object} dependencies
   * @param {object} dependencies.repository SqliteStateRepository instance
   * @param {() => number} [dependencies.nowSec] Optional clock for timestamps
   */
  constructor(dependencies) {
    if (!dependencies || !dependencies.repository) {
      throw new Error('LocalApiDispatcher requires a repository dependency');
    }
    this.repository = dependencies.repository;
    this.accountRegistry = dependencies.accountRegistry || null;
    this.nowSec = dependencies.nowSec || (() => Math.floor(Date.now() / 1000));
    this.getOutboxWorkerStats =
      typeof dependencies.getOutboxWorkerStats === 'function' ? dependencies.getOutboxWorkerStats : null;
    this.getTelegramPollDiagnostics =
      typeof dependencies.getTelegramPollDiagnostics === 'function'
        ? dependencies.getTelegramPollDiagnostics
        : null;
  }

  /**
   * Dispatches an authenticated business request to the appropriate handler.
   *
   * @param {string} path Endpoint path (e.g. '/v1/status')
   * @param {object} body Parsed JSON body
   * @returns {{ status: number, body: object }} Response status and body
   */
  dispatch(path, body) {
    try {
      if (!isJsonObject(body)) {
        return { status: 400, body: { ok: false, code: 'INVALID_REQUEST' } };
      }

      switch (path) {
        case '/v1/status':
          return this._handleStatus(body);
        case '/v1/takeover':
          return this._handleTakeover(body);
        case '/v1/poll':
          return this._handlePoll(body);
        case '/v1/heartbeat':
          return this._handleHeartbeat(body);
        case '/v1/reply':
          return this._handleReply(body);
        case '/v1/topics/list':
          return this._handleTopicsList(body);
        case '/v1/topics/create':
          return this._handleTopicsCreate(body);
        default:
          return { status: 400, body: { ok: false, code: 'INVALID_REQUEST' } };
      }
    } catch {
      // Repository validator/business method exceptions that THROW are treated as unexpected internal failures:
      // HTTP 500 INTERNAL_ERROR with zero detail/stack leakage
      return { status: 500, body: { ok: false, code: 'INTERNAL_ERROR' } };
    }
  }

  /**
   * POST /v1/status
   * Body: { "channel_id": string }
   */
  _handleStatus(body) {
    const keys = Object.keys(body);
    if (keys.length !== 1 || !isNonEmptyString(body.channel_id)) {
      return { status: 400, body: { ok: false, code: 'INVALID_REQUEST' } };
    }

    const state = this.repository.getChannelState(body.channel_id);
    if (state === null) {
      return { status: 404, body: { ok: false, code: 'CHANNEL_NOT_FOUND' } };
    }

    const uncertain = this.repository.getUncertainSummaries(50);
    const failedTerminal = typeof this.repository.getFailedTerminalSummaries === 'function'
      ? this.repository.getFailedTerminalSummaries(50)
      : { count: 0, summaries: [] };
    const archiveFailed = typeof this.repository.getFailedArchiveSummaries === 'function'
      ? this.repository.getFailedArchiveSummaries(50)
      : { count: 0, summaries: [] };

    return {
      status: 200,
      body: {
        ok: true,
        code: 'OK',
        channel_id: state.channelId,
        current_holder: state.currentHolder,
        fencing_token: state.fencingToken,
        last_heartbeat_at: state.lastHeartbeatAt,
        queued_count: state.backlogCount,
        uncertain_count: uncertain.count,
        uncertain_commands: uncertain.summaries.map((s) => ({
          command_id: s.command_id,
          platform: s.platform,
          account_id: s.account_id,
          recipient: s.recipient,
          created_at: s.created_at,
        })),
        failed_terminal_count: failedTerminal.count,
        failed_terminal_commands: failedTerminal.summaries.map((s) => ({
          command_id: s.command_id,
          platform: s.platform,
          account_id: s.account_id,
          recipient: s.recipient,
          created_at: s.created_at,
          updated_at: s.updated_at,
          terminal_reason_code: s.terminal_reason_code,
        })),
        archive_failed_count: archiveFailed.count,
        archive_failed_records: archiveFailed.summaries.map((s) => ({
          archive_id: s.archive_id,
          account_id: s.account_id,
          topic_id: s.topic_id,
          entry_sequence: s.entry_sequence,
          record_kind: s.record_kind,
          failed_reason_code: s.failed_reason_code,
          created_at: s.created_at,
          updated_at: s.updated_at,
        })),
        outbox_worker: this._readOutboxWorkerDiagnostics(),
        telegram_poll: this._readTelegramPollDiagnostics(),
      },
    };
  }

  _readOutboxWorkerDiagnostics() {
    if (!this.getOutboxWorkerStats) {
      return { ...UNAVAILABLE_DIAGNOSTIC };
    }
    let raw;
    try {
      raw = this.getOutboxWorkerStats();
    } catch {
      return { ...UNAVAILABLE_DIAGNOSTIC };
    }
    if (!isJsonObject(raw)) {
      return { ...UNAVAILABLE_DIAGNOSTIC };
    }
    return {
      available: true,
      running: Boolean(raw.running),
      has_delivery_executor: Boolean(raw.has_delivery_executor),
      consecutive_failures: normalizeOptionalNonNegInt(raw.consecutive_failures) ?? 0,
      last_failure_code: normalizeOptionalDiagnosticCode(raw.last_failure_code),
      last_failure_at: normalizeOptionalNonNegInt(raw.last_failure_at),
      last_accepted_at: normalizeOptionalNonNegInt(raw.last_accepted_at),
    };
  }

  _readTelegramPollDiagnostics() {
    if (!this.getTelegramPollDiagnostics) {
      return { ...UNAVAILABLE_DIAGNOSTIC };
    }
    let raw;
    try {
      raw = this.getTelegramPollDiagnostics();
    } catch {
      return { ...UNAVAILABLE_DIAGNOSTIC };
    }
    if (!isJsonObject(raw)) {
      return { ...UNAVAILABLE_DIAGNOSTIC };
    }
    return {
      available: true,
      running: Boolean(raw.running),
      backoff_index: normalizeOptionalNonNegInt(raw.backoff_index) ?? 0,
      terminal_reason: normalizeOptionalDiagnosticCode(raw.terminal_reason),
      consecutive_errors: normalizeOptionalNonNegInt(raw.consecutive_errors) ?? 0,
      last_error_code: normalizeOptionalDiagnosticCode(raw.last_error_code),
      last_error_at: normalizeOptionalNonNegInt(raw.last_error_at),
      last_success_poll_at: normalizeOptionalNonNegInt(raw.last_success_poll_at),
    };
  }

  /**
   * POST /v1/takeover
   * Body: { "channel_id": string, "holder_id": string }
   * Only this endpoint may call takeoverChannel().
   */
  _handleTakeover(body) {
    const keys = Object.keys(body);
    if (
      keys.length !== 2 ||
      !isNonEmptyString(body.channel_id) ||
      !isNonEmptyString(body.holder_id)
    ) {
      return { status: 400, body: { ok: false, code: 'INVALID_REQUEST' } };
    }

    const res = this.repository.takeoverChannel(body.channel_id, body.holder_id, {
      timestamp: this.nowSec(),
    });

    const discardedIds = Array.isArray(res.discardedMessages)
      ? res.discardedMessages.map((m) => m.messageId)
      : [];

    const uncertain = this.repository.getUncertainSummaries(50);
    const failedTerminal = typeof this.repository.getFailedTerminalSummaries === 'function'
      ? this.repository.getFailedTerminalSummaries(50)
      : { count: 0, summaries: [] };

    return {
      status: 200,
      body: {
        ok: true,
        code: 'OK',
        fencing_token: res.fencingToken,
        previous_holder: res.previousHolder,
        discarded_message_ids: discardedIds,
        uncertain_count: uncertain.count,
        uncertain_commands: uncertain.summaries.map((s) => ({
          command_id: s.command_id,
          platform: s.platform,
          account_id: s.account_id,
          recipient: s.recipient,
          created_at: s.created_at,
        })),
        failed_terminal_count: failedTerminal.count,
        failed_terminal_commands: failedTerminal.summaries.map((s) => ({
          command_id: s.command_id,
          platform: s.platform,
          account_id: s.account_id,
          recipient: s.recipient,
          created_at: s.created_at,
          updated_at: s.updated_at,
          terminal_reason_code: s.terminal_reason_code,
        })),
      },
    };
  }

  /**
   * POST /v1/poll
   * Body: {
   *   "channel_id": string,
   *   "holder_id": string,
   *   "fencing_token": non-negative safe integer,
   *   "limit": integer (1..50)
   * }
   *
   * Exact Synchronous Poll Critical Section (Section 10):
   * MUST execute in ONE synchronous, non-yielding JavaScript section.
   * NO await between repository calls.
   */
  _handlePoll(body) {
    const keys = Object.keys(body);
    if (
      keys.length !== 4 ||
      !isNonEmptyString(body.channel_id) ||
      !isNonEmptyString(body.holder_id) ||
      !isNonNegativeSafeInteger(body.fencing_token) ||
      !isBoundedInteger(body.limit, POLL_LIMIT_MIN, POLL_LIMIT_MAX)
    ) {
      return { status: 400, body: { ok: false, code: 'INVALID_REQUEST' } };
    }

    const channelId = body.channel_id;
    const holderId = body.holder_id;
    const fencingToken = body.fencing_token;
    const requestLimit = body.limit;

    // Synchronous critical section
    const existing = this.repository.getClaimedMessages(channelId, holderId, fencingToken);
    const n = existing.length;
    const remainingCapacity = 50 - n;
    const claimLimit = Math.min(requestLimit, remainingCapacity);

    if (claimLimit > 0) {
      const claimResult = this.repository.claimMessages(channelId, holderId, fencingToken, claimLimit);
      if (!claimResult.success) {
        if (claimResult.reason === 'TAKEN_OVER') {
          return { status: 409, body: { ok: false, code: 'TAKEN_OVER' } };
        }
        if (claimResult.reason === 'NOT_CURRENT_HOLDER') {
          return { status: 409, body: { ok: false, code: 'NOT_CURRENT_HOLDER' } };
        }
        if (claimResult.reason === 'STALE_FENCING_TOKEN') {
          return { status: 409, body: { ok: false, code: 'STALE_FENCING_TOKEN' } };
        }
      }
    }

    const finalClaimed = this.repository.getClaimedMessages(channelId, holderId, fencingToken);

    return {
      status: 200,
      body: {
        ok: true,
        code: 'OK',
        messages: finalClaimed.map((m) => ({
          sequence: m.sequence,
          channel_id: m.channel_id,
          message_id: m.message_id,
          account_id: m.account_id,
          status: 'claimed',
          claimed_by: m.claimed_by,
          claimed_at_token: m.claimed_at_token,
          content: m.content,
        })),
      },
    };
  }

  /**
   * POST /v1/heartbeat
   * Body: {
   *   "channel_id": string,
   *   "holder_id": string,
   *   "fencing_token": non-negative safe integer
   * }
   */
  _handleHeartbeat(body) {
    const keys = Object.keys(body);
    if (
      keys.length !== 3 ||
      !isNonEmptyString(body.channel_id) ||
      !isNonEmptyString(body.holder_id) ||
      !isNonNegativeSafeInteger(body.fencing_token)
    ) {
      return { status: 400, body: { ok: false, code: 'INVALID_REQUEST' } };
    }

    const res = this.repository.heartbeatChannel(
      body.channel_id,
      body.holder_id,
      body.fencing_token,
      { timestamp: this.nowSec() }
    );

    if (res.success) {
      return { status: 200, body: { ok: true, code: 'OK' } };
    }

    if (res.reason === 'TAKEN_OVER') {
      return { status: 409, body: { ok: false, code: 'TAKEN_OVER' } };
    }

    if (res.reason === 'HOLDER_MISMATCH') {
      return { status: 409, body: { ok: false, code: 'HOLDER_MISMATCH' } };
    }

    if (res.reason === 'STALE_FENCING_TOKEN') {
      return { status: 409, body: { ok: false, code: 'STALE_FENCING_TOKEN' } };
    }

    return { status: 500, body: { ok: false, code: 'INTERNAL_ERROR' } };
  }

  /**
   * POST /v1/reply
   * Body: {
   *   "client_request_id": string,
   *   "channel_id": string,
   *   "holder_id": string,
   *   "fencing_token": non-negative safe integer,
   *   "message_id": string,
   *   "replying_account_id": string,
   *   "text": string,
   *   "topic_id": positive safe integer
   * }
   */
  _handleReply(body) {
    const keys = Object.keys(body);
    if (
      keys.length !== 8 ||
      !isNonEmptyString(body.client_request_id) ||
      !isNonEmptyString(body.channel_id) ||
      !isNonEmptyString(body.holder_id) ||
      !isNonNegativeSafeInteger(body.fencing_token) ||
      !isNonEmptyString(body.message_id) ||
      !isNonEmptyString(body.replying_account_id) ||
      !isNonEmptyString(body.text) ||
      body.text.length > REPLY_TEXT_MAX_UTF16 ||
      !isPositiveSafeInteger(body.topic_id)
    ) {
      return { status: 400, body: { ok: false, code: 'INVALID_REQUEST' } };
    }

    // Platform / recipient authority (ADR-0025 Section 12)
    if (!this.accountRegistry || typeof this.accountRegistry.get !== 'function') {
      return { status: 501, body: { ok: false, code: 'OUTBOUND_TARGET_NOT_READY' } };
    }
    const account = this.accountRegistry.get(body.replying_account_id);
    if (!account || account.channel !== 'telegram') {
      return { status: 501, body: { ok: false, code: 'OUTBOUND_TARGET_NOT_READY' } };
    }

    const tgMatch = /^tg:(-?\d+):(\d+)$/.exec(body.message_id);
    if (!tgMatch) {
      return { status: 501, body: { ok: false, code: 'OUTBOUND_TARGET_NOT_READY' } };
    }

    const recipient = tgMatch[1];
    const endpointOperation = 'sendMessage';
    const logicalReplyTarget = body.message_id;
    const messageType = 'text';

    const payloadHash = computeCanonicalPayloadHash({
      protocol_version: 'v1',
      platform: 'telegram',
      account_id: body.replying_account_id,
      endpoint_operation: endpointOperation,
      recipient,
      logical_reply_target: logicalReplyTarget,
      message_type: messageType,
      body: body.text,
    });

    const enqueueRes = this.repository.enqueueAuthorizedReply({
      clientRequestId: body.client_request_id,
      channelId: body.channel_id,
      holderId: body.holder_id,
      fencingToken: body.fencing_token,
      messageId: body.message_id,
      replyingAccountId: body.replying_account_id,
      text: body.text,
      topicId: body.topic_id,
      platform: 'telegram',
      endpointOperation,
      recipient,
      logicalReplyTarget,
      messageType,
      payloadHash,
      nowSec: this.nowSec(),
    });

    if (!enqueueRes.success) {
      if (enqueueRes.reason === 'IDEMPOTENCY_CONFLICT') {
        return {
          status: 409,
          body: {
            ok: false,
            code: 'IDEMPOTENCY_CONFLICT',
          },
        };
      }
      if (ALLOWED_REPLY_REASONS.has(enqueueRes.reason)) {
        return {
          status: 403,
          body: {
            ok: false,
            code: 'REPLY_NOT_AUTHORIZED',
            reason: enqueueRes.reason,
          },
        };
      }
      return { status: 500, body: { ok: false, code: 'INTERNAL_ERROR' } };
    }

    return {
      status: 200,
      body: {
        ok: true,
        code: 'OK',
        command_id: enqueueRes.commandId,
        outbox_status: enqueueRes.outboxStatus,
        idempotent_replay: enqueueRes.idempotentReplay,
      },
    };
  }

  /**
   * POST /v1/topics/list
   * Body: {
   *   "account_id": string,
   *   "after_topic_sequence"?: non-negative safe integer,
   *   "limit"?: integer (1..100)
   * }
   */
  _handleTopicsList(body) {
    const keys = Object.keys(body);
    if (
      keys.length < 1 ||
      keys.length > 3 ||
      !isNonEmptyString(body.account_id) ||
      (body.after_topic_sequence !== undefined && !isNonNegativeSafeInteger(body.after_topic_sequence)) ||
      (body.limit !== undefined && !isBoundedInteger(body.limit, 1, 100)) ||
      keys.some((k) => k !== 'account_id' && k !== 'after_topic_sequence' && k !== 'limit')
    ) {
      return { status: 400, body: { ok: false, code: 'INVALID_REQUEST' } };
    }

    if (!this.accountRegistry || typeof this.accountRegistry.get !== 'function') {
      return { status: 400, body: { ok: false, code: 'INVALID_REQUEST' } };
    }
    const account = this.accountRegistry.get(body.account_id);
    if (!account || account.channel !== 'telegram') {
      return { status: 400, body: { ok: false, code: 'INVALID_REQUEST' } };
    }

    const afterTopicSequence = body.after_topic_sequence !== undefined ? body.after_topic_sequence : 0;
    const limit = body.limit !== undefined ? body.limit : 50;

    const result = this.repository.getArchiveTopics({
      accountId: body.account_id,
      afterTopicSequence,
      limit,
    });

    return {
      status: 200,
      body: {
        ok: true,
        code: 'OK',
        topics: result.topics,
        next_after_topic_sequence: result.next_after_topic_sequence,
      },
    };
  }

  /**
   * POST /v1/topics/create
   * Body: {
   *   "account_id": string,
   *   "name": string,
   *   "confirmed": true
   * }
   */
  _handleTopicsCreate(body) {
    const keys = Object.keys(body);
    if (
      keys.length !== 3 ||
      !isNonEmptyString(body.account_id) ||
      !isNonEmptyString(body.name) ||
      body.confirmed !== true
    ) {
      return { status: 400, body: { ok: false, code: 'INVALID_REQUEST' } };
    }

    if (!this.accountRegistry || typeof this.accountRegistry.get !== 'function') {
      return { status: 400, body: { ok: false, code: 'INVALID_REQUEST' } };
    }
    const account = this.accountRegistry.get(body.account_id);
    if (!account || account.channel !== 'telegram') {
      return { status: 400, body: { ok: false, code: 'INVALID_REQUEST' } };
    }

    let normalized;
    let displayName;
    try {
      normalized = normalizeTopicName(body.name);
      displayName = cleanDisplayName(body.name);
    } catch {
      return { status: 400, body: { ok: false, code: 'INVALID_REQUEST' } };
    }

    if (!normalized || normalized.length === 0) {
      return { status: 400, body: { ok: false, code: 'INVALID_REQUEST' } };
    }

    const accountDirName = formatAccountDirName(account.label, body.account_id);

    const res = this.repository.createArchiveTopic({
      accountId: body.account_id,
      displayName,
      normalizedName: normalized,
      accountDirName,
      nowSec: this.nowSec(),
    });

    return {
      status: 200,
      body: {
        ok: true,
        code: 'OK',
        created: res.created,
        topic_id: res.topic_id,
        topic_sequence: res.topic_sequence,
        display_name: res.display_name,
      },
    };
  }
}

module.exports = {
  LocalApiDispatcher,
};

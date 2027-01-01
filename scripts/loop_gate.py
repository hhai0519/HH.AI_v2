"""Read-only LOOP GO/STOP decision gate for HH.AI_v2 (5.4.9b b1).

Pure Python 3.14 stdlib evaluator implementing ADR-0022 (2026-12-29 supplement)
rules 1-10, TD-230 (1)/(2)/(4)/(5), and M4-M8 hardening from M-261229-1136-SO-1.

CLI usage:
    python scripts/loop_gate.py evaluate \
        --config <config.json> \
        --state <state.json> \
        --quota <quota.json> \
        --taskboard <TASKBOARD.md> \
        [--pass-file <pass.json>] \
        [--payload <payload_file>] \
        [--json]

Design invariants:
- Strictly read-only: zero file writes, zero subprocesses, zero network calls,
  zero quota_manager imports, and strict stdlib import allowlist.
- Hard stage lock (M4): LOOP_STAGE is pinned to "B1". Until (b3) drills finish
  and a formal batch updates LOOP_STAGE, CLI verdict is always STOP with reason
  LOOP_STAGE_NOT_ENABLED while also reporting rules_verdict=GO|STOP for audit.
- Caller never supplies current time or day/night period on CLI (M6): clock is
  always UTC+08:00 (no zoneinfo/tzdata dependency), and --now is intentionally
  absent from the CLI (available only as a Python function argument for tests).
- Strict JSON parsing (M7): rejects duplicate keys, unknown keys, missing keys,
  NaN/Infinity/-Infinity, booleans used as numbers, and naive timestamps.
- Pass file contains only task scope, target_role, issuer, and validity window
  (M6); payload SHA-256 is computed read-only from --payload <file>.
- Taskboard order (M8): --taskboard is mandatory and must contain exactly one
  line matching `**LOOP_NEXT**：<TASK_ID>`. Missing line fails closed with
  NEXT_SLICE_UNDETERMINED.
- Exit codes: 0 only when verdict == "GO" (impossible while LOOP_STAGE != "ENABLED");
  2 for any STOP decision, invalid input, missing file, or unexpected error.
  Every output carries authorization=NONE and config_sha256.
"""

import argparse
import datetime
import hashlib
import json
import pathlib
import re
import sys

LOOP_STAGE = "B1"
TZ_TAIPEI = datetime.timezone(datetime.timedelta(hours=8))
MAX_CONSECUTIVE_NO_PROGRESS = 3

ALLOWED_CHANNELS = frozenset({"aud_so", "aud_exec", "exec_aud", "group"})
ALLOWED_CHANNEL_ROLES = {
    "aud_so": frozenset({"SO", "AUD"}),
    "aud_exec": frozenset({"EXEC"}),
    "exec_aud": frozenset({"AUD"}),
    "group": frozenset({"SO", "AUD", "EXEC"}),
}
ALLOWED_PERIODS = frozenset({"day", "night"})
ALLOWED_PHASES = frozenset({"before_round", "in_round"})
ALLOWED_ACTION_KINDS = frozenset({"relay"})
HUMAN_ONLY_ACTIONS = frozenset({
    "promote_main",
    "delete",
    "modify_rules_or_tools",
    "rotate_secrets",
    "spend_money",
    "external_message",
    "s1_recover",
    "clear_stop",
})
ALLOWED_QUOTA_SOURCES = frozenset({
    "antigravity_api",
    "claude_api",
    "openai_api",
    "manual_verified_snapshot",
})
UNDETERMINED_TASKS = frozenset({"UNKNOWN", "NONE", "TBD", "N/A", "待定", "未定"})

MSG_ID_RE = re.compile(r"^M-\d{6}-\d{4}-(AUD|SO|EXEC|USER)-\d+$")
HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LOOP_NEXT_RE = re.compile(r"^\*\*LOOP_NEXT\*\*：\s*(\S+)\s*$")

CONFIG_KEYS = frozenset({
    "schema_version",
    "enabled_by",
    "switches",
    "executor_night_enabled",
    "night_window",
    "limits",
    "daily_usage_unit",
    "stop_points",
    "max_consecutive_no_progress",
    "antigravity_terms_rechecked_by_user",
    "antigravity_terms_checked_date",
    "quota_policy",
})
LIMIT_KEYS = frozenset({"max_rounds", "max_messages", "max_minutes", "max_daily_usage"})
NIGHT_WINDOW_KEYS = frozenset({"start_hour", "end_hour"})
QUOTA_POLICY_KEYS = frozenset({
    "max_age_sec",
    "min_remaining_to_start",
    "min_remaining_running",
    "required_accounts_by_channel",
})
STATE_KEYS = frozenset({
    "schema_version",
    "channel",
    "action_kind",
    "task_id",
    "target_role",
    "phase",
    "involves_antigravity",
    "message_id",
    "seen_message_ids",
    "rounds_used",
    "messages_used",
    "minutes_used",
    "daily_usage_used",
    "daily_usage_unit",
    "current_stop_point",
    "stop_flag",
    "last_stop",
    "consecutive_no_progress",
    "progress_history",
    "user_new_instruction_since_pass",
    "used_payload_sha256",
})
LAST_STOP_KEYS = frozenset({"stopped_at", "cleared_by", "cleared_at"})
QUOTA_KEYS = frozenset({"schema_version", "accounts"})
QUOTA_ACCOUNT_KEYS = frozenset({"source", "checked_at", "remaining"})
PASS_KEYS = frozenset({
    "schema_version",
    "pass_id",
    "issuer",
    "allowed_tasks",
    "target_role",
    "issued_at",
    "expires_at",
    "revoked",
})
LIMIT_PAIRS = (
    ("rounds_used", "max_rounds", "LIMIT_REACHED_ROUNDS"),
    ("messages_used", "max_messages", "LIMIT_REACHED_MESSAGES"),
    ("minutes_used", "max_minutes", "LIMIT_REACHED_MINUTES"),
    ("daily_usage_used", "max_daily_usage", "LIMIT_REACHED_DAILY_USAGE"),
)


class GateInputError(ValueError):
    """Raised when an input file cannot be parsed strictly."""

    @property
    def code(self) -> str:
        return str(self.args[0])


def _is_int(value: object) -> bool:
    return type(value) is int


def _is_num(value: object) -> bool:
    if type(value) is int:
        return True
    if type(value) is float:
        return value == value and abs(value) != float("inf")
    return False


def _is_str(value: object) -> bool:
    return type(value) is str and bool(value.strip())


def _in_set(value: object, allowed: frozenset[str]) -> bool:
    return type(value) is str and value in allowed


def _is_v1(doc: dict) -> bool:
    v = doc.get("schema_version")
    return _is_int(v) and v == 1


def _is_str_list(value: object, *, allow_empty: bool, nonempty_items: bool) -> bool:
    if type(value) is not list:
        return False
    if not allow_empty and not value:
        return False
    pred = _is_str if nonempty_items else (lambda x: type(x) is str)
    return all(pred(item) for item in value)


def _no_dup_pairs(pairs: list[tuple[str, object]]) -> dict:
    obj: dict = {}
    for key, val in pairs:
        if key in obj:
            raise GateInputError("JSON_DUPLICATE_KEY")
        obj[key] = val
    return obj


def _reject_constant(token: str) -> None:
    raise GateInputError("JSON_FORBIDDEN_CONSTANT")


def load_strict_json(path: pathlib.Path, label: str) -> tuple[dict, str]:
    try:
        raw_bytes = path.read_bytes()
    except OSError:
        raise GateInputError(f"{label}_READ_ERROR")
    sha = hashlib.sha256(raw_bytes).hexdigest().upper()
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise GateInputError(f"{label}_INVALID_UTF8")
    try:
        doc = json.loads(text, object_pairs_hook=_no_dup_pairs, parse_constant=_reject_constant)
    except GateInputError:
        raise
    except (ValueError, RecursionError):
        raise GateInputError(f"{label}_INVALID_JSON")
    if type(doc) is not dict:
        raise GateInputError(f"{label}_NOT_OBJECT")
    return doc, sha


def _check_keys(doc: dict, allowed: frozenset[str], prefix: str, reasons: list[str]) -> bool:
    keys = set(doc.keys())
    ok = True
    if keys - allowed:
        reasons.append(f"{prefix}_UNKNOWN_KEY")
        ok = False
    if allowed - keys:
        reasons.append(f"{prefix}_MISSING_KEY")
        ok = False
    return ok


def _check_rules(rules: tuple[tuple[bool, str], ...], reasons: list[str]) -> None:
    for ok, code in rules:
        if not ok:
            reasons.append(code)


def _parse_iso_tz(value: object) -> datetime.datetime | None:
    if not _is_str(value):
        return None
    try:
        dt = datetime.datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if dt.utcoffset() is None:
        return None
    return dt.astimezone(TZ_TAIPEI)


def _parse_valid_date(value: object) -> datetime.date | None:
    if type(value) is not str or not DATE_RE.fullmatch(value):
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        return None


def _compute_period(now_tw: datetime.datetime, start_hour: int, end_hour: int) -> str:
    h = now_tw.hour
    if start_hour < end_hour:
        return "night" if start_hour <= h < end_hour else "day"
    return "night" if (h >= start_hour or h < end_hour) else "day"


def _format_summary(result: dict) -> str:
    reasons_csv = "NONE" if not result["reasons"] else ",".join(result["reasons"])
    return (
        f"LOOP_GATE verdict={result['verdict']} "
        f"rules_verdict={result['rules_verdict']} "
        f"stage={result['stage']} "
        f"authorization={result['authorization']} "
        f"config_sha256={result['config_sha256']} "
        f"reasons={reasons_csv}"
    )


def _finalize_result(
    reasons_raw: list[str],
    config_sha256: str,
    *,
    period: str | None = None,
    payload_sha256: str | None = None,
) -> dict:
    rule_reasons = sorted(set(reasons_raw))
    rules_verdict = "GO" if not rule_reasons else "STOP"
    stage_open = LOOP_STAGE == "ENABLED"
    final_reasons = rule_reasons if stage_open else sorted(set(rule_reasons + ["LOOP_STAGE_NOT_ENABLED"]))
    return {
        "verdict": "GO" if (rules_verdict == "GO" and stage_open) else "STOP",
        "rules_verdict": rules_verdict,
        "stage": LOOP_STAGE,
        "authorization": "NONE",
        "config_sha256": config_sha256,
        "period": period,
        "payload_sha256": payload_sha256,
        "reasons": final_reasons,
    }


def _check_config(config: dict, now_tw: datetime.datetime, reasons: list[str]) -> bool:
    before = len(reasons)
    _check_keys(config, CONFIG_KEYS, "CONFIG", reasons)
    t_date = config.get("antigravity_terms_checked_date")
    parsed_t_date = _parse_valid_date(t_date) if t_date is not None else None
    t_date_ok = t_date is None or (parsed_t_date is not None and parsed_t_date <= now_tw.date())
    mcnp = config.get("max_consecutive_no_progress")
    _check_rules((
        (_is_v1(config), "CONFIG_SCHEMA_INVALID"),
        (config.get("enabled_by") == "USER", "NOT_USER_ENABLED"),
        (type(config.get("executor_night_enabled")) is bool, "CONFIG_EXECUTOR_NIGHT_INVALID"),
        (_is_str(config.get("daily_usage_unit")), "CONFIG_UNIT_MISSING"),
        (type(config.get("antigravity_terms_rechecked_by_user")) is bool, "CONFIG_TERMS_FLAG_INVALID"),
        (t_date_ok, "CONFIG_TERMS_DATE_INVALID"),
        (_is_str_list(config.get("stop_points"), allow_empty=True, nonempty_items=True), "CONFIG_STOP_POINTS_INVALID"),
        (_is_int(mcnp) and 1 <= mcnp <= MAX_CONSECUTIVE_NO_PROGRESS, "CONFIG_NO_PROGRESS_LIMIT_INVALID"),
    ), reasons)

    switches = config.get("switches")
    if type(switches) is not dict:
        reasons.append("CONFIG_SWITCHES_INVALID")
    elif _check_keys(switches, ALLOWED_CHANNELS, "CONFIG_SWITCHES", reasons):
        for ch in sorted(ALLOWED_CHANNELS):
            entry = switches[ch]
            if type(entry) is not dict:
                reasons.append("CONFIG_SWITCHES_INVALID")
            elif _check_keys(entry, ALLOWED_PERIODS, "CONFIG_SWITCH_PERIOD", reasons):
                if not all(type(entry[pd]) is bool for pd in ALLOWED_PERIODS):
                    reasons.append("CONFIG_SWITCHES_INVALID")

    nw = config.get("night_window")
    if type(nw) is not dict:
        reasons.append("CONFIG_NIGHT_WINDOW_INVALID")
    elif _check_keys(nw, NIGHT_WINDOW_KEYS, "CONFIG_NIGHT_WINDOW", reasons):
        sh, eh = nw["start_hour"], nw["end_hour"]
        if not (_is_int(sh) and _is_int(eh) and 0 <= sh <= 23 and 0 <= eh <= 23 and sh != eh):
            reasons.append("CONFIG_NIGHT_WINDOW_INVALID")

    limits = config.get("limits")
    if type(limits) is not dict:
        reasons.append("CONFIG_LIMIT_MISSING")
    elif _check_keys(limits, LIMIT_KEYS, "CONFIG_LIMITS", reasons):
        if not all(_is_int(limits[lk]) and limits[lk] > 0 for lk in LIMIT_KEYS):
            reasons.append("CONFIG_LIMIT_INVALID")

    qp = config.get("quota_policy")
    if type(qp) is not dict:
        reasons.append("CONFIG_QUOTA_POLICY_INVALID")
    elif _check_keys(qp, QUOTA_POLICY_KEYS, "CONFIG_QUOTA_POLICY", reasons):
        max_age = qp["max_age_sec"]
        thresholds_ok = all(_is_num(qp[k]) and qp[k] >= 0 for k in ("min_remaining_to_start", "min_remaining_running"))
        if not (_is_int(max_age) and max_age > 0 and thresholds_ok):
            reasons.append("CONFIG_QUOTA_POLICY_INVALID")
        req_map = qp["required_accounts_by_channel"]
        if type(req_map) is not dict:
            reasons.append("CONFIG_QUOTA_ACCOUNTS_INVALID")
        elif _check_keys(req_map, ALLOWED_CHANNELS, "CONFIG_QUOTA_CHANNELS", reasons):
            if not all(_is_str_list(req_map[ch], allow_empty=False, nonempty_items=True) for ch in ALLOWED_CHANNELS):
                reasons.append("CONFIG_QUOTA_ACCOUNTS_INVALID")
    return len(reasons) == before


def _check_state(state: dict, now_tw: datetime.datetime, reasons: list[str]) -> bool:
    before = len(reasons)
    _check_keys(state, STATE_KEYS, "STATE", reasons)
    csp = state.get("current_stop_point")
    used_shas = state.get("used_payload_sha256")
    used_shas_ok = _is_str_list(used_shas, allow_empty=True, nonempty_items=False)
    _check_rules((
        (_is_v1(state), "STATE_SCHEMA_INVALID"),
        (_in_set(state.get("channel"), ALLOWED_CHANNELS), "CHANNEL_INVALID"),
        (_in_set(state.get("phase"), ALLOWED_PHASES), "STATE_PHASE_INVALID"),
        (_is_str(state.get("task_id")), "STATE_TASK_ID_INVALID"),
        (_is_str(state.get("target_role")), "STATE_TARGET_ROLE_INVALID"),
        (type(state.get("involves_antigravity")) is bool, "STATE_ANTIGRAVITY_FLAG_INVALID"),
        (_is_str(state.get("daily_usage_unit")), "STATE_UNIT_MISSING"),
        (type(state.get("stop_flag")) is bool, "STATE_STOP_FLAG_INVALID"),
        (type(state.get("user_new_instruction_since_pass")) is bool, "STATE_USER_INSTRUCTION_FLAG_INVALID"),
        (csp is None or _is_str(csp), "STATE_STOP_POINT_INVALID"),
        (all(_is_int(state.get(k)) and state[k] >= 0 for k in ("rounds_used", "messages_used", "consecutive_no_progress")), "STATE_COUNTER_INVALID"),
        (all(_is_num(state.get(k)) and state[k] >= 0 for k in ("minutes_used", "daily_usage_used")), "STATE_COUNTER_INVALID"),
        (used_shas_ok and all(_is_str_list(state.get(k), allow_empty=True, nonempty_items=False) for k in ("seen_message_ids", "progress_history")), "STATE_LIST_INVALID"),
    ), reasons)
    if used_shas_ok and not all(HEX64_RE.fullmatch(x) for x in used_shas):
        reasons.append("STATE_USED_SHA_INVALID")

    ls = state.get("last_stop")
    if ls is not None:
        if type(ls) is not dict:
            reasons.append("STOP_CLEAR_INVALID")
        elif _check_keys(ls, LAST_STOP_KEYS, "STATE_LAST_STOP", reasons):
            st_dt = _parse_iso_tz(ls["stopped_at"])
            cl_dt = _parse_iso_tz(ls["cleared_at"])
            if ls["cleared_by"] != "USER" or st_dt is None or cl_dt is None or cl_dt <= st_dt or cl_dt > now_tw:
                reasons.append("STOP_CLEAR_INVALID")
    return len(reasons) == before


def _check_taskboard(taskboard_path: pathlib.Path, task_id: str, reasons: list[str]) -> None:
    try:
        raw_text = taskboard_path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        reasons.append("TASKBOARD_READ_ERROR")
        return
    hits = [
        m.group(1)
        for line in "\n".join(raw_text.split("\r\n")).split("\n")
        if (m := LOOP_NEXT_RE.match(line.strip()))
    ]
    if not hits:
        reasons.append("NEXT_SLICE_UNDETERMINED")
    elif len(hits) > 1:
        reasons.append("TASKBOARD_LOOP_NEXT_DUPLICATE")
    elif hits[0] in UNDETERMINED_TASKS:
        reasons.append("NEXT_SLICE_UNDETERMINED")
    elif hits[0] != task_id.strip():
        reasons.append("TASKBOARD_ORDER_MISMATCH")


def _check_quota(quota: dict, config: dict, state: dict, now_tw: datetime.datetime, reasons: list[str]) -> None:
    _check_keys(quota, QUOTA_KEYS, "QUOTA", reasons)
    if not _is_v1(quota):
        reasons.append("QUOTA_SCHEMA_INVALID")
    accounts = quota.get("accounts")
    if type(accounts) is not dict:
        reasons.append("QUOTA_ACCOUNTS_INVALID")
        return
    qp = config["quota_policy"]
    max_age = qp["max_age_sec"]
    thr_key = "min_remaining_running" if state["phase"] == "in_round" else "min_remaining_to_start"
    threshold = qp[thr_key]
    for acc_id in qp["required_accounts_by_channel"][state["channel"]]:
        entry = accounts.get(acc_id)
        if type(entry) is not dict:
            reasons.append("QUOTA_ACCOUNT_MISSING")
            continue
        if not _check_keys(entry, QUOTA_ACCOUNT_KEYS, "QUOTA_ENTRY", reasons):
            continue
        if not _in_set(entry["source"], ALLOWED_QUOTA_SOURCES):
            reasons.append("QUOTA_SOURCE_FORBIDDEN")
        dt = _parse_iso_tz(entry["checked_at"])
        if dt is None:
            reasons.append("QUOTA_TIMESTAMP_INVALID")
        elif dt > now_tw:
            reasons.append("QUOTA_TIMESTAMP_IN_FUTURE")
        elif (now_tw - dt).total_seconds() > max_age:
            reasons.append("QUOTA_STALE")
        rem = entry["remaining"]
        if not (_is_num(rem) and rem >= 0):
            reasons.append("QUOTA_REMAINING_INVALID")
        elif rem < threshold:
            reasons.append("QUOTA_BELOW_THRESHOLD")


def _check_pass_and_payload(
    pass_path: pathlib.Path | None,
    payload_path: pathlib.Path | None,
    state: dict,
    now_tw: datetime.datetime,
    reasons: list[str],
) -> str | None:
    if state["user_new_instruction_since_pass"]:
        reasons.append("PASS_INVALIDATED_BY_USER_INSTRUCTION")
    if pass_path is None:
        reasons.append("PASS_MISSING")
    else:
        pass_doc, _ = load_strict_json(pass_path, "PASS")
        _check_keys(pass_doc, PASS_KEYS, "PASS", reasons)
        allowed_tasks = pass_doc.get("allowed_tasks")
        tasks_valid = _is_str_list(allowed_tasks, allow_empty=False, nonempty_items=True)
        _check_rules((
            (_is_v1(pass_doc), "PASS_INVALID"),
            (_is_str(pass_doc.get("pass_id")), "PASS_INVALID"),
            (pass_doc.get("issuer") == "USER", "PASS_ISSUER_INVALID"),
            (pass_doc.get("revoked") is False, "PASS_REVOKED"),
            (tasks_valid, "PASS_INVALID"),
            (pass_doc.get("target_role") == state["target_role"], "PASS_ROLE_MISMATCH"),
        ), reasons)
        if tasks_valid and state["task_id"] not in allowed_tasks:
            reasons.append("PASS_SCOPE_MISMATCH")
        issued_at = _parse_iso_tz(pass_doc.get("issued_at"))
        expires_at = _parse_iso_tz(pass_doc.get("expires_at"))
        if issued_at is None or expires_at is None:
            reasons.append("PASS_TIMESTAMP_INVALID")
        else:
            _check_rules((
                (issued_at <= now_tw, "PASS_ISSUED_IN_FUTURE"),
                (expires_at > issued_at, "PASS_WINDOW_INVALID"),
                (now_tw < expires_at, "PASS_EXPIRED"),
            ), reasons)

    if payload_path is None:
        reasons.append("PAYLOAD_MISSING")
        return None
    try:
        payload_bytes = payload_path.read_bytes()
    except OSError:
        reasons.append("PAYLOAD_READ_ERROR")
        return None
    if not payload_bytes:
        reasons.append("PAYLOAD_EMPTY")
        return None
    payload_sha = hashlib.sha256(payload_bytes).hexdigest().upper()
    if payload_sha in {x.upper() for x in state["used_payload_sha256"]}:
        reasons.append("PASS_SHA_REUSED")
    return payload_sha


def _now_taipei() -> datetime.datetime:
    """Isolated Taipei wall-clock seam so tests can inject deterministic timestamps."""
    return datetime.datetime.now(TZ_TAIPEI)


def evaluate_loop_gate(
    *,
    config_path: pathlib.Path,
    state_path: pathlib.Path,
    quota_path: pathlib.Path,
    taskboard_path: pathlib.Path,
    pass_path: pathlib.Path | None = None,
    payload_path: pathlib.Path | None = None,
    now: datetime.datetime | None = None,
) -> dict:
    """Evaluate all LOOP v1 rules fail-closed and enforce hard stage lock."""
    if now is None:
        now_tw = _now_taipei()
    elif now.utcoffset() is None:
        return _finalize_result(["CLOCK_NAIVE"], "NONE")
    else:
        now_tw = now.astimezone(TZ_TAIPEI)

    config_sha256 = "NONE"
    reasons: list[str] = []
    try:
        config, config_sha256 = load_strict_json(config_path, "CONFIG")
        state, _ = load_strict_json(state_path, "STATE")
        quota, _ = load_strict_json(quota_path, "QUOTA")
    except GateInputError as exc:
        return _finalize_result([exc.code], config_sha256)

    # G1: Schema validation gates G2-G10 (run both to report all schema errors)
    cfg_ok = _check_config(config, now_tw, reasons)
    st_ok = _check_state(state, now_tw, reasons)
    if not cfg_ok or not st_ok:
        return _finalize_result(reasons, config_sha256)

    # G2: Day/night computed strictly from UTC+08:00 clock and config.night_window (M6)
    channel = state["channel"]
    target_role = state["target_role"]
    if not _in_set(target_role, ALLOWED_CHANNEL_ROLES[channel]):
        reasons.append("CHANNEL_ROLE_MISMATCH")
    nw = config["night_window"]
    period = _compute_period(now_tw, nw["start_hour"], nw["end_hour"])
    if not config["switches"][channel][period]:
        reasons.append("CHANNEL_SWITCH_OFF")
    if target_role == "EXEC" and period == "night" and not config["executor_night_enabled"]:
        reasons.append("EXECUTOR_NIGHT_OFF")

    # G3: Limits, daily_usage_unit parity, and stop_points (M7)
    if config["daily_usage_unit"] != state["daily_usage_unit"]:
        reasons.append("DAILY_USAGE_UNIT_MISMATCH")
    limits = config["limits"]
    for used_k, lim_k, code in LIMIT_PAIRS:
        if state[used_k] >= limits[lim_k]:
            reasons.append(code)
    if state["current_stop_point"] in config["stop_points"]:
        reasons.append("STOP_POINT_HIT")

    # G4: Action allowlist ("relay" only; explicit codes for 8 human-only actions) (M5)
    action_kind = state["action_kind"]
    if _in_set(action_kind, HUMAN_ONLY_ACTIONS):
        reasons.append(f"HUMAN_ONLY_ACTION:{action_kind}")
    elif not _in_set(action_kind, ALLOWED_ACTION_KINDS):
        reasons.append("ACTION_NOT_ALLOWED")

    # G5: Active stop flag (ADR-0022 #7)
    if state["stop_flag"]:
        reasons.append("STOP_FLAG_ACTIVE")

    # G6: Executor pass & read-only payload SHA-256 verification regardless of channel (NB31/C8)
    payload_sha: str | None = None
    if target_role == "EXEC":
        try:
            payload_sha = _check_pass_and_payload(pass_path, payload_path, state, now_tw, reasons)
        except GateInputError as exc:
            reasons.append(exc.code)

    # G7: Antigravity terms recheck before > 1 round (ADR-0022 #8)
    multi_round = limits["max_rounds"] > 1 or state["rounds_used"] >= 1
    if state["involves_antigravity"] and multi_round:
        if not (config["antigravity_terms_rechecked_by_user"] and config["antigravity_terms_checked_date"]):
            reasons.append("TERMS_RECHECK_REQUIRED")

    # G8: Mandatory --taskboard and **LOOP_NEXT**：<TASK_ID> (M8)
    _check_taskboard(taskboard_path, state["task_id"], reasons)

    # G9: Quota freshness, source allowlist, and multi-account coverage (M7)
    _check_quota(quota, config, state, now_tw, reasons)

    # G10: Consecutive no-progress (capped at 3), A-B-A-B oscillation, and M- message_id dedup (NB32/NB33)
    np_limit = config["max_consecutive_no_progress"]
    ph = state["progress_history"]
    tail = ph[-np_limit:]
    same_tail = len(tail) == np_limit and all(_is_str(x) for x in tail) and len(set(tail)) == 1
    oscillating = len(ph) >= 4 and ph[-4] == ph[-2] and ph[-3] == ph[-1] and _is_str(ph[-4]) and _is_str(ph[-3])
    if state["consecutive_no_progress"] >= np_limit or same_tail or oscillating:
        reasons.append("NO_PROGRESS_LIMIT")

    msg_id = state["message_id"]
    if not (_is_str(msg_id) and MSG_ID_RE.fullmatch(msg_id)):
        reasons.append("MESSAGE_ID_INVALID")
    elif msg_id in state["seen_message_ids"]:
        reasons.append("DUPLICATE_MESSAGE_ID")

    return _finalize_result(reasons, config_sha256, period=period, payload_sha256=payload_sha)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read-only LOOP GO/STOP decision gate (5.4.9b b1)")
    sub = parser.add_subparsers(dest="command", required=True)
    ev = sub.add_parser("evaluate", help="Evaluate read-only LOOP gate decision")
    for flag in ("--config", "--state", "--quota", "--taskboard"):
        ev.add_argument(flag, required=True)
    ev.add_argument("--pass-file", default=None)
    ev.add_argument("--payload", default=None)
    ev.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args_list = sys.argv[1:] if argv is None else argv
    want_json = "--json" in args_list
    try:
        ns = _build_parser().parse_args(args_list)
        result = evaluate_loop_gate(
            config_path=pathlib.Path(ns.config),
            state_path=pathlib.Path(ns.state),
            quota_path=pathlib.Path(ns.quota),
            taskboard_path=pathlib.Path(ns.taskboard),
            pass_path=pathlib.Path(ns.pass_file) if ns.pass_file else None,
            payload_path=pathlib.Path(ns.payload) if ns.payload else None,
        )
    except SystemExit:
        result = _finalize_result(["INVALID_ARGS"], "NONE")
    except Exception:
        result = _finalize_result(["INTERNAL_ERROR"], "NONE")

    print(json.dumps(result, ensure_ascii=False, sort_keys=True) if want_json else _format_summary(result))
    return 0 if result["verdict"] == "GO" else 2


if __name__ == "__main__":
    raise SystemExit(main())

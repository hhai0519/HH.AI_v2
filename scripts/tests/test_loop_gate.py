"""Tests for scripts/loop_gate.py (5.4.9b b1, M4-M8)."""

import ast
import datetime
import hashlib
import json
from pathlib import Path

import pytest

from scripts import loop_gate as lg

REPO_ROOT = Path(__file__).resolve().parents[2]
LOOP_GATE_PATH = REPO_ROOT / "scripts" / "loop_gate.py"
TZ_TW = datetime.timezone(datetime.timedelta(hours=8))

ALLOWED_IMPORTS = frozenset({"argparse", "json", "sys", "re", "hashlib", "datetime", "pathlib"})
FORBIDDEN_CALL_NAMES = frozenset({"eval", "exec", "__import__", "compile"})
FORBIDDEN_ATTR_NAMES = frozenset({
    "write_text", "write_bytes", "unlink", "rmdir", "mkdir", "rename", "replace",
    "touch", "chmod", "chown", "symlink_to", "hardlink_to", "system", "popen",
})


def _make_base_inputs(tmp_path: Path, *, channel: str = "aud_so", now: datetime.datetime | None = None):
    now_tw = (now or datetime.datetime(2026, 12, 29, 14, 0, 0, tzinfo=TZ_TW)).astimezone(TZ_TW)
    cfg = {
        "schema_version": 1,
        "enabled_by": "USER",
        "switches": {
            "aud_so": {"day": True, "night": False},
            "aud_exec": {"day": True, "night": False},
            "exec_aud": {"day": True, "night": False},
            "group": {"day": False, "night": False},
        },
        "executor_night_enabled": False,
        "night_window": {"start_hour": 23, "end_hour": 7},
        "limits": {
            "max_rounds": 1,
            "max_messages": 10,
            "max_minutes": 120,
            "max_daily_usage": 500,
        },
        "daily_usage_unit": "messages",
        "stop_points": [],
        "max_consecutive_no_progress": 3,
        "antigravity_terms_rechecked_by_user": False,
        "antigravity_terms_checked_date": None,
        "quota_policy": {
            "max_age_sec": 600,
            "min_remaining_to_start": 20,
            "min_remaining_running": 10,
            "required_accounts_by_channel": {
                "aud_so": ["acc_aud", "acc_so"],
                "aud_exec": ["acc_aud", "acc_exec"],
                "exec_aud": ["acc_exec", "acc_aud"],
                "group": ["acc_group"],
            },
        },
    }
    state = {
        "schema_version": 1,
        "channel": channel,
        "action_kind": "relay",
        "task_id": "B117-TEST-TASK-R1-261229",
        "target_role": "EXEC" if channel == "aud_exec" else "SO",
        "phase": "before_round",
        "involves_antigravity": True,
        "message_id": "M-261229-1400-AUD-1",
        "seen_message_ids": [],
        "rounds_used": 0,
        "messages_used": 0,
        "minutes_used": 0.0,
        "daily_usage_used": 0,
        "daily_usage_unit": "messages",
        "current_stop_point": None,
        "stop_flag": False,
        "last_stop": None,
        "consecutive_no_progress": 0,
        "progress_history": ["fp-1"],
        "user_new_instruction_since_pass": False,
        "used_payload_sha256": [],
    }
    fresh_ts = (now_tw - datetime.timedelta(seconds=30)).isoformat()
    quota = {
        "schema_version": 1,
        "accounts": {
            "acc_aud": {"source": "antigravity_api", "checked_at": fresh_ts, "remaining": 80},
            "acc_so": {"source": "claude_api", "checked_at": fresh_ts, "remaining": 70},
            "acc_exec": {"source": "antigravity_api", "checked_at": fresh_ts, "remaining": 60},
            "acc_group": {"source": "manual_verified_snapshot", "checked_at": fresh_ts, "remaining": 50},
        },
    }
    taskboard = "# Board\n\n**LOOP_NEXT**：B117-TEST-TASK-R1-261229\n"
    pass_doc = {
        "schema_version": 1,
        "pass_id": "PASS-261229-001",
        "issuer": "USER",
        "allowed_tasks": ["B117-TEST-TASK-R1-261229"],
        "target_role": "EXEC",
        "issued_at": (now_tw - datetime.timedelta(minutes=5)).isoformat(),
        "expires_at": (now_tw + datetime.timedelta(minutes=60)).isoformat(),
        "revoked": False,
    }
    payload_bytes = b"verified executor prompt payload\n"
    files = {
        "cfg": tmp_path / "config.json",
        "state": tmp_path / "state.json",
        "quota": tmp_path / "quota.json",
        "tb": tmp_path / "TASKBOARD.md",
        "pass": tmp_path / "pass.json",
        "payload": tmp_path / "payload.txt",
    }
    tmp_path.mkdir(parents=True, exist_ok=True)
    files["cfg"].write_text(json.dumps(cfg), encoding="utf-8", newline="\n")
    files["state"].write_text(json.dumps(state), encoding="utf-8", newline="\n")
    files["quota"].write_text(json.dumps(quota), encoding="utf-8", newline="\n")
    files["tb"].write_text(taskboard, encoding="utf-8", newline="\n")
    files["pass"].write_text(json.dumps(pass_doc), encoding="utf-8", newline="\n")
    files["payload"].write_bytes(payload_bytes)
    return now_tw, cfg, state, quota, taskboard, pass_doc, payload_bytes, files


def _save(files: dict[str, Path], cfg=None, state=None, quota=None, tb=None, pass_doc=None) -> None:
    if cfg is not None:
        files["cfg"].write_text(json.dumps(cfg), encoding="utf-8", newline="\n")
    if state is not None:
        files["state"].write_text(json.dumps(state), encoding="utf-8", newline="\n")
    if quota is not None:
        files["quota"].write_text(json.dumps(quota), encoding="utf-8", newline="\n")
    if tb is not None:
        files["tb"].write_text(tb, encoding="utf-8", newline="\n")
    if pass_doc is not None:
        files["pass"].write_text(json.dumps(pass_doc), encoding="utf-8", newline="\n")


def _eval(files: dict[str, Path], now: datetime.datetime, *, with_pass: bool = False) -> dict:
    return lg.evaluate_loop_gate(
        config_path=files["cfg"],
        state_path=files["state"],
        quota_path=files["quota"],
        taskboard_path=files["tb"],
        pass_path=files["pass"] if with_pass else None,
        payload_path=files["payload"] if with_pass else None,
        now=now,
    )


def test_mut_fast_loop_gate_ast_readonly_guard():
    src = LOOP_GATE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(LOOP_GATE_PATH))
    imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module is not None
            imports.add(node.module.split(".")[0])
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                assert node.func.id not in FORBIDDEN_CALL_NAMES, node.func.id
                if node.func.id == "open":
                    mode_val = None
                    if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
                        mode_val = node.args[1].value
                    for kw in node.keywords:
                        if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
                            mode_val = kw.value.value
                    assert mode_val is None or (isinstance(mode_val, str) and set(mode_val) <= {"r", "b", "t"}), mode_val
            elif isinstance(node.func, ast.Attribute):
                assert node.func.attr not in FORBIDDEN_ATTR_NAMES, node.func.attr
                if node.func.attr == "open":
                    for kw in node.keywords:
                        if kw.arg == "mode":
                            assert isinstance(kw.value, ast.Constant) and set(str(kw.value.value)) <= {"r", "b", "t"}
    assert imports <= ALLOWED_IMPORTS, sorted(imports - ALLOWED_IMPORTS)


def test_mut_fast_loop_gate_stage_lock_and_happy_paths(tmp_path: Path, monkeypatch):
    now_tw, cfg, state, quota, _tb, _pass, payload, files = _make_base_inputs(tmp_path, channel="aud_exec")
    _save(files, cfg=cfg, state=state, quota=quota)
    res_locked = _eval(files, now_tw, with_pass=True)
    assert res_locked["rules_verdict"] == "GO"
    assert res_locked["verdict"] == "STOP"
    assert res_locked["stage"] == "B1"
    assert res_locked["authorization"] == "NONE"
    assert res_locked["payload_sha256"] == hashlib.sha256(payload).hexdigest().upper()
    assert res_locked["reasons"] == ["LOOP_STAGE_NOT_ENABLED"]
    assert res_locked["period"] == "day"

    monkeypatch.setattr(lg, "LOOP_STAGE", "ENABLED")
    res_open = _eval(files, now_tw, with_pass=True)
    assert res_open["verdict"] == "GO" and res_open["reasons"] == [] and res_open["authorization"] == "NONE"

    # aud_so without pass/payload also GO when stage enabled
    now2, cfg2, state2, quota2, _tb2, _p2, _pl2, f2 = _make_base_inputs(tmp_path / "so", channel="aud_so")
    _save(f2, cfg=cfg2, state=state2, quota=quota2)
    res_so = _eval(f2, now2, with_pass=False)
    assert res_so["verdict"] == "GO" and res_so["rules_verdict"] == "GO" and res_so["payload_sha256"] is None


def test_mut_fast_loop_gate_action_allowlist_and_human_only_codes(tmp_path: Path):
    now_tw, _cfg, state, _quota, _tb, _p, _pl, files = _make_base_inputs(tmp_path)
    for act in sorted(lg.HUMAN_ONLY_ACTIONS):
        state["action_kind"] = act
        _save(files, state=state)
        res = _eval(files, now_tw)
        assert f"HUMAN_ONLY_ACTION:{act}" in res["reasons"]
        assert res["rules_verdict"] == "STOP"
    for bad in ("relqy", "", "promote", None):
        state["action_kind"] = bad
        _save(files, state=state)
        res = _eval(files, now_tw)
        assert "ACTION_NOT_ALLOWED" in res["reasons"]


def test_mut_fast_loop_gate_clock_period_and_night_rules(tmp_path: Path):
    night_dt = datetime.datetime(2026, 12, 29, 23, 30, 0, tzinfo=TZ_TW)
    _now, cfg, state, quota, _tb, _p, _pl, files = _make_base_inputs(tmp_path, channel="aud_exec", now=night_dt)
    _save(files, cfg=cfg, state=state, quota=quota)
    res = _eval(files, night_dt, with_pass=True)
    assert res["period"] == "night"
    assert "CHANNEL_SWITCH_OFF" in res["reasons"]
    assert "EXECUTOR_NIGHT_OFF" in res["reasons"]

    # Day window start_hour < end_hour branch
    cfg["night_window"] = {"start_hour": 1, "end_hour": 6}
    early_dt = datetime.datetime(2026, 12, 29, 3, 0, 0, tzinfo=TZ_TW)
    _now2, _c2, st2, q2, _t2, p2, _pl2, f2 = _make_base_inputs(tmp_path / "w2", channel="aud_so", now=early_dt)
    cfg["switches"]["aud_so"]["night"] = True
    _save(f2, cfg=cfg, state=st2, quota=q2, pass_doc=p2)
    res2 = _eval(f2, early_dt)
    assert res2["period"] == "night" and res2["rules_verdict"] == "GO"

    # Early morning wrap (hour < end_hour in 23..7)
    wrap_dt = datetime.datetime(2026, 12, 29, 6, 59, 0, tzinfo=TZ_TW)
    cfg["night_window"] = {"start_hour": 23, "end_hour": 7}
    _now3, _c3, st3, q3, _t3, _p3, _pl3, f3 = _make_base_inputs(tmp_path / "w3", channel="aud_so", now=wrap_dt)
    _save(f3, cfg=cfg, state=st3, quota=q3)
    assert _eval(f3, wrap_dt)["period"] == "night"

    # Naive clock rejected
    res_naive = _eval(files, datetime.datetime(2026, 12, 29, 14, 0, 0))
    assert res_naive["verdict"] == "STOP" and "CLOCK_NAIVE" in res_naive["reasons"]


def test_mut_fast_loop_gate_config_limits_units_stops_and_terms(tmp_path: Path):
    now_tw, cfg, state, _quota, _tb, _p, _pl, files = _make_base_inputs(tmp_path)
    # Schema validation errors (G1 fail-closed)
    cfg_bad = json.loads(json.dumps(cfg))
    cfg_bad["enabled_by"] = "AI"
    cfg_bad["max_consecutive_no_progress"] = 4
    cfg_bad["daily_usage_unit"] = "  "
    cfg_bad["executor_night_enabled"] = "no"
    cfg_bad["antigravity_terms_rechecked_by_user"] = 1
    cfg_bad["antigravity_terms_checked_date"] = "2026-02-30"
    cfg_bad["stop_points"] = [""]
    cfg_bad["night_window"] = {"start_hour": 12, "end_hour": 12}
    cfg_bad["limits"]["max_rounds"] = 0
    cfg_bad["quota_policy"]["max_age_sec"] = -1
    state_bad = json.loads(json.dumps(state))
    state_bad["last_stop"] = {
        "stopped_at": (now_tw - datetime.timedelta(minutes=10)).isoformat(),
        "cleared_by": "AI",
        "cleared_at": (now_tw - datetime.timedelta(minutes=20)).isoformat(),
    }
    _save(files, cfg=cfg_bad, state=state_bad)
    res_g1 = _eval(files, now_tw)
    for code in (
        "NOT_USER_ENABLED",
        "CONFIG_NO_PROGRESS_LIMIT_INVALID",
        "CONFIG_UNIT_MISSING",
        "CONFIG_EXECUTOR_NIGHT_INVALID",
        "CONFIG_TERMS_FLAG_INVALID",
        "CONFIG_TERMS_DATE_INVALID",
        "CONFIG_STOP_POINTS_INVALID",
        "CONFIG_NIGHT_WINDOW_INVALID",
        "CONFIG_LIMIT_INVALID",
        "CONFIG_QUOTA_POLICY_INVALID",
        "STOP_CLEAR_INVALID",
    ):
        assert code in res_g1["reasons"], (code, res_g1["reasons"])

    # Rule-level failures (G3, G5, G7) on schema-valid config & state
    cfg["daily_usage_unit"] = "tokens"
    cfg["stop_points"] = ["AFTER_SIM"]
    cfg["limits"]["max_rounds"] = 2
    state["current_stop_point"] = "AFTER_SIM"
    state["rounds_used"] = 2
    state["messages_used"] = 10
    state["minutes_used"] = 120.0
    state["daily_usage_used"] = 500
    state["stop_flag"] = True
    state["last_stop"] = {
        "stopped_at": (now_tw - datetime.timedelta(minutes=20)).isoformat(),
        "cleared_by": "USER",
        "cleared_at": (now_tw - datetime.timedelta(minutes=5)).isoformat(),
    }
    _save(files, cfg=cfg, state=state)
    res = _eval(files, now_tw)
    for code in (
        "DAILY_USAGE_UNIT_MISMATCH",
        "STOP_POINT_HIT",
        "LIMIT_REACHED_ROUNDS",
        "LIMIT_REACHED_MESSAGES",
        "LIMIT_REACHED_MINUTES",
        "LIMIT_REACHED_DAILY_USAGE",
        "STOP_FLAG_ACTIVE",
        "TERMS_RECHECK_REQUIRED",
    ):
        assert code in res["reasons"], (code, res["reasons"])
    assert "STOP_CLEAR_INVALID" not in res["reasons"]

    # Boundary: cleared_at == stopped_at MUST fail STOP_CLEAR_INVALID
    state["stop_flag"] = False
    eq_ts = (now_tw - datetime.timedelta(minutes=10)).isoformat()
    state["last_stop"] = {"stopped_at": eq_ts, "cleared_by": "USER", "cleared_at": eq_ts}
    _save(files, state=state)
    assert "STOP_CLEAR_INVALID" in _eval(files, now_tw)["reasons"]


def test_mut_fast_loop_gate_pass_payload_and_sha_reuse(tmp_path: Path):
    now_tw, _cfg, state, _quota, _tb, pass_doc, payload, files = _make_base_inputs(tmp_path, channel="aud_exec")
    # Missing pass & payload
    res_miss = _eval(files, now_tw, with_pass=False)
    assert "PASS_MISSING" in res_miss["reasons"] and "PAYLOAD_MISSING" in res_miss["reasons"]

    # Content hash forbidden inside pass file (unknown key per M6)
    bad_pass = dict(pass_doc, payload_sha256="a" * 64)
    _save(files, pass_doc=bad_pass)
    assert "PASS_UNKNOWN_KEY" in _eval(files, now_tw, with_pass=True)["reasons"]

    # Issued in future, expired, wrong window, revoked, issuer, scope, role
    bad_pass = dict(
        pass_doc,
        issuer="AI",
        revoked=True,
        allowed_tasks=["OTHER"],
        target_role="SecondOpinion",
        issued_at=(now_tw + datetime.timedelta(minutes=5)).isoformat(),
        expires_at=(now_tw - datetime.timedelta(minutes=1)).isoformat(),
    )
    state["user_new_instruction_since_pass"] = True
    state["used_payload_sha256"] = [hashlib.sha256(payload).hexdigest()]
    _save(files, state=state, pass_doc=bad_pass)
    res = _eval(files, now_tw, with_pass=True)
    for code in (
        "PASS_ISSUER_INVALID",
        "PASS_REVOKED",
        "PASS_SCOPE_MISMATCH",
        "PASS_ROLE_MISMATCH",
        "PASS_ISSUED_IN_FUTURE",
        "PASS_WINDOW_INVALID",
        "PASS_EXPIRED",
        "PASS_INVALIDATED_BY_USER_INSTRUCTION",
        "PASS_SHA_REUSED",
    ):
        assert code in res["reasons"], (code, res["reasons"])

    # Empty payload rejected
    files["payload"].write_bytes(b"")
    _save(files, pass_doc=pass_doc)
    assert "PAYLOAD_EMPTY" in _eval(files, now_tw, with_pass=True)["reasons"]

    # Boundary timestamps: issued_at == now (valid), expires_at == now (expired), Z suffix accepted
    files["payload"].write_bytes(payload)
    state["user_new_instruction_since_pass"] = False
    state["used_payload_sha256"] = []
    eq_pass = dict(
        pass_doc,
        issued_at=now_tw.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z"),
        expires_at=(now_tw + datetime.timedelta(minutes=1)).isoformat(),
    )
    _save(files, state=state, pass_doc=eq_pass)
    assert _eval(files, now_tw, with_pass=True)["rules_verdict"] == "GO"

    exp_eq_pass = dict(pass_doc, expires_at=now_tw.isoformat())
    _save(files, pass_doc=exp_eq_pass)
    assert "PASS_EXPIRED" in _eval(files, now_tw, with_pass=True)["reasons"]


def test_mut_fast_loop_gate_quota_noprogress_dedup_and_taskboard(tmp_path: Path):
    now_tw, _cfg, state, quota, _tb, _p, _pl, files = _make_base_inputs(tmp_path, channel="aud_so")
    # Missing account, forbidden source, future timestamp, stale, below threshold
    quota["accounts"] = {
        "acc_aud": {
            "source": "quota_manager",
            "checked_at": (now_tw + datetime.timedelta(minutes=2)).isoformat(),
            "remaining": 5,
        }
    }
    state["consecutive_no_progress"] = 3
    state["progress_history"] = ["a", "x", "x", "x"]
    state["message_id"] = "M-261229-1400-AUD-1"
    state["seen_message_ids"] = ["M-261229-1400-AUD-1"]
    _save(files, state=state, quota=quota, tb="# Board\n")
    res = _eval(files, now_tw)
    for code in (
        "QUOTA_ACCOUNT_MISSING",
        "QUOTA_SOURCE_FORBIDDEN",
        "QUOTA_TIMESTAMP_IN_FUTURE",
        "QUOTA_BELOW_THRESHOLD",
        "NO_PROGRESS_LIMIT",
        "DUPLICATE_MESSAGE_ID",
        "NEXT_SLICE_UNDETERMINED",
    ):
        assert code in res["reasons"], (code, res["reasons"])

    # Stale quota & in_round threshold
    quota["accounts"] = {
        "acc_aud": {
            "source": "antigravity_api",
            "checked_at": (now_tw - datetime.timedelta(minutes=30)).isoformat(),
            "remaining": 15,
        },
        "acc_so": {
            "source": "claude_api",
            "checked_at": (now_tw - datetime.timedelta(seconds=10)).isoformat(),
            "remaining": 9,
        },
    }
    state["phase"] = "in_round"
    state["message_id"] = "BAD-ID"
    _save(files, state=state, quota=quota, tb="**LOOP_NEXT**：A\n**LOOP_NEXT**：B\n")
    res2 = _eval(files, now_tw)
    for code in ("QUOTA_STALE", "QUOTA_BELOW_THRESHOLD", "MESSAGE_ID_INVALID", "TASKBOARD_LOOP_NEXT_DUPLICATE"):
        assert code in res2["reasons"], (code, res2["reasons"])

    # Taskboard mismatch & placeholder
    _save(files, tb="**LOOP_NEXT**：UNKNOWN\n")
    assert "NEXT_SLICE_UNDETERMINED" in _eval(files, now_tw)["reasons"]
    _save(files, tb="**LOOP_NEXT**：OTHER-TASK\n")
    assert "TASKBOARD_ORDER_MISMATCH" in _eval(files, now_tw)["reasons"]


def test_mut_fast_loop_gate_nb31_nb32_nb33_c8_hardening(tmp_path: Path, monkeypatch):
    # NB31 + C8: channel/target_role allowlist (group excludes USER) and EXEC guards on EVERY channel
    assert lg.ALLOWED_CHANNEL_ROLES["group"] == frozenset({"SO", "AUD", "EXEC"})
    assert "USER" not in lg.ALLOWED_CHANNEL_ROLES["group"]

    night_dt = datetime.datetime(2026, 12, 29, 23, 30, 0, tzinfo=TZ_TW)
    for ch in ("group", "aud_so"):
        _, cfg, state, quota, tb, pass_doc, payload, files = _make_base_inputs(tmp_path / f"ch_{ch}", channel=ch, now=night_dt)
        cfg["switches"][ch]["night"] = True
        cfg["switches"][ch]["day"] = True
        state["target_role"] = "EXEC"
        state["user_new_instruction_since_pass"] = True
        _save(files, cfg=cfg, state=state, quota=quota, tb=tb, pass_doc=pass_doc)
        res = _eval(files, night_dt, with_pass=False)
        assert "CHANNEL_ROLE_MISMATCH" in res["reasons"] if ch == "aud_so" else "CHANNEL_ROLE_MISMATCH" not in res["reasons"]
        assert "EXECUTOR_NIGHT_OFF" in res["reasons"]
        assert "PASS_MISSING" in res["reasons"]
        assert "PAYLOAD_MISSING" in res["reasons"]
        assert "PASS_INVALIDATED_BY_USER_INSTRUCTION" in res["reasons"]
        assert res["rules_verdict"] == "STOP"

    # Valid group + EXEC in daytime with pass & payload -> GO
    now_tw, cfg_g, st_g, q_g, tb_g, p_g, _pl_g, f_g = _make_base_inputs(tmp_path / "grp_ok", channel="group")
    cfg_g["switches"]["group"]["day"] = True
    st_g["target_role"] = "EXEC"
    _save(f_g, cfg=cfg_g, state=st_g, quota=q_g, tb=tb_g, pass_doc=p_g)
    assert _eval(f_g, now_tw, with_pass=True)["rules_verdict"] == "GO"

    # group + USER MUST fail CHANNEL_ROLE_MISMATCH (C8)
    st_gu = dict(st_g, target_role="USER")
    _save(f_g, state=st_gu)
    assert "CHANNEL_ROLE_MISMATCH" in _eval(f_g, now_tw, with_pass=False)["reasons"]

    # exec_aud + AUD valid; exec_aud + SO invalid
    _, c_ea, s_ea, q_ea, tb_ea, p_ea, _pl_ea, f_ea = _make_base_inputs(tmp_path / "ea", channel="exec_aud")
    s_ea["target_role"] = "AUD"
    _save(f_ea, cfg=c_ea, state=s_ea, quota=q_ea, tb=tb_ea, pass_doc=p_ea)
    assert _eval(f_ea, now_tw)["rules_verdict"] == "GO"
    _save(f_ea, state=dict(s_ea, target_role="SO"))
    assert "CHANNEL_ROLE_MISMATCH" in _eval(f_ea, now_tw)["reasons"]

    # NB32: MSG_ID_RE accepts EXEC and still rejects unknown roles
    assert lg.MSG_ID_RE.fullmatch("M-261229-1500-EXEC-1") is not None
    assert lg.MSG_ID_RE.fullmatch("M-261229-1500-BOT-1") is None
    st_ex = dict(s_ea, message_id="M-261229-1500-EXEC-2")
    _save(f_ea, state=st_ex)
    assert "MESSAGE_ID_INVALID" not in _eval(f_ea, now_tw)["reasons"]

    # NB33 #1/#2: future cleared_at and future antigravity_terms_checked_date rejected; equal-to-now allowed
    _, c_f, s_f, q_f, tb_f, p_f, _pl_f, f_f = _make_base_inputs(tmp_path / "fut", channel="aud_so")
    c_f["antigravity_terms_checked_date"] = (now_tw.date() + datetime.timedelta(days=1)).isoformat()
    s_f["last_stop"] = {
        "stopped_at": (now_tw - datetime.timedelta(minutes=5)).isoformat(),
        "cleared_by": "USER",
        "cleared_at": (now_tw + datetime.timedelta(seconds=1)).isoformat(),
    }
    _save(f_f, cfg=c_f, state=s_f, quota=q_f, tb=tb_f, pass_doc=p_f)
    res_f = _eval(f_f, now_tw)
    assert "CONFIG_TERMS_DATE_INVALID" in res_f["reasons"]
    assert "STOP_CLEAR_INVALID" in res_f["reasons"]
    c_f["antigravity_terms_checked_date"] = now_tw.date().isoformat()
    s_f["last_stop"]["cleared_at"] = now_tw.isoformat()
    _save(f_f, cfg=c_f, state=s_f)
    res_eq = _eval(f_f, now_tw)
    assert "CONFIG_TERMS_DATE_INVALID" not in res_eq["reasons"]
    assert "STOP_CLEAR_INVALID" not in res_eq["reasons"]

    # NB33 #4: A-B-A-B oscillation triggers NO_PROGRESS_LIMIT; A-B-A, A-B-C-B, and empty strings do not
    for hist, should_stop in (
        (["A", "B", "A", "B"], True),
        (["Z", "A", "B", "A", "B"], True),
        (["A", "B", "A"], False),
        (["A", "B", "A", "C"], False),
        (["A", "B", "C", "B"], False),
        (["A", "", "A", ""], False),
        (["", "B", "", "B"], False),
    ):
        _save(f_f, state=dict(s_f, last_stop=None, consecutive_no_progress=0, progress_history=hist))
        got = "NO_PROGRESS_LIMIT" in _eval(f_f, now_tw)["reasons"]
        assert got is should_stop, (hist, got)

    # NB33 #5: Deeply nested JSON (including RecursionError) and list-typed fields never raise from evaluate_loop_gate
    f_f["cfg"].write_text('{"a":' * 2000 + "1" + "}" * 2000, encoding="utf-8", newline="\n")
    with monkeypatch.context() as mp:
        def _boom(*_a, **_kw):
            raise RecursionError("max nesting")
        mp.setattr(lg.json, "loads", _boom)
        res_deep = _eval(f_f, now_tw)
    assert res_deep["verdict"] == "STOP" and "CONFIG_INVALID_JSON" in res_deep["reasons"]
    f_f["cfg"].write_text("[" * 2000 + "]" * 2000, encoding="utf-8", newline="\n")
    res_arr = _eval(f_f, now_tw)
    assert res_arr["verdict"] == "STOP" and "CONFIG_NOT_OBJECT" in res_arr["reasons"]

    _save(f_f, cfg=dict(c_f, antigravity_terms_checked_date=now_tw.date().isoformat()))
    bad_list_state = dict(s_f, channel=["aud_so"], phase=["before_round"], action_kind=["relay"], target_role=["SO"])
    _save(f_f, state=bad_list_state)
    res_lists = _eval(f_f, now_tw)
    for code in ("CHANNEL_INVALID", "STATE_PHASE_INVALID", "STATE_TARGET_ROLE_INVALID"):
        assert code in res_lists["reasons"], (code, res_lists["reasons"])
    _save(f_f, state=dict(s_f, action_kind=["relay"]))
    assert "ACTION_NOT_ALLOWED" in _eval(f_f, now_tw)["reasons"]
    q_list_src = {"schema_version": 1, "accounts": {
        "acc_aud": {"source": ["antigravity_api"], "checked_at": now_tw.isoformat(), "remaining": 80},
        "acc_so": {"source": "claude_api", "checked_at": now_tw.isoformat(), "remaining": 80},
    }}
    _save(f_f, state=dict(s_f, last_stop=None), quota=q_list_src)
    assert "QUOTA_SOURCE_FORBIDDEN" in _eval(f_f, now_tw)["reasons"]


def test_mut_fast_loop_gate_strict_json_and_cli_no_now_flag(tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch):
    now_tw, _cfg, _state, _quota, _tb, _p, _pl, files = _make_base_inputs(tmp_path)
    # Duplicate key rejected
    files["cfg"].write_text('{"schema_version": 1, "schema_version": 1}', encoding="utf-8", newline="\n")
    res_dup = _eval(files, now_tw)
    assert res_dup["verdict"] == "STOP" and "JSON_DUPLICATE_KEY" in res_dup["reasons"]

    # NaN / Infinity rejected
    files["cfg"].write_text('{"x": NaN}', encoding="utf-8", newline="\n")
    assert "JSON_FORBIDDEN_CONSTANT" in _eval(files, now_tw)["reasons"]

    # Non-dict JSON rejected
    files["cfg"].write_text("[]", encoding="utf-8", newline="\n")
    assert "CONFIG_NOT_OBJECT" in _eval(files, now_tw)["reasons"]

    # CLI has NO --now flag and always emits canonical STOP line with rc=2
    rc_now = lg.main([
        "evaluate",
        "--config", str(files["cfg"]),
        "--state", str(files["state"]),
        "--quota", str(files["quota"]),
        "--taskboard", str(files["tb"]),
        "--now", now_tw.isoformat(),
    ])
    out_now = capsys.readouterr().out.strip()
    assert rc_now == 2 and "LOOP_GATE verdict=STOP" in out_now and "INVALID_ARGS" in out_now

    # CLI missing --taskboard fails closed with rc=2
    rc_mtb = lg.main([
        "evaluate",
        "--config", str(files["cfg"]),
        "--state", str(files["state"]),
        "--quota", str(files["quota"]),
    ])
    out_mtb = capsys.readouterr().out.strip()
    assert rc_mtb == 2 and "LOOP_GATE verdict=STOP" in out_mtb and "INVALID_ARGS" in out_mtb

    # CLI --json emits structured payload with stage lock & authorization=NONE (fixed day & night clocks)
    for fixed_tw in (datetime.datetime(2026, 12, 30, 10, 30, tzinfo=TZ_TW), datetime.datetime(2026, 12, 30, 23, 30, tzinfo=TZ_TW)):
        now_tw2, cfg2, st2, q2, tb2, _p2, _pl2, f2 = _make_base_inputs(tmp_path / f"cli_{fixed_tw.hour}", now=fixed_tw)
        cfg2["switches"]["aud_so"]["night"] = True
        cfg2["switches"]["aud_so"]["day"] = True
        monkeypatch.setattr(lg, "_now_taipei", lambda _dt=fixed_tw: _dt)
        for acc in q2["accounts"].values():
            acc["checked_at"] = (fixed_tw - datetime.timedelta(seconds=5)).isoformat()
        _save(f2, cfg=cfg2, state=st2, quota=q2, tb=tb2)
        rc_j = lg.main([
            "evaluate",
            "--config", str(f2["cfg"]),
            "--state", str(f2["state"]),
            "--quota", str(f2["quota"]),
            "--taskboard", str(f2["tb"]),
            "--json",
        ])
        payload_j = json.loads(capsys.readouterr().out)
        assert rc_j == 2
        assert payload_j["verdict"] == "STOP"
        assert payload_j["stage"] == "B1"
        assert payload_j["authorization"] == "NONE"
        assert len(payload_j["config_sha256"]) == 64
        assert "LOOP_STAGE_NOT_ENABLED" in payload_j["reasons"]

    # Current repo TASKBOARD.md has no **LOOP_NEXT**： line yet -> STOP NEXT_SLICE_UNDETERMINED
    rc_repo = lg.main([
        "evaluate",
        "--config", str(f2["cfg"]),
        "--state", str(f2["state"]),
        "--quota", str(f2["quota"]),
        "--taskboard", str(REPO_ROOT / "docs" / "TASKBOARD.md"),
    ])
    out_repo = capsys.readouterr().out.strip()
    assert rc_repo == 2 and "NEXT_SLICE_UNDETERMINED" in out_repo


def test_mut_fast_loop_gate_helpers_and_full_boundary_matrix(tmp_path: Path, monkeypatch, capsys):
    # GateInputError message preserved
    err = lg.GateInputError("BOOM")
    assert str(err) == "BOOM" and err.code == "BOOM"

    # Strict primitive helpers (use `is` to kill return None)
    for good_n in (0, 1, -2, 1.5, 0.0):
        assert lg._is_num(good_n) is True
    for bad_n in (True, False, "1", None, float("nan"), float("inf"), float("-inf")):
        assert lg._is_num(bad_n) is False
    assert lg._is_str("x") is True
    assert lg._is_str("  ") is False and lg._is_str(123) is False and lg._is_str(None) is False
    assert lg._is_v1({"schema_version": 1}) is True
    assert lg._is_v1({"schema_version": True}) is False
    assert lg._is_v1({"schema_version": 2}) is False
    assert lg._is_v1({}) is False
    assert lg._is_str_list("nope", allow_empty=True, nonempty_items=False) is False
    assert lg._is_str_list([], allow_empty=False, nonempty_items=True) is False
    assert lg._is_str_list([], allow_empty=True, nonempty_items=True) is True
    assert lg._is_str_list(["  "], allow_empty=False, nonempty_items=True) is False
    assert lg._is_str_list([""], allow_empty=True, nonempty_items=False) is True
    assert lg._parse_valid_date(20261229) is None
    assert lg._parse_valid_date("2026-1-1") is None
    assert lg._parse_valid_date("20261229") is None
    assert lg._parse_valid_date("2026-02-30") is None
    assert lg._parse_valid_date("2026-12-29") == datetime.date(2026, 12, 29)

    # _parse_iso_tz edge cases (non-str, naive, tzinfo returning None utcoffset)
    class _NullOffsetTZ(datetime.tzinfo):
        def utcoffset(self, dt):
            return None
        def tzname(self, dt):
            return None
        def dst(self, dt):
            return None

    assert lg._parse_iso_tz(123) is None
    assert lg._parse_iso_tz("2026-12-29T14:00:00") is None
    assert lg._parse_iso_tz("2026-12-29T14:00:00Z") == datetime.datetime(2026, 12, 29, 22, 0, 0, tzinfo=TZ_TW)

    # _compute_period exact boundaries including start==end direct call
    def _at(hour: int) -> datetime.datetime:
        return datetime.datetime(2026, 12, 29, hour, 0, 0, tzinfo=TZ_TW)

    assert lg._compute_period(_at(0), 1, 6) == "day"
    assert lg._compute_period(_at(1), 1, 6) == "night"
    assert lg._compute_period(_at(5), 1, 6) == "night"
    assert lg._compute_period(_at(6), 1, 6) == "day"
    assert lg._compute_period(_at(22), 23, 7) == "day"
    assert lg._compute_period(_at(23), 23, 7) == "night"
    assert lg._compute_period(_at(6), 23, 7) == "night"
    assert lg._compute_period(_at(7), 23, 7) == "day"
    assert lg._compute_period(_at(5), 5, 5) == "night"

    # _check_keys missing/unknown/ok bool returns (test unknown-only too)
    rs: list[str] = []
    assert lg._check_keys({"a": 1}, frozenset({"a"}), "P", rs) is True and rs == []
    assert lg._check_keys({"a": 1, "extra": 2}, frozenset({"a"}), "P", rs) is False and rs == ["P_UNKNOWN_KEY"]
    rs.clear()
    assert lg._check_keys({"b": 1}, frozenset({"a"}), "P", rs) is False
    assert "P_UNKNOWN_KEY" in rs and "P_MISSING_KEY" in rs

    # _format_summary empty reasons -> NONE; _finalize_result STOP when stage ENABLED
    monkeypatch.setattr(lg, "LOOP_STAGE", "ENABLED")
    fin_go = lg._finalize_result([], "A" * 64)
    assert fin_go["verdict"] == "GO" and "reasons=NONE" in lg._format_summary(fin_go)
    fin_stop = lg._finalize_result(["X"], "A" * 64)
    assert fin_stop["verdict"] == "STOP" and "reasons=X" in lg._format_summary(fin_stop)
    monkeypatch.setattr(lg, "LOOP_STAGE", "B1")

    # Config / state structural invalid branches (each sub-object non-dict / missing / boundary)
    now_tw, cfg, state, quota, _tb, pass_doc, payload, files = _make_base_inputs(tmp_path / "m1", channel="aud_exec")
    for label, mut, want in (
        ("sw_nondict", lambda c: c.__setitem__("switches", []), "CONFIG_SWITCHES_INVALID"),
        ("sw_ch_nondict", lambda c: c["switches"].__setitem__("aud_so", []), "CONFIG_SWITCHES_INVALID"),
        ("sw_ch_miss", lambda c: c["switches"].pop("group"), "CONFIG_SWITCHES_MISSING_KEY"),
        ("sw_pd_miss", lambda c: c["switches"]["aud_so"].pop("day"), "CONFIG_SWITCH_PERIOD_MISSING_KEY"),
        ("sw_pd_nonbool", lambda c: c["switches"]["aud_so"].__setitem__("day", 1), "CONFIG_SWITCHES_INVALID"),
        ("nw_nondict", lambda c: c.__setitem__("night_window", []), "CONFIG_NIGHT_WINDOW_INVALID"),
        ("nw_sh_bool", lambda c: c.__setitem__("night_window", {"start_hour": True, "end_hour": 7}), "CONFIG_NIGHT_WINDOW_INVALID"),
        ("nw_eh_bool", lambda c: c.__setitem__("night_window", {"start_hour": 23, "end_hour": False}), "CONFIG_NIGHT_WINDOW_INVALID"),
        ("nw_sh_neg", lambda c: c.__setitem__("night_window", {"start_hour": -1, "end_hour": 7}), "CONFIG_NIGHT_WINDOW_INVALID"),
        ("nw_sh_24", lambda c: c.__setitem__("night_window", {"start_hour": 24, "end_hour": 7}), "CONFIG_NIGHT_WINDOW_INVALID"),
        ("nw_eh_neg", lambda c: c.__setitem__("night_window", {"start_hour": 2, "end_hour": -1}), "CONFIG_NIGHT_WINDOW_INVALID"),
        ("nw_eh_24", lambda c: c.__setitem__("night_window", {"start_hour": 2, "end_hour": 24}), "CONFIG_NIGHT_WINDOW_INVALID"),
        ("lim_nondict", lambda c: c.__setitem__("limits", []), "CONFIG_LIMIT_MISSING"),
        ("lim_bool", lambda c: c["limits"].__setitem__("max_rounds", True), "CONFIG_LIMIT_INVALID"),
        ("qp_nondict", lambda c: c.__setitem__("quota_policy", []), "CONFIG_QUOTA_POLICY_INVALID"),
        ("qp_age_bool", lambda c: c["quota_policy"].__setitem__("max_age_sec", True), "CONFIG_QUOTA_POLICY_INVALID"),
        ("qp_age_zero", lambda c: c["quota_policy"].__setitem__("max_age_sec", 0), "CONFIG_QUOTA_POLICY_INVALID"),
        ("qp_thr_neg", lambda c: c["quota_policy"].__setitem__("min_remaining_to_start", -1), "CONFIG_QUOTA_POLICY_INVALID"),
        ("qp_thr_bool", lambda c: c["quota_policy"].__setitem__("min_remaining_running", False), "CONFIG_QUOTA_POLICY_INVALID"),
        ("qp_req_nondict", lambda c: c["quota_policy"].__setitem__("required_accounts_by_channel", []), "CONFIG_QUOTA_ACCOUNTS_INVALID"),
        ("qp_req_miss", lambda c: c["quota_policy"]["required_accounts_by_channel"].pop("group"), "CONFIG_QUOTA_CHANNELS_MISSING_KEY"),
        ("qp_req_empty", lambda c: c["quota_policy"]["required_accounts_by_channel"].__setitem__("group", []), "CONFIG_QUOTA_ACCOUNTS_INVALID"),
        ("qp_req_ws", lambda c: c["quota_policy"]["required_accounts_by_channel"].__setitem__("group", ["  "]), "CONFIG_QUOTA_ACCOUNTS_INVALID"),
        ("mcnp_bool", lambda c: c.__setitem__("max_consecutive_no_progress", True), "CONFIG_NO_PROGRESS_LIMIT_INVALID"),
        ("mcnp_zero", lambda c: c.__setitem__("max_consecutive_no_progress", 0), "CONFIG_NO_PROGRESS_LIMIT_INVALID"),
    ):
        c_copy = json.loads(json.dumps(cfg))
        mut(c_copy)
        r_list: list[str] = []
        assert lg._check_config(c_copy, now_tw, r_list) is False, label
        assert want in r_list, (label, r_list)

    # Valid boundary values for config (sh=0, eh=23 and sh=23, eh=0, mcnp=1, min_remaining=0, max_age_sec=1, checked_date set)
    c_bnd = json.loads(json.dumps(cfg))
    c_bnd["night_window"] = {"start_hour": 0, "end_hour": 23}
    c_bnd["max_consecutive_no_progress"] = 1
    c_bnd["quota_policy"]["max_age_sec"] = 1
    c_bnd["quota_policy"]["min_remaining_to_start"] = 0
    c_bnd["quota_policy"]["min_remaining_running"] = 0
    c_bnd["antigravity_terms_checked_date"] = "2026-12-29"
    r_ok: list[str] = []
    assert lg._check_config(c_bnd, now_tw, r_ok) is True and r_ok == []
    c_bnd["night_window"] = {"start_hour": 23, "end_hour": 0}
    assert lg._check_config(c_bnd, now_tw, r_ok) is True and r_ok == []
    c_uk = dict(cfg, extra_cfg=1)
    r_uk: list[str] = []
    assert lg._check_config(c_uk, now_tw, r_uk) is False and "CONFIG_UNKNOWN_KEY" in r_uk

    # Valid state boundary values: empty lists & empty string item in progress_history
    s_bnd = json.loads(json.dumps(state))
    s_bnd["seen_message_ids"] = []
    s_bnd["progress_history"] = [""]
    s_bnd["used_payload_sha256"] = []
    r_sok: list[str] = []
    assert lg._check_state(s_bnd, now_tw, r_sok) is True and r_sok == []
    s_uk = dict(state, extra_st=1)
    r_suk: list[str] = []
    assert lg._check_state(s_uk, now_tw, r_suk) is False and "STATE_UNKNOWN_KEY" in r_suk

    # cleared_by != USER with valid cleared_at > stopped_at MUST fail
    s_ai = json.loads(json.dumps(state))
    s_ai["last_stop"] = {
        "stopped_at": (now_tw - datetime.timedelta(minutes=20)).isoformat(),
        "cleared_by": "AI",
        "cleared_at": (now_tw - datetime.timedelta(minutes=5)).isoformat(),
    }
    r_ai: list[str] = []
    assert lg._check_state(s_ai, now_tw, r_ai) is False and "STOP_CLEAR_INVALID" in r_ai

    # State invalid branches
    for label, mut, want in (
        ("st_schema", lambda s: s.__setitem__("schema_version", 2), "STATE_SCHEMA_INVALID"),
        ("st_int_bool", lambda s: s.__setitem__("rounds_used", True), "STATE_COUNTER_INVALID"),
        ("st_int_neg", lambda s: s.__setitem__("messages_used", -1), "STATE_COUNTER_INVALID"),
        ("st_num_bool", lambda s: s.__setitem__("minutes_used", False), "STATE_COUNTER_INVALID"),
        ("st_num_neg", lambda s: s.__setitem__("daily_usage_used", -0.1), "STATE_COUNTER_INVALID"),
        ("st_list_bad", lambda s: s.__setitem__("seen_message_ids", [1]), "STATE_LIST_INVALID"),
        ("st_sha_bad", lambda s: s.__setitem__("used_payload_sha256", ["not-hex"]), "STATE_USED_SHA_INVALID"),
        ("st_sha_empty_str", lambda s: s.__setitem__("used_payload_sha256", [""]), "STATE_USED_SHA_INVALID"),
        ("st_sha_nonstr", lambda s: s.__setitem__("used_payload_sha256", [123]), "STATE_LIST_INVALID"),
        ("st_ls_nondict", lambda s: s.__setitem__("last_stop", []), "STOP_CLEAR_INVALID"),
        ("st_ls_bad_st", lambda s: s.__setitem__("last_stop", {"stopped_at": "bad", "cleared_by": "USER", "cleared_at": now_tw.isoformat()}), "STOP_CLEAR_INVALID"),
        ("st_ls_bad_cl", lambda s: s.__setitem__("last_stop", {"stopped_at": now_tw.isoformat(), "cleared_by": "USER", "cleared_at": "bad"}), "STOP_CLEAR_INVALID"),
    ):
        s_copy = json.loads(json.dumps(state))
        mut(s_copy)
        r_list = []
        assert lg._check_state(s_copy, now_tw, r_list) is False, label
        assert want in r_list, (label, r_list)
        if label == "st_sha_empty_str":
            assert "STATE_LIST_INVALID" not in r_list, r_list

    # Only state invalid (cfg valid) -> evaluate_loop_gate returns early on st_ok=False
    bad_st = dict(state, channel="bogus")
    _save(files, cfg=cfg, state=bad_st, quota=quota)
    res_st_only = _eval(files, now_tw, with_pass=True)
    assert "CHANNEL_INVALID" in res_st_only["reasons"] and res_st_only["period"] is None

    # Only cfg invalid (st valid) -> evaluate_loop_gate returns early on cfg_ok=False
    bad_cfg = dict(cfg, enabled_by="AI")
    _save(files, cfg=bad_cfg, state=state, quota=quota)
    res_cfg_only = _eval(files, now_tw, with_pass=True)
    assert "NOT_USER_ENABLED" in res_cfg_only["reasons"] and res_cfg_only["period"] is None

    # Quota branches: missing key, bad schema, accounts non-dict, entry missing key, bad ts, exact boundaries
    for label, q_obj, phase, want in (
        ("q_schema", {"schema_version": 2, "accounts": {}}, "before_round", "QUOTA_SCHEMA_INVALID"),
        ("q_miss", {"schema_version": 1}, "before_round", "QUOTA_MISSING_KEY"),
        ("q_acc_nondict", {"schema_version": 1, "accounts": []}, "before_round", "QUOTA_ACCOUNTS_INVALID"),
        ("q_entry_miss", {"schema_version": 1, "accounts": {"acc_aud": {"source": "antigravity_api"}, "acc_exec": {"source": "antigravity_api", "checked_at": now_tw.isoformat(), "remaining": 50}}}, "before_round", "QUOTA_ENTRY_MISSING_KEY"),
        ("q_ts_bad", {"schema_version": 1, "accounts": {"acc_aud": {"source": "antigravity_api", "checked_at": "naive", "remaining": 50}, "acc_exec": {"source": "antigravity_api", "checked_at": now_tw.isoformat(), "remaining": 50}}}, "before_round", "QUOTA_TIMESTAMP_INVALID"),
        ("q_rem_neg", {"schema_version": 1, "accounts": {"acc_aud": {"source": "antigravity_api", "checked_at": now_tw.isoformat(), "remaining": -1}, "acc_exec": {"source": "antigravity_api", "checked_at": now_tw.isoformat(), "remaining": 50}}}, "before_round", "QUOTA_REMAINING_INVALID"),
        ("q_rem_bool", {"schema_version": 1, "accounts": {"acc_aud": {"source": "antigravity_api", "checked_at": now_tw.isoformat(), "remaining": True}, "acc_exec": {"source": "antigravity_api", "checked_at": now_tw.isoformat(), "remaining": 50}}}, "before_round", "QUOTA_REMAINING_INVALID"),
        ("q_in_round_low", {"schema_version": 1, "accounts": {"acc_aud": {"source": "antigravity_api", "checked_at": now_tw.isoformat(), "remaining": 9}, "acc_exec": {"source": "antigravity_api", "checked_at": now_tw.isoformat(), "remaining": 50}}}, "in_round", "QUOTA_BELOW_THRESHOLD"),
    ):
        st_q = dict(state, phase=phase)
        r_q: list[str] = []
        lg._check_quota(q_obj, cfg, st_q, now_tw, r_q)
        assert want in r_q, (label, r_q)

    # Exact valid quota boundaries: checked_at == now, age == max_age, remaining == threshold, before_round uses 20, in_round uses 10, remaining == 0 with threshold 0
    q_bnd = {
        "schema_version": 1,
        "accounts": {
            "acc_aud": {"source": "antigravity_api", "checked_at": now_tw.isoformat(), "remaining": 20},
            "acc_exec": {"source": "antigravity_api", "checked_at": (now_tw - datetime.timedelta(seconds=600)).isoformat(), "remaining": 20},
        },
    }
    r_qb: list[str] = []
    lg._check_quota(q_bnd, cfg, dict(state, phase="before_round"), now_tw, r_qb)
    assert r_qb == []
    q_bnd["accounts"]["acc_aud"]["remaining"] = 10
    r_qi: list[str] = []
    lg._check_quota(q_bnd, cfg, dict(state, phase="in_round"), now_tw, r_qi)
    assert r_qi == []
    c_zero = json.loads(json.dumps(cfg))
    c_zero["quota_policy"]["min_remaining_to_start"] = 0
    q_bnd["accounts"]["acc_aud"]["remaining"] = 0
    r_qz: list[str] = []
    lg._check_quota(q_bnd, c_zero, dict(state, phase="before_round"), now_tw, r_qz)
    assert r_qz == []

    # Pass branches: invalid allowed_tasks ([] and ["  "]), bad timestamps, expires_at == issued_at
    for bad_tasks in ([], ["  "]):
        bp = tmp_path / "m1" / "bad_pass.json"
        bp.write_text(json.dumps(dict(pass_doc, allowed_tasks=bad_tasks)), encoding="utf-8", newline="\n")
        rp: list[str] = []
        lg._check_pass_and_payload(bp, files["payload"], state, now_tw, rp)
        assert "PASS_INVALID" in rp and "PASS_SCOPE_MISMATCH" not in rp
    bp_ts = tmp_path / "m1" / "bad_ts_pass.json"
    bp_ts.write_text(json.dumps(dict(pass_doc, issued_at="bad")), encoding="utf-8", newline="\n")
    rp_ts: list[str] = []
    lg._check_pass_and_payload(bp_ts, files["payload"], state, now_tw, rp_ts)
    assert "PASS_TIMESTAMP_INVALID" in rp_ts
    bp_ts.write_text(json.dumps(dict(pass_doc, expires_at="bad")), encoding="utf-8", newline="\n")
    rp_ts2: list[str] = []
    lg._check_pass_and_payload(bp_ts, files["payload"], state, now_tw, rp_ts2)
    assert "PASS_TIMESTAMP_INVALID" in rp_ts2
    bp_ts.write_text(json.dumps(dict(pass_doc, issued_at=now_tw.isoformat(), expires_at=now_tw.isoformat())), encoding="utf-8", newline="\n")
    rp_eq: list[str] = []
    lg._check_pass_and_payload(bp_ts, files["payload"], state, now_tw, rp_eq)
    assert "PASS_WINDOW_INVALID" in rp_eq

    # evaluate_loop_gate remaining branches: tzinfo with utcoffset() is None, executor_night_enabled=True,
    # G7 (rounds_used==1 with max_rounds==1, involves_antigravity=False, rechecked=True w/ date=None, rechecked=True w/ date),
    # G10 (same_tail w/ empty str, non-identical tail, msg_id="")
    res_null_tz = _eval(files, datetime.datetime(2026, 12, 29, 14, 0, 0, tzinfo=_NullOffsetTZ()))
    assert "CLOCK_NAIVE" in res_null_tz["reasons"]

    night_dt = datetime.datetime(2026, 12, 29, 23, 30, 0, tzinfo=TZ_TW)
    _, c_en, s_en, q_en, _t, p_en, _pl, f_en = _make_base_inputs(tmp_path / "en", channel="aud_exec", now=night_dt)
    c_en["switches"]["aud_exec"]["night"] = True
    c_en["executor_night_enabled"] = True
    _save(f_en, cfg=c_en, state=s_en, quota=q_en, pass_doc=p_en)
    assert _eval(f_en, night_dt, with_pass=True)["rules_verdict"] == "GO"

    # G7: rounds_used=1 with max_rounds=1 requires terms recheck; max_rounds=2 with rounds_used=0 also requires; date set w/ rechecked=False still fails
    s_g7 = dict(state, rounds_used=1)
    _save(files, cfg=cfg, state=s_g7, quota=quota, pass_doc=pass_doc)
    assert "TERMS_RECHECK_REQUIRED" in _eval(files, now_tw, with_pass=True)["reasons"]
    c_g7_mr2 = json.loads(json.dumps(cfg))
    c_g7_mr2["limits"]["max_rounds"] = 2
    _save(files, cfg=c_g7_mr2, state=state)
    assert "TERMS_RECHECK_REQUIRED" in _eval(files, now_tw, with_pass=True)["reasons"]
    c_g7_noflag = json.loads(json.dumps(c_g7_mr2))
    c_g7_noflag["antigravity_terms_checked_date"] = "2026-12-29"
    _save(files, cfg=c_g7_noflag, state=state)
    assert "TERMS_RECHECK_REQUIRED" in _eval(files, now_tw, with_pass=True)["reasons"]
    c_g7_nodate = json.loads(json.dumps(cfg))
    c_g7_nodate["antigravity_terms_rechecked_by_user"] = True
    c_g7_nodate["antigravity_terms_checked_date"] = None
    _save(files, cfg=c_g7_nodate, state=s_g7)
    assert "TERMS_RECHECK_REQUIRED" in _eval(files, now_tw, with_pass=True)["reasons"]
    c_g7_ok = json.loads(json.dumps(c_g7_nodate))
    c_g7_ok["antigravity_terms_checked_date"] = "2026-12-29"
    _save(files, cfg=c_g7_ok)
    assert "TERMS_RECHECK_REQUIRED" not in _eval(files, now_tw, with_pass=True)["reasons"]
    s_noag = dict(state, rounds_used=1, involves_antigravity=False)
    _save(files, cfg=cfg, state=s_noag)
    assert "TERMS_RECHECK_REQUIRED" not in _eval(files, now_tw, with_pass=True)["reasons"]

    # G10: empty string tail is NOT treated as same_tail; identical non-empty tail IS; consecutive_no_progress==3 IS; msg_id="" IS invalid
    s_np_empty = dict(state, consecutive_no_progress=0, progress_history=["", "", ""])
    _save(files, cfg=cfg, state=s_np_empty)
    assert "NO_PROGRESS_LIMIT" not in _eval(files, now_tw, with_pass=True)["reasons"]
    s_np_diff = dict(state, consecutive_no_progress=0, progress_history=["a", "b", "b"])
    _save(files, state=s_np_diff)
    assert "NO_PROGRESS_LIMIT" not in _eval(files, now_tw, with_pass=True)["reasons"]
    s_np_same = dict(state, consecutive_no_progress=0, progress_history=["x", "x", "x"])
    _save(files, state=s_np_same)
    assert "NO_PROGRESS_LIMIT" in _eval(files, now_tw, with_pass=True)["reasons"]
    s_np_cnt = dict(state, consecutive_no_progress=3, progress_history=["a", "b", "c"])
    _save(files, state=s_np_cnt)
    assert "NO_PROGRESS_LIMIT" in _eval(files, now_tw, with_pass=True)["reasons"]
    s_msg_empty = dict(state, message_id="")
    _save(files, state=s_msg_empty)
    assert "MESSAGE_ID_INVALID" in _eval(files, now_tw, with_pass=True)["reasons"]
    s_msg_int = dict(state, message_id=123)
    _save(files, state=s_msg_int)
    assert "MESSAGE_ID_INVALID" in _eval(files, now_tw, with_pass=True)["reasons"]

    # CLI: argv=None via monkeypatch, --pass-file & --payload, LOOP_STAGE=ENABLED returns rc=0 (fixed day & night clocks)
    orig_now_taipei = lg._now_taipei
    monkeypatch.setattr(lg, "LOOP_STAGE", "ENABLED")
    for fixed_go in (datetime.datetime(2026, 12, 30, 10, 30, tzinfo=TZ_TW), datetime.datetime(2026, 12, 30, 23, 30, tzinfo=TZ_TW)):
        monkeypatch.setattr(lg, "_now_taipei", lambda _dt=fixed_go: _dt)
        _, c_cli, s_cli, q_cli, tb_cli, p_cli, pl_cli, f_cli = _make_base_inputs(tmp_path / f"cli_go_{fixed_go.hour}", channel="aud_exec", now=fixed_go)
        c_cli["switches"]["aud_exec"]["day"] = True
        c_cli["switches"]["aud_exec"]["night"] = True
        c_cli["executor_night_enabled"] = True
        _save(f_cli, cfg=c_cli, state=s_cli, quota=q_cli, tb=tb_cli, pass_doc=p_cli)
        monkeypatch.setattr(
            "sys.argv",
            [
                "loop_gate.py", "evaluate",
                "--config", str(f_cli["cfg"]),
                "--state", str(f_cli["state"]),
                "--quota", str(f_cli["quota"]),
                "--taskboard", str(f_cli["tb"]),
                "--pass-file", str(f_cli["pass"]),
                "--payload", str(f_cli["payload"]),
            ],
        )
        assert lg.main() == 0
        out_go = capsys.readouterr().out.strip()
        assert "LOOP_GATE verdict=GO" in out_go and "reasons=NONE" in out_go
    assert lg.main([]) == 2
    assert "INVALID_ARGS" in capsys.readouterr().out
    # Direct seam test on real _now_taipei (restored after monkeypatch, with deterministic datetime stub)
    monkeypatch.setattr(lg, "_now_taipei", orig_now_taipei)
    fixed_seam = datetime.datetime(2026, 12, 31, 10, 0, tzinfo=TZ_TW)
    class _FakeDT(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz == lg.TZ_TAIPEI
            return fixed_seam
    monkeypatch.setattr(lg.datetime, "datetime", _FakeDT)
    tw_now = lg._now_taipei()
    assert tw_now == fixed_seam and tw_now.utcoffset() == datetime.timedelta(hours=8)

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TD-156 + TD-158 (A1-A8) + TD-186 (C3 S_ISREG/A9 mock & real mkfifo skipped only on Windows)."""

from __future__ import annotations

import datetime
import os
import stat
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "tests"))

import aud_pipeline as ap  # noqa: E402
import run_report_gate as rrg  # noqa: E402
from test_child_pytest_helper import assert_child_returncode  # noqa: E402

RECV_ISO = "2026-12-11T10:00:00+08:00"
VALID_RR_NAME = "HHAI_AUD-GEMINI-261208_RUN-REPORT_RECV-261211-1000_261211-1205.md"


def _make_run_report_text(
    *,
    produced: str = "2026-12-11 12:05:00",
    omit_section: str | None = None,
    empty_section: str | None = None,
    swap_order: bool = False,
    extra_body: str = "",
) -> str:
    sections = [
        ("steps_timing", "## 一、各步驟起訖時間與耗時", ["- Step 1: 10:00-11:00（60 分鐘）"]),
        ("extra_mid", "## 已落盤之證據與檢查點", ["- sha256: abcd"]),
        ("bottleneck", "## 二、最耗時步驟與原因", ["- Step 2 Docker 編譯與驗證耗時 65 分。"]),
        ("remaining", "## 三、未完成事項與下輪預估", ["- 餘下步驟預估 15 分鐘。"]),
        ("second_opinion", "## 四、需要第二意見協助之處", ["- 請協助複核 D-SO。"]),
    ]
    if swap_order:
        sections[2], sections[3] = sections[3], sections[2]
    out = [f"產出時間：{produced}（台灣，UTC+8）", "# 執行進度報告", ""]
    if extra_body:
        out.append(extra_body)
    for key, hdr, body in sections:
        if key == omit_section:
            continue
        out.append(hdr)
        if key == empty_section:
            out.extend(["", "---", ""])
        else:
            out.extend(body + [""])
    return "\n".join(out) + "\n"


def _make_reply_text(
    *,
    produced: str = "2026-12-11 12:05:00",
    notice: str = "本輪工作超過 2 小時（約 125 分鐘），已另交報告：",
    rr_name: str = VALID_RR_NAME,
    include_l1: bool = True,
    include_l2: bool = True,
) -> str:
    lines = [
        f"產出時間：{produced}（台灣，UTC+8）",
        "本輪基準：HH.AI_v2｜Base=" + "a" * 40,
        "[建議推理級別：中]",
        "",
    ]
    if include_l1:
        lines.extend(["# 第一層：白話結論與你需要做的事", "", f"- **{notice}**", f"- 詳情見 {rr_name}", ""])
    if include_l2:
        lines.extend(["# 第二層：依據與細節", "", "- 細節一。", ""])
    return "\n".join(lines) + "\n"


def _write_rr(tmp_path: Path, name: str = VALID_RR_NAME, text: str | None = None) -> Path:
    p = tmp_path / name
    p.write_bytes((_make_run_report_text() if text is None else text).encode("utf-8"))
    return p


def test_over_2h_without_run_report_fails_closed(tmp_path: Path, capsys) -> None:
    """A1: elapsed > 7200s without run_report_path fails closed with RUN_REPORT_REQUIRED_OVER_2H."""
    rep_txt = _make_reply_text(produced="2026-12-11 12:00:01")
    with pytest.raises(rrg.GateError) as exc:
        rrg.check_run_report_gate(RECV_ISO, "2026-12-11T12:00:01+08:00", run_report_path=None, reply_text=rep_txt)
    assert str(exc.value) == "RUN_REPORT_REQUIRED_OVER_2H"

    rep_p = tmp_path / "reply.md"
    rep_p.write_bytes(rep_txt.encode("utf-8"))
    assert rrg.main(["check", "--recv-time", RECV_ISO, "--reply", str(rep_p)]) == 1
    assert "RUN_REPORT_GATE FAIL RUN_REPORT_REQUIRED_OVER_2H" in capsys.readouterr().out

    rr_p = _write_rr(tmp_path)
    res = rrg.check_run_report_gate(RECV_ISO, "2026-12-11T12:05:00+08:00", run_report_path=str(rr_p), reply_text=_make_reply_text())
    assert res == {"status": "OVERDUE_OK", "elapsed_sec": 7500, "remaining_sec": 0, "warning": None}


def test_approaching_2h_boundary_5400_and_7200_emits_warning(tmp_path: Path, capsys) -> None:
    """A2 + TD-156 #6/#7: Test exact 5399/5400/7200/7201 boundaries incl. UTC Z cross-timezone."""
    r_ok = rrg.check_run_report_gate(RECV_ISO, "2026-12-11T11:29:59+08:00")
    assert r_ok == {"status": "OK", "elapsed_sec": 5399, "remaining_sec": 1801, "warning": None}

    r_w1 = rrg.check_run_report_gate("2026-12-11T02:00:00Z", "2026-12-11T11:30:00+08:00")
    assert r_w1["status"] == "APPROACHING" and r_w1["elapsed_sec"] == 5400 and r_w1["remaining_sec"] == 1800
    assert r_w1["warning"] == "RUN_REPORT_GATE WARN RUN_REPORT_APPROACHING elapsed_sec=5400 remaining_sec=1800"

    r_w2 = rrg.check_run_report_gate(RECV_ISO, "2026-12-11T12:00:00+08:00")
    assert r_w2["status"] == "APPROACHING" and r_w2["elapsed_sec"] == 7200 and r_w2["remaining_sec"] == 0

    assert rrg.main(["check", "--recv-time", RECV_ISO, "--reply-time", "2026-12-11T11:30:00+08:00"]) == 0
    out = capsys.readouterr().out
    assert "RUN_REPORT_GATE WARN RUN_REPORT_APPROACHING elapsed_sec=5400 remaining_sec=1800" in out
    assert "RUN_REPORT_GATE PASS status=APPROACHING elapsed_sec=5400" in out

    # Explicit naive datetime in reply_time is rejected
    with pytest.raises(rrg.GateError) as e_dt:
        rrg.check_run_report_gate(RECV_ISO, datetime.datetime(2026, 12, 11, 11, 0, 0))
    assert str(e_dt.value) == "REPLY_TIME_INVALID"


def test_recv_time_after_reply_time_fails_closed() -> None:
    """A3: Negative elapsed_sec (-1) rejects with RECV_TIME_AFTER_REPLY; 0 passes OK."""
    assert rrg.check_run_report_gate(RECV_ISO, RECV_ISO)["status"] == "OK"
    with pytest.raises(rrg.GateError) as exc:
        rrg.check_run_report_gate(RECV_ISO, "2026-12-11T09:59:59+08:00")
    assert str(exc.value) == "RECV_TIME_AFTER_REPLY"


def test_run_report_missing_or_reordered_or_empty_section_fails(tmp_path: Path) -> None:
    """A4: 4-section RUN-REPORT missing, out-of-order, empty, fenced H2 fakeout, BOM, CR, hidden comment."""
    # Fenced fake headings before real headings must not break valid report (also non-ASCII subdir!)
    sub = tmp_path / "中文目錄 名稱"
    sub.mkdir()
    fenced_rr = _make_run_report_text(extra_body="```md\n## 二、假標題\n## 一、假標題\n```\n")
    p_ok = _write_rr(sub, text=fenced_rr)
    assert rrg.validate_run_report_file(p_ok)["name"] == VALID_RR_NAME

    for sec in ("steps_timing", "bottleneck", "remaining", "second_opinion"):
        with pytest.raises(rrg.GateError) as e_miss:
            rrg.validate_run_report_text(_make_run_report_text(omit_section=sec))
        assert str(e_miss.value) == "RUN_REPORT_SECTIONS_MISSING"

        with pytest.raises(rrg.GateError) as e_emp:
            rrg.validate_run_report_text(_make_run_report_text(empty_section=sec))
        assert str(e_emp.value) == "RUN_REPORT_SECTION_EMPTY"

    with pytest.raises(rrg.GateError) as e_ord:
        rrg.validate_run_report_text(_make_run_report_text(swap_order=True))
    assert str(e_ord.value) == "RUN_REPORT_SECTIONS_ORDER"

    for bad_txt, want in [
        (_make_run_report_text().replace("\n", "\r\n"), "RUN_REPORT_CR"),
        ("\ufeff" + _make_run_report_text(), "RUN_REPORT_BOM"),
        (_make_run_report_text(extra_body="<" + "!-- hidden -->"), "RUN_REPORT_HIDDEN_CONTENT"),
        ("產出時間：bad\n" + _make_run_report_text(), "RUN_REPORT_HEADER_INVALID"),
        ("產出時間：2026-02-30 10:00:00（台灣，UTC+8）\n", "RUN_REPORT_HEADER_INVALID"),
        (_make_run_report_text(extra_body="```text\nunclosed"), "RUN_REPORT_FENCE_UNCLOSED"),
    ]:
        with pytest.raises(rrg.GateError) as e_b:
            rrg.validate_run_report_text(bad_txt)
        assert str(e_b.value) == want

    bom_file = sub / VALID_RR_NAME
    bom_file.write_bytes(b"\xef\xbb\xbf" + _make_run_report_text().encode("utf-8"))
    with pytest.raises(rrg.GateError) as e_bf:
        rrg.validate_run_report_file(bom_file)
    assert str(e_bf.value) == "RUN_REPORT_BOM"


def test_over_2h_missing_layer1_notice_or_under_120_min_fails(tmp_path: Path) -> None:
    """A5 + Q2 tolerance + TD-156 #5: Even with valid RUN-REPORT, missing/under-120/off-by->5m notice fails."""
    rr_p = _write_rr(tmp_path)
    for bad_rep, want in [
        (_make_reply_text(include_l1=False), "RUN_REPORT_NOTICE_MISSING"),
        (_make_reply_text(notice="已完成全部檢查"), "RUN_REPORT_NOTICE_MISSING"),
        (_make_reply_text(notice="本輪工作超過 2 小時（約 119 分鐘）"), "RUN_REPORT_NOTICE_MISSING"),
        (_make_reply_text(notice="本輪工作超過 2 小時（約 131 分鐘）"), "RUN_REPORT_NOTICE_DURATION_MISMATCH"),
    ]:
        with pytest.raises(rrg.GateError) as exc:
            rrg.check_run_report_gate(RECV_ISO, "2026-12-11T12:05:00+08:00", run_report_path=str(rr_p), reply_text=bad_rep)
        assert str(exc.value) == want

    # Tolerance boundary: elapsed=7500s -> 125m; 130m (diff 5) passes, 120m (diff 5) passes, 119m fails (<120), 131m fails
    for ok_mins in (120, 125, 130):
        ok_rep = _make_reply_text(notice=f"本輪工作超過 2 小時（約 {ok_mins} 分鐘）")
        assert rrg.verify_over_2h_notice(ok_rep, run_report_name=VALID_RR_NAME, elapsed_sec=7500)["minutes"] == ok_mins


def test_over_2h_missing_run_report_filename_reference_fails(tmp_path: Path) -> None:
    """A6 + TD-156 #5: Valid RUN-REPORT + valid over-2h notice still fails if filename missing from reply."""
    rr_p = _write_rr(tmp_path)
    bad_ref = _make_reply_text(rr_name="other_file.md")
    with pytest.raises(rrg.GateError) as exc:
        rrg.check_run_report_gate(RECV_ISO, "2026-12-11T12:05:00+08:00", run_report_path=str(rr_p), reply_text=bad_ref)
    assert str(exc.value) == "RUN_REPORT_NOT_REFERENCED_IN_REPLY"


def test_proactive_run_report_under_2h_validated_and_naive_rejected(tmp_path: Path) -> None:
    """A7 + TD-156 #8: Proactive --run-report under 2h still validated; naive/missing ISO/reply rejected fail-closed."""
    bad_rr = _write_rr(tmp_path, name="HHAI_AUD-GEMINI-261208_RUN-REPORT_RECV-261211-1000_261211-1030.md",
                       text=_make_run_report_text(omit_section="remaining"))
    with pytest.raises(rrg.GateError) as e_pro:
        rrg.check_run_report_gate(RECV_ISO, "2026-12-11T10:30:00+08:00", run_report_path=str(bad_rr))
    assert str(e_pro.value) == "RUN_REPORT_SECTIONS_MISSING"

    for bad_ts in ("2026-12-11T10:00:00", "2026-12-11T10:00+08:00", "2026-12-11", "2026-02-30T10:00:00+08:00"):
        with pytest.raises(rrg.GateError) as e_ts:
            rrg.parse_aware_iso_timestamp(bad_ts)
        assert str(e_ts.value) == "RECV_TIME_INVALID"

    with pytest.raises(rrg.GateError) as e_rp:
        rrg.parse_reply_produced_time("產出時間：2026-12-11 10:00:00（UTC）\n")
    assert str(e_rp.value) == "REPLY_PRODUCED_TIME_INVALID"


def test_prior_round_run_report_filename_mismatch_fails_closed(tmp_path: Path) -> None:
    """A8 + R2: Prior-round valid RUN-REPORT or prod < recv_min fails with RUN_REPORT_NOT_THIS_ROUND."""
    old_rr = _write_rr(tmp_path, name="HHAI_AUD-GEMINI-261208_RUN-REPORT_RECV-261211-0959_261211-1205.md")
    with pytest.raises(rrg.GateError) as e1:
        rrg.check_run_report_gate(RECV_ISO, "2026-12-11T12:05:00+08:00", run_report_path=str(old_rr))
    assert str(e1.value) == "RUN_REPORT_NOT_THIS_ROUND"

    early_prod_rr = _write_rr(tmp_path, name="HHAI_AUD-GEMINI-261208_RUN-REPORT_RECV-261211-1000_261211-0959.md")
    with pytest.raises(rrg.GateError) as e2:
        rrg.check_run_report_gate(RECV_ISO, "2026-12-11T12:05:00+08:00", run_report_path=str(early_prod_rr))
    assert str(e2.value) == "RUN_REPORT_NOT_THIS_ROUND"

    for bad_name in ("not_a_report.md", "HHAI_AUD-X_RUN-REPORT_RECV-260230-1000_261211-1200.md"):
        with pytest.raises(rrg.GateError) as e3:
            rrg.parse_run_report_filename_stamps(bad_name)
        assert str(e3.value) == "RUN_REPORT_NAME_INVALID"


def test_td156_env_reparse_subprocess_and_r1_verifier_exclusion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-156 #1-#4 & R1: Env isolation under FORCE_COLOR/CI, reparse/missing guards, subprocess CLI, R1 D5 eligibility."""
    # Reparse point & unreadable / missing file guards (cross-platform)
    with pytest.raises(rrg.GateError) as e_miss:
        rrg.validate_run_report_file(tmp_path / VALID_RR_NAME)
    assert str(e_miss.value) == "RUN_REPORT_MISSING"

    dir_rr = tmp_path / VALID_RR_NAME
    dir_rr.mkdir()
    with pytest.raises(rrg.GateError) as e_dir:
        rrg.validate_run_report_file(dir_rr)
    assert str(e_dir.value) == "RUN_REPORT_UNREADABLE"

    fake_file = tmp_path / "sub" / VALID_RR_NAME
    fake_file.parent.mkdir()
    fake_file.write_bytes(_make_run_report_text().encode("utf-8"))
    orig_lstat = Path.lstat

    def _mock_reparse_lstat(self: Path):
        st = orig_lstat(self)
        if self.name == VALID_RR_NAME:
            class _Rep:
                st_mode = st.st_mode
                st_file_attributes = stat.FILE_ATTRIBUTE_REPARSE_POINT
            return _Rep()
        return st

    monkeypatch.setattr(Path, "lstat", _mock_reparse_lstat)
    with pytest.raises(rrg.GateError) as e_rep:
        rrg.validate_run_report_file(fake_file)
    assert str(e_rep.value) == "RUN_REPORT_UNREADABLE"
    monkeypatch.undo()

    raw_bad = tmp_path / "u8" / VALID_RR_NAME
    raw_bad.parent.mkdir()
    raw_bad.write_bytes(b"\xff\xfe" + _make_run_report_text().encode("utf-8"))
    with pytest.raises(rrg.GateError) as e_u8:
        rrg.validate_run_report_file(raw_bad)
    assert str(e_u8.value) == "RUN_REPORT_UNREADABLE"

    # Real subprocess CLI under polluted color + CI env (TD-156 #1 & #4)
    rr_sub = tmp_path / "cli" / VALID_RR_NAME
    rr_sub.parent.mkdir()
    rr_sub.write_bytes(_make_run_report_text().encode("utf-8"))
    rep_sub = tmp_path / "cli" / "reply.md"
    rep_sub.write_bytes(_make_reply_text().encode("utf-8"))
    cli_env = dict(os.environ, FORCE_COLOR="1", PY_COLORS="1", CLICOLOR_FORCE="1", CI="true")
    proc = subprocess.run(
        [
            sys.executable, "-B", str(REPO_ROOT / "scripts" / "run_report_gate.py"),
            "check", "--recv-time", RECV_ISO, "--reply", str(rep_sub), "--run-report", str(rr_sub),
        ],
        cwd=str(tmp_path), env=cli_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    assert_child_returncode(proc, 0)
    assert "\x1b" not in proc.stdout
    assert "RUN_REPORT_GATE PASS status=OVERDUE_OK elapsed_sec=7500" in proc.stdout

    # Also test main() default clock path when neither --reply nor --reply-time passed (fixed clock)
    import types
    class _FixedRRGDT(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            base = cls(2026, 12, 30, 12, 0, tzinfo=rrg.TAIWAN)
            return base if tz is None else base.astimezone(tz)
    monkeypatch.setattr(rrg, "datetime", types.SimpleNamespace(datetime=_FixedRRGDT, timedelta=datetime.timedelta, timezone=datetime.timezone))
    fixed_iso = datetime.datetime(2026, 12, 30, 11, 59, 30, tzinfo=rrg.TAIWAN).isoformat(timespec="seconds")
    assert rrg.main(["check", "--recv-time", fixed_iso]) == 0

    # R1: Standalone module MUST NOT enter VERIFIER_TOOLS closure and preserves D5 eligible=True
    vtools = ap.compute_verifier_tools(REPO_ROOT)
    assert "scripts/run_report_gate.py" not in vtools
    assert ap.check_verifier_tools_closure(REPO_ROOT, vtools) == []
    d5 = ap.evaluate_d5_eligibility(
        ["scripts/run_report_gate.py", "scripts/tests/test_td158_run_report.py", "docs/TASKBOARD.md"],
        {"runner_update": False},
        linux_evidence="VERIFIED",
        spec_review_gate={"status": "VERIFIED"},
        verifier_tools=vtools,
    )
    assert d5["eligible"] is True and d5["reasons"] == [] and d5["touched_verifier_tools"] == []


class _FakePath:
    """Minimal Path stand-in: lstat() result (or OSError) plus an explicit parents tuple."""

    def __init__(self, result, parents=()):
        self._result = result
        self.parents = parents

    def lstat(self):
        if isinstance(self._result, OSError):
            raise self._result
        return self._result


def _fake_stat(mode: int = stat.S_IFREG, attrs: int | None = None):
    ns = types.SimpleNamespace(st_mode=mode)
    if attrs is not None:
        ns.st_file_attributes = attrs
    return ns


class _NoOffsetTz(datetime.tzinfo):
    def utcoffset(self, dt):
        return None

    def dst(self, dt):
        return None

    def tzname(self, dt):
        return "none"


def test_reparse_stat_and_ancestor_walk_decisions() -> None:
    """Reparse/symlink classification and the ancestor walk, exercised without OS privileges."""
    reparse = stat.FILE_ATTRIBUTE_REPARSE_POINT
    assert rrg._is_reparse_stat(_fake_stat()) is False
    assert rrg._is_reparse_stat(_fake_stat(attrs=0x1)) is False
    assert rrg._is_reparse_stat(_fake_stat(attrs=0)) is False
    assert rrg._is_reparse_stat(_fake_stat(mode=stat.S_IFLNK)) is True
    assert rrg._is_reparse_stat(_fake_stat(attrs=reparse)) is True
    assert rrg._is_reparse_stat(_fake_stat(attrs=reparse | 0x1)) is True

    ok = _fake_stat()
    bad = _fake_stat(attrs=reparse)
    assert rrg._has_reparse_or_symlink(_FakePath(ok, (_FakePath(ok), _FakePath(ok)))) is False
    assert rrg._has_reparse_or_symlink(_FakePath(ok)) is False
    assert rrg._has_reparse_or_symlink(_FakePath(bad, (_FakePath(ok),))) is True
    assert rrg._has_reparse_or_symlink(_FakePath(ok, (_FakePath(ok), _FakePath(bad)))) is True
    assert rrg._has_reparse_or_symlink(_FakePath(OSError("gone"), (_FakePath(bad),))) is False
    assert rrg._has_reparse_or_symlink(_FakePath(ok, (_FakePath(OSError("gone")), _FakePath(bad)))) is False


def test_outside_fence_indices_and_unclosed_code() -> None:
    assert rrg._outside_fence_indices([]) == []
    assert rrg._outside_fence_indices(["a", "```", "b", "```", "c"]) == [0, 4]
    assert rrg._outside_fence_indices(["~~~", "b", "~~~", "c"]) == [3]
    assert rrg._outside_fence_indices(["x", "y"]) == [0, 1]
    with pytest.raises(rrg.GateError) as exc:
        rrg._outside_fence_indices(["a", "```", "b"], code="CUSTOM_CODE")
    assert str(exc.value) == "CUSTOM_CODE"


def test_parse_helpers_reject_non_strings_and_bad_values() -> None:
    aware = rrg.parse_aware_iso_timestamp("2026-12-11T02:00:00Z")
    assert aware.utcoffset() == datetime.timedelta(0) and aware.hour == 2
    plus8 = rrg.parse_aware_iso_timestamp("2026-12-11 10:00:00.5+08:00")
    assert plus8.utcoffset() == datetime.timedelta(hours=8) and plus8.microsecond == 500000
    assert aware == rrg.parse_aware_iso_timestamp("2026-12-11T10:00:00+08:00")
    for bad in (None, 123, "2026-12-11T10:00:00+99:00"):
        with pytest.raises(rrg.GateError) as e_bad:
            rrg.parse_aware_iso_timestamp(bad, code="CUSTOM_TS")
        assert str(e_bad.value) == "CUSTOM_TS"

    assert rrg.parse_reply_produced_time("產出時間：2026-12-11 10:00:00（台灣，UTC+8）\nbody\n") == datetime.datetime(
        2026, 12, 11, 10, 0, 0, tzinfo=rrg.TAIWAN
    )
    for bad_reply in (
        None,
        "產出時間：2026-12-11 10:00:00（台灣，UTC+8）\nbody\r\n",
        "產出時間：2026-02-30 10:00:00（台灣，UTC+8）\n",
    ):
        with pytest.raises(rrg.GateError) as e_rep:
            rrg.parse_reply_produced_time(bad_reply)
        assert str(e_rep.value) == "REPLY_PRODUCED_TIME_INVALID"

    recv_dt, prod_dt = rrg.parse_run_report_filename_stamps(VALID_RR_NAME)
    assert recv_dt == datetime.datetime(2026, 12, 11, 10, 0, tzinfo=rrg.TAIWAN)
    assert prod_dt == datetime.datetime(2026, 12, 11, 12, 5, tzinfo=rrg.TAIWAN)
    with pytest.raises(rrg.GateError) as e_name:
        rrg.parse_run_report_filename_stamps(None)
    assert str(e_name.value) == "RUN_REPORT_NAME_INVALID"
    with pytest.raises(rrg.GateError) as e_txt:
        rrg.validate_run_report_text(None)
    assert str(e_txt.value) == "RUN_REPORT_UNREADABLE"


def test_run_report_section_body_inside_fence_counts_as_empty() -> None:
    text = _make_run_report_text().replace("- Step 1: 10:00-11:00（60 分鐘）", "```\n- only fenced\n```")
    with pytest.raises(rrg.GateError) as exc:
        rrg.validate_run_report_text(text)
    assert str(exc.value) == "RUN_REPORT_SECTION_EMPTY"


def test_safe_read_error_codes_are_distinct(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kw = {"missing_code": "E_MISS", "unreadable_code": "E_UNR", "bom_code": "E_BOM"}
    good = tmp_path / "good.md"
    good.write_bytes("內容\n".encode("utf-8"))
    assert rrg._read_safe_utf8_file(good, **kw) == "內容\n"

    def _code(p: Path) -> str:
        with pytest.raises(rrg.GateError) as exc:
            rrg._read_safe_utf8_file(p, **kw)
        return str(exc.value)

    assert _code(tmp_path / "absent.md") == "E_MISS"
    bom = tmp_path / "bom.md"
    bom.write_bytes(b"\xef\xbb\xbf" + "內容\n".encode("utf-8"))
    assert _code(bom) == "E_BOM"
    bad = tmp_path / "bad.md"
    bad.write_bytes(b"\xff\xfe\x00")
    assert _code(bad) == "E_UNR"
    assert _code(tmp_path) == "E_UNR"

    monkeypatch.setattr(rrg, "_has_reparse_or_symlink", lambda _p: True)
    assert _code(good) == "E_UNR"


def test_run_report_filename_binding_boundaries(tmp_path: Path) -> None:
    recv = rrg.parse_aware_iso_timestamp("2026-12-11T10:00:59+08:00")
    same_minute = _write_rr(tmp_path, name="HHAI_AUD-GEMINI-261208_RUN-REPORT_RECV-261211-1000_261211-1000.md")
    assert rrg.validate_run_report_file(same_minute, recv_dt=recv)["name"] == same_minute.name
    utc_recv = rrg.parse_aware_iso_timestamp("2026-12-11T02:00:30Z")
    assert rrg.validate_run_report_file(same_minute, recv_dt=utc_recv)["name"] == same_minute.name
    next_recv = rrg.parse_aware_iso_timestamp("2026-12-11T10:01:00+08:00")
    with pytest.raises(rrg.GateError) as exc:
        rrg.validate_run_report_file(same_minute, recv_dt=next_recv)
    assert str(exc.value) == "RUN_REPORT_NOT_THIS_ROUND"


def test_over_2h_notice_structure_rules() -> None:
    notice = "本輪工作超過 2 小時（約 125 分鐘）"

    def _expect_missing(reply) -> None:
        with pytest.raises(rrg.GateError) as exc:
            rrg.verify_over_2h_notice(reply)
        assert str(exc.value) == "RUN_REPORT_NOTICE_MISSING"

    _expect_missing(None)
    _expect_missing(_make_reply_text().replace("\n", "\r\n"))
    _expect_missing("# 第一層：結論\n\n# 第二層：細節\n- " + notice + "\n")
    _expect_missing("# 第一層：結論\n文字沒有項目\n")
    _expect_missing("# 第一層：結論\n```\n- " + notice + "\n```\n- 其他項目\n")
    _expect_missing("# 第一層：結論\n- 其他項目\n- " + notice + "\n")

    assert rrg.verify_over_2h_notice("# 第二層：細節\n- 其他\n# 第一層：結論\n- **" + notice + "**\n")["minutes"] == 125
    assert rrg.verify_over_2h_notice("```\n# 第一層：假\n- x\n- y\n```\n# 第一層：真\n- " + notice + "\n")["minutes"] == 125
    assert rrg.verify_over_2h_notice("# 第一層：結論\n- " + notice + "\n- 後續\n# 第二層：細節\n- 其他\n")["minutes"] == 125


def test_reply_time_without_utc_offset_and_cli_argument_requirements(tmp_path: Path, capsys) -> None:
    with pytest.raises(rrg.GateError) as exc:
        rrg.check_run_report_gate(RECV_ISO, datetime.datetime(2026, 12, 11, 11, 0, 0, tzinfo=_NoOffsetTz()))
    assert str(exc.value) == "REPLY_TIME_INVALID"

    with pytest.raises(SystemExit) as e_cmd:
        rrg.main([])
    assert e_cmd.value.code == 2
    with pytest.raises(SystemExit) as e_recv:
        rrg.main(["check"])
    assert e_recv.value.code == 2
    capsys.readouterr()

    bom_reply = tmp_path / "bom_reply.md"
    bom_reply.write_bytes(b"\xef\xbb\xbf" + _make_reply_text().encode("utf-8"))
    assert rrg.main(["check", "--recv-time", RECV_ISO, "--reply", str(bom_reply)]) == 1
    assert "RUN_REPORT_GATE FAIL REPLY_UNREADABLE" in capsys.readouterr().out
    assert rrg.main(["check", "--recv-time", RECV_ISO, "--reply", str(tmp_path / "none.md")]) == 1
    assert "RUN_REPORT_GATE FAIL REPLY_UNREADABLE" in capsys.readouterr().out


def test_non_regular_fifo_rejected_before_read_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C3 / A9: Non-regular file (FIFO mock) fails with RUN_REPORT_UNREADABLE before read_bytes()."""
    rr_p = _write_rr(tmp_path)
    orig_lstat = Path.lstat
    orig_read_bytes = Path.read_bytes

    def _fifo_lstat(self: Path):
        if self == rr_p:
            return types.SimpleNamespace(st_mode=stat.S_IFIFO | 0o600, st_file_attributes=0)
        return orig_lstat(self)

    def _forbid_read(self: Path) -> bytes:
        if self == rr_p:
            raise AssertionError("read_bytes() must NOT be called on non-regular FIFO path")
        return orig_read_bytes(self)

    monkeypatch.setattr(Path, "lstat", _fifo_lstat)
    monkeypatch.setattr(Path, "read_bytes", _forbid_read)
    with pytest.raises(rrg.GateError) as exc:
        rrg.validate_run_report_file(rr_p)
    assert str(exc.value) == "RUN_REPORT_UNREADABLE"
    monkeypatch.undo()

    def _fail_read(self: Path) -> bytes:
        if self == rr_p:
            raise PermissionError("denied")
        return orig_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", _fail_read)
    with pytest.raises(rrg.GateError) as exc_io:
        rrg.validate_run_report_file(rr_p)
    assert str(exc_io.value) == "RUN_REPORT_UNREADABLE"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX mkfifo only")
def test_real_posix_mkfifo_rejected_without_blocking(tmp_path: Path) -> None:
    """C3(2): Real POSIX named pipe fails closed quickly in a subprocess with timeout=5."""
    fifo_p = tmp_path / VALID_RR_NAME
    os.mkfifo(fifo_p)
    proc = subprocess.run(
        [
            sys.executable, "-B", str(REPO_ROOT / "scripts" / "run_report_gate.py"),
            "check", "--recv-time", RECV_ISO, "--reply-time", "2026-12-11T12:05:00+08:00",
            "--run-report", str(fifo_p),
        ],
        cwd=str(tmp_path), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
    )
    assert_child_returncode(proc, 1)
    assert "RUN_REPORT_GATE FAIL RUN_REPORT_UNREADABLE" in proc.stdout

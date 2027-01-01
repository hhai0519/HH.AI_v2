# -*- coding: utf-8 -*-
"""TD-190/TD-191/N2/N3/N4: Comprehensive regression and A1-A11 ablation suite."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import statistics
import sys
import types

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import affected_tests as af  # noqa: E402
import aud_pipeline as ap  # noqa: E402
import draft_precheck as q2  # noqa: E402
import gate4_groups  # noqa: E402


def _make_min_repo(tmp_path: Path, test_files: dict[str, str]) -> Path:
    tdir = tmp_path / "scripts" / "tests"
    tdir.mkdir(parents=True, exist_ok=True)
    for name, content in test_files.items():
        (tdir / name).write_text(content, encoding="utf-8", newline="\n")
    return tmp_path


def _add_three_probes(files: dict[str, str]) -> dict[str, str]:
    files["test_s1_registry.py"] = (
        "from pathlib import Path\n"
        "REPO_ROOT = Path(__file__).resolve().parents[2]\n"
        "def test_real_repo_registry_passes_check_and_summary():\n"
        "    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
        "    assert p.name == 's1-registry.json'\n"
    )
    files["test_check_consistency.py"] = (
        "import os\n"
        "def test_check_31_real_repo_passes():\n"
        "    root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))\n"
        "    p = os.path.join(root, 'docs', 'governance', 's1-registry.json')\n"
        "    assert p.endswith('.json')\n"
    )
    files["test_draft_precheck.py"] = (
        "from pathlib import Path\n"
        "def test_beta1_s1_registry_summary_printed_when_present_and_omitted_when_absent(tmp_path):\n"
        "    p = Path(__file__).resolve().parents[2] / 'docs' / 'governance' / 's1-registry.json'\n"
        "    f = tmp_path / 'docs' / 'governance' / 's1-registry.json'\n"
        "    assert str(p) != str(f)\n"
    )
    return files


def test_td195_norm_rel_preserves_hidden_dot_dirs() -> None:
    """TD-195 A1 + S1: Preserve .github/.agents/.claude leading dots while stripping leading / and ./."""
    assert af._norm_rel(".github/workflows/verify.yml") == ".github/workflows/verify.yml"
    assert af._norm_rel("./.github/workflows/verify.yml") == ".github/workflows/verify.yml"
    assert af._norm_rel("/./.github/workflows/verify.yml") == ".github/workflows/verify.yml"
    assert af._norm_rel("///./.agents/rules/role-boundaries.md") == ".agents/rules/role-boundaries.md"
    assert af._norm_rel(".claude\\rules\\auditor-protocol.md") == ".claude/rules/auditor-protocol.md"
    assert af._norm_rel("/./x") == "x"
    assert af._norm_rel("././docs\\TASKBOARD.md") == "docs/TASKBOARD.md"


def test_td195_default_cleanup_readonly_mock_and_win32_real(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-195 A2 + C2 + S2: Real shutil.rmtree + onexc=_remove_readonly with os.unlink mock and real win32 readonly."""
    td_sim = tmp_path / "ro_sim"
    ro_sub = td_sim / "source.git" / "objects" / "pack"
    ro_sub.mkdir(parents=True)
    ro_idx = ro_sub / "pack-abc.idx"
    ro_idx.write_bytes(b"idx")
    ro_st = ro_idx.stat()
    target_id = (ro_st.st_dev, ro_st.st_ino)
    ro_key = os.path.abspath(str(ro_idx))
    ro_modes: dict[str, int] = {ro_key: 0o444}
    real_unlink = os.unlink
    real_chmod = os.chmod

    def _is_target(p, kw):
        if os.path.abspath(os.fspath(p)) == ro_key:
            return True
        dir_fd = kw.get("dir_fd")
        if dir_fd is not None:
            try:
                st = os.stat(p, dir_fd=dir_fd, follow_symlinks=False)
                return (st.st_dev, st.st_ino) == target_id
            except OSError:
                return False
        return False

    def _mock_unlink(p, *args, **kwargs):
        if _is_target(p, kwargs) and (ro_modes[ro_key] & stat.S_IWRITE) == 0:
            raise PermissionError(5, "Access denied simulated", os.fspath(p))
        return real_unlink(p, *args, **kwargs)

    def _spy_chmod(p, mode, *args, **kwargs):
        if _is_target(p, kwargs):
            ro_modes[ro_key] = mode
        return real_chmod(p, mode, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", _mock_unlink)
    monkeypatch.setattr(os, "chmod", _spy_chmod)

    af._default_cleanup(td_sim)
    assert not td_sim.exists() and (ro_modes[ro_key] & stat.S_IWRITE) != 0

    # S2: _remove_readonly re-raises non-PermissionError without calling os.chmod
    chmod_calls: list[str] = []
    monkeypatch.setattr(os, "chmod", lambda p, m: chmod_calls.append(str(p)))
    with pytest.raises(OSError, match="boom"):
        af._remove_readonly(lambda x: None, str(tmp_path / "x"), OSError("boom"))
    assert chmod_calls == []
    monkeypatch.undo()

    # Layer 2 (real Windows readonly attribute on disk, 0 skips anywhere)
    if sys.platform == "win32":
        td_win = tmp_path / "ro_win_real"
        p_sub = td_win / "source.git" / "objects" / "pack"
        p_sub.mkdir(parents=True)
        idx_real = p_sub / "pack-real.idx"
        idx_real.write_bytes(b"real_pack")
        os.chmod(idx_real, stat.S_IREAD)
        assert (os.stat(idx_real).st_mode & stat.S_IWRITE) == 0
        af._default_cleanup(td_win)
        assert not td_win.exists()


def test_td195_cleanup_error_does_not_mask_primary_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-195 A3 + C1: Cleanup exception records cleanup_error on normal exit and adds note without masking primary raise."""
    syn = _make_min_repo(tmp_path / "c1_repo", {"test_pass.py": "def test_ok():\n    assert True\n"})

    def _boom_clean(p: Path) -> None:
        raise PermissionError("locked by antivirus")

    try:
        def _fake_rb_pass(cmd, *a, **kw):
            jp = Path(cmd[cmd.index("--junitxml") + 1])
            jp.parent.mkdir(parents=True, exist_ok=True)
            jp.write_text('<?xml version="1.0" encoding="utf-8"?><testsuite tests="1" failures="0" errors="0" skipped="0"><testcase classname="scripts.tests.test_pass" name="test_ok"/></testsuite>', encoding="utf-8", newline="\n")
            return types.SimpleNamespace(stdout=b"ok", timed_out=False, launch_error=None, returncode=0)
        monkeypatch.setattr(af.bounded_process, "run_bounded", _fake_rb_pass)
        r_pass = af.run_affected_tests(syn, ["scripts/tests/test_pass.py"], timeout=30.0, temp_parent=tmp_path, cleanup_fn=_boom_clean)
        assert r_pass["status"] == "PASS" and r_pass["rc"] == 0 and r_pass["cleanup_error"] == "PermissionError: locked by antivirus"

        def _fake_rb_fail(cmd, *a, **kw):
            jp = Path(cmd[cmd.index("--junitxml") + 1])
            jp.parent.mkdir(parents=True, exist_ok=True)
            jp.write_text('<?xml version="1.0" encoding="utf-8"?><testsuite tests="1" failures="1" errors="0" skipped="0"><testcase classname="scripts.tests.test_pass" name="test_ok"><failure message="x"/></testcase></testsuite>', encoding="utf-8", newline="\n")
            return types.SimpleNamespace(stdout=b"fail", timed_out=False, launch_error=None, returncode=1)
        monkeypatch.setattr(af.bounded_process, "run_bounded", _fake_rb_fail)
        r_fail = af.run_affected_tests(syn, ["scripts/tests/test_pass.py"], timeout=30.0, temp_parent=tmp_path, cleanup_fn=_boom_clean)
        assert r_fail["status"] == "FAIL" and r_fail["reason_code"] == "AFFECTED_TESTS_FAILED" and r_fail["rc"] == 1
        assert "PermissionError" in str(r_fail["cleanup_error"])

        monkeypatch.setattr(af.bounded_process, "run_bounded", lambda *a, **kw: types.SimpleNamespace(stdout=b"to", timed_out=True, launch_error=None, returncode=124))
        r_to = af.run_affected_tests(syn, ["scripts/tests/test_pass.py"], timeout=30.0, temp_parent=tmp_path, cleanup_fn=_boom_clean)
        assert r_to["status"] == "FAIL" and r_to["reason_code"] == "AFFECTED_TESTS_TIMEOUT" and r_to["rc"] == 124
        assert r_to["timed_out"] is True and "PermissionError" in str(r_to["cleanup_error"])

        # C1: When run_bounded raises primary exception AND cleanup raises, re-raise original exception with add_note
        def _raise_rb(*a, **kw):
            raise RuntimeError("primary_boom")

        monkeypatch.setattr(af.bounded_process, "run_bounded", _raise_rb)
        with pytest.raises(RuntimeError, match="primary_boom") as ei_prim:
            af.run_affected_tests(syn, ["scripts/tests/test_pass.py"], timeout=30.0, temp_parent=tmp_path, cleanup_fn=_boom_clean)
        notes = getattr(ei_prim.value, "__notes__", [])
        assert any("cleanup_error: PermissionError: locked by antivirus" in n for n in notes)
    finally:
        for leftover in tmp_path.glob("hhai-af-*"):
            af._default_cleanup(leftover)


def test_td195_execution_record_mapping_and_gov_negative_controls(tmp_path: Path) -> None:
    """TD-195 A4 + C4: execution-record.json is GENERATED (NO_EFFECT in selector); C4 AST subset check guards mapping."""
    er_sel = af.select_affected_tests(REPO_ROOT, ["docs/governance/execution-record.json"])
    assert er_sel["status"] == "NO_EFFECT" and er_sel["scope"] == "NO_EFFECT"
    assert {"scripts/tests/test_check_consistency.py", "scripts/tests/test_execution_record.py"} <= set(af.DOC_TO_REAL_REPO_TESTS["docs/governance/execution-record.json"])

    # C4: All real-repo readers of docs/governance/execution-record.json MUST be a subset of DOC_TO_REAL_REPO_TESTS mapping
    real_readers = af.find_real_repo_governance_readers(REPO_ROOT)
    exec_rec_files = {nid.split("::", 1)[0] for nid in real_readers["execution_record"]}
    assert exec_rec_files <= set(af.DOC_TO_REAL_REPO_TESTS["docs/governance/execution-record.json"])

    # Synthetic C4 omission catch: new real-repo reader not in DOC_TO_REAL_REPO_TESTS triggers subset failure
    rogue = _make_min_repo(tmp_path / "rogue_er", _add_three_probes({
        "test_rogue_exec.py": (
            "from pathlib import Path\n"
            "REPO_ROOT = Path(__file__).resolve().parents[2]\n"
            "def test_read_er():\n"
            "    p = REPO_ROOT / 'docs' / 'governance' / 'execution-record.json'\n"
            "    return p\n"
        ),
    }))
    rogue_readers = af.find_real_repo_governance_readers(rogue)
    assert "scripts/tests/test_rogue_exec.py::test_read_er" in rogue_readers["execution_record"]
    rogue_files = {nid.split("::", 1)[0] for nid in rogue_readers["execution_record"]}
    assert not (rogue_files <= set(af.DOC_TO_REAL_REPO_TESTS["docs/governance/execution-record.json"]))

    # Negative controls: s1-registry.json & rule-registry.json keep full real-repo reader selection
    s1_sel = af.select_affected_tests(REPO_ROOT, ["docs/governance/s1-registry.json"])
    assert "scripts/tests/test_s1_registry.py" in s1_sel["selected_files"]
    assert "scripts/tests/test_draft_precheck.py" in s1_sel["selected_files"]
    rule_sel = af.select_affected_tests(REPO_ROOT, ["docs/governance/rule-registry.json"])
    assert "scripts/tests/test_governance_preflight.py" in rule_sel["selected_files"]


def test_td195_estimate_duration_and_invalid_timings_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-195 A5 + C5: gate4_timings.json missing vs median uncalibrated default vs fail-closed TIMINGS_FILE_INVALID."""
    real_est = af.estimate_affected_duration_sec(REPO_ROOT, ["scripts/tests/test_reply_check.py", "scripts/tests/test_uncalibrated_xyz.py"])
    assert real_est["timings_source"] == "gate4_timings.json"
    assert real_est["uncalibrated_count"] == 1
    real_files = json.loads((REPO_ROOT / "scripts" / "gate4_timings.json").read_text(encoding="utf-8"))["files"]
    assert real_est["uncalibrated_default_sec"] == round(statistics.median(real_files.values()), 3) > 0
    assert real_est["estimated_sec"] > real_est["uncalibrated_default_sec"]

    syn_missing = _make_min_repo(tmp_path / "no_tim", {"test_ok.py": "def test_ok():\n    assert True\n"})
    miss_est = af.estimate_affected_duration_sec(syn_missing, ["scripts/tests/test_ok.py"])
    assert miss_est == {"timings_source": "missing", "estimated_sec": None, "uncalibrated_default_sec": None, "uncalibrated_count": 1}

    # Exact median default + 3-decimal rounding + uncal_cnt (0 / 1 / 2) verification
    syn_med = _make_min_repo(tmp_path / "med", {"test_a.py": "def test_a():\n    pass\n"})
    (syn_med / "scripts" / "gate4_timings.json").write_text(
        json.dumps({"files": {
            "scripts/tests/test_a.py": 10.1234,
            "scripts/tests/test_b.py": 20.1234,
            "scripts/tests/test_c.py": 40.1234,
        }}),
        encoding="utf-8",
        newline="\n",
    )
    med_0 = af.estimate_affected_duration_sec(syn_med, ["scripts/tests/test_a.py", "scripts/tests/test_b.py"])
    assert med_0 == {"timings_source": "gate4_timings.json", "estimated_sec": 30.247, "uncalibrated_default_sec": 20.123, "uncalibrated_count": 0}
    med_2 = af.estimate_affected_duration_sec(syn_med, ["scripts/tests/test_a.py", "scripts/tests/test_u1.py", "scripts/tests/test_u2.py"])
    assert med_2 == {"timings_source": "gate4_timings.json", "estimated_sec": 50.369, "uncalibrated_default_sec": 20.123, "uncalibrated_count": 2}

    # Invalid timings variants all fail-closed in estimate AND via C5 in run_affected_tests (literal rc=2)
    for idx, bad_payload in enumerate((
        b"{not json",
        b"{}",
        json.dumps({"files": [1, 2]}).encode("utf-8"),
        json.dumps({"files": {}}).encode("utf-8"),
        json.dumps({"files": {"scripts/tests/test_a.py": "1.0"}}).encode("utf-8"),
        b'{"files": {"scripts/tests/test_a.py": 1e309}}',
        json.dumps({"files": {"scripts/tests/test_a.py": -1.0}}).encode("utf-8"),
        json.dumps({"files": {"scripts/tests/test_a.py": True}}).encode("utf-8"),
    )):
        bad_repo = _make_min_repo(tmp_path / f"bad_tim_{idx}", {"test_ok.py": "def test_ok():\n    assert True\n"})
        (bad_repo / "scripts" / "gate4_timings.json").write_bytes(bad_payload)
        with pytest.raises(af.AffectedSelectError) as ei:
            af.estimate_affected_duration_sec(bad_repo, ["scripts/tests/test_ok.py"])
        assert ei.value.code == "TIMINGS_FILE_INVALID"

        r_bad = af.run_affected_tests(bad_repo, ["scripts/tests/test_ok.py"])
        assert r_bad["status"] == "FAIL" and r_bad["reason_code"] == "TIMINGS_FILE_INVALID" and r_bad["rc"] == 2

    # C5: SyntaxError in select_affected_tests is also caught into FAIL reason_code=AFFECTED_SELECT_SYNTAX_ERROR rc=2
    bad_syn = _make_min_repo(tmp_path / "bad_syn_c5", {"test_broken.py": "def bad(:\n"})
    r_syn = af.run_affected_tests(bad_syn, ["docs/TASKBOARD.md"])
    assert r_syn["status"] == "FAIL" and r_syn["reason_code"] == "AFFECTED_SELECT_SYNTAX_ERROR" and r_syn["rc"] == 2

    r_na_u = af.run_affected_tests(syn_med, ["docs/HANDOVER.md"])
    assert r_na_u["status"] == "PASS" and r_na_u["scope"] == "NO_EFFECT" and r_na_u["reason_code"] == "NO_EFFECT" and r_na_u["uncalibrated_count"] == 0

    assert af.compute_dynamic_timeout_sec(10.0, scope="AFFECTED") == 50.0
    assert af.compute_dynamic_timeout_sec(5000.0, scope="AFFECTED") == af.DEFAULT_TIMEOUT_CAP_SEC
    assert af.compute_dynamic_timeout_sec(5000.0, scope="FULL") == af.DEFAULT_FULL_TIMEOUT_CAP_SEC
    for bad_to in (0, -1.0, True, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            af.run_affected_tests(syn_missing, ["scripts/tests/test_ok.py"], timeout=bad_to)


def test_td195_over_budget_skips_with_distinct_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B3: Dynamic timeout replaces 300s/60% over-budget skip; heavy selection runs instead of skipping."""
    syn = _make_min_repo(tmp_path / "over_b", {"test_heavy.py": "def test_h():\n    assert True\n"})
    (syn / "scripts" / "gate4_timings.json").write_text(
        json.dumps({"files": {"scripts/tests/test_heavy.py": 180.1}}),
        encoding="utf-8",
        newline="\n",
    )
    rb_calls: list[list[str]] = []

    def _fake_rb(cmd, *a, **kw):
        rb_calls.append(cmd)
        jp = Path(cmd[cmd.index("--junitxml") + 1])
        jp.parent.mkdir(parents=True, exist_ok=True)
        jp.write_text('<?xml version="1.0" encoding="utf-8"?><testsuite tests="1" failures="0" errors="0" skipped="0"><testcase classname="scripts.tests.test_heavy" name="test_h"/></testsuite>', encoding="utf-8", newline="\n")
        return types.SimpleNamespace(stdout=b"ok", timed_out=False, launch_error=None, returncode=0)

    monkeypatch.setattr(af.bounded_process, "run_bounded", _fake_rb)
    r_dyn = af.run_affected_tests(syn, ["scripts/tests/test_heavy.py"], timeout=None)
    assert r_dyn["status"] == "PASS" and r_dyn["rc"] == 0 and len(rb_calls) == 1
    assert r_dyn["estimated_sec"] == 180.1 and r_dyn["timeout_sec"] == 390.2
    r_exp = af.run_affected_tests(syn, ["scripts/tests/test_heavy.py"], timeout=300.0)
    assert r_exp["status"] == "PASS" and r_exp["timeout_sec"] == 300.0 and len(rb_calls) == 2


def test_td195_under_budget_failing_test_still_fails(tmp_path: Path) -> None:
    """B3: Failing test under timeout MUST still execute and FAIL."""
    syn = _make_min_repo(tmp_path / "under_b", {"test_bad.py": "def test_bad():\n    assert False\n"})
    (syn / "scripts" / "gate4_timings.json").write_text(
        json.dumps({"files": {"scripts/tests/test_bad.py": 180.0}}),
        encoding="utf-8",
        newline="\n",
    )
    r_under = af.run_affected_tests(syn, ["scripts/tests/test_bad.py"], timeout=300.0, temp_parent=tmp_path)
    assert r_under["status"] == "FAIL" and r_under["reason_code"] == "AFFECTED_TESTS_FAILED" and r_under["rc"] == 1
    assert r_under["estimated_sec"] == 180.0 and r_under["timeout_sec"] == 300.0 and r_under["cleanup_error"] is None


def test_td195_draft_precheck_over_budget_still_runs_verify_all_and_cli_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """NB5: draft_precheck skips redundant run_affected_tests without receipt, fails closed on bad receipt, forwards --affected-timeout."""
    work = tmp_path / "w_dp"
    (work / "candclone" / "scripts" / "tests").mkdir(parents=True)
    (work / "candclone" / "scripts" / "tests" / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8", newline="\n")
    (work / "plan.json").write_text('{"allowed_paths": ["scripts/tests/test_ok.py"]}', encoding="utf-8", newline="\n")

    v_calls = {"base": 0, "cand": 0}
    monkeypatch.setattr(q2, "assert_baseclone", lambda *a, **kw: "t" * 40)
    monkeypatch.setattr(q2, "_build_verify_all_env", lambda *a, **kw: {})
    monkeypatch.setattr(q2, "_run_or_load_base_verify", lambda *a, **kw: v_calls.__setitem__("base", v_calls["base"] + 1) or (0, {"FAIL_IDS": [], "FAILED_GATES": [], "LOG_SHA256": "a"}, {"status": "HIT"}))
    monkeypatch.setattr(q2, "_run_verify_clone", lambda *a, **kw: v_calls.__setitem__("cand", v_calls["cand"] + 1) or (0, {"FAIL_IDS": [], "FAILED_GATES": [], "LOG_SHA256": "b"}, None))
    monkeypatch.setattr(q2, "classify_base_candidate", lambda *a, **kw: "VERIFY_ALL_PASS")
    monkeypatch.setattr(q2.affected_tests, "compute_author_tree_oid", lambda *a, **kw: "c" * 40)

    # 1. Missing receipt passed explicitly -> fails closed before Gate 4
    with pytest.raises(q2.DraftError, match="AFFECTED_RECEIPT_MISSING"):
        q2._run_base_diff_verify_all(work, "b" * 40, {}, gate4_mode="grouped", groups_n=4, eff_timeout=120, cache_dir=tmp_path, affected_receipt=str(tmp_path / "nope.json"))
    assert v_calls == {"base": 0, "cand": 0}

    # 2. No receipt -> COVERED_BY_FULL_VERIFY_ALL continues and calls both base & cand verify_all
    det, _ = q2._run_base_diff_verify_all(work, "b" * 40, {}, gate4_mode="grouped", groups_n=4, eff_timeout=120, cache_dir=tmp_path, affected_timeout=300.0)
    assert det["AFFECTED_FAST"]["status"] == "PASS" and det["AFFECTED_FAST"]["reason_code"] == "COVERED_BY_FULL_VERIFY_ALL"
    assert v_calls == {"base": 1, "cand": 1}

    # 3. CLI --affected-timeout validation & forwarding through execute() -> _run_base_diff_verify_all
    src_d = tmp_path / "src_dp"
    src_d.mkdir()
    exec_w = tmp_path / "exec_dp"
    exec_w.mkdir()
    hashes_stub = {k: k.lower() for k in ("BASE_OID", "AUTHOR_SHA256", "PLAN_SHA256", "TOOL_SHA256", "ENV_SHA256", "CACHE_KEY_SHA256")}
    monkeypatch.setattr(q2, "_validate_inputs", lambda ns: (src_d, None, None, exec_w, None, None, True, "b" * 40, {}, [], hashes_stub))
    monkeypatch.setattr(q2, "resolve_gate4_mode", lambda *a, **kw: ("grouped", 4))
    monkeypatch.setattr(q2, "resolve_effective_timeout", lambda *a, **kw: (120, "default"))
    monkeypatch.setattr(q2, "_validate_lock_wait", lambda *a, **kw: 0)
    monkeypatch.setattr(q2, "_prepare_clones", lambda *a, **kw: (exec_w / "candclone").mkdir(parents=True, exist_ok=True))
    monkeypatch.setattr(q2, "git", lambda r, *a, **kw: "b" * 40 if a[0] == "rev-parse" and "^{tree}" not in str(a) else ("t" * 40 if a[0] == "rev-parse" else ""))
    monkeypatch.setattr(q2, "candidate_digest", lambda *a, **kw: "cdig")
    monkeypatch.setattr(q2, "verify_stage", lambda *a, **kw: {"STATUS": "PASS", "GENERATED_SHA256": {}})
    monkeypatch.setattr(q2, "_collect_s1_registry_summary", lambda *a, **kw: None)
    monkeypatch.setattr(q2, "_collect_cap_count_summary", lambda *a, **kw: None)
    monkeypatch.setattr(q2, "_collect_todo_ledger_review", lambda *a, **kw: None)
    seen_af_to: list[float | None] = []
    monkeypatch.setattr(q2, "_run_base_diff_verify_all", lambda *a, **kw: seen_af_to.append(kw.get("affected_timeout")) or ({"STATUS": "VERIFY_ALL_PASS"}, {"status": "HIT"}))

    rc_bad = q2.main(["--source", str(src_d), "--patch", "p", "--plan", "pl", "--workdir", str(exec_w), "--affected-timeout", "0"])
    assert rc_bad == 1 and seen_af_to == []
    rc_ok = q2.main(["--source", str(src_d), "--patch", "p", "--plan", "pl", "--workdir", str(exec_w), "--affected-timeout", "42.5"])
    assert rc_ok == 0 and seen_af_to == [42.5]
    rc_sub1 = q2.execute(argparse.Namespace(warm_base_cache=False, fast=False, resume=False, gate4_mode=None, timeout=None, lock_wait=None, no_cache=True, base_cache_dir=None, affected_timeout=0.5))
    assert rc_sub1 == 0 and seen_af_to[-1] == 0.5
    for bad_exec_to in (True, float("inf")):
        with pytest.raises(q2.DraftError, match="INVALID_AFFECTED_TIMEOUT"):
            q2.execute(argparse.Namespace(warm_base_cache=False, fast=False, resume=False, gate4_mode=None, timeout=None, lock_wait=None, no_cache=True, base_cache_dir=None, affected_timeout=bad_exec_to))


def test_td195_gate1_unified_affected_timeout_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B3: gate1 --affected-timeout defaults to None (dynamic), fails closed on TIMINGS_FILE_INVALID, continues on PASS."""
    parser = ap.build_parser()
    ns_def = parser.parse_args(["gate1", "--mode", "full", "--task-id", "T1"])
    assert ns_def.affected_timeout is None
    ns_ov = parser.parse_args(["gate1", "--mode", "full", "--task-id", "T1", "--affected-timeout", "123"])
    assert ns_ov.affected_timeout == 123.0

    repo_d = tmp_path / "repo_g1"
    (repo_d / "scripts" / "tests").mkdir(parents=True)
    (repo_d / "scripts" / "tests" / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8", newline="\n")
    (repo_d / "scripts" / "gate4_timings.json").write_bytes(b"{corrupt")
    patch_p = tmp_path / "g1.patch"
    patch_p.write_text("", encoding="utf-8", newline="\n")
    plan_p = tmp_path / "g1.plan.json"
    plan_p.write_text('{"allowed_paths": ["scripts/tests/test_ok.py"]}', encoding="utf-8", newline="\n")
    out_d = tmp_path / "g1_out"
    td_d = tmp_path / "g1_td"
    td_d.mkdir()
    ablate_calls = {"n": 0}
    seen_preflight_fast_to: list[tuple[float, int]] = []

    monkeypatch.setattr(ap, "_is_windows", lambda: False)
    monkeypatch.setattr(ap, "_run_git_bounded", lambda r, a, timeout=120.0: ("b" * 40 + "\n").encode("utf-8"))
    monkeypatch.setattr(ap.affected_tests, "compute_author_tree_oid", lambda *a, **kw: "c" * 40)

    def _fake_clone(rp, dst, td, fc, det, extra_args=()):
        shutil.copytree(rp, dst)

    monkeypatch.setattr(ap, "_clone_isolated", _fake_clone)
    monkeypatch.setattr(ap, "validate_external_dir", lambda p, forb, lbl="dir": Path(p).resolve())
    monkeypatch.setattr(ap, "ensure_safe_temp_dir", lambda td, forb, max_rel_len=146: (td_d, {}))
    monkeypatch.setattr(ap, "_preflight_lint_exec", lambda ns: seen_preflight_fast_to.append((ns.fast_timeout, ns.max_rel_len)) or {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": []})
    monkeypatch.setattr(ap, "run_declarative_ablations", lambda **kw: ablate_calls.__setitem__("n", ablate_calls["n"] + 1) or {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": []})
    monkeypatch.setattr(ap, "_env_matrix_exec", lambda ns: {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": [{"name": "linux_min", "status": "PASS", "details": {"skipped_count": 0}}]})
    monkeypatch.setattr(ap, "_dso_pack_exec", lambda ns: {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": []})
    monkeypatch.setattr(ap, "validate_docker_image_ref", lambda ref: {"ref": "img@sha256:" + "1" * 64, "kind": "repo_digest"})
    monkeypatch.setattr(ap, "_run_docker_dso_verify", lambda **kw: {"rc": 0, "status": "VERIFIED", "canonical_sha256": "c", "content_canonical_sha256": "cc", "inputs": {"pack_sha256": "pk1"}, "survived": 0, "caught_timeout": 0, "survived_ids": [], "elapsed_sec": 0.01, "json_path": None})
    monkeypatch.setattr(ap, "_run_host_dso_verify", lambda **kw: {"rc": 0, "status": "VERIFIED", "canonical_sha256": "c", "content_canonical_sha256": "cc", "inputs": {"pack_sha256": "pk1"}, "survived": 0, "caught_timeout": 0, "survived_ids": [], "elapsed_sec": 0.01, "json_path": None})

    ns_bad = argparse.Namespace(
        mode="full", repo=str(repo_d), base="HEAD", task_id="T-C5",
        out_zip=str(out_d / "d.zip"), out_dir=str(out_d), stage_dir=None, pb_out=None,
        patch=str(patch_p), plan=str(plan_p), temp_dir=str(td_d), ablate_spec="ab.json",
        definition=None, prompt=None, e24_discover=None, evidence_files=[],
        test_files=["scripts/tests/test_ok.py"], fast_tests=None, tests=["scripts/tests/test_ok.py"],
        deps_volume=None, prepare_deps_volume=False, max_mutants=400, qualnames=(), test_map=None,
        baseline_max_sec=120.0, baseline_probe_timeout=180.0, mutate_test_cmd=None, accept=None,
        zip_entry_time="fixed", dso_verify_timeout=100.0, require_delivery_ready=False,
        allow_linux_skips_reason=None, forbid_linux_skips=False, json_out=None,
        affected_timeout=300.0, docker_image="img@sha256:" + "1" * 64,
    )
    # 1. C5: corrupt gate4_timings.json -> gate1 affected_fast is FAIL reason_code=TIMINGS_FILE_INVALID (not INTERNAL_ERROR)
    rep_corrupt = ap._gate1_exec(ns_bad)
    af_chk_corrupt = next(c for c in rep_corrupt["checks"] if c["name"] == "affected_fast")
    assert rep_corrupt["exit_code"] == 1 and rep_corrupt["overall_status"] == "TIMINGS_FILE_INVALID"
    assert af_chk_corrupt["status"] == "FAIL" and af_chk_corrupt["reason_code"] == "TIMINGS_FILE_INVALID"
    assert ablate_calls["n"] == 0 and seen_preflight_fast_to[-1] == (ap.DEFAULT_PYTEST_TIMEOUT, 146)

    # 2. Heavy timing runs dynamically instead of skipping, emits PASS and continues to ablate
    (repo_d / "scripts" / "gate4_timings.json").write_text(json.dumps({"files": {"scripts/tests/test_ok.py": 250.0}}), encoding="utf-8", newline="\n")
    rep_ob = ap._gate1_exec(ns_bad)
    af_chk_ob = next(c for c in rep_ob["checks"] if c["name"] == "affected_fast")
    assert rep_ob["exit_code"] == 0 and af_chk_ob["status"] == "PASS" and af_chk_ob["reason_code"] == "PASS"
    assert ablate_calls["n"] == 1

    # 2b. Minimal Namespace without optional defaults relies on _gate1_exec base_ns.update(...)
    ns_bare = argparse.Namespace(
        mode="full", repo=str(repo_d), base="HEAD", task_id="T-BARE",
        out_zip=str(out_d / "d2.zip"), out_dir=str(out_d), stage_dir=None, pb_out=None,
        patch=str(patch_p), plan=str(plan_p), temp_dir=str(td_d), ablate_spec=None,
        tests=["scripts/tests/test_ok.py"], docker_image="img@sha256:" + "1" * 64,
        allow_linux_skips_reason=None, forbid_linux_skips=False,
    )
    assert ap._gate1_exec(ns_bare)["exit_code"] == 0

    # 3. C3 negative: --affected-timeout 0 fails with EXIT_INVALID_ARGS (2)
    ns_zero = argparse.Namespace(**vars(ns_bad))
    ns_zero.affected_timeout = 0.0
    with pytest.raises(ap.PipelineError) as ei_zero:
        ap._gate1_exec(ns_zero)
    assert ei_zero.value.exit_code == ap.EXIT_INVALID_ARGS


def test_a8_draft_precheck_q2_option1_and_e17_negative_controls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """A8: draft_precheck runs affected_fast before Gate 4, stops on FAIL/TIMEOUT, continues on PASS/NA, and uses named lookup."""
    assert q2._stage_entry({"completed": [{"stage": "x", "details": {"STATUS": "A"}}, {"stage": "base_diff_verify_all", "details": {"STATUS": "VERIFY_ALL_PASS"}}]}, "base_diff_verify_all")["details"]["STATUS"] == "VERIFY_ALL_PASS"
    with pytest.raises(q2.DraftError):
        q2._stage_entry({"completed": []}, "base_diff_verify_all")

    work = tmp_path / "work"
    (work / "candclone" / "scripts" / "tests").mkdir(parents=True)
    (work / "plan.json").write_text('{"allowed_paths": ["scripts/affected_tests.py"]}', encoding="utf-8", newline="\n")
    calls = {"base": 0, "cand": 0, "af": []}
    monkeypatch.setattr(q2, "assert_baseclone", lambda *a, **kw: "t" * 40)
    monkeypatch.setattr(q2, "_build_verify_all_env", lambda *a, **kw: {})
    monkeypatch.setattr(q2, "_run_or_load_base_verify", lambda *a, **kw: calls.__setitem__("base", calls["base"] + 1) or (0, {"FAIL_IDS": [], "FAILED_GATES": [], "LOG_SHA256": "a"}, {"status": "HIT"}))
    monkeypatch.setattr(q2, "_run_verify_clone", lambda *a, **kw: calls.__setitem__("cand", calls["cand"] + 1) or (0, {"FAIL_IDS": [], "FAILED_GATES": [], "LOG_SHA256": "b"}, None))
    monkeypatch.setattr(q2, "classify_base_candidate", lambda *a, **kw: "VERIFY_ALL_PASS")

    # Case 1: invalid/missing receipt stops before Gate 4
    monkeypatch.setattr(q2.affected_tests, "compute_author_tree_oid", lambda *a, **kw: "c" * 40)
    monkeypatch.setattr(q2.affected_tests, "verify_affected_receipt", lambda *a, **kw: (_ for _ in ()).throw(af.AffectedSelectError("AFFECTED_RECEIPT_NOT_PASS", "FAIL")))
    with pytest.raises(q2.DraftError, match="AFFECTED_RECEIPT_NOT_PASS"):
        q2._run_base_diff_verify_all(work, "b" * 40, {}, gate4_mode="grouped", groups_n=4, eff_timeout=120, cache_dir=tmp_path, affected_receipt=str(tmp_path / "r.json"))
    assert calls["base"] == 0 and calls["cand"] == 0

    # Case 2: valid receipt -> REUSED_RECEIPT continues to Gate 4; no receipt -> COVERED_BY_FULL_VERIFY_ALL continues
    rec_p = tmp_path / "r_ok.json"
    rec_p.write_text("{}", encoding="utf-8", newline="\n")
    mg_p = tmp_path / "mg_ok.json"
    mg_p.write_text("{}", encoding="utf-8", newline="\n")
    monkeypatch.setattr(q2.affected_tests, "verify_affected_receipt", lambda *a, **kw: {"status": "PASS", "scope": "AFFECTED", "selected_files": ["x.py"]})
    monkeypatch.setattr(ap, "verify_mutate_gate_receipt", lambda *a, **kw: {"status": "PASS"})
    det_re, _ = q2._run_base_diff_verify_all(work, "b" * 40, {}, gate4_mode="grouped", groups_n=4, eff_timeout=120, cache_dir=tmp_path, affected_receipt=str(rec_p), mutate_gate_receipt=str(mg_p))
    assert det_re["AFFECTED_FAST"]["status"] == "PASS" and det_re["AFFECTED_FAST"]["reason_code"] == "REUSED_RECEIPT"
    assert calls["base"] == 1 and calls["cand"] == 1
    assert "status=REUSED_RECEIPT scope=AFFECTED selected=1" in capsys.readouterr().out

    # Case 3: Absent plan.json still proceeds (COVERED_BY_FULL_VERIFY_ALL); absent scripts/tests dir skips cleanly (NO_EFFECT)
    (work / "plan.json").unlink()
    det_no_plan, _ = q2._run_base_diff_verify_all(work, "b" * 40, {}, gate4_mode="grouped", groups_n=4, eff_timeout=120, cache_dir=tmp_path)
    assert det_no_plan["AFFECTED_FAST"]["status"] == "PASS" and det_no_plan["AFFECTED_FAST"]["reason_code"] == "COVERED_BY_FULL_VERIFY_ALL"
    (work / "candclone" / "scripts" / "tests").rmdir()
    det_no_tests, _ = q2._run_base_diff_verify_all(work, "b" * 40, {}, gate4_mode="grouped", groups_n=4, eff_timeout=120, cache_dir=tmp_path)
    assert det_no_tests["AFFECTED_FAST"]["status"] == "PASS" and det_no_tests["AFFECTED_FAST"]["scope"] == "NO_EFFECT"

    # Case 4: execute() uses named _stage_entry(state, 'base_diff_verify_all') for SIX_STEPS_PASS vs BASE_EQUIVALENT_NONZERO
    exec_work = tmp_path / "exec_w"
    src_d = tmp_path / "src_d"
    exec_work.mkdir()
    src_d.mkdir()
    hashes_stub = {k: k.lower() for k in ("BASE_OID", "AUTHOR_SHA256", "PLAN_SHA256", "TOOL_SHA256", "ENV_SHA256", "CACHE_KEY_SHA256")}
    monkeypatch.setattr(q2, "_validate_inputs", lambda ns: (src_d, None, None, exec_work, None, None, True, "b" * 40, {}, [], hashes_stub))
    monkeypatch.setattr(q2, "resolve_gate4_mode", lambda *a, **kw: ("grouped", 4))
    monkeypatch.setattr(q2, "resolve_effective_timeout", lambda *a, **kw: (120, "default"))
    monkeypatch.setattr(q2, "_validate_lock_wait", lambda *a, **kw: 0)
    monkeypatch.setattr(q2, "_prepare_clones", lambda *a, **kw: (exec_work / "candclone").mkdir(parents=True, exist_ok=True))
    monkeypatch.setattr(q2, "git", lambda r, *a, **kw: "b" * 40 if a[0] == "rev-parse" and "^{tree}" not in str(a) else ("t" * 40 if a[0] == "rev-parse" else ""))
    monkeypatch.setattr(q2, "candidate_digest", lambda *a, **kw: "cdig")
    monkeypatch.setattr(q2, "verify_stage", lambda *a, **kw: {"STATUS": "PASS", "GENERATED_SHA256": {}})
    monkeypatch.setattr(q2, "_collect_s1_registry_summary", lambda *a, **kw: None)
    monkeypatch.setattr(q2, "_collect_cap_count_summary", lambda *a, **kw: None)
    monkeypatch.setattr(q2, "_collect_todo_ledger_review", lambda *a, **kw: None)
    for bd_status, expected_overall in (("VERIFY_ALL_PASS", "SIX_STEPS_PASS"), ("BASE_EQUIVALENT_NONZERO", "BASE_EQUIVALENT_NONZERO")):
        monkeypatch.setattr(q2, "_run_base_diff_verify_all", lambda *a, _s=bd_status, **kw: ({"STATUS": _s}, {"status": "HIT"}))
        q2.execute(argparse.Namespace(warm_base_cache=False, fast=False, resume=False, gate4_mode=None, timeout=None, lock_wait=None, no_cache=True, base_cache_dir=None))
        assert q2.json.loads((exec_work / "draft-result.json").read_text(encoding="utf-8"))["overall"] == expected_overall


def test_a9_gate1_n3_no_hardlinks_and_e17_negative_controls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A9: aud_pipeline gate1 runs affected_fast with --no-hardlinks before ablate, aborts on fail, continues to ablate on PASS/NA."""
    repo_d = tmp_path / "repo"
    (repo_d / "scripts").mkdir(parents=True)
    patch_p = tmp_path / "a.patch"
    patch_p.write_text("diff --git a/x b/x\n", encoding="utf-8", newline="\n")
    plan_p = tmp_path / "plan.json"
    plan_p.write_text('{"allowed_paths": ["scripts/affected_tests.py"]}', encoding="utf-8", newline="\n")
    out_d = tmp_path / "out"
    td_d = tmp_path / "td"
    td_d.mkdir()
    rec: dict = {"clones": [], "git_cmds": [], "ablate": 0, "af_timeouts": []}

    monkeypatch.setattr(ap, "_is_windows", lambda: False)
    monkeypatch.setattr(ap, "_run_git_bounded", lambda r, a, timeout=120.0: rec["git_cmds"].append(a) or ("b" * 40 + "\n").encode("utf-8"))
    monkeypatch.setattr(ap.affected_tests, "compute_author_tree_oid", lambda *a, **kw: "c" * 40)
    monkeypatch.setattr(ap, "_clone_isolated", lambda rp, dst, td, fc, det, extra_args=(): rec["clones"].append(extra_args))
    monkeypatch.setattr(ap, "validate_external_dir", lambda p, forb, lbl="dir": Path(p).resolve())
    monkeypatch.setattr(ap, "ensure_safe_temp_dir", lambda td, forb, max_rel_len=146: (td_d, {}))
    monkeypatch.setattr(ap, "_preflight_lint_exec", lambda ns: {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": []})
    monkeypatch.setattr(ap, "run_declarative_ablations", lambda **kw: rec.__setitem__("ablate", rec["ablate"] + 1) or {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": []})
    monkeypatch.setattr(ap, "_env_matrix_exec", lambda ns: {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": [{"name": "docker_linux", "status": "PASS", "details": {"skipped_count": 0}}]})
    monkeypatch.setattr(ap, "_dso_pack_exec", lambda ns: {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": []})
    monkeypatch.setattr(ap, "validate_docker_image_ref", lambda ref: {"ref": "img@sha256:" + "1" * 64, "kind": "repo_digest"})
    monkeypatch.setattr(ap, "_run_docker_dso_verify", lambda **kw: {"rc": 0, "status": "VERIFIED", "canonical_sha256": "c", "content_canonical_sha256": "cc", "inputs": {"pack_sha256": "pk1"}, "survived": 0, "caught_timeout": 0, "survived_ids": [], "elapsed_sec": 0.01, "json_path": None})
    monkeypatch.setattr(ap, "_run_host_dso_verify", lambda **kw: {"rc": 0, "status": "VERIFIED", "canonical_sha256": "c", "content_canonical_sha256": "cc", "inputs": {"pack_sha256": "pk1"}, "survived": 0, "caught_timeout": 0, "survived_ids": [], "elapsed_sec": 0.01, "json_path": None})

    ns = argparse.Namespace(
        mode="full", repo=str(repo_d), base="HEAD", task_id="T-AF",
        out_zip=str(out_d / "d.zip"), out_dir=str(out_d), stage_dir=None, pb_out=None,
        patch=str(patch_p), plan=str(plan_p), temp_dir=str(td_d), ablate_spec="ab.json",
        definition=None, prompt=None, e24_discover=None, evidence_files=[],
        test_files=["scripts/tests/test_a.py"], fast_tests=None, tests=["scripts/tests/test_a.py"],
        deps_volume=None, prepare_deps_volume=False, max_mutants=400, qualnames=(), test_map=None,
        baseline_max_sec=120.0, baseline_probe_timeout=180.0, mutate_test_cmd=None, accept=None,
        zip_entry_time="fixed", dso_verify_timeout=100.0, require_delivery_ready=False,
        allow_linux_skips_reason=None, forbid_linux_skips=False, json_out=None,
        affected_timeout=77.0, docker_image="img@sha256:" + "1" * 64,
    )

    # FAIL aborts before ablate, with git apply on non-empty patch
    monkeypatch.setattr(ap.affected_tests, "run_affected_tests", lambda wc, cp, **kw: rec["af_timeouts"].append(kw["timeout"]) or {"status": "FAIL", "reason_code": "AFFECTED_TESTS_TIMEOUT"})
    rep_fail = ap._gate1_exec(ns)
    assert rep_fail["exit_code"] == 1 and rep_fail["overall_status"] == "AFFECTED_TESTS_TIMEOUT" and rec["ablate"] == 0
    assert rec["clones"][-1] == ("--no-hardlinks",) and rec["af_timeouts"][-1] == 77.0
    assert ["checkout", "-q", "--detach", "b" * 40] in rec["git_cmds"]
    assert ["apply", str(patch_p)] in rec["git_cmds"]

    # Direct timing & PASS overall_status test (kills IF_COND_FALSE on 'ok' and arithmetic/round mutants)
    orig_mono = ap.time.monotonic
    t_vals = iter([10.0, 10.12345])
    monkeypatch.setattr(ap.time, "monotonic", lambda: next(t_vals))
    monkeypatch.setattr(ap.affected_tests, "run_affected_tests", lambda wc, cp, **kw: {"status": "PASS", "reason_code": "OK"})
    direct_af = ap._run_gate1_affected_fast(repo_d, "b" * 40, patch_p, plan_p, td_d, timeout=5.0)
    assert direct_af["elapsed_sec"] == 0.123 and direct_af["overall_status"] == "PASS" and direct_af["exit_code"] == 0
    monkeypatch.setattr(ap.time, "monotonic", orig_mono)

    # Empty patch skips git apply; PASS continues into ablate; non-PASS fails closed
    patch_p.write_text("", encoding="utf-8", newline="\n")
    rec["git_cmds"].clear()
    monkeypatch.setattr(ap.affected_tests, "run_affected_tests", lambda wc, cp, **kw: {"status": "PASS", "reason_code": "OK"})
    rep_ok = ap._gate1_exec(ns)
    assert rep_ok["exit_code"] == 0 and any(
        c["name"] == "affected_fast" and c["status"] == "PASS" and c["reason_code"] == "PASS"
        for c in rep_ok["checks"]
    )
    assert not any(c[0] == "apply" for c in rec["git_cmds"]) and rec["ablate"] == 1
    monkeypatch.setattr(ap.affected_tests, "run_affected_tests", lambda wc, cp, **kw: {"status": "NOT_APPLICABLE_NO_AFFECTED", "reason_code": "NOT_APPLICABLE_NO_AFFECTED"})
    rep_na_fail = ap._gate1_exec(ns)
    assert rep_na_fail["exit_code"] == 1 and rep_na_fail["overall_status"] == "NOT_APPLICABLE_NO_AFFECTED" and rec["ablate"] == 1

    # plan=None (with patch set) & patch=None both skip affected_fast cleanly
    orig_plan = ns.plan
    ns.plan = None
    assert not any(c["name"] == "affected_fast" for c in ap._gate1_exec(ns)["checks"])
    ns.plan = orig_plan
    ns.patch = None
    rep_no_patch = ap._gate1_exec(ns)
    assert rep_no_patch["exit_code"] == 0 and not any(c["name"] == "affected_fast" for c in rep_no_patch["checks"])


def test_a1_a2_probe_positive_presence_and_exec_log_tmp_exclusions(tmp_path: Path) -> None:
    """A1/A2: Synthetic probe matrices first (fast fail), then full REPO_ROOT governance scan."""
    bad_repo = _make_min_repo(tmp_path / "bad", {"test_s1_registry.py": "def test_x(): pass\n"})
    with pytest.raises(af.AffectedSelectError) as ei:
        af.find_real_repo_governance_readers(bad_repo)
    assert ei.value.code == "PROBE_KNOWN_TARGET_MISSING"
    with pytest.raises(af.AffectedSelectError):
        af.find_real_repo_governance_literal_asserts(bad_repo)
    with pytest.raises(af.AffectedSelectError):
        af.select_affected_tests(bad_repo, ["docs/governance/s1-registry.json"])
    assert af.find_real_repo_governance_readers(bad_repo, require_probes=False)["all_gov"] == []

    edge_files = _add_three_probes({
        "test_edges.py": (
            "from pathlib import Path\n"
            "CUSTOM_ROOT = Path(__file__).resolve().parents[2]\n"
            "BOGUS = 123\n"
            "def test_custom_mod_root():\n"
            "    p = CUSTOM_ROOT / 'docs' / 'governance' / 'rule-registry.json'\n"
            "    return p\n"
            "def test_bogus_root():\n"
            "    p = BOGUS / 'docs' / 'governance' / 'rule-registry.json'\n"
            "    return p\n"
            "def test_exec_log_skip():\n"
            "    p = CUSTOM_ROOT / 'docs' / 'governance' / 'EXEC-LOG.md' / 'x.json'\n"
            "    return p\n"
            "def test_other_dir_skip():\n"
            "    p = CUSTOM_ROOT / 'docs' / 'other' / 'rule-registry.json'\n"
            "    return p\n"
            "def test_non_json_skip():\n"
            "    p = CUSTOM_ROOT / 'docs' / 'governance' / 'notes.md'\n"
            "    return p\n"
        ),
    })
    edge_res = af.find_real_repo_governance_readers(_make_min_repo(tmp_path / "edges", edge_files))
    assert "scripts/tests/test_edges.py::test_custom_mod_root" in edge_res["all_gov"]
    for excluded in ("test_bogus_root", "test_exec_log_skip", "test_other_dir_skip", "test_non_json_skip"):
        assert f"scripts/tests/test_edges.py::{excluded}" not in edge_res["all_gov"]

    real_res = af.find_real_repo_governance_readers(REPO_ROOT)
    for req in af.REQUIRED_REAL_REPO_GOV_PROBES:
        assert req in real_res["s1_registry"]
    assert (
        "scripts/tests/test_check_consistency.py::test_b116_c20_historical_exact_sha_pinned_and_mutation_killing"
        not in real_res["all_gov"]
    )
    assert "scripts/tests/test_governance_preflight.py::test_cli_location_and_anchor_defenses" in real_res["all_gov"]


def test_a3_a4_ast_literal_count_guard_and_real_repo_clean(tmp_path: Path) -> None:
    """A3/A4: Synthetic literal AST violations first, then real REPO_ROOT cleanliness check."""
    files = _add_three_probes({
        "test_good_real.py": (
            "from pathlib import Path\n"
            "REPO_ROOT = Path(__file__).resolve().parents[2]\n"
            "def test_ok(tmp_path):\n"
            "    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
            "    data = {'schema': 2, 'total': 29, 'confirmed_false': 0}\n"
            "    assert data['schema'] == 2 and data['total'] >= 26 and data['total'] != 1 and data['total'] != True\n"
            "    assert by_status == {'fixed': True} and len([p]) == 1\n"
            "def test_tmp_reassigned(tmp_path):\n"
            "    r = REPO_ROOT\n"
            "    r = tmp_path / 'x'\n"
            "    p = r / 'docs' / 'governance' / 's1-registry.json'\n"
            "    assert p and total == 99\n"
            "def test_untracked_var():\n"
            "    u = OTHER\n"
            "    p = u / 'docs' / 'governance' / 's1-registry.json'\n"
            "    assert p and total == 99\n"
        ),
        "test_bad_eq.py": (
            "from pathlib import Path\n"
            "REPO_ROOT = Path(__file__).resolve().parents[2]\n"
            "def test_fail_eq():\n"
            "    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
            "    data = {'total': 29, 'by_status': {'fixed': 20}}\n"
            "    assert p and data['total'] == 2\n"
            "def test_fail_neq_rhs():\n"
            "    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
            "    assert 30 != data_total\n"
            "def test_fail_dict():\n"
            "    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
            "    assert by_status == {'fixed': 2}\n"
            "def test_fail_str():\n"
            "    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
            "    assert 'causes=29' in info and f'causes={29}' != ''\n"
        ),
    })
    files["test_bad_fstr.py"] = (
        "from pathlib import Path\n"
        "REPO_ROOT = Path(__file__).resolve().parents[2]\n"
        "def test_fstr():\n"
        "    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
        "    x = 1\n"
        "    s = f'causes=29 {x}'\n"
        "    return p, s\n"
    )
    syn = _make_min_repo(tmp_path / "syn", files)
    v = af.find_real_repo_governance_literal_asserts(syn)
    reasons = {item["reason"] for item in v}
    assert reasons == {"LITERAL_COUNT_EQ", "CAUSES_LITERAL"}
    assert len([x for x in v if x["reason"] == "CAUSES_LITERAL"]) == 2
    assert len([x for x in v if x["reason"] == "LITERAL_COUNT_EQ"]) == 3
    assert {item["func"] for item in v}.isdisjoint({"test_ok", "test_tmp_reassigned", "test_untracked_var"})

    assert af.find_real_repo_governance_literal_asserts(REPO_ROOT) == []


def test_a5_a6_a7_first_layer_exact_sets_global_bypass_and_syntax_fail(tmp_path: Path) -> None:
    """B1/NB6: Synthetic import/syntax checks first, then core-subset & NB6 R1 3-mock regression on REPO_ROOT."""
    for gp in af.GLOBAL_AFFECTED_BYPASS_PATHS:
        g_res = af.select_affected_tests(REPO_ROOT, [gp, "scripts/draft_precheck.py"])
        assert g_res["status"] == "ESCALATE_FULL_SUITE" and g_res["scope"] == "FULL" and g_res["reason"] == f"GLOBAL_PATH:{gp}"
        assert "scripts/tests/test_affected_tests.py" in g_res["selected_files"]

    bad = _make_min_repo(tmp_path / "bad_syn", {"test_broken.py": "def oops(:\n"})
    with pytest.raises(af.AffectedSelectError) as ei:
        af.select_affected_tests(bad, ["docs/TASKBOARD.md"])
    assert ei.value.code == "AFFECTED_SELECT_SYNTAX_ERROR" and str(ei.value) == "AFFECTED_SELECT_SYNTAX_ERROR: scripts/tests/test_broken.py:1"

    imp_repo = _make_min_repo(tmp_path / "imp", {
        "test_dotted.py": "import scripts.alpha_mod\n",
        "test_from_scripts.py": "from scripts import alpha_mod\n",
        "test_from_mod.py": "from scripts.alpha_mod import fn\n",
        "test_rel_import.py": "from . import helper\n",
        "test_unrelated_pkg.py": "from other_pkg import alpha_mod\n",
    })
    (imp_repo / "scripts" / "alpha_mod.py").write_text("def fn(): pass\n", encoding="utf-8", newline="\n")
    imp_sel = af.select_affected_tests(imp_repo, ["scripts/alpha_mod.py"])
    assert imp_sel["selected_files"] == [
        "scripts/tests/test_dotted.py",
        "scripts/tests/test_from_mod.py",
        "scripts/tests/test_from_scripts.py",
    ]

    s1 = af.select_affected_tests(REPO_ROOT, ["./docs/governance/s1-registry.json", "docs\\TASKBOARD.md", "   ", "scripts/tests/test_missing_xyz.py", "scripts/tests/helper.py"])
    assert s1["schema_version"] == 1 and s1["status"] == "APPLICABLE"
    assert {
        "scripts/tests/test_cap_count.py",
        "scripts/tests/test_check_consistency.py",
        "scripts/tests/test_draft_precheck.py",
        "scripts/tests/test_s1_registry.py",
    } <= set(s1["selected_files"])
    assert "scripts/tests/test_batch_runner.py" not in s1["selected_files"]
    vp_path = "scripts/" + "verification" + "_primitives.py"
    s2 = af.select_affected_tests(REPO_ROOT, [vp_path])
    expected_s2_core = {
        "scripts/tests/test_batch_runner.py",
        "scripts/tests/test_batch_sim.py",
        "scripts/tests/test_verification_primitives.py",
        "scripts/tests/test_verifier_l10_l8_td145_l5.py",
    }
    assert s2["status"] == "APPLICABLE" and expected_s2_core <= set(s2["selected_files"])
    assert set(s2["selected_files"]).isdisjoint({"scripts/tests/test_s1_registry.py", "scripts/tests/test_cap_count.py", "scripts/tests/test_aud_pipeline.py"})
    s3 = af.select_affected_tests(REPO_ROOT, ["scripts/draft_precheck.py", "scripts/aud_pipeline.py"])
    expected_s3_core = {
        "scripts/tests/test_aud_pipeline.py",
        "scripts/tests/test_d5_td037_harden.py",
        "scripts/tests/test_docker_verify.py",
        "scripts/tests/test_draft_precheck.py",
        "scripts/tests/test_draft_precheck_fast.py",
        "scripts/tests/test_dso_verify.py",
        "scripts/tests/test_gate_runner.py",
        "scripts/tests/test_postmain_verify.py",
        "scripts/tests/test_prompt_builder.py",
        "scripts/tests/test_r5_b111_selfcheck_td176.py",
        "scripts/tests/test_td158_run_report.py",
        "scripts/tests/test_td161_rewrite_bare_returncode.py",
        "scripts/tests/test_td185_reply_sha_guard.py",
        "scripts/tests/test_td190_td191_affected_fast.py",
    }
    assert s3["status"] == "APPLICABLE" and expected_s3_core <= set(s3["selected_files"])
    assert set(s3["selected_files"]).isdisjoint({"scripts/tests/test_batch_runner.py", "scripts/tests/test_s1_registry.py", "scripts/tests/test_cap_count.py"})
    s_other_gov = af.select_affected_tests(REPO_ROOT, ["docs/governance/rule-registry.json"])
    assert s_other_gov["status"] == "APPLICABLE"
    assert "scripts/tests/test_governance_preflight.py" in s_other_gov["selected_files"]

    na = af.select_affected_tests(REPO_ROOT, ["docs/HANDOVER.md"])
    assert na == {"schema_version": 1, "status": "NO_EFFECT", "scope": "NO_EFFECT", "reason": "exact_no_effect_allowlist", "escalation_reason": None, "selected_files": []}

    # NB6: batch_runner.py multi-hop & string-ref selection must catch all 3 R1 missed mocks
    nb6 = af.select_affected_tests(REPO_ROOT, ["scripts/batch_runner.py"])
    assert nb6["status"] == "APPLICABLE"
    assert {
        "scripts/tests/test_delivery_pack_r1.py",
        "scripts/tests/test_delivery_pack_r2.py",
        "scripts/tests/test_prompt_manifest.py",
    } <= set(nb6["selected_files"])


def test_a10_a11_cmd_env_n4_importers_and_n3_timeout_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A10/A11: Fast N2 cmd/env & mock unit guards first, then N4 importers & N3 subprocess integration."""
    # N2 command & environment contract
    td = tmp_path / "iso_td"
    base_env = {"PATH": os.environ.get("PATH", ""), "FORCE_COLOR": "1", "PYTEST_ADDOPTS": "-k x", "PYTHONPATH": "bad", "KEEP": "yes"}
    cmd, clean_env = af.build_affected_pytest_cmd_and_env(sys.executable, ["b.py", "a.py"], temp_dir=td, base_env=base_env)
    assert cmd[:6] == [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q"]
    assert "-x" in cmd and cmd[-2:] == ["a.py", "b.py"]
    for opt in gate4_groups.output_form_args(["-p", "no:cacheprovider", "-q", "-x"]):
        assert opt in cmd
    for k in ("FORCE_COLOR", "PYTEST_ADDOPTS", "PYTHONPATH"):
        assert k not in clean_env
    assert clean_env["KEEP"] == "yes"
    assert clean_env["TEMP"] == str(td) and clean_env["TMP"] == str(td)
    assert clean_env["PYTHONPYCACHEPREFIX"] == str(td / "pyc") and clean_env["PYTHONDONTWRITEBYTECODE"] == "1"
    _, default_env = af.build_affected_pytest_cmd_and_env(sys.executable, ["a.py"], temp_dir=td)
    assert default_env["TEMP"] == str(td)

    syn = _make_min_repo(tmp_path / "runner", {
        "test_pass.py": "def test_ok():\n    assert True\n",
        "test_fail.py": "def test_bad():\n    assert False\n",
        "test_sleep.py": "import time\ndef test_slow():\n    time.sleep(5)\n",
    })
    clean_calls: list[Path] = []
    def _track_clean(p: Path) -> None:
        clean_calls.append(p)
        af._default_cleanup(p)

    af._default_cleanup(tmp_path / "already_gone_xyz")
    r_na = af.run_affected_tests(syn, ["docs/HANDOVER.md"])
    assert {k: r_na[k] for k in ("status", "scope", "reason_code", "rc", "timed_out", "selected_files")} == {"status": "PASS", "scope": "NO_EFFECT", "reason_code": "NO_EFFECT", "rc": 0, "timed_out": False, "selected_files": []}

    # Fast monkeypatched run_bounded check for merge_stderr=True and nested/existing log_path
    seen_kw: dict = {}
    def _spy_rb(*a, **kw):
        seen_kw.update(kw)
        return types.SimpleNamespace(stdout=b"ok", timed_out=False, launch_error=None, returncode=0)
    with monkeypatch.context() as mp:
        mp.setattr(af.bounded_process, "run_bounded", _spy_rb)
        log_spy = tmp_path / "logs" / "sub" / "spy.log"
        af.run_affected_tests(syn, ["scripts/tests/test_pass.py"], log_path=log_spy)
        assert seen_kw["merge_stderr"] is True and log_spy.is_file()
        af.run_affected_tests(syn, ["scripts/tests/test_pass.py"], log_path=log_spy)

    # N4 real repo test-to-test importers (TD-199: core subset, never exact repo-wide list)
    n4_pb = af.select_affected_tests(REPO_ROOT, ["scripts/tests/test_prompt_builder.py"])
    assert {
        "scripts/tests/test_candidate_check.py",
        "scripts/tests/test_delivery_pack.py",
        "scripts/tests/test_delivery_pack_r1.py",
        "scripts/tests/test_delivery_pack_r2.py",
        "scripts/tests/test_prompt_builder.py",
        "scripts/tests/test_reply_check.py",
        "scripts/tests/test_w2_focused_callsites.py",
    } <= set(n4_pb["selected_files"])
    assert "scripts/tests/test_cap_count.py" not in n4_pb["selected_files"]
    n4_rc = af.select_affected_tests(REPO_ROOT, ["scripts/tests/test_reply_check.py"])
    assert {
        "scripts/tests/test_alpha_reply_lines.py",
        "scripts/tests/test_reply_check.py",
        "scripts/tests/test_td188_sync_guard.py",
    } <= set(n4_rc["selected_files"])
    n4_c9 = af.select_affected_tests(REPO_ROOT, ["scripts/tests/test_c9_base_guard.py"])
    assert {
        "scripts/tests/test_c9_base_guard.py",
        "scripts/tests/test_c9_local_history_guard.py",
        "scripts/tests/test_c9_s1_capture_guard.py",
    } <= set(n4_c9["selected_files"])

    # Real subprocess runner: PASS, FAIL (nonzero), LAUNCH_ERROR, TIMEOUT (N3) + single-shot cleanup
    log_ok = tmp_path / "logs" / "sub" / "ok.log"
    r_ok = af.run_affected_tests(syn, ["scripts/tests/test_pass.py"], timeout=30.0, temp_parent=tmp_path, log_path=log_ok, cleanup_fn=_track_clean)
    assert {k: r_ok[k] for k in ("status", "reason_code", "rc", "timed_out", "selected_files", "cleanup_error")} == {"status": "PASS", "reason_code": "OK", "rc": 0, "timed_out": False, "selected_files": ["scripts/tests/test_pass.py"], "cleanup_error": None}
    assert log_ok.is_file() and len(clean_calls) == 1 and clean_calls[0].parent == tmp_path and not clean_calls[0].exists()

    r_fail = af.run_affected_tests(syn, ["scripts/tests/test_fail.py"], timeout=30.0, temp_parent=tmp_path, cleanup_fn=_track_clean)
    assert r_fail["status"] == "FAIL" and r_fail["reason_code"] == "AFFECTED_TESTS_FAILED" and r_fail["rc"] == 1 and r_fail["timed_out"] is False
    assert len(clean_calls) == 2

    r_launch = af.run_affected_tests(syn, ["scripts/tests/test_pass.py"], py_exe="nonexistent_py_exe_td191_xyz", temp_parent=tmp_path, cleanup_fn=_track_clean)
    assert r_launch["status"] == "FAIL" and r_launch["reason_code"] == "AFFECTED_TESTS_LAUNCH_ERROR" and r_launch["rc"] == 127 and r_launch["timed_out"] is False
    assert len(clean_calls) == 3

    r_to = af.run_affected_tests(syn, ["scripts/tests/test_sleep.py"], timeout=0.6, temp_parent=tmp_path, cleanup_fn=_track_clean)
    assert r_to["status"] == "FAIL" and r_to["reason_code"] == "AFFECTED_TESTS_TIMEOUT" and r_to["rc"] == 124 and r_to["timed_out"] is True
    assert len(clean_calls) == 4 and not clean_calls[-1].exists()

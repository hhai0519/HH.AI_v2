#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TD-199/TD-200/TD-201/B1-B4/Q2/NB5/NB6 tests for affected_tests, receipts, tree binding, and callers."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import types
import zipfile

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import affected_tests as af  # noqa: E402
import aud_pipeline as ap  # noqa: E402
import batch_sim as bs  # noqa: E402
import draft_precheck as q2  # noqa: E402
import gate4_groups  # noqa: E402


def _make_min_repo(root: Path, test_files: dict[str, str], scripts: dict[str, str] | None = None) -> Path:
    tdir = root / "scripts" / "tests"
    tdir.mkdir(parents=True, exist_ok=True)
    for name, src in test_files.items():
        (tdir / name).write_text(src, encoding="utf-8", newline="\n")
    for name, src in (scripts or {}).items():
        sp = root / "scripts" / name
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(src, encoding="utf-8", newline="\n")
    return root


def _write_junit(path: Path, cases: list[tuple[str, str, str]]) -> Path:
    """cases: list of (classname, name, status) where status in ('passed','failure','error','skipped')."""
    fails = sum(1 for _, _, s in cases if s == "failure")
    errs = sum(1 for _, _, s in cases if s == "error")
    skips = sum(1 for _, _, s in cases if s == "skipped")
    body = []
    for cname, name, st in cases:
        if st == "passed":
            body.append(f'<testcase classname="{cname}" name="{name}"/>')
        else:
            body.append(f'<testcase classname="{cname}" name="{name}"><{st} message="x"/></testcase>')
    xml = (
        f'<?xml version="1.0" encoding="utf-8"?>'
        f'<testsuite name="pytest" tests="{len(cases)}" failures="{fails}" errors="{errs}" skipped="{skips}">'
        + "".join(body)
        + "</testsuite>"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(xml, encoding="utf-8", newline="\n")
    return path


def _v2_stage_fields(sel_files: list[str] = (), *, extra_lf: list[str] = (), scope: str = "AFFECTED", lf_status: str = "NOT_CONFIGURED") -> dict:
    s1 = list(af.ALL_AST_GUARD_NODEIDS)
    s2 = list(extra_lf)
    s3 = [] if scope == "NO_EFFECT" else list(sel_files)
    ts0, ts1 = "2026-12-31T00:00:00Z", "2026-12-31T00:00:01Z"
    return {
        "started_at_utc": ts0,
        "ended_at_utc": ts1,
        "last_failed_load_status": lf_status,
        "extra_last_failed": list(extra_lf),
        "stages": [
            {"name": "ast_guards", "order": 1, "files_or_nodeids": s1, "started_at_utc": ts0, "ended_at_utc": ts0, "elapsed_sec": 0.1, "status": "PASS", "rc": 0},
            {"name": "changed_and_last_failed", "order": 2, "files_or_nodeids": s2, "started_at_utc": ts0, "ended_at_utc": ts0, "elapsed_sec": 0.0, "status": "PASS", "rc": 0},
            {"name": "remaining_affected", "order": 3, "files_or_nodeids": s3, "started_at_utc": ts0, "ended_at_utc": ts1, "elapsed_sec": 0.2, "status": "PASS", "rc": 0},
        ],
    }


def _init_git_repo(repo_dir: Path) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    env = {"PATH": subprocess.os.environ.get("PATH", ""), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": subprocess.os.devnull}
    def _g(*args: str) -> str:
        res = subprocess.run(["git", "-C", str(repo_dir), *args], capture_output=True, text=True, env=env, check=True)
        return res.stdout.strip()
    _g("init", "-q", "-b", "main")
    _g("config", "user.name", "T")
    _g("config", "user.email", "t@example.invalid")
    (repo_dir / "docs" / "fingerprints").mkdir(parents=True)
    (repo_dir / "docs" / "governance").mkdir(parents=True)
    (repo_dir / "docs" / "HANDOVER.md").write_text("base\n", encoding="utf-8", newline="\n")
    (repo_dir / "docs" / "fingerprints" / "exec-latest.json").write_text('{"v": 0}\n', encoding="utf-8", newline="\n")
    (repo_dir / "docs" / "governance" / "execution-record.json").write_text('{"v": 0}\n', encoding="utf-8", newline="\n")
    (repo_dir / "scripts" / "tests").mkdir(parents=True)
    (repo_dir / "scripts" / "tests" / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8", newline="\n")
    (repo_dir / "scripts" / "diff_ast_mutate.py").write_text(
        "import json, pathlib, sys\nout = sys.argv[sys.argv.index('--json-out') + 1]\n"
        "pathlib.Path(out).write_text(json.dumps({'summary': {'total': 0}, 'mutants': []}), encoding='utf-8')\n",
        encoding="utf-8", newline="\n",
    )
    _g("add", "-A")
    _g("commit", "-q", "-m", "base")
    return _g("rev-parse", "HEAD")


# ---- Fast unit tests first (TD-153) ----

def test_mut_fast_constants_and_helpers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import prompt_builder as pb
    assert af.RECEIPT_SCHEMA_VERSION == 2
    assert af._EMPTY_RUN_OUT == {
        "status": "FAIL", "scope": "UNKNOWN", "reason_code": "", "escalation_reason": None,
        "rc": 0, "timed_out": False, "selected_files": [], "executed_files": [], "groups": [],
        "stages": [], "extra_last_failed": [], "last_failed_load_status": "NOT_CONFIGURED",
        "started_at_utc": "", "ended_at_utc": "",
        "tests_total": 0, "failures": 0, "errors": 0, "skipped": 0,
        "estimated_sec": None, "timeout_sec": 0.0, "elapsed_sec": 0.0, "workers": 0,
        "uncalibrated_default_sec": None, "uncalibrated_count": 0, "cleanup_error": None,
    }
    assert af.DEFAULT_TIMEOUT_CAP_SEC == 3300.0
    assert af.DEFAULT_FULL_TIMEOUT_CAP_SEC == 3300.0
    assert af.DEFAULT_AFFECTED_TIMEOUT_SEC == 3300.0
    assert af._EMPTY_GMETA == {"name": "", "files": [], "rc": None, "sec": 0.0, "tests": 0, "failures": 0, "errors": 0}
    ro = af._make_run_out()
    assert isinstance(ro, dict) and ro["status"] == "FAIL" and ro["selected_files"] == []
    assert ro["selected_files"] is not af._EMPTY_RUN_OUT["selected_files"]

    # normalize_author_paths: empty string (NB14), non-str, whitespace, slash-only, generated
    assert af.normalize_author_paths(["", 123, None, "   ", "///", "./docs/HANDOVER.md", *af.GENERATED_PATHS]) == ["docs/HANDOVER.md"]  # type: ignore[list-item]
    assert af.normalize_author_paths(["", "   "]) == []

    # build_affected_pytest_cmd_and_env: junit_path=None vs set
    cmd_no_j, _ = af.build_affected_pytest_cmd_and_env("py", ["scripts/tests/test_a.py"], temp_dir=tmp_path / "t1")
    assert "-x" in cmd_no_j and "--junitxml" not in cmd_no_j
    cmd_j, _ = af.build_affected_pytest_cmd_and_env("py", ["scripts/tests/test_a.py"], temp_dir=tmp_path / "t2", junit_path=tmp_path / "t2" / "j.xml")
    assert "--junitxml" in cmd_j and "--basetemp" in cmd_j and "-x" not in cmd_j

    # compute_dynamic_timeout_sec: cap_sec override & 3-decimal rounding (both branches)
    assert af.compute_dynamic_timeout_sec(50.0, cap_sec=45.0) == 45.0
    assert af.compute_dynamic_timeout_sec(None, cap_sec=45.1234) == 45.123
    assert af.compute_dynamic_timeout_sec(1.1234, scope="AFFECTED") == 32.247
    assert af.compute_dynamic_timeout_sec(1.1234, scope="FULL") == 32.247
    with monkeypatch.context() as mp_cap:
        mp_cap.setattr(af, "DEFAULT_FULL_TIMEOUT_CAP_SEC", 3400.0)
        assert af.compute_dynamic_timeout_sec(5000.0, scope="FULL") == 3400.0
        assert af.compute_dynamic_timeout_sec(5000.0, scope="AFFECTED") == 3300.0

    # build_affected_receipt default zero fields + _write_json_receipt nested/existing parent
    mkdir_kw: list[dict] = []
    orig_mkdir = Path.mkdir
    def _spy_mkdir(self, mode=0o777, parents=False, exist_ok=False):
        mkdir_kw.append((self.name, parents, exist_ok))
        return orig_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)
    monkeypatch.setattr(Path, "mkdir", _spy_mkdir)
    ar = af.build_affected_receipt(base_oid="1" * 40, author_tree_oid="2" * 40, author_paths=["scripts/a.py"], result={"status": "PASS", "scope": "NO_EFFECT", **_v2_stage_fields(scope="NO_EFFECT")})
    assert ar["tests_total"] == 0 and ar["failures"] == 0 and ar["errors"] == 0 and ar["skipped"] == 0 and ar["elapsed_sec"] == 0.0
    assert ar["workers"] == 0 and ar["author_patch_sha256"] is None
    nested_p = tmp_path / "nest_a" / "nest_b" / "r.json"
    af.write_affected_receipt(nested_p, ar)
    af.write_affected_receipt(nested_p, ar)
    nest_calls = [(p, e) for n, p, e in mkdir_kw if n == "nest_b"]
    assert nested_p.is_file() and nest_calls[0] == (True, True) and nest_calls[-1] == (True, True)

    # parse_and_check_junit_strict: <testsuites> wrapper, empty name, unmapped classname, tests attr mismatch, 2 cases same file
    wrap_ok = tmp_path / "wrap.xml"
    wrap_ok.write_text(
        '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest" tests="2" failures="0" errors="0" skipped="0">'
        '<testcase classname="scripts.tests.test_a" name="test_1"/>'
        '<testcase classname="scripts.tests.test_a" name="test_2"/>'
        '</testsuite></testsuites>',
        encoding="utf-8", newline="\n",
    )
    wp = af.parse_and_check_junit_strict(wrap_ok, ["scripts/tests/test_a.py"])
    assert wp["tests"] == 2 and wp["file_counts"] == {"scripts/tests/test_a.py": 2}
    empty_name = _write_junit(tmp_path / "ename.xml", [("scripts.tests.test_a", "", "passed")])
    with pytest.raises(af.AffectedSelectError, match="JUNIT_DUPLICATE_OR_INVALID_CASE"):
        af.parse_and_check_junit_strict(empty_name, ["scripts/tests/test_a.py"])
    unmapped = _write_junit(tmp_path / "unmap.xml", [("scripts.tests.test_other", "test_1", "passed")])
    with pytest.raises(af.AffectedSelectError, match="JUNIT_UNMAPPED_CASE"):
        af.parse_and_check_junit_strict(unmapped, ["scripts/tests/test_a.py"])
    bad_cnt = tmp_path / "bcnt.xml"
    bad_cnt.write_text(
        '<?xml version="1.0" encoding="utf-8"?><testsuite name="pytest" tests="99" failures="0" errors="0" skipped="0">'
        '<testcase classname="scripts.tests.test_a" name="test_1"/></testsuite>',
        encoding="utf-8", newline="\n",
    )
    with pytest.raises(af.AffectedSelectError, match="JUNIT_COUNT_MISMATCH"):
        af.parse_and_check_junit_strict(bad_cnt, ["scripts/tests/test_a.py"])

    # _load_receipt_common missing & non-dict; verify_affected_receipt / verify_winemu_receipt bool/empty/error guards
    with pytest.raises(af.AffectedSelectError, match="AFFECTED_RECEIPT_MISSING"):
        af.verify_affected_receipt(tmp_path / "absent.json", expected_base_oid="1" * 40, expected_author_tree_oid="2" * 40, expected_author_paths=["scripts/a.py"])
    list_p = tmp_path / "list.json"
    list_p.write_text("[]\n", encoding="utf-8", newline="\n")
    with pytest.raises(af.AffectedSelectError, match="AFFECTED_RECEIPT_INVALID"):
        af.verify_affected_receipt(list_p, expected_base_oid="1" * 40, expected_author_tree_oid="2" * 40, expected_author_paths=["scripts/a.py"])
    base, tree, paths = "1" * 40, "2" * 40, ["scripts/a.py"]
    af_base = af.build_affected_receipt(base_oid=base, author_tree_oid=tree, author_paths=paths, result={"status": "PASS", "scope": "AFFECTED", "selected_files": ["scripts/tests/test_a.py"], "executed_files": ["scripts/tests/test_a.py"], "groups": [{"name": "g1", "rc": 0, "files": ["scripts/tests/test_a.py"], "tests": 1, "failures": 0, "errors": 0}], "tests_total": 1, **_v2_stage_fields(["scripts/tests/test_a.py"])})
    assert af.verify_affected_receipt(af.write_affected_receipt(tmp_path / "af_one.json", af_base), expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)["tests_total"] == 1
    af_ne = af.write_affected_receipt(tmp_path / "af_ne.json", ar)
    assert af.verify_affected_receipt(af_ne, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)["scope"] == "NO_EFFECT"
    for lbl, mut, want in [("bool", lambda d: d.__setitem__("tests_total", True), "AFFECTED_RECEIPT_EMPTY_OR_FAILED"), ("err", lambda d: d.__setitem__("errors", 1), "AFFECTED_RECEIPT_EMPTY_OR_FAILED"), ("no_exec", lambda d: d.__setitem__("executed_files", []), "AFFECTED_RECEIPT_EXECUTED_MISMATCH")]:
        bad = dict(af_base)
        mut(bad)
        bp = af.write_affected_receipt(tmp_path / f"af_{lbl}.json", bad)
        with pytest.raises(af.AffectedSelectError, match=want):
            af.verify_affected_receipt(bp, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)
    af_nb18 = af.build_affected_receipt(
        base_oid=base, author_tree_oid=tree, author_paths=paths, author_patch_sha256="A" * 64,
        result={"status": "PASS", "scope": "AFFECTED", "selected_files": ["scripts/tests/test_a.py"], "executed_files": ["scripts/tests/test_a.py"], "tests_total": 1, "workers": 4, "groups": [{"name": "g1", "rc": 0, "files": ["scripts/tests/test_a.py"], "tests": 1, "failures": 0, "errors": 0}], **_v2_stage_fields(["scripts/tests/test_a.py"])},
    )
    nb18_doc = af.verify_affected_receipt(af.write_affected_receipt(tmp_path / "af_nb18.json", af_nb18), expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)
    assert nb18_doc["workers"] == 4 and nb18_doc["author_patch_sha256"] == "A" * 64
    for lbl, bad_rc in [("rc1", 1), ("rcnone", None)]:
        bad_g = dict(af_nb18)
        bad_g["groups"] = [{"name": "g1", "rc": bad_rc, "files": ["scripts/tests/test_a.py"], "tests": 1}]
        bp_g = af.write_affected_receipt(tmp_path / f"af_g_{lbl}.json", bad_g)
        with pytest.raises(af.AffectedSelectError, match="AFFECTED_RECEIPT_EMPTY_OR_FAILED"):
            af.verify_affected_receipt(bp_g, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)
    wf_base = af.build_winemu_receipt(base_oid=base, author_tree_oid=tree, author_paths=paths, pytest_args=["-q"], parsed_candidate={"tests": 1, "failures": 0, "errors": 0, "junit_sha256": "a" * 64})
    wp_one = af.write_winemu_receipt(tmp_path / "wf_one.json", wf_base)
    assert af.verify_winemu_receipt(wp_one, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths, expected_pytest_args=["-q"])["tests_count"] == 1
    for lbl, mut in [("bool", lambda d: d.__setitem__("tests_count", True)), ("fail", lambda d: d.__setitem__("failures", 1)), ("err", lambda d: d.__setitem__("errors", 1)), ("none_sha", lambda d: d.__setitem__("junit_sha256", None))]:
        bad = dict(wf_base)
        mut(bad)
        bp = af.write_winemu_receipt(tmp_path / f"wf_{lbl}.json", bad)
        with pytest.raises(af.AffectedSelectError, match="WINEMU_RECEIPT_COUNTS_INVALID"):
            af.verify_winemu_receipt(bp, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths, expected_pytest_args=["-q"])

    # prompt_builder.py M-00c421c5b4 (run_protocol_text RUNNER_UPDATED same-turn line)
    pb_lines = pb.run_protocol_text("production", runner_update=True)
    assert any("RUN_STOPPED CODE=RUNNER_UPDATED" in ln and "請立即再次執行第一個命令" in ln for ln in pb_lines)


def test_mut_fast_td232_receipt_group_and_skip_guards(tmp_path: Path) -> None:
    """TD-232(e) / M3: per-group strict int rc/failures/errors==0, total-only all-skip rejection, NO_EFFECT strict skipped==0."""
    base, tree, paths = "1" * 40, "2" * 40, ["scripts/a.py"]
    ok_res = {
        "status": "PASS", "scope": "AFFECTED",
        "selected_files": ["scripts/tests/test_a.py", "scripts/tests/test_b.py"],
        "executed_files": ["scripts/tests/test_a.py", "scripts/tests/test_b.py"],
        "groups": [
            {"name": "g1", "rc": 0, "files": ["scripts/tests/test_a.py"], "tests": 2, "failures": 0, "errors": 0},
            {"name": "g2", "rc": 0, "files": ["scripts/tests/test_b.py"], "tests": 2, "failures": 0, "errors": 0},
        ],
        "tests_total": 4, "failures": 0, "errors": 0, "skipped": 2,
        **_v2_stage_fields(["scripts/tests/test_a.py", "scripts/tests/test_b.py"]),
    }
    rec = af.build_affected_receipt(base_oid=base, author_tree_oid=tree, author_paths=paths, result=ok_res)
    # Partial skip (e.g. one group all-skipped, total skipped < tests_total) MUST remain valid per M3(e)
    rp_ok = af.write_affected_receipt(tmp_path / "ok.json", rec)
    assert af.verify_affected_receipt(rp_ok, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)["skipped"] == 2

    # Per-group failures/errors/rc invalid
    for lbl, g_patch in (
        ("g_fail_1", {"failures": 1}),
        ("g_err_1", {"errors": 1}),
        ("g_fail_bool", {"failures": False}),
        ("g_err_bool", {"errors": False}),
        ("g_rc_bool", {"rc": False}),
        ("g_fail_miss", {"failures": None}),
        ("g_err_miss", {"errors": None}),
    ):
        bad = dict(rec)
        g0 = dict(rec["groups"][0])
        g0.update(g_patch)
        bad["groups"] = [g0, dict(rec["groups"][1])]
        bp = af.write_affected_receipt(tmp_path / f"bad_{lbl}.json", bad)
        with pytest.raises(af.AffectedSelectError, match="AFFECTED_RECEIPT_EMPTY_OR_FAILED"):
            af.verify_affected_receipt(bp, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)

    # All-skipped total rejected; negative/bool skipped rejected
    for lbl, sk_val, want in (
        ("all_skip", 4, "AFFECTED_RECEIPT_ALL_SKIPPED"),
        ("over_skip", 5, "AFFECTED_RECEIPT_ALL_SKIPPED"),
        ("neg_skip", -1, "AFFECTED_RECEIPT_EMPTY_OR_FAILED"),
        ("bool_skip", False, "AFFECTED_RECEIPT_EMPTY_OR_FAILED"),
    ):
        bad = dict(rec, skipped=sk_val)
        bp = af.write_affected_receipt(tmp_path / f"bad_{lbl}.json", bad)
        with pytest.raises(af.AffectedSelectError, match=want):
            af.verify_affected_receipt(bp, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)

    # Boundary tests for tests_total=True / errors=1 / tests_total=1
    bad_tt_bool = dict(rec, tests_total=True)
    bp_tb = af.write_affected_receipt(tmp_path / "bad_tt_bool.json", bad_tt_bool)
    with pytest.raises(af.AffectedSelectError, match="AFFECTED_RECEIPT_EMPTY_OR_FAILED"):
        af.verify_affected_receipt(bp_tb, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)

    bad_err = dict(rec, errors=1)
    bp_er = af.write_affected_receipt(tmp_path / "bad_err.json", bad_err)
    with pytest.raises(af.AffectedSelectError, match="AFFECTED_RECEIPT_EMPTY_OR_FAILED"):
        af.verify_affected_receipt(bp_er, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)

    ok_one = af.build_affected_receipt(
        base_oid=base, author_tree_oid=tree, author_paths=paths,
        result={
            "status": "PASS", "scope": "AFFECTED",
            "selected_files": ["scripts/tests/test_a.py"],
            "executed_files": ["scripts/tests/test_a.py"],
            "groups": [{"name": "g1", "rc": 0, "files": ["scripts/tests/test_a.py"], "tests": 1, "failures": 0, "errors": 0}],
            "tests_total": 1, "failures": 0, "errors": 0, "skipped": 0,
            **_v2_stage_fields(["scripts/tests/test_a.py"]),
        },
    )
    rp_one = af.write_affected_receipt(tmp_path / "ok_one.json", ok_one)
    assert af.verify_affected_receipt(rp_one, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)["tests_total"] == 1

    # run_affected_tests MUST fail closed with AFFECTED_TESTS_ALL_SKIPPED (rc=1) when all tests skip
    skip_repo = tmp_path / "skip_repo"
    (skip_repo / "scripts" / "tests").mkdir(parents=True)
    (skip_repo / "scripts" / "a.py").write_text("X = 1\n", encoding="utf-8", newline="\n")
    (skip_repo / "scripts" / "tests" / "test_a.py").write_text(
        "import pytest\n\n@pytest.mark.skip(reason='all')\ndef test_s():\n    assert True\n",
        encoding="utf-8", newline="\n",
    )
    sk_res = af.run_affected_tests(
        skip_repo, ["scripts/a.py"], py_exe=sys.executable, temp_parent=tmp_path,
        base_oid=base, author_tree_oid=tree,
    )
    assert sk_res["status"] == "FAIL"
    assert sk_res["reason_code"] == "AFFECTED_TESTS_ALL_SKIPPED"
    assert sk_res["rc"] == 1

    # NO_EFFECT strict int == 0 for failures/errors/skipped
    ne = af.build_affected_receipt(base_oid=base, author_tree_oid=tree, author_paths=["docs/HANDOVER.md"], result={"status": "PASS", "scope": "NO_EFFECT", **_v2_stage_fields(scope="NO_EFFECT")})
    for field, bad_val in (("failures", False), ("errors", False), ("skipped", False), ("skipped", 1), ("failures", 1), ("errors", 1)):
        bad_ne = dict(ne, **{field: bad_val})
        bp = af.write_affected_receipt(tmp_path / f"bad_ne_{field}_{bad_val}.json", bad_ne)
        with pytest.raises(af.AffectedSelectError, match="AFFECTED_RECEIPT_INVALID"):
            af.verify_affected_receipt(bp, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=["docs/HANDOVER.md"])



def test_mut_fast_nb25_and_nb26b_receipt_tampering_and_regex(tmp_path: Path) -> None:
    """NB25: re-selection, executed==selected, non-empty groups, test sum, group files union (no dupes), NO_EFFECT strictness; NB26(b): .+.md$ -> .+\\.md$."""
    syn = _make_min_repo(
        tmp_path / "nb25_repo",
        {
            "test_a.py": "import mod_a\ndef test_a(): pass\n",
            "test_b.py": "import mod_a\ndef test_b(): pass\n",
            "test_check_27_secret_guidance.py": "def test_c27(): pass\n",
            "test_check_consistency.py": "def test_cc(): pass\n",
            "test_rule_loadability.py": "def test_rl(): pass\n",
            "test_rule_traceability.py": "def test_rt(): pass\n",
        },
        scripts={"mod_a.py": "X = 1\n"},
    )
    # NB26(b): .agents/fooXmd MUST NOT match rule tests (escalates to FULL instead)
    (syn / ".agents").mkdir(exist_ok=True)
    sel_xmd = af.select_affected_tests(syn, [".agents/fooXmd"])
    assert sel_xmd["status"] == "ESCALATE_FULL_SUITE" and sel_xmd["scope"] == "FULL"
    sel_md = af.select_affected_tests(syn, [".agents/foo.md"])
    assert sel_md["status"] == "APPLICABLE" and "scripts/tests/test_rule_loadability.py" in sel_md["selected_files"]
    sel_cmd = af.select_affected_tests(syn, [".claude/bar.md"])
    assert sel_cmd["status"] == "APPLICABLE" and "scripts/tests/test_rule_loadability.py" in sel_cmd["selected_files"]

    base, tree, paths = "1" * 40, "2" * 40, ["scripts/mod_a.py"]
    good_res = {
        "status": "PASS", "scope": "AFFECTED",
        "selected_files": ["scripts/tests/test_a.py", "scripts/tests/test_b.py"],
        "executed_files": ["scripts/tests/test_b.py", "scripts/tests/test_a.py"],
        "groups": [
            {"name": "g1", "rc": 0, "files": ["scripts/tests/test_a.py"], "tests": 2, "failures": 0, "errors": 0},
            {"name": "g2", "rc": 0, "files": ["scripts/tests/test_b.py"], "tests": 3, "failures": 0, "errors": 0},
        ],
        "tests_total": 5, "failures": 0, "errors": 0,
        **_v2_stage_fields(["scripts/tests/test_a.py", "scripts/tests/test_b.py"]),
    }
    good = af.build_affected_receipt(base_oid=base, author_tree_oid=tree, author_paths=paths, result=good_res)
    gp = af.write_affected_receipt(tmp_path / "good.json", good)
    assert af.verify_affected_receipt(gp, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths, repo_root=syn)["tests_total"] == 5

    # All SO tampering scenarios MUST fail closed
    tamper_cases = [
        ("exec_truncated", lambda d: d.__setitem__("executed_files", ["scripts/tests/test_a.py"]), "AFFECTED_RECEIPT_EXECUTED_MISMATCH"),
        ("groups_empty", lambda d: d.__setitem__("groups", []), "AFFECTED_RECEIPT_EMPTY_OR_FAILED"),
        ("groups_not_list", lambda d: d.__setitem__("groups", "nope"), "AFFECTED_RECEIPT_INVALID"),
        ("groups_non_dict", lambda d: d.__setitem__("groups", ["bad"]), "AFFECTED_RECEIPT_INVALID"),
        ("sel_dup", lambda d: d.__setitem__("selected_files", ["scripts/tests/test_a.py", "scripts/tests/test_a.py"]), "AFFECTED_RECEIPT_INVALID"),
        ("exec_dup", lambda d: d.__setitem__("executed_files", ["scripts/tests/test_a.py", "scripts/tests/test_a.py"]), "AFFECTED_RECEIPT_INVALID"),
        ("sel_forged", lambda d: d.__setitem__("selected_files", ["scripts/tests/test_a.py"]), "AFFECTED_RECEIPT_SELECTED_MISMATCH"),
        ("scope_no_effect", lambda d: (d.__setitem__("scope", "NO_EFFECT"), d.__setitem__("tests_total", 0), d.__setitem__("selected_files", []), d.__setitem__("executed_files", []), d.__setitem__("groups", [])), "AFFECTED_RECEIPT_SCOPE_MISMATCH"),
        ("group_tests_zero", lambda d: d.__setitem__("groups", [{"name": "g1", "rc": 0, "files": ["scripts/tests/test_a.py"], "tests": 0, "failures": 0, "errors": 0}, {"name": "g2", "rc": 0, "files": ["scripts/tests/test_b.py"], "tests": 5, "failures": 0, "errors": 0}]), "AFFECTED_RECEIPT_GROUPS_TOTAL_MISMATCH"),
        ("group_tests_bool", lambda d: d.__setitem__("groups", [{"name": "g1", "rc": 0, "files": ["scripts/tests/test_a.py"], "tests": True, "failures": 0, "errors": 0}, {"name": "g2", "rc": 0, "files": ["scripts/tests/test_b.py"], "tests": 4, "failures": 0, "errors": 0}]), "AFFECTED_RECEIPT_GROUPS_TOTAL_MISMATCH"),
        ("group_sum_mismatch", lambda d: d.__setitem__("tests_total", 6), "AFFECTED_RECEIPT_GROUPS_TOTAL_MISMATCH"),
        ("group_files_empty", lambda d: d.__setitem__("groups", [{"name": "g1", "rc": 0, "files": [], "tests": 2, "failures": 0, "errors": 0}, {"name": "g2", "rc": 0, "files": ["scripts/tests/test_b.py"], "tests": 3, "failures": 0, "errors": 0}]), "AFFECTED_RECEIPT_GROUPS_FILES_MISMATCH"),
        ("group_files_dup", lambda d: d.__setitem__("groups", [{"name": "g1", "rc": 0, "files": ["scripts/tests/test_a.py"], "tests": 2, "failures": 0, "errors": 0}, {"name": "g2", "rc": 0, "files": ["scripts/tests/test_a.py", "scripts/tests/test_b.py"], "tests": 3, "failures": 0, "errors": 0}]), "AFFECTED_RECEIPT_GROUPS_FILES_MISMATCH"),
        ("group_files_missing", lambda d: d.__setitem__("groups", [{"name": "g1", "rc": 0, "files": ["scripts/tests/test_a.py"], "tests": 5, "failures": 0, "errors": 0}]), "AFFECTED_RECEIPT_GROUPS_FILES_MISMATCH"),
        ("sel_non_list", lambda d: d.__setitem__("selected_files", "bad"), "AFFECTED_RECEIPT_INVALID"),
        ("sel_non_str", lambda d: d.__setitem__("selected_files", [123]), "AFFECTED_RECEIPT_INVALID"),
        ("exec_non_list", lambda d: d.__setitem__("executed_files", "bad"), "AFFECTED_RECEIPT_INVALID"),
        ("exec_non_str", lambda d: d.__setitem__("executed_files", [123]), "AFFECTED_RECEIPT_INVALID"),
        ("groups_int", lambda d: d.__setitem__("groups", 123), "AFFECTED_RECEIPT_INVALID"),
        ("group_files_int", lambda d: d.__setitem__("groups", [{"name": "g1", "rc": 0, "files": 123, "tests": 2, "failures": 0, "errors": 0}, {"name": "g2", "rc": 0, "files": ["scripts/tests/test_b.py"], "tests": 3, "failures": 0, "errors": 0}]), "AFFECTED_RECEIPT_GROUPS_FILES_MISMATCH"),
        ("group_files_non_str", lambda d: d.__setitem__("groups", [{"name": "g1", "rc": 0, "files": [123], "tests": 2, "failures": 0, "errors": 0}, {"name": "g2", "rc": 0, "files": ["scripts/tests/test_b.py"], "tests": 3, "failures": 0, "errors": 0}]), "AFFECTED_RECEIPT_GROUPS_FILES_MISMATCH"),
    ]
    for lbl, mut, want in tamper_cases:
        bad = json.loads(json.dumps(good))
        mut(bad)
        bp = af.write_affected_receipt(tmp_path / f"tamper_{lbl}.json", bad)
        with pytest.raises(af.AffectedSelectError, match=want) as exc_t:
            af.verify_affected_receipt(bp, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths, repo_root=syn)
        if lbl in ("group_files_empty", "group_files_int", "group_files_non_str"):
            assert "group_files_invalid" in str(exc_t.value), (lbl, str(exc_t.value))
    # Kill L580 bool(exec_files) check (without repo_root, empty sel/exec with non-empty groups & tests_total>0)
    bad_no_exec = json.loads(json.dumps(good))
    bad_no_exec["selected_files"] = []
    bad_no_exec["executed_files"] = []
    bad_no_exec["stages"][2]["files_or_nodeids"] = []
    bp_ne = af.write_affected_receipt(tmp_path / "tamper_empty_exec_both.json", bad_no_exec)
    with pytest.raises(af.AffectedSelectError, match="AFFECTED_RECEIPT_EMPTY_OR_FAILED"):
        af.verify_affected_receipt(bp_ne, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)

    # NO_EFFECT receipt with forged non-empty fields rejected even without repo_root
    ne_base = af.build_affected_receipt(base_oid=base, author_tree_oid=tree, author_paths=["docs/HANDOVER.md"], result={"status": "PASS", "scope": "NO_EFFECT"})
    for lbl, mut in [
        ("ne_tests", lambda d: d.__setitem__("tests_total", 1)),
        ("ne_bool", lambda d: d.__setitem__("tests_total", False)),
        ("ne_groups", lambda d: d.__setitem__("groups", [{"name": "g1", "rc": 0}])),
        ("ne_fail", lambda d: d.__setitem__("failures", 1)),
        ("ne_err", lambda d: d.__setitem__("errors", 1)),
        ("ne_sel", lambda d: d.__setitem__("selected_files", ["scripts/tests/test_a.py"])),
        ("ne_exec", lambda d: d.__setitem__("executed_files", ["scripts/tests/test_a.py"])),
    ]:
        bad_ne = json.loads(json.dumps(ne_base))
        mut(bad_ne)
        bp_ne = af.write_affected_receipt(tmp_path / f"bad_{lbl}.json", bad_ne)
        with pytest.raises(af.AffectedSelectError, match="AFFECTED_RECEIPT_INVALID"):
            af.verify_affected_receipt(bp_ne, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=["docs/HANDOVER.md"])


def test_mut_fast_git_ro_and_compute_tree_mocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # _git_ro check=False, timeout=60, non-zero returncode
    seen_sp: list[tuple[list[str], dict]] = []
    def _fake_sp(cmd, **kw):
        seen_sp.append((cmd, kw))
        rc = 1 if "fail" in cmd else 0
        return subprocess.CompletedProcess(cmd, rc, stdout=b"ok\n", stderr=b"boom")
    monkeypatch.setattr(af.subprocess, "run", _fake_sp)
    assert af._git_ro(tmp_path, ["status"], {}) == b"ok\n"
    assert seen_sp[-1][1]["check"] is False and seen_sp[-1][1]["timeout"] == 60 and seen_sp[-1][1]["capture_output"] is True
    with pytest.raises(af.AffectedSelectError, match="AUTHOR_TREE_GIT_FAILED"):
        af._git_ro(tmp_path, ["fail"], {})

    # compute_author_tree_oid validation + mocked full branch coverage
    with pytest.raises(af.AffectedSelectError, match="AUTHOR_TREE_BASE_INVALID"):
        af.compute_author_tree_oid(tmp_path, 123, ["a.py"])  # type: ignore[arg-type]
    with pytest.raises(af.AffectedSelectError, match="AUTHOR_TREE_BASE_INVALID"):
        af.compute_author_tree_oid(tmp_path, "bad", ["a.py"])
    monkeypatch.setenv("GIT_DIR", "should-be-stripped")
    monkeypatch.setenv("KEEP_ENV", "1")
    git_calls: list[tuple[list[str], dict]] = []
    base_tree = "a" * 40
    cur_tree = [base_tree]
    def _fake_git_ro(repo_p, args, env, *, input_bytes=None):
        git_calls.append((list(args), dict(env)))
        if args[0] == "rev-parse" and "--git-common-dir" in args:
            return str(tmp_path / ".git").encode("utf-8")
        if args[0] == "rev-parse":
            assert Path(env["GIT_OBJECT_DIRECTORY"]).is_dir()
            return base_tree.encode("ascii")
        if args[0] == "ls-tree":
            return b"100755 tree " + b"b" * 40 + b"\tnt_exec\x00100755 blob " + b"c" * 40 + b"\texec.sh\x00"
        if args[0] == "hash-object":
            return b"d" * 40
        if args[0] == "write-tree":
            return cur_tree[0].encode("ascii")
        return b""
    monkeypatch.setattr(af, "_git_ro", _fake_git_ro)

    # Empty author_paths skips ls-tree & unchanged check; non-empty unchanged tree raises AUTHOR_TREE_UNCHANGED_FROM_BASE
    assert af.compute_author_tree_oid(tmp_path, "1" * 40, []) == base_tree
    assert not any(c[0][0] == "ls-tree" for c in git_calls)
    (tmp_path / "unch.txt").write_bytes(b"same")
    with pytest.raises(af.AffectedSelectError, match="AUTHOR_TREE_UNCHANGED_FROM_BASE"):
        af.compute_author_tree_oid(tmp_path, "1" * 40, ["unch.txt"], worktree_root=tmp_path)

    # Invalid path traversal rejected
    with pytest.raises(af.AffectedSelectError, match="AUTHOR_TREE_PATH_INVALID"):
        af.compute_author_tree_oid(tmp_path, "1" * 40, ["../escape.py"])

    # Removed file + existing exec blob + symlink + posix exec bit 0o1 + non-exec 0o2 + nt exec ignored
    cur_tree[0] = "e" * 40
    wt = tmp_path / "wt"
    wt.mkdir()
    for rel in ("exec.sh", "sym", "p_exec", "p_noexec", "nt_exec"):
        (wt / rel).write_bytes(b"data")
    modes_by_name = {"exec.sh": 0o100644, "sym": 0o120777, "p_exec": 0o100645, "p_noexec": 0o100646, "nt_exec": 0o100755}
    orig_lexists, orig_lstat = af.os.path.lexists, af.os.lstat
    monkeypatch.setattr(af.os.path, "lexists", lambda p: Path(p).name != "gone.txt" and orig_lexists(p))

    git_calls.clear()
    real_os = af.os
    class _OsProxy:
        def __init__(self, name_val: str) -> None:
            self.name = name_val
        def lstat(self, p, *a, **kw):
            if not kw and isinstance(p, (str, Path)) and Path(p).name in modes_by_name:
                return types.SimpleNamespace(st_mode=modes_by_name[Path(p).name])
            return orig_lstat(p, *a, **kw)
        def readlink(self, p):
            return "target_lnk"
        def __getattr__(self, attr: str):
            return getattr(real_os, attr)
    monkeypatch.setattr(af, "os", _OsProxy("posix"))
    assert af.compute_author_tree_oid(tmp_path, "1" * 40, ["gone.txt", "exec.sh", "sym", "p_exec", "p_noexec"], worktree_root=wt) == "e" * 40
    for args, env in git_calls:
        if args[0] == "rev-parse" and "--git-common-dir" not in args:
            assert "GIT_DIR" not in env and env.get("KEEP_ENV") == "1" and "GIT_INDEX_FILE" in env
    assert any(a[:2] == ["update-index", "--force-remove"] and a[-1] == "gone.txt" for a, _ in git_calls)
    assert ["read-tree", base_tree] in [a for a, _ in git_calls]
    cacheinfos = {a[-1].split(",", 2)[2]: a[-1].split(",", 2)[0] for a, _ in git_calls if a[:3] == ["update-index", "--add", "--cacheinfo"]}
    assert cacheinfos == {"exec.sh": "100755", "sym": "120000", "p_exec": "100755", "p_noexec": "100644"}

    git_calls.clear()
    monkeypatch.setattr(af, "os", _OsProxy("nt"))
    af.compute_author_tree_oid(tmp_path, "1" * 40, ["nt_exec"], worktree_root=wt)
    nt_ci = [a[-1].split(",", 2)[0] for a, _ in git_calls if a[:3] == ["update-index", "--add", "--cacheinfo"]]
    assert nt_ci == ["100644"]


def test_mut_fast_select_synthetic_edge_cases(tmp_path: Path) -> None:
    # B5: synthetic repo with direct string-ref ONLY (no import at all, not even transitive)
    syn = _make_min_repo(
        tmp_path / "b5_str",
        {
            "test_direct_str.py": "CMD = 'mod_a.py'\ndef test_d(): pass\n",
            "test_imp_helper.py": "import helper_x\ndef test_h(): pass\n",
            "test_self.py": "def test_self(): pass\n",
            "test_imp_self.py": "import test_self\ndef test_is(): pass\n",
            "test_affected_tests.py": "def test_af_stub(): pass\n",
            "test_td190_td191_affected_fast.py": "def test_td190_stub(): pass\n",
            "test_cap_count.py": "def test_cap_stub(): pass\n",
            "test_check_27_secret_guidance.py": "def test_c27_stub(): pass\n",
            "test_channel_gateway_core.py": "def test_gw_stub(): pass\n",
            "test_s1_registry.py": (
                "from pathlib import Path\nREPO_ROOT = Path(__file__).resolve().parents[2]\n"
                "def test_real_repo_registry_passes_check_and_summary():\n    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
            ),
            "test_check_consistency.py": (
                "from pathlib import Path\nREPO_ROOT = Path(__file__).resolve().parents[2]\n"
                "def test_check_31_real_repo_passes():\n    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
            ),
            "test_draft_precheck.py": (
                "from pathlib import Path\nREPO_ROOT = Path(__file__).resolve().parents[2]\n"
                "def test_beta1_s1_registry_summary_printed_when_present_and_omitted_when_absent():\n    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
            ),
            "test_other_gov.py": (
                "from pathlib import Path\nREPO_ROOT = Path(__file__).resolve().parents[2]\n"
                "def test_g():\n    p = REPO_ROOT / 'docs' / 'governance' / 'custom.json'\n"
            ),
        },
        scripts={"mod_a.py": "VAL = 1\n"},
    )
    (syn / "scripts" / "tests" / "helper_x.py").write_text("X = 1\n", encoding="utf-8", newline="\n")

    empty = af.select_affected_tests(syn, [])
    assert empty["status"] == "NO_EFFECT" and empty["reason"] == "no_author_paths"
    # NB14: empty / whitespace strings normalize away cleanly (never unmapped escalation)
    assert af.select_affected_tests(syn, ["", "   "])["status"] == "NO_EFFECT"
    assert af.select_affected_tests(syn, ["", "scripts/mod_a.py"])["selected_files"] == ["scripts/tests/test_direct_str.py"]
    # Fast synthetic checks for EXACT_NO_EFFECT, GLOBAL_BYPASS, DOC_TO_REAL_REPO, EXPLICIT_FAMILY, TD-200
    assert af.select_affected_tests(syn, ["docs/HANDOVER.md"]) == {"schema_version": 1, "status": "NO_EFFECT", "scope": "NO_EFFECT", "reason": "exact_no_effect_allowlist", "escalation_reason": None, "selected_files": []}
    gb = af.select_affected_tests(syn, ["conftest.py", "docs/HANDOVER.md"])
    assert gb["status"] == "ESCALATE_FULL_SUITE" and gb["scope"] == "FULL" and gb["reason"] == "GLOBAL_PATH:conftest.py"
    tb = af.select_affected_tests(syn, ["docs/TASKBOARD.md"])
    assert tb["status"] == "APPLICABLE" and "scripts/tests/test_cap_count.py" in tb["selected_files"] and "scripts/tests/test_check_consistency.py" in tb["selected_files"]
    ops = af.select_affected_tests(syn, ["docs/ops/sample.md"])
    assert ops["status"] == "APPLICABLE" and "scripts/tests/test_check_27_secret_guidance.py" in ops["selected_files"]
    gw = af.select_affected_tests(syn, ["setup-gateway.ps1"])
    assert gw["status"] == "APPLICABLE" and gw["selected_files"] == ["scripts/tests/test_channel_gateway_core.py"]
    assert "scripts/tests/test_td190_td191_affected_fast.py" in af.select_affected_tests(syn, ["scripts/tests/test_self.py"])["selected_files"]

    # Direct string-only ref selects test_direct_str.py
    direct = af.select_affected_tests(syn, ["scripts/mod_a.py"])
    assert direct["status"] == "APPLICABLE" and direct["selected_files"] == ["scripts/tests/test_direct_str.py"]

    # Present test file + absent test file + non-test helper in scripts/tests/
    t_pres = af.select_affected_tests(syn, ["scripts/tests/test_self.py"])
    assert t_pres["status"] == "APPLICABLE" and "scripts/tests/test_self.py" in t_pres["selected_files"] and "scripts/tests/test_imp_self.py" in t_pres["selected_files"]
    t_abs = af.select_affected_tests(syn, ["scripts/tests/test_missing_xyz.py"])
    assert t_abs["status"] == "APPLICABLE" and "scripts/tests/test_missing_xyz.py" not in t_abs["selected_files"]
    hlp = af.select_affected_tests(syn, ["scripts/tests/helper_x.py"])
    assert hlp["status"] == "APPLICABLE" and hlp["selected_files"] == ["scripts/tests/test_imp_helper.py"]

    # Governance JSON vs execution-record.json (GENERATED -> NO_EFFECT)
    gov = af.select_affected_tests(syn, ["docs/governance/custom.json"])
    assert gov["status"] == "APPLICABLE" and "scripts/tests/test_other_gov.py" in gov["selected_files"]
    assert af.select_affected_tests(syn, ["docs/governance/execution-record.json"])["status"] == "NO_EFFECT"

    # 6 unmapped paths -> escalation_reason capped at 5
    six = [f"unknown/p{i}.xyz" for i in range(6)]
    esc = af.select_affected_tests(syn, six)
    assert esc["status"] == "ESCALATE_FULL_SUITE"
    assert esc["reason"] == "UNMAPPED_PATH:unknown/p0.xyz"
    assert esc["escalation_reason"] == "UNMAPPED_PATH:" + ",".join(six[:5])


def test_mut_fast_run_affected_tests_matrix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for bad_to in (True, float("nan"), float("inf"), 0.0, -1.0):
        with pytest.raises(ValueError, match="timeout must be finite > 0"):
            af.run_affected_tests(tmp_path, [], timeout=bad_to)  # type: ignore[arg-type]

    # NO_EFFECT with/without receipt conditions + fake monotonic with 5 decimals
    t_vals = iter([10.0 + i * 0.12349 for i in range(200)])
    monkeypatch.setattr(af.time, "monotonic", lambda: next(t_vals))
    monkeypatch.setattr(af.gate4_groups, "load_timings", lambda _p: (_ for _ in ()).throw(AssertionError("no load_timings for NO_EFFECT")))
    ne_rp = tmp_path / "ne_r.json"
    ne_out = af.run_affected_tests(tmp_path, [], receipt_path=ne_rp, base_oid="1" * 40, author_tree_oid="2" * 40, author_patch_sha256="E" * 64)
    assert ne_out["status"] == "PASS" and ne_out["estimated_sec"] == 0.0 and ne_out["uncalibrated_default_sec"] == 0.0 and ne_out["timeout_sec"] == 30.0
    assert ne_out["elapsed_sec"] == 0.247 and ne_rp.is_file()
    ne_rec = json.loads(ne_rp.read_text(encoding="utf-8"))
    assert ne_rec["author_patch_sha256"] == "E" * 64 and ne_rec["workers"] == 0
    assert af.run_affected_tests(tmp_path, [], timeout=42.0)["timeout_sec"] == 42.0
    for lbl, kw in [("no_rp", {"receipt_path": None, "base_oid": "1" * 40, "author_tree_oid": "2" * 40}),
                    ("no_base", {"receipt_path": tmp_path / "nb.json", "base_oid": "", "author_tree_oid": "2" * 40}),
                    ("no_tree", {"receipt_path": tmp_path / "nt.json", "base_oid": "1" * 40, "author_tree_oid": ""})]:
        out_k = af.run_affected_tests(tmp_path, [], **kw)
        assert out_k["status"] == "PASS"
        if kw["receipt_path"] is not None:
            assert not Path(kw["receipt_path"]).exists(), lbl

    # Prepare synthetic repo with gate4_timings.json and mocked runners
    syn = _make_min_repo(tmp_path / "raf", {"test_s.py": "def test_s(): pass\n", "test_p1.py": "def test_p1(): pass\n", "test_p2.py": "def test_p2(): pass\n"})
    (syn / "scripts" / "gate4_timings.json").write_text(
        json.dumps({"schema_version": 1, "unit": "seconds", "files": {"scripts/tests/test_s.py": 1.0, "scripts/tests/test_p1.py": 2.0, "scripts/tests/test_p2.py": 2.0}}),
        encoding="utf-8", newline="\n",
    )
    monkeypatch.setattr(af.gate4_groups, "load_timings", lambda _p: ({"scripts/tests/test_s.py": 7.5}, {"wrong": 9.9}))
    sel_files = ["scripts/tests/test_s.py", "scripts/tests/test_p1.py", "scripts/tests/test_p2.py"]
    monkeypatch.setattr(af, "select_affected_tests", lambda *_a: {"status": "APPLICABLE", "scope": "AFFECTED", "selected_files": sel_files, "escalation_reason": None})

    seen_plan_n: list[int] = []
    plan_cfg: dict = {"seq": ["scripts/tests/test_s.py"], "par": [["scripts/tests/test_p1.py"], ["scripts/tests/test_p2.py"]]}
    def _fake_plan(_files, _tm, n, sequential=()):
        assert _tm == {"scripts/tests/test_s.py": 7.5}
        seen_plan_n.append(n)
        return list(plan_cfg["seq"]), [list(g) for g in plan_cfg["par"]], []
    monkeypatch.setattr(af.gate4_groups, "plan_groups", _fake_plan)

    rb_calls: list[tuple[list[str], float, dict]] = []
    rb_plan: dict[str, tuple[int, bool, str | None, bytes | None, list[tuple[str, str, str]] | None]] = {}
    def _fake_rb(cmd, _cwd, to, env=None, merge_stderr=False):
        rb_calls.append((cmd, to, {"merge_stderr": merge_stderr}))
        jp = Path(cmd[cmd.index("--junitxml") + 1])
        assert jp.parent.is_dir()
        gname = jp.stem
        rc, tout, lerr, stdout, cases = rb_plan[gname]
        if cases is not None:
            _write_junit(jp, cases)
        return types.SimpleNamespace(returncode=rc, timed_out=tout, launch_error=lerr, stdout=stdout)
    monkeypatch.setattr(af.bounded_process, "run_bounded", _fake_rb)

    # Explicit timeout, cpu_count=0 -> max(1, 0) == 1, seq+g1+g2 happy path, receipt + log + mkdir + merge_stderr + py_exe fallback
    rb_plan.update({
        "seq": (0, False, None, b"s-out", [("scripts.tests.test_s", "test_s", "passed")]),
        "g1": (0, False, None, None, [("scripts.tests.test_p1", "test_p1", "passed")]),
        "g2": (0, False, None, b"p2-out", [("scripts.tests.test_p2", "test_p2", "passed")]),
    })
    seen_cpu: list[int | None] = []
    monkeypatch.setattr(af.gate4_groups, "group_count", lambda c: (seen_cpu.append(c) or 0))
    monkeypatch.setattr(af.os, "cpu_count", lambda: 4)
    log_p = tmp_path / "logs" / "af.log"
    rp_ok = tmp_path / "ok_ar.json"
    mkdir_seen: list[dict] = []
    orig_mk = Path.mkdir
    monkeypatch.setattr(Path, "mkdir", lambda self, mode=0o777, parents=False, exist_ok=False: (mkdir_seen.append({"name": self.name, "p": parents, "e": exist_ok}), orig_mk(self, mode=mode, parents=parents, exist_ok=exist_ok))[1])
    res_ok = af.run_affected_tests(syn, ["scripts/a.py"], timeout=55.0, cpu_count=None, py_exe=None, log_path=log_p, receipt_path=rp_ok, base_oid="1" * 40, author_tree_oid="2" * 40, author_patch_sha256="F" * 64)
    assert seen_cpu == [4] and seen_plan_n == [1]
    assert res_ok["status"] == "PASS" and res_ok["rc"] == 0 and res_ok["timeout_sec"] == 55.0 and res_ok["tests_total"] == 3 and res_ok["workers"] == 1
    assert res_ok["estimated_sec"] == 5.0 and res_ok["uncalibrated_default_sec"] == 2.0
    assert [g["name"] for g in res_ok["groups"]] == ["seq", "g1", "g2"]
    assert res_ok["groups"][0]["tests"] == 1 and res_ok["groups"][0]["sec"] == 0.123
    assert log_p.is_file() and b"s-out" in log_p.read_bytes() and b"p2-out" in log_p.read_bytes()
    assert rp_ok.is_file() and all(c[2]["merge_stderr"] is True for c in rb_calls)
    rp_ok_doc = json.loads(rp_ok.read_text(encoding="utf-8"))
    assert rp_ok_doc["workers"] == 1 and rp_ok_doc["scope"] == "AFFECTED" and rp_ok_doc["author_patch_sha256"] == "F" * 64 and rp_ok_doc["timeout_sec"] == res_ok["timeout_sec"]
    assert all(c[0][0] == af.sys.executable for c in rb_calls)
    assert all(m["p"] is True and m["e"] is True for m in mkdir_seen if m["name"] in ("seq", "g1", "g2"))

    # timeout_sec propagated as eff_timeout - (gt0 - t_start) (decreasing, positive); elapsed_sec < 10 kills +
    assert rb_calls[0][1] < 55.0 and rb_calls[0][1] > 50.0
    assert 0 < res_ok["elapsed_sec"] < 10.0 and round(res_ok["elapsed_sec"], 3) == res_ok["elapsed_sec"]

    # Explicit py_exe + APPLICABLE receipt gating (missing receipt_path / base_oid / author_tree_oid)
    rb_calls.clear()
    for lbl, kw in [
        ("ap_no_rp", {"receipt_path": None, "base_oid": "1" * 40, "author_tree_oid": "2" * 40}),
        ("ap_no_base", {"receipt_path": tmp_path / "ap_nb.json", "base_oid": "", "author_tree_oid": "2" * 40}),
        ("ap_no_tree", {"receipt_path": tmp_path / "ap_nt.json", "base_oid": "1" * 40, "author_tree_oid": ""}),
    ]:
        ok_k = af.run_affected_tests(syn, ["scripts/a.py"], timeout=55.0, cpu_count=2, py_exe="custom_py_bin", **kw)
        assert ok_k["status"] == "PASS" and rb_calls[-1][0][0] == "custom_py_bin", lbl
        if kw["receipt_path"] is not None:
            assert not Path(kw["receipt_path"]).exists(), lbl

    # seq failure cases skip par_jobs (timed_out, launch_error, rc=1)
    for lbl, s_ent, want_reason, want_rc, want_to in [
        ("seq_to", (0, True, None, b"", None), "AFFECTED_TESTS_TIMEOUT", af.TIMEOUT_RC, True),
        ("seq_le", (0, False, "noexec", b"", None), "AFFECTED_TESTS_LAUNCH_ERROR", af.LAUNCH_ERR_RC, False),
        ("seq_rc", (1, False, None, b"", [("scripts.tests.test_s", "test_s", "passed")]), "AFFECTED_TESTS_FAILED", 1, False),
    ]:
        rb_calls.clear()
        rb_plan["seq"] = s_ent
        no_rp = tmp_path / f"no_{lbl}.json"
        out_s = af.run_affected_tests(syn, ["scripts/a.py"], timeout=55.0, cpu_count=2, receipt_path=no_rp, base_oid="1" * 40, author_tree_oid="2" * 40)
        assert len(rb_calls) == 1, lbl
        assert out_s["status"] == "FAIL" and out_s["reason_code"] == want_reason and out_s["rc"] == want_rc and out_s["timed_out"] is want_to
        if lbl in ("seq_to", "seq_le"):
            assert out_s["groups"][0]["rc"] == want_rc
        assert [g["name"] for g in out_s["groups"]] == ["seq", "g1", "g2"]
        assert out_s["groups"][1]["skip_reason"] == "AFFECTED_GROUP_SKIPPED_AFTER_FAILURE"
        assert not no_rp.exists()

    # Empty par_jobs does not enter ThreadPoolExecutor
    orig_tpe = af.concurrent.futures.ThreadPoolExecutor
    plan_cfg.update({"seq": ["scripts/tests/test_s.py"], "par": []})
    rb_plan["seq"] = (0, False, None, b"", [("scripts.tests.test_s", "test_s", "passed")])
    monkeypatch.setattr(af.concurrent.futures, "ThreadPoolExecutor", lambda **_k: (_ for _ in ()).throw(AssertionError("should not enter pool")))
    out_np = af.run_affected_tests(syn, ["scripts/a.py"], timeout=55.0, cpu_count=2)
    assert out_np["status"] == "FAIL" and out_np["reason_code"] == "JUNIT_COVERAGE_INCOMPLETE"  # missing p1/p2

    # Restore ThreadPoolExecutor for par-only tests
    monkeypatch.setattr(af.concurrent.futures, "ThreadPoolExecutor", orig_tpe)
    plan_cfg.update({"seq": [], "par": [["scripts/tests/test_p1.py"], ["scripts/tests/test_p2.py"]]})
    monkeypatch.setattr(af, "select_affected_tests", lambda *_a: {"status": "APPLICABLE", "scope": "AFFECTED", "selected_files": ["scripts/tests/test_p1.py", "scripts/tests/test_p2.py"], "escalation_reason": None})

    # g1 timed_out=True, g2 launch_error (timed_out=False) -> enters branch twice, timed_out stays True
    rb_plan["g1"] = (0, True, None, b"", None)
    rb_plan["g2"] = (0, False, "boom", b"", None)
    out_gto = af.run_affected_tests(syn, ["scripts/a.py"], timeout=55.0, cpu_count=2)
    assert out_gto["timed_out"] is True and out_gto["reason_code"] == "AFFECTED_TESTS_TIMEOUT"

    # g1 fails with rc=3, g2 fails with launch_error -> g1 reason/rc preserved (not overwritten)
    rb_plan["g1"] = (3, False, None, b"", [("scripts.tests.test_p1", "test_p1", "passed")])
    rb_plan["g2"] = (0, False, "boom", b"", None)
    out_keep = af.run_affected_tests(syn, ["scripts/a.py"], timeout=55.0, cpu_count=2)
    assert out_keep["reason_code"] == "AFFECTED_TESTS_FAILED" and out_keep["rc"] == 3

    # Duplicate across groups, failures=1 with rc=0, errors=1 with rc=0
    rb_plan["g1"] = (0, False, None, b"", [("scripts.tests.test_p1", "test_p1", "passed")])
    rb_plan["g2"] = (0, False, None, b"", [("scripts.tests.test_p1", "test_p1", "passed")])
    monkeypatch.setattr(af, "parse_and_check_junit_strict", lambda jp, _f: {"tests": 1, "failures": 0, "errors": 0, "skipped": 0, "case_keys": {("c", "k")}, "file_counts": {"scripts/tests/test_p1.py": 1}})
    out_dup = af.run_affected_tests(syn, ["scripts/a.py"], timeout=55.0, cpu_count=2)
    assert out_dup["reason_code"] == "JUNIT_DUPLICATE_ACROSS_GROUPS" and out_dup["rc"] == 1

    monkeypatch.setattr(af, "parse_and_check_junit_strict", lambda jp, f: {"tests": 1, "failures": 1 if jp.stem == "g1" else 0, "errors": 0, "skipped": 0, "case_keys": {(jp.stem, "k")}, "file_counts": {f[0]: 1}})
    out_f1 = af.run_affected_tests(syn, ["scripts/a.py"], timeout=55.0, cpu_count=2)
    assert out_f1["reason_code"] == "AFFECTED_TESTS_FAILED" and out_f1["rc"] == 1

    monkeypatch.setattr(af, "parse_and_check_junit_strict", lambda jp, f: {"tests": 1, "failures": 0, "errors": 1 if jp.stem == "g1" else 0, "skipped": 0, "case_keys": {(jp.stem, "k")}, "file_counts": {f[0]: 1}})
    out_e1 = af.run_affected_tests(syn, ["scripts/a.py"], timeout=55.0, cpu_count=2)
    assert out_e1["reason_code"] == "AFFECTED_TESTS_FAILED" and out_e1["rc"] == 1

    # totals['tests'] == 0 with matching exec_files -> JUNIT_COVERAGE_INCOMPLETE (rc=1); totals['tests'] == 1 passes
    monkeypatch.setattr(af, "parse_and_check_junit_strict", lambda jp, f: {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "case_keys": {(jp.stem, "k")}, "file_counts": {f[0]: 1}})
    out_z = af.run_affected_tests(syn, ["scripts/a.py"], timeout=55.0, cpu_count=2)
    assert out_z["reason_code"] == "JUNIT_COVERAGE_INCOMPLETE" and out_z["rc"] == 1
    plan_cfg.update({"seq": [], "par": [["scripts/tests/test_p1.py"]]})
    monkeypatch.setattr(af, "select_affected_tests", lambda *_a: {"status": "APPLICABLE", "scope": "AFFECTED", "selected_files": ["scripts/tests/test_p1.py"], "escalation_reason": None})
    monkeypatch.setattr(af, "parse_and_check_junit_strict", lambda jp, f: {"tests": 1, "failures": 0, "errors": 0, "skipped": 0, "case_keys": {(jp.stem, "k")}, "file_counts": {f[0]: 1}})
    assert af.run_affected_tests(syn, ["scripts/a.py"], timeout=55.0, cpu_count=2)["status"] == "PASS"


def test_mut_fast_batch_sim_q2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import inspect
    sig = inspect.signature(bs.Sim.__init__)
    assert sig.parameters["verify_source_bytes"].default is False
    assert sig.parameters["quick_gate4"].default is False

    # report_run: setup + reused must NOT emit; apply without reused must NOT emit
    lines: list[str] = []
    sim = bs.Sim.__new__(bs.Sim)
    sim.out = lines.append
    raw_sr = ("RUN_STEP_DONE step=setup\nFOCUSED_REUSED_RECEIPT task=T oid=a\nRUN_END STATE=COMPLETE\n").encode("utf-8")
    sim.report_run("T", 0, raw_sr)
    assert not any("FOCUSED_REUSED_RECEIPT" in ln for ln in lines)
    lines.clear()
    sim.report_run("T", 0, b"RUN_STEP_DONE step=apply\nRUN_END STATE=COMPLETE\n")
    assert not any("FOCUSED_REUSED_RECEIPT" in ln for ln in lines)

    # _verify_and_stage_winemu_receipt full branch coverage
    sim.source = str(tmp_path)
    sim.work = str(tmp_path / "sw")
    (tmp_path / "sw" / ".git").mkdir(parents=True)
    sim.quick_gate4 = False
    sim.winemu_receipt = None
    assert sim._verify_and_stage_winemu_receipt({"focused": {"pytest_args": ["-q"]}, "w2_focused": False}, "d") is None

    rp = tmp_path / "wr.json"
    rp.write_text('{"ok": true}\n', encoding="utf-8", newline="\n")
    sim.winemu_receipt = str(rp)
    sim.quick_gate4 = True
    with pytest.raises(bs.SimError, match="WINEMU_RECEIPT_CONFLICT_QUICK_GATE4"):
        sim._verify_and_stage_winemu_receipt({"focused": {"pytest_args": ["-q"]}, "w2_focused": False}, "d")
    sim.quick_gate4 = False
    with pytest.raises(bs.SimError, match="WINEMU_RECEIPT_NO_FOCUSED"):
        sim._verify_and_stage_winemu_receipt({"focused": None, "w2_focused": False}, "d")
    with pytest.raises(bs.SimError, match="WINEMU_RECEIPT_REQUIRES_W2_FOCUSED"):
        sim._verify_and_stage_winemu_receipt({"focused": {"pytest_args": ["-q"]}, "w2_focused": True}, "d")

    monkeypatch.setattr(bs.batch_runner, "build_authors", lambda *a: {"sub/dir/a.txt": "hello", "sub/dir/b.txt": "world"})
    monkeypatch.setattr(bs.batch_runner, "prompt_lines", lambda d: [])
    def _check_tree_wt(_src, _base, _paths, *, worktree_root):
        assert (Path(worktree_root) / "sub" / "dir" / "a.txt").read_bytes() == b"hello"
        return "2" * 40
    monkeypatch.setattr(af, "compute_author_tree_oid", _check_tree_wt)
    monkeypatch.setattr(af, "verify_winemu_receipt", lambda *a, **k: {"author_tree_oid": "2" * 40, "kind": "winemu"})
    mk_seen: list[dict] = []
    orig_mk = Path.mkdir
    monkeypatch.setattr(Path, "mkdir", lambda self, mode=0o777, parents=False, exist_ok=False: (mk_seen.append({"name": self.name, "p": parents, "e": exist_ok}), orig_mk(self, mode=mode, parents=parents, exist_ok=exist_ok))[1])
    doc = sim._verify_and_stage_winemu_receipt({"base_oid": "1" * 40, "authors": ["sub/dir/a.txt", "sub/dir/b.txt"], "focused": {"pytest_args": ["-q"]}, "w2_focused": False}, "d")
    assert doc == {"author_tree_oid": "2" * 40, "kind": "winemu"}
    assert (tmp_path / "sw" / ".git" / "batch-sim-winemu-receipt.json").read_bytes() == rp.read_bytes()
    assert any(m == {"name": "dir", "p": True, "e": True} for m in mk_seen)

    # run_steps: focused with receipt pops SIM_ROOT_ENV & emits line; non-focused / no receipt calls step()
    step_calls: list[str] = []
    lines.clear()
    sim.env = {bs.batch_runner.SIM_ROOT_ENV: "x"}
    sim.step = lambda task, name: (step_calls.append(name), (0, None))[1]
    sim._verified_winemu_receipt = {"author_tree_oid": "2" * 40}
    sim.run_steps("T-1", ["apply", "focused"])
    assert step_calls == ["apply"] and bs.batch_runner.SIM_ROOT_ENV not in sim.env
    assert any("BATCH_SIM FOCUSED_REUSED_RECEIPT task=T-1 author_tree_oid=" + "2" * 40 in ln for ln in lines)
    step_calls.clear()
    sim._verified_winemu_receipt = None
    sim.run_steps("T-1", ["focused"])
    assert step_calls == ["focused"]

    # main: --winemu-receipt accepted & quick_gate4 False on promotion, True on production
    captured_sim: list[dict] = []
    class _StubSim:
        def __init__(self, source, workdir, locale, git_profile="isolated", verify_source_bytes=False, quick_gate4=False, winemu_receipt=None):
            captured_sim.append({"quick_gate4": quick_gate4, "winemu_receipt": winemu_receipt})
            self.quick_gate4 = quick_gate4
            self.env = {}
        def production(self, *a): pass
        def promotion(self, *a): pass
    monkeypatch.setattr(bs, "Sim", _StubSim)
    assert bs.main(["production", "--source", str(tmp_path), "--workdir", str(tmp_path / "w"), "--prompt", "p.txt", "--winemu-receipt", "wr.json"]) == 0
    assert captured_sim[-1] == {"quick_gate4": False, "winemu_receipt": "wr.json"}
    assert bs.main(["production", "--source", str(tmp_path), "--workdir", str(tmp_path / "w"), "--prompt", "p.txt", "--quick-gate4"]) == 0
    assert captured_sim[-1]["quick_gate4"] is True
    assert bs.main(["promotion", "--source", str(tmp_path), "--workdir", str(tmp_path / "w"), "--prompt", "p.txt"]) == 0
    assert captured_sim[-1]["quick_gate4"] is False


def test_mut_fast_draft_precheck_winemu_and_nb5(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    # _merge_winemu_junit_strict: rc=1 allowed, <testsuites> wrapper, <?xml declaration
    g_wrap = tmp_path / "gw.xml"
    g_wrap.write_text(
        '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest" tests="1" failures="1" errors="0" skipped="0">'
        '<testcase classname="scripts.tests.test_a" name="test_1"><failure message="x"/></testcase></testsuite></testsuites>',
        encoding="utf-8", newline="\n",
    )
    merged = tmp_path / "m.xml"
    q2._merge_winemu_junit_strict([("g1", g_wrap, ["scripts/tests/test_a.py"], 1)], merged, ["scripts/tests/test_a.py"])
    assert merged.read_bytes().startswith(b"<?xml")

    # _run_winemu_grouped full matrix
    clone = tmp_path / "clone"
    (clone / "scripts").mkdir(parents=True)
    (clone / "scripts" / "gate4_timings.json").write_text('{"schema_version":1,"unit":"seconds","files":{}}\n', encoding="utf-8", newline="\n")
    monkeypatch.setattr(q2.gate4_groups, "load_timings", lambda _p: ({}, {}))
    gc_seen: list[int] = []
    monkeypatch.setattr(q2.gate4_groups, "group_count", lambda c: (gc_seen.append(c) or 0))
    monkeypatch.setattr(q2.os, "cpu_count", lambda: None)
    plan_mode: dict = {"seq": ["scripts/tests/test_s.py"], "par": [["scripts/tests/test_p.py"]]}
    plan_n: list[int] = []
    monkeypatch.setattr(q2.gate4_groups, "plan_groups", lambda files, _tm, n, sequential=(): (plan_n.append(n) or (list(plan_mode["seq"]), [list(g) for g in plan_mode["par"]], [])))
    wc_calls: list[list[str]] = []
    wc_rc: dict[str, int] = {"seq": 0, "g1": 0}
    def _fake_wc(_cl, args, xml_p, timeout=60):
        wc_calls.append(list(args))
        gn = Path(xml_p).stem.rsplit("-", 1)[-1]
        assert not Path(xml_p).exists()  # stale xml unlinked
        f = "scripts.tests.test_s" if gn == "seq" else "scripts.tests.test_p"
        st_xml = "failure" if wc_rc[gn] == 1 else "passed"
        _write_junit(Path(xml_p), [(f, "test_1", st_xml)])
        return wc_rc[gn], f"raw-{gn}".encode("utf-8")
    monkeypatch.setattr(q2.batch_sim, "winemu_collect", _fake_wc)
    t_vals = iter([100.0 + i * 0.12349 for i in range(100)])
    monkeypatch.setattr(q2.time, "monotonic", lambda: next(t_vals))

    jp = tmp_path / "winemu-candidate.xml"
    lp = tmp_path / "winemu_base_diff-candidate.log"
    stale_seq = tmp_path / "winemu-candidate-seq.xml"
    stale_seq.write_text("stale", encoding="utf-8", newline="\n")
    parsed = q2._run_winemu_grouped(clone, ["-q", "scripts/tests/test_s.py::test_1", "scripts/tests/test_p.py::test_1"], jp, lp, ["scripts/tests/test_s.py", "scripts/tests/test_p.py"], timeout=30, label="CANDIDATE")
    assert gc_seen == [2] and plan_n == [1]
    assert parsed["rc"] == 0 and 0 < parsed["elapsed_sec"] < 10.0 and round(parsed["elapsed_sec"], 3) == parsed["elapsed_sec"]
    assert lp.is_file() and b"raw-seq" in lp.read_bytes() and b"raw-g1" in lp.read_bytes()
    assert (tmp_path / "winemu_base_diff-candidate-seq.log").read_bytes() == b"raw-seq"
    assert [g["name"] for g in parsed["groups"]] == ["seq", "g1"]
    assert wc_calls[0][0] == "-q" and "scripts/tests/test_s.py::test_1" in wc_calls[0]

    # rc=1 yields final_rc=1; cpu_count=8 forwarded
    gc_seen.clear()
    monkeypatch.setattr(q2.os, "cpu_count", lambda: 8)
    wc_rc["g1"] = 1
    p_r1 = q2._run_winemu_grouped(clone, ["-q", "scripts/tests/test_s.py::test_1", "scripts/tests/test_p.py::test_1"], jp, lp, ["scripts/tests/test_s.py", "scripts/tests/test_p.py"], timeout=30, label="CANDIDATE")
    assert gc_seen == [8] and p_r1["rc"] == 1

    # rem == 1.0 PASS vs rem == 0.99 WINEMU_TIMEOUT
    plan_mode.update({"seq": ["scripts/tests/test_s.py"], "par": []})
    wc_rc["seq"] = 0
    monkeypatch.setattr(q2.time, "monotonic", lambda vals=iter([10.0, 39.0, 39.0]): next(vals))
    assert q2._run_winemu_grouped(clone, ["-q", "scripts/tests/test_s.py::test_1"], jp, lp, ["scripts/tests/test_s.py"], timeout=30, label="CANDIDATE")["rc"] == 0
    monkeypatch.setattr(q2.time, "monotonic", lambda vals=iter([10.0, 39.01]): next(vals))
    with pytest.raises(q2.DraftError, match="WINEMU_TIMEOUT"):
        q2._run_winemu_grouped(clone, ["-q", "scripts/tests/test_s.py::test_1"], jp, lp, ["scripts/tests/test_s.py"], timeout=30, label="CANDIDATE")

    # winemu_stage: BASE excluded new files + receipt boundary table
    w_st = tmp_path / "ws"
    (w_st / "baseclone" / "scripts" / "tests").mkdir(parents=True)
    (w_st / "candclone" / "scripts" / "tests").mkdir(parents=True)
    (w_st / "baseclone" / "scripts" / "tests" / "test_old.py").write_text("x", encoding="utf-8", newline="\n")
    (w_st / "candclone" / "scripts" / "tests" / "test_old.py").write_text("x", encoding="utf-8", newline="\n")
    (w_st / "candclone" / "scripts" / "tests" / "test_new.py").write_text("x", encoding="utf-8", newline="\n")
    defn_p, pr_p, pl_p = w_st / "d.json", w_st / "p.txt", w_st / "pl.json"
    for p in (defn_p, pr_p, pl_p):
        p.write_text("{}\n", encoding="utf-8", newline="\n")
    monkeypatch.setattr(q2, "validate_focused_binding", lambda *a: {
        "d": {"new_files": {"scripts/tests/test_new.py": {}}},
        "pj": {"required_paths": ["scripts/tests/test_new.py"], "allowed_paths": ["scripts/tests/test_new.py"]},
        "spec": {"authors": {"scripts/tests/test_new.py": {"source": {"kind": "block"}}}},
        "args": ["-q", "scripts/tests/test_old.py", "scripts/tests/test_new.py"],
        "paths": ["scripts/tests/test_old.py", "scripts/tests/test_new.py"],
        "changed_tests": ["scripts/tests/test_new.py"],
    })
    exp_seen: dict[str, list[str]] = {}
    cand_state: dict = {"rc": 0, "failures": 0, "errors": 0, "tests": 1}
    def _fake_rwg(_cl, _na, _jp, _lp, expected_paths, *, timeout, label):
        exp_seen[label] = list(expected_paths)
        if label == "BASE":
            return {"rc": 0, "failures": 0, "errors": 0, "tests": 1, "fail_ids": [], "executed_ids": ["scripts/tests/test_old.py::t"], "junit_sha256": "a" * 64}
        return {**cand_state, "fail_ids": [], "executed_ids": ["scripts/tests/test_new.py::t"], "junit_sha256": "b" * 64}
    monkeypatch.setattr(q2, "_run_winemu_grouped", _fake_rwg)
    monkeypatch.setattr(q2.affected_tests, "compute_author_tree_oid", lambda *a, **k: "2" * 40)
    for st_cand, want_rec in [
        ({"rc": 0, "failures": 0, "errors": 0, "tests": 1}, True),
        ({"rc": 1, "failures": 0, "errors": 0, "tests": 1}, False),
        ({"rc": 0, "failures": 1, "errors": 0, "tests": 1}, False),
        ({"rc": 0, "failures": 0, "errors": 1, "tests": 1}, False),
        ({"rc": 0, "failures": 0, "errors": 0, "tests": 0}, False),
    ]:
        (w_st / af.WINEMU_RECEIPT_FILENAME).unlink(missing_ok=True)
        cand_state.update(st_cand)
        q2.winemu_stage(w_st, defn_p, pr_p, pl_p, "1" * 40, timeout=30)
        assert exp_seen["BASE"] == ["scripts/tests/test_old.py"] and exp_seen["CANDIDATE"] == ["scripts/tests/test_new.py", "scripts/tests/test_old.py"]
        assert (w_st / af.WINEMU_RECEIPT_FILENAME).exists() is want_rec, st_cand

    # _run_base_diff_verify_all with valid affected_receipt -> REUSED_RECEIPT, and failing status raises
    w_ar = tmp_path / "w_ar"
    (w_ar / "candclone" / "scripts" / "tests").mkdir(parents=True)
    (w_ar / "candclone" / "scripts" / "a.py").write_text("X = 1\n", encoding="utf-8", newline="\n")
    (w_ar / "candclone" / "scripts" / "tests" / "test_a.py").write_text("import a\ndef test_a():\n    assert a.X == 1\n", encoding="utf-8", newline="\n")
    (w_ar / "plan.json").write_text('{"allowed_paths": ["scripts/a.py"]}', encoding="utf-8", newline="\n")
    rp_ar = af.write_affected_receipt(
        tmp_path / "ar_ok.json",
        af.build_affected_receipt(base_oid="1" * 40, author_tree_oid="2" * 40, author_paths=["scripts/a.py"], result={"status": "PASS", "scope": "AFFECTED", "selected_files": ["scripts/tests/test_a.py"], "executed_files": ["scripts/tests/test_a.py"], "groups": [{"name": "g1", "rc": 0, "files": ["scripts/tests/test_a.py"], "tests": 1, "failures": 0, "errors": 0}], "tests_total": 1, **_v2_stage_fields(["scripts/tests/test_a.py"])}),
    )
    mg_ar = tmp_path / "mg_ar.json"
    mg_ar.write_text("{}", encoding="utf-8", newline="\n")
    monkeypatch.setattr(q2.affected_tests, "compute_author_tree_oid", lambda *a, **k: "2" * 40)
    monkeypatch.setattr(ap, "verify_mutate_gate_receipt", lambda *a, **k: {"status": "PASS"})
    monkeypatch.setattr(q2, "assert_baseclone", lambda *a, **k: "t" * 40)
    monkeypatch.setattr(q2, "_build_verify_all_env", lambda *a, **k: {})
    monkeypatch.setattr(q2, "_run_or_load_base_verify", lambda *a, **k: (0, {"FAIL_IDS": [], "FAILED_GATES": [], "LOG_SHA256": "a"}, {"status": "HIT"}))
    monkeypatch.setattr(q2, "_run_verify_clone", lambda *a, **k: (0, {"FAIL_IDS": [], "FAILED_GATES": [], "LOG_SHA256": "b"}, None))
    monkeypatch.setattr(q2, "classify_base_candidate", lambda *a, **k: "VERIFY_ALL_PASS")
    det_r, _ = q2._run_base_diff_verify_all(w_ar, "1" * 40, {}, gate4_mode="grouped", groups_n=4, eff_timeout=120, cache_dir=tmp_path, affected_receipt=rp_ar, mutate_gate_receipt=mg_ar)
    assert det_r["AFFECTED_FAST"]["reason_code"] == "REUSED_RECEIPT"
    monkeypatch.setattr(q2.affected_tests, "verify_affected_receipt", lambda *a, **k: {"status": "FAIL", "scope": "AFFECTED", "selected_files": []})
    with pytest.raises(q2.DraftError, match="REUSED_RECEIPT"):
        q2._run_base_diff_verify_all(w_ar, "1" * 40, {}, gate4_mode="grouped", groups_n=4, eff_timeout=120, cache_dir=tmp_path, affected_receipt=rp_ar, mutate_gate_receipt=mg_ar)


def test_mut_fast_aud_pipeline_dso_pack_and_gate1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo_p = tmp_path / "ap_repo"
    base_oid = _init_git_repo(repo_p)
    stage = tmp_path / "st"
    stage.mkdir()
    empty_patch = tmp_path / "empty.patch"
    empty_patch.write_text("", encoding="utf-8", newline="\n")
    (repo_p / "docs" / "HANDOVER.md").write_text("changed\n", encoding="utf-8", newline="\n")
    real_patch = tmp_path / "real.patch"
    real_patch.write_text(subprocess.check_output(["git", "-C", str(repo_p), "diff"], text=True), encoding="utf-8", newline="\n")
    (repo_p / "docs" / "HANDOVER.md").write_text("base\n", encoding="utf-8", newline="\n")

    t_vals = iter([100.0 + i * 0.12349 for i in range(200)])
    monkeypatch.setattr(ap.time, "monotonic", lambda: next(t_vals))

    # ns.patch-only (empty patch -> author_paths=[]), raw_ar_arg-only (nonexistent), missing receipt check & elapsed_sec rounding
    with monkeypatch.context() as m_ctx:
        m_ctx.setattr(ap.affected_tests, "verify_affected_receipt", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not verify missing file")))
        for lbl, extra in [("patch_only", ["--patch", str(empty_patch)]), ("raw_ar_only", ["--affected-receipt", str(tmp_path / "nope.json")])]:
            jp = tmp_path / f"j_{lbl}.json"
            rc = ap.main(["dso-pack", "--repo", str(repo_p), "--base", base_oid, "--task-id", "T", "--stage-dir", str(stage), "--out-zip", str(tmp_path / f"z_{lbl}.zip"), "--json-out", str(jp), *extra])
            env_d = json.loads(jp.read_text(encoding="utf-8"))
            assert rc == 1 and env_d["overall_status"] == "AFFECTED_RECEIPT_MISSING"
            assert 0 < env_d["elapsed_sec"] < 10.0 and round(env_d["elapsed_sec"], 3) == env_d["elapsed_sec"]
            chk_m = next(c for c in env_d["checks"] if c["name"] == "affected_receipt_guard")
            assert chk_m["status"] == "FAIL" and chk_m["elapsed_sec"] == 0.0

    # author_paths-only (no --patch, no --affected-receipt) via --changed-files
    st_ap = tmp_path / "st_ap"
    st_ap.mkdir(parents=True)
    jp_ap = tmp_path / "j_ap.json"
    rc_ap = ap.main(["dso-pack", "--repo", str(repo_p), "--base", base_oid, "--task-id", "T", "--stage-dir", str(st_ap), "--changed-files", "docs/HANDOVER.md", "--out-zip", str(tmp_path / "z_ap.zip"), "--json-out", str(jp_ap)])
    assert rc_ap == 1 and json.loads(jp_ap.read_text(encoding="utf-8"))["overall_status"] == "AFFECTED_RECEIPT_MISSING"

    # Build valid receipt, test stage_ar_p auto-discovery, identical bytes ok, conflicting bytes raises, checkout spy, PASS check & round(3)
    wt = tmp_path / "wt_ap"
    (wt / "docs").mkdir(parents=True)
    (wt / "docs" / "HANDOVER.md").write_text("changed\n", encoding="utf-8", newline="\n")
    tree_oid = af.compute_author_tree_oid(repo_p, base_oid, ["docs/HANDOVER.md"], worktree_root=wt)
    rp_ok = af.write_affected_receipt(tmp_path / "ar_good.json", af.build_affected_receipt(base_oid=base_oid, author_tree_oid=tree_oid, author_paths=["docs/HANDOVER.md"], result={"status": "PASS", "scope": "NO_EFFECT", **_v2_stage_fields(scope="NO_EFFECT")}))
    mg_ok = tmp_path / "mg_good.json"
    mg_ok.write_text(json.dumps({"schema_version": ap.MUTATE_GATE_SCHEMA_VERSION, "base_oid": base_oid, "author_tree_oid": tree_oid, "status": "NOT_REQUIRED"}), encoding="utf-8", newline="\n")

    git_cmds: list[list[str]] = []
    orig_rgb = ap._run_git_bounded
    monkeypatch.setattr(ap, "_run_git_bounded", lambda r, a, *x, **k: (git_cmds.append(list(a)), orig_rgb(r, a, *x, **k))[1])
    st_auto = tmp_path / "st_auto"
    (st_auto / "evidence").mkdir(parents=True)
    (st_auto / "evidence" / af.RECEIPT_FILENAME).write_bytes(rp_ok.read_bytes())
    (st_auto / "evidence" / ap.MUTATE_GATE_RECEIPT_FILENAME).write_bytes(mg_ok.read_bytes())
    jp_ok = tmp_path / "j_ok.json"
    assert ap.main(["dso-pack", "--repo", str(repo_p), "--base", base_oid, "--task-id", "T", "--stage-dir", str(st_auto), "--patch", str(real_patch), "--out-zip", str(tmp_path / "z_ok.zip"), "--json-out", str(jp_ok)]) == 0
    assert ["checkout", "-q", base_oid] in git_cmds
    ok_d = json.loads(jp_ok.read_text(encoding="utf-8"))
    arg_chk = next(c for c in ok_d["checks"] if c["name"] == "affected_receipt_guard")
    assert arg_chk["status"] == "PASS" and 0 < arg_chk["elapsed_sec"] < 10.0 and round(arg_chk["elapsed_sec"], 3) == arg_chk["elapsed_sec"]

    # Identical --affected-receipt passes; differing bytes raises AFFECTED_RECEIPT_CONFLICT
    assert ap.main(["dso-pack", "--repo", str(repo_p), "--base", base_oid, "--task-id", "T", "--stage-dir", str(st_auto), "--patch", str(real_patch), "--affected-receipt", str(rp_ok), "--out-zip", str(tmp_path / "z_same.zip")]) == 0
    rp_diff = tmp_path / "ar_diff.json"
    rp_diff.write_bytes(rp_ok.read_bytes() + b"\n")
    with pytest.raises(ap.PipelineError) as exc_info:
        ap._dso_pack_exec(argparse.Namespace(
            repo=str(repo_p), base=base_oid, task_id="T", stage_dir=str(st_auto), patch=str(real_patch),
            out_zip=str(tmp_path / "z_diff.zip"), affected_receipt=str(rp_diff), definition=None,
            spec_review_ref=None, spec_file_sha256=None, closed_loop_exempt=0, test_files=[], fast_tests=[],
            base_matrix_json=None, cand_matrix_json=None, allow_not_run_platform=1, max_mutants=400, qualnames=[],
            test_map=None, accept=None, baseline_max_sec=120.0, baseline_probe_timeout=60.0, temp_dir=str(tmp_path),
            mutate_total_timeout=600.0, mutate_workers=1, mutant_memory_limit_mb=1024, zip_entry_time="fixed",
            collect_from_pb_out=None, run_dual_dso_verify=0, changed_files=[],
        ))
    assert exc_info.value.reason_code == "AFFECTED_RECEIPT_CONFLICT"

    # _run_gate1_affected_fast: 3 combinations of receipt_out & author_paths
    seen_tree_calls: list[int] = []
    monkeypatch.setattr(ap.affected_tests, "compute_author_tree_oid", lambda *a, **k: (seen_tree_calls.append(1) or "2" * 40))
    monkeypatch.setattr(ap.affected_tests, "run_affected_tests", lambda *a, **k: {"status": "PASS", "reason_code": "OK"})
    pl_nonempty = tmp_path / "pl1.json"
    pl_nonempty.write_text('{"allowed_paths": ["docs/HANDOVER.md"]}', encoding="utf-8", newline="\n")
    pl_empty = tmp_path / "pl0.json"
    pl_empty.write_text('{"allowed_paths": []}', encoding="utf-8", newline="\n")
    ap._run_gate1_affected_fast(repo_p, base_oid, empty_patch, pl_nonempty, tmp_path, timeout=None, receipt_out=None)
    ap._run_gate1_affected_fast(repo_p, base_oid, empty_patch, pl_empty, tmp_path, timeout=None, receipt_out=tmp_path / "o.json")
    assert seen_tree_calls == []
    ap._run_gate1_affected_fast(repo_p, base_oid, empty_patch, pl_nonempty, tmp_path, timeout=None, receipt_out=tmp_path / "o.json")
    assert seen_tree_calls == [1]

    # _gate1_exec: exercises base_ns defaults, affected_timeout None vs explicit, af_receipt_arg, _run_gate1_affected_fast call, run_dual_dso_verify=0
    g1_out = tmp_path / "g1_out"
    g1_tmp = tmp_path / "g1_tmp"
    g1_tmp.mkdir()
    af_calls: list[dict] = []
    dp_calls: list[int] = []
    monkeypatch.setattr(ap, "ensure_safe_temp_dir", lambda td, *a, **k: (Path(td), {}))
    monkeypatch.setattr(ap, "_resolve_gate1_plan", lambda _ns: {"mode": "linux-fast-screen", "out_dir": str(g1_out), "test_targets": [], "forbid_skips": 0, "allow_reason": None, "target_zip": tmp_path / "g1.zip"})
    monkeypatch.setattr(ap, "_preflight_lint_exec", lambda _ns: {"exit_code": ap.EXIT_PASS, "overall_status": "PASS", "elapsed_sec": 0.1, "checks": []})
    monkeypatch.setattr(ap, "_run_gate1_affected_fast", lambda *a, **k: (af_calls.append(dict(k)), {"exit_code": ap.EXIT_PASS, "overall_status": "PASS", "elapsed_sec": 0.1, "checks": []})[1])
    monkeypatch.setattr(ap, "_env_matrix_exec", lambda _ns: {"exit_code": ap.EXIT_PASS, "overall_status": "PASS", "elapsed_sec": 0.1, "checks": []})
    monkeypatch.setattr(ap, "_check_linux_skips", lambda *_a, **_k: {"name": "linux_skips", "status": "PASS", "reason_code": "OK", "elapsed_sec": 0.0, "details": {}})
    monkeypatch.setattr(ap, "_dso_pack_exec", lambda sub_ns: (dp_calls.append(sub_ns.run_dual_dso_verify), {"exit_code": ap.EXIT_PASS, "overall_status": "PASS", "elapsed_sec": 0.1, "checks": []})[1])
    monkeypatch.setattr(ap, "_run_docker_dso_verify", lambda **_k: {"json_path": "x.json", "survived_ids": [], "elapsed_sec": 0.1, "exit_code": 0, "overall_status": "VERIFIED"})
    monkeypatch.setattr(ap, "_dso_verified_ok", lambda _r: True)
    ns_g1 = argparse.Namespace(repo=str(repo_p), base=base_oid, patch=str(empty_patch), plan=str(pl_empty), temp_dir=str(g1_tmp), stage_dir=None, ablate_spec=None, pb_out=None, docker_image="sha256:" + "a" * 64)
    assert ap._gate1_exec(ns_g1)["exit_code"] == ap.EXIT_PASS
    assert af_calls[-1]["timeout"] is None and af_calls[-1]["receipt_out"] == g1_out / af.RECEIPT_FILENAME and dp_calls == [0]
    ns_g1b = argparse.Namespace(repo=str(repo_p), base=base_oid, patch=str(empty_patch), plan=str(pl_empty), temp_dir=str(g1_tmp), stage_dir=None, ablate_spec=None, pb_out=None, docker_image="sha256:" + "a" * 64, affected_timeout=12.0, affected_receipt=str(tmp_path / "custom_ar.json"))
    assert ap._gate1_exec(ns_g1b)["exit_code"] == ap.EXIT_PASS
    assert af_calls[-1]["timeout"] == 12.0 and af_calls[-1]["receipt_out"] == tmp_path / "custom_ar.json"


def test_b2_normalize_author_paths_and_digest() -> None:
    raw = [
        "docs\\HANDOVER.md",
        "./docs/HANDOVER.md",
        "docs/fingerprints/exec-latest.json",
        "docs/governance/execution-record.json",
        "   ",
        "scripts/affected_tests.py",
    ]
    norm = af.normalize_author_paths(raw)
    assert norm == ["docs/HANDOVER.md", "scripts/affected_tests.py"]
    assert af.changed_paths_sha256(norm) == hashlib.sha256("docs/HANDOVER.md\nscripts/affected_tests.py".encode("utf-8")).hexdigest()


def test_nb6_synthetic_multihop_transitive_and_cycle(tmp_path: Path) -> None:
    """NB6: Multi-hop transitive closure + string reference + cycle termination in synthetic repo."""
    syn = _make_min_repo(
        tmp_path / "mh",
        {
            "test_leaf.py": "import mod_c\ndef test_leaf(): pass\n",
            "test_str_ref.py": "TARGET = 'mod_b.py'\ndef test_s(): pass\n",
            "test_unrelated.py": "def test_u(): pass\n",
        },
        scripts={
            "mod_a.py": "VAL = 1\n",
            "mod_b.py": "import mod_a\nVAL = mod_a.VAL\n",
            "mod_c.py": "from mod_b import VAL\n",
            "cyc_x.py": "import cyc_y\n",
            "cyc_y.py": "import cyc_x\n",
        },
    )
    sel = af.select_affected_tests(syn, ["scripts/mod_a.py"])
    assert sel["status"] == "APPLICABLE"
    assert sel["selected_files"] == ["scripts/tests/test_leaf.py", "scripts/tests/test_str_ref.py"]
    cyc = af.select_affected_tests(syn, ["scripts/cyc_x.py"])
    assert cyc["status"] == "ESCALATE_FULL_SUITE" and cyc["reason"] == "NO_TESTS_SELECTED"


def test_b3_dynamic_timeout_and_strict_junit(tmp_path: Path) -> None:
    assert af.compute_dynamic_timeout_sec(10.0, scope="AFFECTED") == 50.0
    assert af.compute_dynamic_timeout_sec(0.0, scope="AFFECTED") == af.DEFAULT_TIMEOUT_CONSTANT_SEC
    assert af.compute_dynamic_timeout_sec(5000.0, scope="AFFECTED") == af.DEFAULT_TIMEOUT_CAP_SEC
    assert af.compute_dynamic_timeout_sec(5000.0, scope="FULL") == af.DEFAULT_FULL_TIMEOUT_CAP_SEC
    assert af.compute_dynamic_timeout_sec(None, scope="AFFECTED") == af.DEFAULT_TIMEOUT_CAP_SEC

    # Missing XML
    with pytest.raises(af.AffectedSelectError, match="JUNIT_MISSING"):
        af.parse_and_check_junit_strict(tmp_path / "nope.xml", ["scripts/tests/test_a.py"])
    # Unreadable XML
    bad = tmp_path / "bad.xml"
    bad.write_text("<broken", encoding="utf-8", newline="\n")
    with pytest.raises(af.AffectedSelectError, match="JUNIT_UNREADABLE"):
        af.parse_and_check_junit_strict(bad, ["scripts/tests/test_a.py"])
    # No suite
    nos = tmp_path / "nos.xml"
    nos.write_text("<empty/>", encoding="utf-8", newline="\n")
    with pytest.raises(af.AffectedSelectError, match="JUNIT_NO_SUITE"):
        af.parse_and_check_junit_strict(nos, ["scripts/tests/test_a.py"])
    # Duplicate testcase
    dup = _write_junit(tmp_path / "dup.xml", [
        ("scripts.tests.test_a", "test_1", "passed"),
        ("scripts.tests.test_a", "test_1", "passed"),
    ])
    with pytest.raises(af.AffectedSelectError, match="JUNIT_DUPLICATE_OR_INVALID_CASE"):
        af.parse_and_check_junit_strict(dup, ["scripts/tests/test_a.py"])
    # Missing expected file
    miss = _write_junit(tmp_path / "miss.xml", [("scripts.tests.test_a", "test_1", "passed")])
    with pytest.raises(af.AffectedSelectError, match="JUNIT_COUNT_MISMATCH"):
        af.parse_and_check_junit_strict(miss, ["scripts/tests/test_a.py", "scripts/tests/test_b.py"])
    # Valid
    ok = _write_junit(tmp_path / "ok.xml", [("scripts.tests.test_a", "test_1", "passed")])
    parsed = af.parse_and_check_junit_strict(ok, ["scripts/tests/test_a.py"])
    assert parsed["tests"] == 1 and parsed["failures"] == 0 and parsed["errors"] == 0


def test_b2_b3_q2_receipt_verification_matrices(tmp_path: Path) -> None:
    base = "1" * 40
    tree = "2" * 40
    paths = ["scripts/a.py"]
    res_ok = {
        "status": "PASS", "scope": "AFFECTED", "selected_files": ["scripts/tests/test_a.py"],
        "executed_files": ["scripts/tests/test_a.py"], "groups": [{"name": "g1", "rc": 0, "files": ["scripts/tests/test_a.py"], "tests": 3, "failures": 0, "errors": 0}], "tests_total": 3,
        "failures": 0, "errors": 0, "skipped": 0, "elapsed_sec": 1.2, "timeout_sec": 60.0,
        **_v2_stage_fields(["scripts/tests/test_a.py"]),
    }
    rec = af.build_affected_receipt(base_oid=base, author_tree_oid=tree, author_paths=paths, result=res_ok)
    rp = af.write_affected_receipt(tmp_path / "ar.json", rec)
    assert af.verify_affected_receipt(rp, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)["status"] == "PASS"

    # Negative mutations on affected receipt
    for label, mut, want in (
        ("kind", lambda d: d.__setitem__("kind", "winemu"), "AFFECTED_RECEIPT_KIND_MISMATCH"),
        ("status", lambda d: d.__setitem__("status", "ESCALATE_FULL_SUITE"), "AFFECTED_RECEIPT_STATUS_MISMATCH"),
        ("scope", lambda d: d.__setitem__("scope", "BOGUS"), "AFFECTED_RECEIPT_INVALID"),
        ("base", lambda d: d.__setitem__("base_oid", "9" * 40), "AFFECTED_RECEIPT_BASE_OID_MISMATCH"),
        ("tree", lambda d: d.__setitem__("author_tree_oid", "9" * 40), "AFFECTED_RECEIPT_AUTHOR_TREE_OID_MISMATCH"),
        ("paths", lambda d: d.__setitem__("author_paths", ["scripts/b.py"]), "AFFECTED_RECEIPT_AUTHOR_PATHS_MISMATCH"),
        ("empty", lambda d: d.__setitem__("tests_total", 0), "AFFECTED_RECEIPT_EMPTY_OR_FAILED"),
        ("fail", lambda d: d.__setitem__("failures", 1), "AFFECTED_RECEIPT_EMPTY_OR_FAILED"),
    ):
        bad = dict(rec)
        mut(bad)
        bp = af.write_affected_receipt(tmp_path / f"bad_{label}.json", bad)
        with pytest.raises(af.AffectedSelectError, match=want):
            af.verify_affected_receipt(bp, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)

    # Q2 Option A: winemu receipt 7-point check
    wrec = af.build_winemu_receipt(
        base_oid=base, author_tree_oid=tree, author_paths=paths,
        pytest_args=["-q", "-rs", "scripts/tests/test_a.py"],
        parsed_candidate={"tests": 5, "failures": 0, "errors": 0, "junit_sha256": "a" * 64, "elapsed_sec": 2.0},
    )
    wp = af.write_winemu_receipt(tmp_path / "wr.json", wrec)
    assert af.verify_winemu_receipt(
        wp, expected_base_oid=base, expected_author_tree_oid=tree,
        expected_author_paths=paths, expected_pytest_args=["-q", "-rs", "scripts/tests/test_a.py"],
    )["kind"] == "winemu"

    for label, mut, want in (
        ("kind_affected", lambda d: d.__setitem__("kind", "affected"), "WINEMU_RECEIPT_KIND_MISMATCH"),
        ("profile", lambda d: d.__setitem__("git_profile", "isolated"), "WINEMU_RECEIPT_ENV_MISMATCH"),
        ("status", lambda d: d.__setitem__("status", "FAIL"), "WINEMU_RECEIPT_STATUS_MISMATCH"),
        ("base", lambda d: d.__setitem__("base_oid", "8" * 40), "WINEMU_RECEIPT_BASE_OID_MISMATCH"),
        ("tree", lambda d: d.__setitem__("author_tree_oid", "8" * 40), "WINEMU_RECEIPT_AUTHOR_TREE_OID_MISMATCH"),
        ("paths", lambda d: d.__setitem__("author_paths", ["scripts/b.py"]), "WINEMU_RECEIPT_AUTHOR_PATHS_MISMATCH"),
        ("args", lambda d: d.__setitem__("pytest_args", ["-q", "scripts/tests/test_a.py"]), "WINEMU_RECEIPT_ENV_MISMATCH"),
        ("pyver", lambda d: d.__setitem__("python_version", "0.0.0"), "WINEMU_RECEIPT_ENV_MISMATCH"),
        ("plat", lambda d: d.__setitem__("platform", "other_os"), "WINEMU_RECEIPT_ENV_MISMATCH"),
        ("zero", lambda d: d.__setitem__("tests_count", 0), "WINEMU_RECEIPT_COUNTS_INVALID"),
        ("bad_sha", lambda d: d.__setitem__("junit_sha256", "xyz"), "WINEMU_RECEIPT_COUNTS_INVALID"),
    ):
        bad = dict(wrec)
        mut(bad)
        bp = af.write_winemu_receipt(tmp_path / f"wbad_{label}.json", bad)
        with pytest.raises(af.AffectedSelectError, match=want):
            af.verify_winemu_receipt(
                bp, expected_base_oid=base, expected_author_tree_oid=tree,
                expected_author_paths=paths, expected_pytest_args=["-q", "-rs", "scripts/tests/test_a.py"],
            )


def test_b2_compute_author_tree_oid_pins_generated_and_is_readonly(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "git_b2")
    wt = tmp_path / "wt"
    wt.mkdir()
    doc_p = wt / "docs" / "HANDOVER.md"
    doc_p.parent.mkdir(parents=True)
    doc_p.write_text("changed\n", encoding="utf-8", newline="\n")
    gen_p = wt / "docs" / "fingerprints" / "exec-latest.json"
    gen_p.parent.mkdir(parents=True)
    gen_p.write_text('{"v": 999}\n', encoding="utf-8", newline="\n")

    oid_1 = af.compute_author_tree_oid(tmp_path / "git_b2", repo, ["docs/HANDOVER.md"], worktree_root=wt)
    oid_2 = af.compute_author_tree_oid(tmp_path / "git_b2", repo, ["docs/HANDOVER.md", *af.GENERATED_PATHS], worktree_root=wt)
    assert oid_1 == oid_2

    doc_p.write_text("changed2\n", encoding="utf-8", newline="\n")
    oid_3 = af.compute_author_tree_oid(tmp_path / "git_b2", repo, ["docs/HANDOVER.md"], worktree_root=wt)
    assert oid_3 != oid_1

    doc_p.write_text("base\n", encoding="utf-8", newline="\n")
    with pytest.raises(af.AffectedSelectError, match="AUTHOR_TREE_UNCHANGED_FROM_BASE"):
        af.compute_author_tree_oid(tmp_path / "git_b2", repo, ["docs/HANDOVER.md"], worktree_root=wt)


def test_b4_winemu_strict_merge_and_nb5_draft_precheck(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    g1 = _write_junit(tmp_path / "g1.xml", [("scripts.tests.test_a", "test_1", "passed")])
    g2 = _write_junit(tmp_path / "g2.xml", [("scripts.tests.test_b", "test_2", "passed")])
    merged = tmp_path / "merged.xml"
    q2._merge_winemu_junit_strict([("g1", g1, ["scripts/tests/test_a.py"], 0), ("g2", g2, ["scripts/tests/test_b.py"], 0)], merged, ["scripts/tests/test_a.py", "scripts/tests/test_b.py"])
    assert q2.parse_junit_xml(merged, 0, ["scripts/tests/test_a.py", "scripts/tests/test_b.py"])["tests"] == 2

    # Missing group xml, unreadable XML, non-test rc, duplicate case, missing expected file
    with pytest.raises(q2.DraftError, match="WINEMU_GROUP_JUNIT_MISSING"):
        q2._merge_winemu_junit_strict([("g1", tmp_path / "absent.xml", ["scripts/tests/test_a.py"], 0)], merged, ["scripts/tests/test_a.py"])
    bad_xml = tmp_path / "bad_g.xml"
    bad_xml.write_text("<broken", encoding="utf-8", newline="\n")
    with pytest.raises(q2.DraftError, match="WINEMU_XML_INVALID"):
        q2._merge_winemu_junit_strict([("g1", bad_xml, ["scripts/tests/test_a.py"], 0)], merged, ["scripts/tests/test_a.py"])
    no_suite_xml = tmp_path / "nosuite_g.xml"
    no_suite_xml.write_text("<testsuites><bogus/></testsuites>", encoding="utf-8", newline="\n")
    with pytest.raises(q2.DraftError, match="WINEMU_XML_INVALID"):
        q2._merge_winemu_junit_strict([("g1", no_suite_xml, ["scripts/tests/test_a.py"], 0)], merged, ["scripts/tests/test_a.py"])
    dup_in_g = _write_junit(tmp_path / "dup_g.xml", [
        ("scripts.tests.test_a", "test_1", "passed"),
        ("scripts.tests.test_a", "test_1", "passed"),
    ])
    with pytest.raises(q2.DraftError, match="WINEMU_NODE_ID_COLLISION"):
        q2._merge_winemu_junit_strict([("g1", dup_in_g, ["scripts/tests/test_a.py"], 0)], merged, ["scripts/tests/test_a.py"])
    with pytest.raises(q2.DraftError, match="WINEMU_PYTEST_NONTEST_EXIT"):
        q2._merge_winemu_junit_strict([("g1", g1, ["scripts/tests/test_a.py"], 2)], merged, ["scripts/tests/test_a.py"])
    with pytest.raises(q2.DraftError, match="WINEMU_NODE_ID_COLLISION"):
        q2._merge_winemu_junit_strict([("g1", g1, ["scripts/tests/test_a.py"], 0), ("g2", g1, ["scripts/tests/test_a.py"], 0)], merged, ["scripts/tests/test_a.py"])
    with pytest.raises(q2.DraftError, match="WINEMU_MERGED_FILE_MISSING"):
        q2._merge_winemu_junit_strict([("g1", g1, ["scripts/tests/test_a.py"], 0)], merged, ["scripts/tests/test_a.py", "scripts/tests/test_b.py"])

    # NB5: draft_precheck skips redundant run_affected_tests without receipt, verifies when passed
    work = tmp_path / "w_nb5"
    (work / "candclone" / "scripts" / "tests").mkdir(parents=True)
    (work / "plan.json").write_text('{"allowed_paths": ["scripts/affected_tests.py"]}', encoding="utf-8", newline="\n")
    monkeypatch.setattr(q2, "assert_baseclone", lambda *a, **kw: "t" * 40)
    monkeypatch.setattr(q2, "_build_verify_all_env", lambda *a, **kw: {})
    monkeypatch.setattr(q2, "_run_or_load_base_verify", lambda *a, **kw: (0, {"FAIL_IDS": [], "FAILED_GATES": [], "LOG_SHA256": "a"}, {"status": "HIT"}))
    monkeypatch.setattr(q2, "_run_verify_clone", lambda *a, **kw: (0, {"FAIL_IDS": [], "FAILED_GATES": [], "LOG_SHA256": "b"}, None))
    monkeypatch.setattr(q2, "classify_base_candidate", lambda *a, **kw: "VERIFY_ALL_PASS")
    monkeypatch.setattr(q2.affected_tests, "run_affected_tests", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not run")))

    monkeypatch.setattr(q2.affected_tests, "compute_author_tree_oid", lambda *a, **kw: "t" * 40)
    monkeypatch.setattr(ap, "verify_mutate_gate_receipt", lambda *a, **kw: {"status": "PASS"})
    mg_nb5 = tmp_path / "mg_nb5.json"
    mg_nb5.write_text("{}", encoding="utf-8", newline="\n")
    det, _ = q2._run_base_diff_verify_all(work, "b" * 40, {}, gate4_mode="grouped", groups_n=4, eff_timeout=120, cache_dir=tmp_path, mutate_gate_receipt=mg_nb5)
    assert det["AFFECTED_FAST"]["status"] == "PASS" and det["AFFECTED_FAST"]["reason_code"] == "COVERED_BY_FULL_VERIFY_ALL"
    assert "COVERED_BY_FULL_VERIFY_ALL" in capsys.readouterr().out


def test_b3_dso_pack_requires_affected_receipt_and_gate1_pass_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base_oid = _init_git_repo(tmp_path / "dp_repo")
    repo_p = tmp_path / "dp_repo"
    stage = tmp_path / "stage"
    stage.mkdir()
    patch_p = tmp_path / "a.patch"
    # Create a real patch editing docs/HANDOVER.md
    (repo_p / "docs" / "HANDOVER.md").write_text("changed\n", encoding="utf-8", newline="\n")
    diff = subprocess.check_output(["git", "-C", str(repo_p), "diff"], text=True)
    patch_p.write_text(diff, encoding="utf-8", newline="\n")
    (repo_p / "docs" / "HANDOVER.md").write_text("base\n", encoding="utf-8", newline="\n")

    # Missing receipt fails closed with AFFECTED_RECEIPT_MISSING
    oz = tmp_path / "p.zip"
    j_miss = tmp_path / "miss.json"
    rc_miss = ap.main(["dso-pack", "--repo", str(repo_p), "--base", base_oid, "--task-id", "T-AR", "--stage-dir", str(stage), "--patch", str(patch_p), "--out-zip", str(oz), "--json-out", str(j_miss)])
    assert rc_miss == 1 and not oz.exists()
    assert json.loads(j_miss.read_text(encoding="utf-8"))["overall_status"] == "AFFECTED_RECEIPT_MISSING"

    # Valid NO_EFFECT receipt succeeds and embeds evidence/affected-receipt.json
    wt = tmp_path / "wt"
    (wt / "docs").mkdir(parents=True)
    (wt / "docs" / "HANDOVER.md").write_text("changed\n", encoding="utf-8", newline="\n")
    tree_oid = af.compute_author_tree_oid(repo_p, base_oid, ["docs/HANDOVER.md"], worktree_root=wt)
    rec = af.build_affected_receipt(
        base_oid=base_oid, author_tree_oid=tree_oid, author_paths=["docs/HANDOVER.md"],
        result={"status": "PASS", "scope": "NO_EFFECT", **_v2_stage_fields(scope="NO_EFFECT")},
    )
    rp = af.write_affected_receipt(tmp_path / "affected-receipt.json", rec)
    mg_b3 = tmp_path / "mg_b3.json"
    mg_b3.write_text(json.dumps({"schema_version": ap.MUTATE_GATE_SCHEMA_VERSION, "base_oid": base_oid, "author_tree_oid": tree_oid, "status": "NOT_REQUIRED"}), encoding="utf-8", newline="\n")
    rc_ok = ap.main(["dso-pack", "--repo", str(repo_p), "--base", base_oid, "--task-id", "T-AR", "--stage-dir", str(stage), "--patch", str(patch_p), "--affected-receipt", str(rp), "--mutate-gate-receipt", str(mg_b3), "--out-zip", str(oz)])
    assert rc_ok == 0 and oz.is_file()
    with zipfile.ZipFile(oz) as zf:
        assert "evidence/affected-receipt.json" in zf.namelist()
        em = json.loads(zf.read("EVIDENCE_MANIFEST.json").decode("utf-8"))
        assert em["affected_receipt"]["author_tree_oid"] == tree_oid

    # _run_gate1_affected_fast strictly checks status == "PASS"
    plan_p = tmp_path / "plan.json"
    plan_p.write_text('{"allowed_paths": ["docs/HANDOVER.md"]}', encoding="utf-8", newline="\n")
    monkeypatch.setattr(ap.affected_tests, "run_affected_tests", lambda *a, **kw: {"status": "ESCALATE_FULL_SUITE", "reason_code": "UNMAPPED"})
    g1_rep = ap._run_gate1_affected_fast(repo_p, base_oid, patch_p, plan_p, tmp_path, timeout=None)
    assert g1_rep["exit_code"] == ap.EXIT_CHECK_FAIL


def test_q2_batch_sim_report_run_reused_receipt_vocabulary(tmp_path: Path) -> None:
    lines: list[str] = []
    sim = bs.Sim.__new__(bs.Sim)
    sim.out = lines.append
    raw = (
        "RUN_STEP_DONE step=apply\n"
        "FOCUSED_REUSED_RECEIPT task=T-1 author_tree_oid=" + "a" * 40 + "\n"
        "RUN_END STATE=COMPLETE TIMING_RC=0\n"
    ).encode("utf-8")
    stop, _step, s1 = sim.report_run("T-1", 0, raw)
    assert stop == "END" and s1 is None
    assert "BATCH_SIM FOCUSED_REUSED_RECEIPT task=T-1 author_tree_oid=" + "a" * 40 in lines
    assert not any("BATCH_SIM STEP focused rc=0" in ln for ln in lines)
    assert "BATCH_SIM STEP apply rc=0" in lines


def test_b1_explicit_mappings_no_effect_and_escalation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # No wildcards in EXACT_NO_EFFECT_PATHS (placed last so fast unit tests fail-fast first)
    assert all("*" not in p and "?" not in p for p in af.EXACT_NO_EFFECT_PATHS)
    orig_pt, orig_ps, orig_imp = af._parse_test_files, af._parse_script_files, af._imported_stems
    pt_cache: dict[Path, list] = {}
    ps_cache: dict[Path, list] = {}
    imp_cache: dict[int, set[str]] = {}
    def _c_pt(r):
        k = Path(r)
        if k not in pt_cache:
            pt_cache[k] = orig_pt(r)
        return pt_cache[k]
    def _c_ps(r):
        k = Path(r)
        if k not in ps_cache:
            ps_cache[k] = orig_ps(r)
        return ps_cache[k]
    def _c_imp(t):
        k = id(t)
        if k not in imp_cache:
            imp_cache[k] = orig_imp(t)
        return imp_cache[k]
    monkeypatch.setattr(af, "_parse_test_files", _c_pt)
    monkeypatch.setattr(af, "_parse_script_files", _c_ps)
    monkeypatch.setattr(af, "_imported_stems", _c_imp)

    # Empty / GENERATED-only -> NO_EFFECT
    assert af.select_affected_tests(REPO_ROOT, list(af.GENERATED_PATHS))["status"] == "NO_EFFECT"
    ne = af.select_affected_tests(REPO_ROOT, ["docs/HANDOVER.md"])
    assert ne["status"] == "NO_EFFECT" and ne["scope"] == "NO_EFFECT" and ne["selected_files"] == []

    # Key real-repo families (subset assertions, never pinning exact repo-wide list)
    expectations = [
        ("setup-gateway.ps1", "scripts/tests/test_channel_gateway_core.py"),
        ("setup-mcp.ps1", "scripts/tests/test_channel_gateway_core.py"),
        ("runtime/channel-gateway/bin/windows-credential-manager-read.ps1", "scripts/tests/test_channel_gateway_core.py"),
        ("runtime/channel-gateway/core/account-registry.js", "scripts/tests/test_channel_gateway_core.py"),
        ("runtime/channel-gateway/setup.zh-TW.json", "scripts/tests/test_channel_gateway_core.py"),
        (".github/workflows/verify.yml", "scripts/tests/test_verify_all.py"),
        (".github/workflows/windows-full.yml", "scripts/tests/test_ci_windows_shard.py"),
        ("AGENTS.md", "scripts/tests/test_rule_loadability.py"),
        (".claude/rules/auditor-protocol.md", "scripts/tests/test_rule_loadability.py"),
        (".agents/rules/role-boundaries.md", "scripts/tests/test_rule_loadability.py"),
        ("SOP/SOP_01_Automation_Process.md", "scripts/tests/test_check_consistency.py"),
        ("skills/README.md", "scripts/tests/test_validate_skills.py"),
        ("docs/archive/TASKBOARD-ARCHIVE-MANIFEST.json", "scripts/tests/test_taskboard_archive.py"),
        ("docs/archive/TASKBOARD-RECORDS-0073.md", "scripts/tests/test_taskboard_records.py"),
        ("docs/refactor-backlog.md", "scripts/tests/test_history_guard.py"),
        ("docs/ops/aud-pipeline.md", "scripts/tests/test_check_27_secret_guidance.py"),
        ("docs/adr/0025-outbound-reliability-loopback-api-security.md", "scripts/tests/test_check_consistency.py"),
        ("docs/generated/rule-traceability.md", "scripts/tests/test_rule_traceability.py"),
        ("docs/mcp-environment-guide.md", "scripts/tests/test_check_27_secret_guidance.py"),
        ("scripts/gate4_timings.json", "scripts/tests/test_gate4_groups.py"),
    ]
    for changed, must_include in expectations:
        sel = af.select_affected_tests(REPO_ROOT, [changed])
        assert sel["status"] == "APPLICABLE" and sel["scope"] == "AFFECTED", changed
        assert must_include in sel["selected_files"], (changed, must_include, sel["selected_files"])

    # Fabricated unmapped path MUST escalate to FULL suite
    fab = af.select_affected_tests(REPO_ROOT, ["runtime/new-mystery/foo.xyz"])
    assert fab["status"] == "ESCALATE_FULL_SUITE" and fab["scope"] == "FULL"
    assert fab["reason"] == "UNMAPPED_PATH:runtime/new-mystery/foo.xyz"
    assert "scripts/tests/test_affected_tests.py" in fab["selected_files"]

    # Global bypass escalates to FULL suite
    for gp in af.GLOBAL_AFFECTED_BYPASS_PATHS:
        g = af.select_affected_tests(REPO_ROOT, [gp, "docs/HANDOVER.md"])
        assert g["status"] == "ESCALATE_FULL_SUITE" and g["scope"] == "FULL" and g["reason"] == f"GLOBAL_PATH:{gp}"

    # TD-200: adding/modifying a test file pulls in structural affected-fast tests
    td200 = af.select_affected_tests(REPO_ROOT, ["scripts/tests/test_brand_new_synthetic.py"])
    assert td200["status"] == "APPLICABLE"
    assert "scripts/tests/test_td190_td191_affected_fast.py" in td200["selected_files"]
    assert "scripts/tests/test_affected_tests.py" in td200["selected_files"]

    # Synthetic empty-match escalates instead of returning NO_AFFECTED
    syn = _make_min_repo(tmp_path / "empty_sel", {"test_a.py": "def test_a(): pass\n"})
    sel_unmap = af.select_affected_tests(syn, ["docs/archive/UNKNOWN.bin"])
    assert sel_unmap["status"] == "ESCALATE_FULL_SUITE" and sel_unmap["selected_files"] == ["scripts/tests/test_a.py"]


def test_m1_stage_order_last_failed_and_v2_receipt_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """M1(a)/C5/Q2: Stage 1 runs on NO_EFFECT & halts on fail, last_failed fail-closed, extra_last_failed parity, v1 rejected."""
    # 1. load_last_failed_tests / save_last_failed_tests
    assert af.load_last_failed_tests(None) == ([], "NOT_CONFIGURED")
    assert af.load_last_failed_tests(tmp_path / "absent_lf.json") == ([], "NOT_PRESENT")
    bad_lf = tmp_path / "bad_lf.json"
    bad_lf.write_text("{broken", encoding="utf-8", newline="\n")
    with pytest.raises(af.AffectedSelectError, match="LAST_FAILED_FILE_INVALID"):
        af.load_last_failed_tests(bad_lf)
    bad_schema = tmp_path / "bad_schema_lf.json"
    bad_schema.write_text(json.dumps({"schema_version": 99, "failed_files": []}), encoding="utf-8", newline="\n")
    with pytest.raises(af.AffectedSelectError, match="LAST_FAILED_FILE_INVALID"):
        af.load_last_failed_tests(bad_schema)
    lf_ok = tmp_path / "ok_lf.json"
    af.save_last_failed_tests(lf_ok, ["scripts/tests/test_b.py", "scripts/tests/test_a.py"], task_id="T1", updated_at_utc="2026-12-31T00:00:00Z")
    assert af.load_last_failed_tests(lf_ok) == (["scripts/tests/test_a.py", "scripts/tests/test_b.py"], "LOADED")

    # 2. v2 receipt accepts extra_last_failed excluded from selected_files; rejects overlap & v1 schema
    base, tree, paths = "1" * 40, "2" * 40, ["scripts/a.py"]
    res_extra = {
        "status": "PASS", "scope": "AFFECTED",
        "selected_files": ["scripts/tests/test_a.py"],
        "executed_files": ["scripts/tests/test_a.py"],
        "groups": [{"name": "g1", "rc": 0, "files": ["scripts/tests/test_a.py"], "tests": 1, "failures": 0, "errors": 0}],
        "tests_total": 1, "failures": 0, "errors": 0, "skipped": 0,
        **_v2_stage_fields(["scripts/tests/test_a.py"], extra_lf=["scripts/tests/test_extra.py"], lf_status="LOADED"),
    }
    rp_extra = af.write_affected_receipt(tmp_path / "ar_extra.json", af.build_affected_receipt(base_oid=base, author_tree_oid=tree, author_paths=paths, result=res_extra))
    assert af.verify_affected_receipt(rp_extra, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)["extra_last_failed"] == ["scripts/tests/test_extra.py"]

    overlap = af.build_affected_receipt(base_oid=base, author_tree_oid=tree, author_paths=paths, result={**res_extra, **_v2_stage_fields(["scripts/tests/test_a.py"], extra_lf=["scripts/tests/test_a.py"], lf_status="LOADED")})
    with pytest.raises(af.AffectedSelectError, match="AFFECTED_RECEIPT_INVALID"):
        af.verify_affected_receipt(af.write_affected_receipt(tmp_path / "ar_ov.json", overlap), expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)

    v1 = af.build_affected_receipt(base_oid=base, author_tree_oid=tree, author_paths=paths, result=res_extra)
    v1["schema_version"] = 1
    with pytest.raises(af.AffectedSelectError, match="AFFECTED_RECEIPT_SCHEMA_VERSION_MISMATCH"):
        af.verify_affected_receipt(af.write_affected_receipt(tmp_path / "ar_v1.json", v1), expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)

    # 3. NO_EFFECT runs Stage 1 and fails closed if Stage 1 fails
    calls = {"s1": 0}
    def _fail_s1(*_a, **_kw):
        calls["s1"] += 1
        return af._make_stage_rec("ast_guards", 1, [], "2026-12-31T00:00:00Z", "2026-12-31T00:00:00Z", 0.1, "FAIL", 1), b"boom"
    monkeypatch.setattr(af, "_run_stage1_ast_guards", _fail_s1)
    ne_fail = af.run_affected_tests(tmp_path, [])
    assert calls["s1"] == 1 and ne_fail["status"] == "FAIL" and ne_fail["reason_code"] == "AST_GUARDS_FAILED" and ne_fail["rc"] == 1

    # 4. Stage 2 separates s2_sel and extra_last_failed jobs cleanly and produces a valid v2 receipt
    syn2 = _make_min_repo(
        tmp_path / "s2_split",
        {
            "test_a.py": "def test_a(): assert True\n",
            "test_b.py": "def test_b(): assert True\n",
            "test_ext.py": "def test_ext(): assert True\n",
        },
        scripts={"m.py": "X = 1\n"},
    )
    (syn2 / "scripts" / "gate4_timings.json").write_text(json.dumps({"schema_version": 1, "unit": "seconds", "files": {"scripts/tests/test_a.py": 1.0, "scripts/tests/test_b.py": 1.0, "scripts/tests/test_ext.py": 1.0}}), encoding="utf-8", newline="\n")
    lf_sp = tmp_path / "lf_split.json"
    af.save_last_failed_tests(lf_sp, ["scripts/tests/test_ext.py"], task_id="T0", updated_at_utc="2026-12-31T00:00:00Z")
    monkeypatch.setattr(af, "_run_stage1_ast_guards", lambda *_a, **_kw: (af._make_stage_rec("ast_guards", 1, list(af.ALL_AST_GUARD_NODEIDS), "2026-12-31T00:00:00Z", "2026-12-31T00:00:00Z", 0.0, "PASS", 0), b""))
    monkeypatch.setattr(af, "select_affected_tests", lambda *_a: {"status": "APPLICABLE", "scope": "AFFECTED", "selected_files": ["scripts/tests/test_a.py", "scripts/tests/test_b.py"], "escalation_reason": None})
    def _fake_batch(_root, jobs, **_kw):
        fls = [f for _n, fs in jobs for f in fs]
        meta = [{"name": n, "files": fs, "rc": 0, "sec": 0.01, "tests": len(fs), "failures": 0, "errors": 0} for n, fs in jobs]
        return {"status": "PASS", "reason": "OK", "rc": 0, "timed_out": False, "totals": {"tests": len(fls), "failures": 0, "errors": 0, "skipped": 0}, "keys": {(f, "t") for f in fls}, "exec_f": set(fls), "meta": meta, "failed": set(), "logs": []}
    monkeypatch.setattr(af, "_run_job_batch", _fake_batch)
    rp_sp = tmp_path / "ar_split.json"
    out_sp = af.run_affected_tests(syn2, ["scripts/tests/test_a.py"], receipt_path=rp_sp, base_oid=base, author_tree_oid=tree, last_failed_path=lf_sp, task_id="T1")
    assert out_sp["status"] == "PASS" and out_sp["tests_total"] == 2 and out_sp["extra_last_failed"] == ["scripts/tests/test_ext.py"]
    assert [g["name"] for g in out_sp["groups"]] == ["s2_sel_par", "g1"]
    assert af.verify_affected_receipt(rp_sp, expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=["scripts/tests/test_a.py"])["status"] == "PASS"

    # 5. Deep edge matrix: constants, _parse_utc_iso, load/save_last_failed_tests, _check_ts_pair, _verify_stages_v2
    assert af.LAST_FAILED_SCHEMA_VERSION == 1
    assert af._parse_utc_iso(123) is None and af._parse_utc_iso("not-utc") is None and af._parse_utc_iso("2026-1-1T0:0:0Z") is None and af._parse_utc_iso("2026-12-31T00:00:00Z") is not None
    assert af._make_stage_rec("ast_guards", 1, [], "2026-12-31T00:00:00Z", "2026-12-31T00:00:00Z", 0.12341, "PASS", 0)["elapsed_sec"] == 0.123
    for lbl, raw in (
        ("non_dict", "[]"),
        ("non_list", json.dumps({"schema_version": 1, "failed_files": "bad"})),
        ("non_str", json.dumps({"schema_version": 1, "failed_files": [123]})),
        ("bad_re", json.dumps({"schema_version": 1, "failed_files": ["scripts/foo.py"]})),
    ):
        bp = tmp_path / f"lf_bad_{lbl}.json"
        bp.write_text(raw, encoding="utf-8", newline="\n")
        with pytest.raises(af.AffectedSelectError, match="LAST_FAILED_FILE_INVALID"):
            af.load_last_failed_tests(bp)
    nest_lf = tmp_path / "lf_n1" / "lf_n2" / "lf.json"
    af.save_last_failed_tests(nest_lf, ["scripts/tests/test_a.py"])
    af.save_last_failed_tests(nest_lf, [])
    assert af.load_last_failed_tests(nest_lf) == ([], "LOADED")

    base_ok = af.build_affected_receipt(base_oid=base, author_tree_oid=tree, author_paths=paths, result=res_extra)
    ne_ok = af.build_affected_receipt(base_oid=base, author_tree_oid=tree, author_paths=["docs/HANDOVER.md"], result={"status": "PASS", "scope": "NO_EFFECT", **_v2_stage_fields(scope="NO_EFFECT")})
    v2_negs = [
        ("ts_s_bad", lambda d: d.__setitem__("started_at_utc", "bad"), "timestamps"),
        ("ts_e_bad", lambda d: d.__setitem__("ended_at_utc", "bad"), "timestamps"),
        ("ts_order", lambda d: (d.__setitem__("started_at_utc", "2026-12-31T00:00:05Z"), d.__setitem__("ended_at_utc", "2026-12-31T00:00:01Z")), "timestamps"),
        ("lf_st", lambda d: d.__setitem__("last_failed_load_status", "BOGUS"), "last_failed_load_status"),
        ("ext_not_list", lambda d: d.__setitem__("extra_last_failed", "bad"), "extra_last_failed"),
        ("ext_dup", lambda d: d.__setitem__("extra_last_failed", ["scripts/tests/test_extra.py", "scripts/tests/test_extra.py"]), "extra_last_failed"),
        ("ext_non_str", lambda d: d.__setitem__("extra_last_failed", [1]), "extra_last_failed"),
        ("st_not_list", lambda d: d.__setitem__("stages", "abc"), "stages"),
        ("st_len", lambda d: d.__setitem__("stages", d["stages"][:2]), "stages"),
        ("st_non_dict", lambda d: d["stages"].__setitem__(0, "bad"), "stage_1"),
        ("st_name", lambda d: d["stages"][0].__setitem__("name", "wrong"), "stage_1"),
        ("st_rc_bool", lambda d: d["stages"][0].__setitem__("rc", False), "stage_1"),
        ("st_rc_1", lambda d: d["stages"][0].__setitem__("rc", 1), "stage_1"),
        ("st_items_type", lambda d: d["stages"][0].__setitem__("files_or_nodeids", "bad"), "stage_1_items"),
        ("st_items_elem", lambda d: d["stages"][0].__setitem__("files_or_nodeids", [1]), "stage_1_items"),
        ("st_ts_bad", lambda d: d["stages"][0].__setitem__("started_at_utc", "bad"), "stage_1_ts"),
        ("st1_guard_miss", lambda d: d["stages"][0].__setitem__("files_or_nodeids", []), "stage_1_ast_guards"),
        ("ext_not_in_s2", lambda d: d["stages"][1].__setitem__("files_or_nodeids", []), "stage2_stage3_partition"),
        ("part_mismatch", lambda d: d["stages"][2].__setitem__("files_or_nodeids", []), "stage2_stage3_partition"),
    ]
    for lbl, mut, want_det in v2_negs:
        cand_d = json.loads(json.dumps(base_ok))
        mut(cand_d)
        with pytest.raises(af.AffectedSelectError, match="AFFECTED_RECEIPT_INVALID") as ei_v2:
            af.verify_affected_receipt(af.write_affected_receipt(tmp_path / f"v2n_{lbl}.json", cand_d), expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=paths)
        assert str(ei_v2.value) == f"AFFECTED_RECEIPT_INVALID: {want_det}", (lbl, str(ei_v2.value))
    ne_bad = json.loads(json.dumps(ne_ok))
    ne_bad["stages"][2]["files_or_nodeids"] = ["scripts/tests/test_a.py"]
    with pytest.raises(af.AffectedSelectError, match="AFFECTED_RECEIPT_INVALID") as ei_ne:
        af.verify_affected_receipt(af.write_affected_receipt(tmp_path / "v2n_ne.json", ne_bad), expected_base_oid=base, expected_author_tree_oid=tree, expected_author_paths=["docs/HANDOVER.md"])
    assert str(ei_ne.value) == "AFFECTED_RECEIPT_INVALID: no_effect_stage_nonempty"

    # 6. Direct _run_stage1_ast_guards unit test (empty, pass+scrub+None stdout, fail, timeout, launch_error, fresh nested td)
    import itertools
    monkeypatch.undo()
    monkeypatch.setattr(af.time, "monotonic", itertools.count(100.0, 0.12341).__next__)
    empty_r = tmp_path / "s1_empty"
    empty_r.mkdir()
    rec_e, log_e = af._run_stage1_ast_guards(empty_r, py_exe=sys.executable, temp_dir=tmp_path / "s1t_e", timeout_sec=30.0)
    assert rec_e["order"] == 1 and rec_e["status"] == "PASS" and rec_e["rc"] == 0 and log_e == b""
    g_root = tmp_path / "s1_full"
    g_rf = af.FULL_REPO_AST_GUARD_SPECS[0][1]
    (g_root / g_rf).parent.mkdir(parents=True, exist_ok=True)
    (g_root / g_rf).write_text("", encoding="utf-8", newline="\n")
    s1_td = tmp_path / "fresh_s1_td" / "nested"
    monkeypatch.setenv("PYTEST_ADDOPTS", "BAD")
    seen_s1 = []
    for lbl, bres, want_st, want_rc, want_bytes in (
        ("ok_none", af.bounded_process.BoundedResult(0, False, None, None, b"", "OK"), "PASS", 0, b"=== STAGE 1 rc=0 ==="),
        ("fail", af.bounded_process.BoundedResult(1, False, None, b"OUTX", b"", "OK"), "FAIL", 1, b"OUTX"),
        ("to", af.bounded_process.BoundedResult(None, True, None, b"", b"", "KILL"), "FAIL", af.TIMEOUT_RC, b"rc="),
        ("le", af.bounded_process.BoundedResult(None, False, "boom", b"", b"", "ERR"), "FAIL", af.LAUNCH_ERR_RC, b"rc="),
    ):
        monkeypatch.setattr(af.bounded_process, "run_bounded", lambda c, w, t, env=None, merge_stderr=False, _r=bres: (seen_s1.append((env, merge_stderr)), _r)[1])
        rr, lg = af._run_stage1_ast_guards(g_root, py_exe=sys.executable, temp_dir=s1_td, timeout_sec=30.0)
        assert rr["order"] == 1 and rr["status"] == want_st and rr["rc"] == want_rc and 0.0 <= rr["elapsed_sec"] < 10.0 and want_bytes in lg, lbl
    assert (s1_td / "s1").is_dir() and all("PYTEST_ADDOPTS" not in e and ms is True for e, ms in seen_s1)

    # 6b. Direct _run_job_batch test (default par_from=0, nested nonexistent td, existing td, PASS rc=0, FAIL updates failed & tests==0)
    jb_td = tmp_path / "jb_a" / "jb_b"
    def _jb_rb_ok(cmd, _w, _t, env=None, merge_stderr=False):
        jp = Path(cmd[cmd.index("--junitxml") + 1])
        _write_junit(jp, [("scripts.tests.test_a", "test_a", "passed")])
        return af.bounded_process.BoundedResult(0, False, None, b"JB_OK", b"", "OK")
    monkeypatch.setattr(af.bounded_process, "run_bounded", _jb_rb_ok)
    br_ok = af._run_job_batch(g_root, [("j1", ["scripts/tests/test_a.py"])], py_exe=sys.executable, td=jb_td, tag="ut", eff_timeout=30.0, t_start=100.0, workers=1)
    assert br_ok["status"] == "PASS" and br_ok["rc"] == 0 and br_ok["totals"]["tests"] == 1 and br_ok["failed"] == set()
    # Default par_from=0 runs all 2 jobs in parallel pool (not 1 sequentially + 1 pooled)
    tpe_mw: list[int] = []
    orig_tpe_af = af.concurrent.futures.ThreadPoolExecutor
    class _SpyTPE(orig_tpe_af):
        def submit(self, *a, **k):
            tpe_mw.append(1)
            return super().submit(*a, **k)
    monkeypatch.setattr(af.concurrent.futures, "ThreadPoolExecutor", _SpyTPE)
    def _jb_rb_2(cmd, _w, _t, env=None, merge_stderr=False):
        jp = Path(cmd[cmd.index("--junitxml") + 1])
        mod_n = "test_a" if jp.stem == "j1" else "test_b"
        _write_junit(jp, [(f"scripts.tests.{mod_n}", mod_n, "passed")])
        return af.bounded_process.BoundedResult(0, False, None, b"JB_OK2", b"", "OK")
    monkeypatch.setattr(af.bounded_process, "run_bounded", _jb_rb_2)
    br_ok2 = af._run_job_batch(g_root, [("j1", ["scripts/tests/test_a.py"]), ("j2", ["scripts/tests/test_b.py"])], py_exe=sys.executable, td=jb_td, tag="ut", eff_timeout=30.0, t_start=100.0, workers=2)
    assert br_ok2["status"] == "PASS" and br_ok2["rc"] == 0 and len(tpe_mw) == 2
    monkeypatch.setattr(af.concurrent.futures, "ThreadPoolExecutor", orig_tpe_af)
    monkeypatch.setattr(af.bounded_process, "run_bounded", lambda c, w, t, env=None, merge_stderr=False: af.bounded_process.BoundedResult(1, False, None, b"JB_FAIL", b"", "OK"))
    br_fail = af._run_job_batch(g_root, [("j2", ["scripts/tests/test_a.py"])], py_exe=sys.executable, td=jb_td, tag="ut", eff_timeout=30.0, t_start=100.0, workers=1)
    assert br_fail["status"] == "FAIL" and br_fail["failed"] == {"scripts/tests/test_a.py"} and br_fail["totals"]["tests"] == 0

    # 7. run_affected_tests Stage 2/3 matrix: seq files, empty s2/s3, s2 fail halts s3 + saves lf, dup keys, timeout, tests==0, NO_EFFECT PASS pad, log_path
    monkeypatch.setattr(af, "_run_stage1_ast_guards", lambda *_a, **_kw: (af._make_stage_rec("ast_guards", 1, list(af.ALL_AST_GUARD_NODEIDS), "2026-12-31T00:00:00Z", "2026-12-31T00:00:00Z", 0.0, "PASS", 0), b"S1LOG"))
    seq_file = next(iter(af.gate4_groups.SEQUENTIAL_FILES))
    syn3 = _make_min_repo(tmp_path / "s3_mat", {"test_a.py": "def test_a(): pass\n", "test_b.py": "def test_b(): pass\n", "test_ext.py": "def test_ext(): pass\n"})
    (syn3 / "scripts" / "tests" / Path(seq_file).name).write_text("def test_q(): pass\n", encoding="utf-8", newline="\n")
    (syn3 / "scripts" / "gate4_timings.json").write_text(json.dumps({"schema_version": 1, "unit": "seconds", "files": {"scripts/tests/test_a.py": 1.0, "scripts/tests/test_b.py": 1.0, "scripts/tests/test_ext.py": 1.0, seq_file: 1.0}}), encoding="utf-8", newline="\n")
    lf_m = tmp_path / "lf_m.json"
    af.save_last_failed_tests(lf_m, ["scripts/tests/test_ext.py"])
    monkeypatch.setattr(af, "select_affected_tests", lambda *_a: {"status": "APPLICABLE", "scope": "AFFECTED", "selected_files": [seq_file, "scripts/tests/test_a.py"], "escalation_reason": None})
    calls_m = []
    def _mk_fb(fail_tag=None, dup_key=False, timeout_tag=None, zero_tests=False):
        def _fb(_r, jobs, tag="", workers=0, par_from=0, **_kw):
            calls_m.append((tag, [n for n, _ in jobs], workers, par_from))
            fls = [f for _n, fs in jobs for f in fs]
            is_f = (fail_tag == tag) or (fail_tag == "ext" and any(n.startswith("ext_") for n, _ in jobs))
            is_t = (timeout_tag == tag)
            ks = {("DUP", "t")} if dup_key else {(f, "t") for f in fls}
            return {"status": "FAIL" if (is_f or is_t) else "PASS", "reason": "T" if is_t else ("F" if is_f else "OK"), "rc": 1 if (is_f or is_t) else 0, "timed_out": is_t, "totals": {"tests": 0 if zero_tests else len(fls), "failures": 0, "errors": 0, "skipped": 0}, "keys": ks, "exec_f": set(fls), "meta": [{"name": n, "files": fs, "rc": 0, "sec": 0.01, "tests": len(fs), "failures": 0, "errors": 0} for n, fs in jobs], "failed": set(fls) if is_f else set(), "logs": [f"LOG_{tag}".encode()]}
        return _fb
    # All selected in Stage 2 (empty Stage 3), seq file respected in s2_sel & extra_lf (1 seq + 2 par kills in->not in), workers==1 in Stage 2, logs & PASS clears lf_m
    log_m = tmp_path / "m.log"
    monkeypatch.setattr(af, "select_affected_tests", lambda *_a: {"status": "APPLICABLE", "scope": "AFFECTED", "selected_files": [seq_file, "scripts/tests/test_a.py", "scripts/tests/test_b.py"], "escalation_reason": None})
    monkeypatch.setattr(af, "_run_job_batch", _mk_fb())
    out_all_s2 = af.run_affected_tests(syn3, [seq_file, "scripts/tests/test_a.py", "scripts/tests/test_b.py"], last_failed_path=lf_m, log_path=log_m)
    assert out_all_s2["status"] == "PASS" and out_all_s2["reason_code"] == "OK" and out_all_s2["timed_out"] is False
    assert [g["name"] for g in out_all_s2["groups"]] == ["s2_sel_seq1", "s2_sel_par"]
    assert calls_m[0] == ("s2", ["sel_seq1", "sel_par"], 1, 1) and calls_m[1] == ("s2", ["ext_par"], 1, 0)
    assert len(out_all_s2["stages"]) == 3 and out_all_s2["stages"][2]["name"] == "remaining_affected" and out_all_s2["stages"][2]["order"] == 3 and out_all_s2["stages"][2]["status"] == "PASS" and out_all_s2["stages"][2]["rc"] == 0 and out_all_s2["stages"][2]["files_or_nodeids"] == []
    assert 0.0 <= out_all_s2["stages"][1]["elapsed_sec"] < 10.0 and not any(c[0] == "s3" for c in calls_m)
    assert b"S1LOG" in log_m.read_bytes() and b"LOG_s2" in log_m.read_bytes() and af.load_last_failed_tests(lf_m) == ([], "LOADED")
    # extra_lf containing SEQUENTIAL_FILES sets ext par_from == 1; empty s2_sel skips sel batch
    monkeypatch.setattr(af, "select_affected_tests", lambda *_a: {"status": "APPLICABLE", "scope": "AFFECTED", "selected_files": ["scripts/tests/test_a.py"], "escalation_reason": None})
    af.save_last_failed_tests(lf_m, [seq_file, "scripts/tests/test_ext.py"])
    calls_m.clear()
    out_ext_seq = af.run_affected_tests(syn3, ["scripts/mod.py"], last_failed_path=lf_m)
    assert out_ext_seq["status"] == "PASS" and out_ext_seq["reason_code"] == "OK"
    assert calls_m[0] == ("s2", ["ext_seq1", "ext_par"], 1, 1) and calls_m[1][0] == "s3" and calls_m[1][3] == 0
    assert len(out_ext_seq["stages"]) == 3 and out_ext_seq["stages"][2]["order"] == 3 and out_ext_seq["stages"][2]["files_or_nodeids"] == ["scripts/tests/test_a.py"] and 0.0 <= out_ext_seq["stages"][2]["elapsed_sec"] < 10.0
    # s3 with SEQUENTIAL_FILES sets s3 par_from == 1; s3 fail saves failed file to lf_m
    monkeypatch.setattr(af, "select_affected_tests", lambda *_a: {"status": "APPLICABLE", "scope": "AFFECTED", "selected_files": [seq_file, "scripts/tests/test_a.py"], "escalation_reason": None})
    af.save_last_failed_tests(lf_m, [])
    calls_m.clear()
    monkeypatch.setattr(af, "_run_job_batch", _mk_fb(fail_tag="s3"))
    out_s3f = af.run_affected_tests(syn3, ["scripts/mod.py"], last_failed_path=lf_m)
    assert out_s3f["status"] == "FAIL" and calls_m == [("s3", ["seq", "g1"], out_s3f["workers"], 1)]
    assert seq_file in af.load_last_failed_tests(lf_m)[0] and "scripts/tests/test_a.py" in af.load_last_failed_tests(lf_m)[0]
    assert len(out_s3f["stages"]) == 3 and out_s3f["stages"][2]["order"] == 3 and out_s3f["stages"][2]["status"] == "FAIL" and out_s3f["stages"][2]["rc"] == 1
    # s2_sel fail halts extra_lf & s3, writes failed file to lf_m, pads stage 3 NOT_RUN
    af.save_last_failed_tests(lf_m, ["scripts/tests/test_ext.py"])
    calls_m.clear()
    monkeypatch.setattr(af, "_run_job_batch", _mk_fb(fail_tag="s2"))
    out_s2f = af.run_affected_tests(syn3, [seq_file], last_failed_path=lf_m)
    assert out_s2f["status"] == "FAIL" and out_s2f["stages"][2]["status"] == "NOT_RUN" and out_s2f["stages"][2]["rc"] is None
    assert len(calls_m) == 1 and seq_file in af.load_last_failed_tests(lf_m)[0]
    # s2 extra_lf fail halts s3 and saves extra_lf
    af.save_last_failed_tests(lf_m, ["scripts/tests/test_ext.py"])
    calls_m.clear()
    monkeypatch.setattr(af, "_run_job_batch", _mk_fb(fail_tag="ext"))
    out_ef = af.run_affected_tests(syn3, [seq_file], last_failed_path=lf_m)
    assert out_ef["status"] == "FAIL" and out_ef["stages"][2]["status"] == "NOT_RUN" and "scripts/tests/test_ext.py" in af.load_last_failed_tests(lf_m)[0]
    # Duplicate key between s2_sel and extra_lf fails Stage 2 immediately (rc=1) without entering Stage 3
    af.save_last_failed_tests(lf_m, ["scripts/tests/test_ext.py"])
    calls_m.clear()
    monkeypatch.setattr(af, "_run_job_batch", _mk_fb(dup_key=True))
    out_dup2 = af.run_affected_tests(syn3, [seq_file], last_failed_path=lf_m)
    assert out_dup2["status"] == "FAIL" and out_dup2["reason_code"] == "JUNIT_DUPLICATE_ACROSS_GROUPS" and out_dup2["rc"] == 1
    assert out_dup2["stages"][1]["status"] == "FAIL" and out_dup2["stages"][1]["rc"] == 1 and not any(c[0] == "s3" for c in calls_m)
    # Duplicate key across s2_sel and s3 fails with JUNIT_DUPLICATE_ACROSS_GROUPS (rc=1)
    out_dup = af.run_affected_tests(syn3, [seq_file])
    assert out_dup["status"] == "FAIL" and out_dup["reason_code"] == "JUNIT_DUPLICATE_ACROSS_GROUPS" and out_dup["rc"] == 1
    # Timed out in s3 sets timed_out=True
    monkeypatch.setattr(af, "_run_job_batch", _mk_fb(timeout_tag="s3"))
    out_to3 = af.run_affected_tests(syn3, [seq_file])
    assert out_to3["status"] == "FAIL" and out_to3["timed_out"] is True
    # Zero tests -> JUNIT_COVERAGE_INCOMPLETE
    monkeypatch.setattr(af, "_run_job_batch", _mk_fb(zero_tests=True))
    out_z = af.run_affected_tests(syn3, [seq_file])
    assert out_z["status"] == "FAIL" and out_z["reason_code"] == "JUNIT_COVERAGE_INCOMPLETE"
    # Stage 1 fail pads Stage 2 & 3 with order 2 & 3 NOT_RUN
    monkeypatch.setattr(af, "_run_stage1_ast_guards", lambda *_a, **_kw: (af._make_stage_rec("ast_guards", 1, [], "2026-12-31T00:00:00Z", "2026-12-31T00:00:00Z", 0.0, "FAIL", 1), b""))
    out_s1pad = af.run_affected_tests(syn3, [seq_file])
    assert out_s1pad["status"] == "FAIL" and [st["order"] for st in out_s1pad["stages"]] == [1, 2, 3] and [st["name"] for st in out_s1pad["stages"]] == ["ast_guards", "changed_and_last_failed", "remaining_affected"] and out_s1pad["stages"][1]["status"] == "NOT_RUN" and out_s1pad["stages"][2]["status"] == "NOT_RUN"
    # NO_EFFECT PASS pads Stage 2 & 3 with PASS/0, uncalibrated_count==0, reason_code==NO_EFFECT, timed_out==False
    monkeypatch.setattr(af, "_run_stage1_ast_guards", lambda *_a, **_kw: (af._make_stage_rec("ast_guards", 1, list(af.ALL_AST_GUARD_NODEIDS), "2026-12-31T00:00:00Z", "2026-12-31T00:00:00Z", 0.0, "PASS", 0), b""))
    monkeypatch.setattr(af, "select_affected_tests", lambda *_a: {"status": "NO_EFFECT", "scope": "NO_EFFECT", "selected_files": [], "escalation_reason": None})
    out_ne_ok = af.run_affected_tests(syn3, [])
    assert out_ne_ok["status"] == "PASS" and out_ne_ok["reason_code"] == "NO_EFFECT" and out_ne_ok["timed_out"] is False and out_ne_ok["uncalibrated_count"] == 0 and all(st["status"] == "PASS" and st["rc"] == 0 for st in out_ne_ok["stages"])
    # Empty Stage 2 (no changed test & no lf)
    monkeypatch.setattr(af, "select_affected_tests", lambda *_a: {"status": "APPLICABLE", "scope": "AFFECTED", "selected_files": ["scripts/tests/test_a.py"], "escalation_reason": None})
    monkeypatch.setattr(af, "_run_job_batch", _mk_fb())
    out_es2 = af.run_affected_tests(syn3, ["scripts/mod.py"])
    assert out_es2["status"] == "PASS" and out_es2["stages"][1]["files_or_nodeids"] == [] and out_es2["stages"][1]["status"] == "PASS"

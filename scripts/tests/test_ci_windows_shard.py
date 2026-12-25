#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Cross-platform unit tests for scripts/ci_windows_shard.py (G6 first slice)."""

import ast
import io
import json
import os
import sys
from types import SimpleNamespace

import pytest

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import ci_windows_shard as cws  # noqa: E402
import gate4_groups  # noqa: E402


def _make_collect_output():
    return (
        "scripts/tests/test_a.py::test_1\n"
        "scripts/tests/test_a.py::test_2\n"
        "scripts/tests/test_b.py::test_1\n"
        "3 tests collected in 0.10s\n"
    ).encode("utf-8")


def _write_junit(junit_path, cases, *, tests=None, failures=0, errors=0, skipped=0):
    total = len(cases) if tests is None else tests
    parts = [
        f'<testsuite tests="{total}" failures="{failures}" errors="{errors}" skipped="{skipped}">'
    ]
    for classname, name, sec, skip_msg in cases:
        parts.append(f'<testcase classname="{classname}" name="{name}" time="{sec}">')
        if skip_msg is not None:
            parts.append(f'<skipped message="{skip_msg}" />')
        parts.append("</testcase>")
    parts.append("</testsuite>")
    with open(junit_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("".join(parts))


def _fake_result(rc=0, stdout=b"", timed_out=False, launch_error=None):
    return SimpleNamespace(returncode=rc, stdout=stdout, timed_out=timed_out, launch_error=launch_error)


def test_module_sys_path_bootstrap(tmp_path):
    import importlib.util
    script_path = os.path.join(SCRIPTS_DIR, "ci_windows_shard.py")
    norm_scripts = os.path.normcase(os.path.abspath(SCRIPTS_DIR))
    code_absent = (
        "import importlib.util, os, sys; "
        f"sd = os.path.normcase(os.path.abspath({SCRIPTS_DIR!r})); "
        "sys.path[:] = [p for p in sys.path if os.path.normcase(os.path.abspath(p or '.')) != sd]; "
        f"spec = importlib.util.spec_from_file_location('cws_boot1', {script_path!r}); "
        "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
        "assert os.path.normcase(os.path.abspath(sys.path[0])) == sd"
    )
    import subprocess
    subprocess.check_call([sys.executable, "-B", "-c", code_absent])
    code_present = (
        "import importlib.util, os, sys; "
        f"sd = os.path.abspath({SCRIPTS_DIR!r}); "
        "sys.path[:] = [p for p in sys.path if os.path.normcase(os.path.abspath(p or '.')) != os.path.normcase(sd)]; "
        "sys.path.append(sd); "
        "before = list(sys.path); "
        f"spec = importlib.util.spec_from_file_location('cws_boot2', {script_path!r}); "
        "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
        "assert sys.path == before"
    )
    subprocess.check_call([sys.executable, "-B", "-c", code_present])


def test_compact_json_sorts_and_escapes_ascii():
    assert cws._compact_json({"b": "中", "a": 1}) == '{"a":1,"b":"\\u4e2d"}'


def test_build_gate4_env_sets_utf8_and_drops_local_prefix():
    env = cws.build_gate4_env({gate4_groups.LOCAL_GATE_ENV: "pref", "KEEP": "1"})
    assert gate4_groups.LOCAL_GATE_ENV not in env
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["PYTHONUNBUFFERED"] == "1"
    assert env["KEEP"] == "1"


def test_collect_plan_invalid_and_error_paths(tmp_path, capsys, monkeypatch):
    assert cws.DEFAULT_COLLECT_TIMEOUT == 300.0
    with pytest.raises(ValueError, match="INVALID_SHARD_COUNT"):
        cws.collect_plan(tmp_path, 0, runner=lambda *a, **k: _fake_result())
    with pytest.raises(RuntimeError, match="COLLECT_FAILED"):
        cws.collect_plan(tmp_path, 2, runner=lambda *a, **k: _fake_result(rc=2, stdout=b"ImportError: boom\n"))
    assert "ImportError: boom" in capsys.readouterr().out
    logs = []
    with pytest.raises(RuntimeError, match="COLLECT_FAILED"):
        cws.collect_plan(tmp_path, 2, runner=lambda *a, **k: _fake_result(rc=2, stdout=b"   \n"), out=logs.append)
    assert logs == []
    with pytest.raises(RuntimeError, match="COLLECT_FAILED"):
        cws.collect_plan(tmp_path, 2, runner=lambda *a, **k: _fake_result(rc=2, stdout=b"err_msg\n"), out=logs.append)
    assert logs == ["err_msg"]
    with pytest.raises(RuntimeError, match="COLLECT_FAILED"):
        cws.collect_plan(tmp_path, 2, runner=lambda *a, **k: _fake_result(rc=0, launch_error="OSError"))
    with pytest.raises(RuntimeError, match="COLLECT_FAILED"):
        cws.collect_plan(tmp_path, 2, runner=lambda *a, **k: _fake_result(rc=0, timed_out=True))
    with pytest.raises(RuntimeError, match="COLLECT_COUNT_MISMATCH"):
        cws.collect_plan(
            tmp_path, 2,
            runner=lambda *a, **k: _fake_result(stdout=b"scripts/tests/test_a.py::t1\n2 tests collected\n"),
        )
    with pytest.raises(RuntimeError, match="COLLECT_COUNT_MISMATCH"):
        cws.collect_plan(tmp_path, 2, runner=lambda *a, **k: _fake_result(stdout=b"no tests ran\n"))
    p_nodecl = cws.collect_plan(
        tmp_path, 1,
        runner=lambda *a, **k: _fake_result(stdout=b"scripts/tests/test_a.py::t1\n"),
    )
    assert p_nodecl["collected_total"] == 1 and len(p_nodecl["shards"]) == 1
    monkeypatch.setattr(cws, "run_bounded", lambda *a, **k: _fake_result(stdout=b"scripts/tests/test_a.py::t1\n"))
    assert cws.collect_plan(tmp_path, 1)["collected_total"] == 1


def test_collect_plan_deterministic_balanced_and_default_timings(tmp_path):
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "gate4_timings.json").write_text(
        json.dumps({"schema_version": 1, "files": {"scripts/tests/test_a.py": 12.0, "scripts/tests/test_b.py": 5.0}}),
        encoding="utf-8",
        newline="\n",
    )
    timings = tmp_path / "timings.json"
    timings.write_text(json.dumps({"schema_version": 1, "files": {"scripts/tests/test_a.py": 10.0, "scripts/tests/test_b.py": 5.0}}), encoding="utf-8", newline="\n")
    seen_envs = []
    seen_merge = []

    def runner(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None):
        seen_envs.append(env)
        seen_merge.append(merge_stderr)
        assert "--collect-only" in cmd
        return _fake_result(stdout=_make_collect_output())

    p1 = cws.collect_plan(tmp_path, 2, runner=runner, timings_path=timings, env={gate4_groups.LOCAL_GATE_ENV: "x"})
    p2 = cws.collect_plan(tmp_path, 2, runner=runner, timings_path=timings)
    p_def = cws.collect_plan(tmp_path, 2, runner=runner, timings_path=None)
    assert p1["plan_sha256"] == p2["plan_sha256"]
    assert p1["collected_total"] == 3
    assert p1["expected_by_file"] == {"scripts/tests/test_a.py": 2, "scripts/tests/test_b.py": 1}
    assert sorted(f for shard in p1["shards"] for f in shard) == ["scripts/tests/test_a.py", "scripts/tests/test_b.py"]
    assert gate4_groups.LOCAL_GATE_ENV not in seen_envs[0]
    assert all(flag is True for flag in seen_merge)
    assert sorted(p_def["loads"]) == [5.0, 12.0]


def test_parse_junit_details_extracts_durations_and_skips(tmp_path):
    junit = tmp_path / "j.xml"
    long_reason = "x" * 150
    junit.write_text(
        '<testsuite tests="6" failures="1" errors="1" skipped="4">'
        '<testcase classname="scripts.tests.test_b" name="test_1" time="0.4" />'
        '<testcase classname="scripts.tests.test_a" name="test_z" time="1.25">'
        '<skipped>  body   reason  </skipped></testcase>'
        '<testcase classname="scripts.tests.test_a" name="test_2" time="notnum">'
        f'<skipped message="{long_reason}" /></testcase>'
        '<testcase classname="scripts.tests.test_a" name="test_3" time="0.1">'
        '<skipped /></testcase>'
        '<testcase classname="scripts.tests.test_a" name="test_1" time="0.2">'
        '<skipped message="win only   reason" /></testcase>'
        '</testsuite>',
        encoding="utf-8",
        newline="\n",
    )
    det = cws.parse_junit_details(str(junit), ["scripts/tests/test_a.py", "scripts/tests/test_b.py"])
    assert det["executed_total"] == 6
    assert det["passed"] == 0
    assert det["failures"] == 1
    assert det["errors"] == 1
    assert det["skipped"] == 4
    assert det["per_file_sec"] == {"scripts/tests/test_a.py": 1.6, "scripts/tests/test_b.py": 0.4}
    assert det["skipped_items"] == [
        {"nodeid": "scripts/tests/test_a.py::test_1", "reason": "win only reason"},
        {"nodeid": "scripts/tests/test_a.py::test_2", "reason": "x" * 120},
        {"nodeid": "scripts/tests/test_a.py::test_3", "reason": ""},
        {"nodeid": "scripts/tests/test_a.py::test_z", "reason": "body reason"},
    ]


def test_probe_is_admin_and_probe_env_branches(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cws.ctypes, "windll",
        SimpleNamespace(shell32=SimpleNamespace(IsUserAnAdmin=lambda: 1)),
        raising=False,
    )
    assert cws._probe_is_admin(True) is True
    monkeypatch.delattr(os, "geteuid", raising=False)
    assert cws._probe_is_admin(False) is None
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    assert cws._probe_is_admin(False) is False

    monkeypatch.setattr(os, "name", "nt")
    probe_work = []
    seen_merge = []
    rmtree_flags = []
    real_rmtree = cws.shutil.rmtree

    def spy_rmtree(path, ignore_errors=False):
        rmtree_flags.append(ignore_errors)
        return real_rmtree(path, ignore_errors=ignore_errors)

    monkeypatch.setattr(cws.shutil, "rmtree", spy_rmtree)

    def runner(cmd, cwd, timeout, env=None, merge_stderr=False):
        seen_merge.append(merge_stderr)
        if cmd[0] == "git":
            return _fake_result(stdout=b"true\n")
        return _fake_result(stdout="v24.21.0-測\n".encode("utf-8"))

    def fake_symlink(src, dst):
        assert open(src, "rb").read() == b"ok"
        probe_work.append(os.path.dirname(src))
        raise OSError(1314, "privilege not held")

    monkeypatch.setattr(os, "symlink", fake_symlink)
    lines = []
    info = cws.probe_env(tmp_path, runner=runner, out=lines.append, tmp_parent=str(tmp_path), is_windows=None)
    assert info["symlink_create_ok"] is False
    assert "OSError:" in info["symlink_error"]
    assert info["git_core_autocrlf"] == "true"
    assert info["node_version"] == "v24.21.0-測"
    assert info["temp_dir"] == str(tmp_path)
    assert info["is_admin"] is True
    assert info["python_version"] == sys.version.split()[0]
    assert seen_merge == [True, True]
    assert rmtree_flags == [True]
    assert not os.path.exists(probe_work[0])
    assert lines == ["CI_WINDOWS_PROBE " + json.dumps(info, sort_keys=True, ensure_ascii=True)]
    assert "\\u6e2c" in lines[0]

    monkeypatch.setattr(os, "name", "posix")
    info_posix = cws.probe_env(tmp_path, runner=runner, out=lambda m: None, tmp_parent=str(tmp_path), is_windows=None)
    assert info_posix["is_admin"] is False


def test_probe_env_symlink_success_and_missing_tools(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(os, "symlink", lambda s, d: None)
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    info = cws.probe_env(
        tmp_path,
        runner=lambda *a, **k: _fake_result(rc=1),
        out=None,
        tmp_parent=str(tmp_path),
        is_windows=False,
    )
    assert capsys.readouterr().out.startswith("CI_WINDOWS_PROBE ")
    assert info["symlink_create_ok"] is True
    assert info["symlink_error"] is None
    assert info["is_admin"] is True
    assert info["git_core_autocrlf"] == "UNSET"
    assert info["node_version"] == "UNAVAILABLE"


def test_run_shard_pass_and_flags(tmp_path, monkeypatch, capsys):
    timings = tmp_path / "timings.json"
    timings.write_text(json.dumps({"schema_version": 1, "files": {"scripts/tests/test_a.py": 10.0, "scripts/tests/test_b.py": 5.0}}), encoding="utf-8", newline="\n")
    out_file = tmp_path / "s1.json"
    gh_out = tmp_path / "gh_out.txt"
    seen_cmd = []
    seen_merge = []
    work_dirs = []
    rmtree_flags = []
    real_rmtree = cws.shutil.rmtree
    monkeypatch.setattr(cws.time, "monotonic", iter([100.0, 101.26]).__next__)

    def spy_rmtree(path, ignore_errors=False):
        rmtree_flags.append(ignore_errors)
        return real_rmtree(path, ignore_errors=ignore_errors)

    monkeypatch.setattr(cws.shutil, "rmtree", spy_rmtree)

    def runner(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None):
        if "--collect-only" in cmd:
            return _fake_result(stdout=_make_collect_output())
        seen_cmd.extend(cmd)
        seen_merge.append(merge_stderr)
        assert env["PYTHONUTF8"] == "1"
        junit = cmd[cmd.index("--junitxml") + 1]
        work_dirs.append(os.path.dirname(junit))
        _write_junit(junit, [("scripts.tests.test_a", "test_1", "0.5", None), ("scripts.tests.test_a", "test_2", "0.2", None)])
        return _fake_result(rc=0, stdout=b"2 passed\n")

    rc, summary = cws.run_shard(
        tmp_path, 1, 2, output_file=str(out_file), github_output=str(gh_out),
        runner=runner, timings_path=timings, out=None, tmp_parent=str(tmp_path),
    )
    stdout = capsys.readouterr().out
    assert rc == 0
    assert summary["schema_version"] == 1
    assert summary["elapsed_sec"] == 1.3
    assert summary["executed_total"] == 2
    assert seen_merge == [True]
    assert rmtree_flags == [True]
    assert not os.path.exists(work_dirs[0])
    assert "--force-short-summary" in seen_cmd and "--color=no" in seen_cmd and "-rfEs" in seen_cmd and "--no-fold-skipped" in seen_cmd
    assert json.loads(out_file.read_text(encoding="utf-8")) == summary
    assert gh_out.read_text(encoding="utf-8").startswith("summary=")
    assert "2 passed" in stdout
    assert "CI_WINDOWS_SHARD_RESULT shard=1/2 status=PASS " in stdout


@pytest.mark.parametrize("case", [
    "rc2",
    "timed_out",
    "launch_error",
    "junit_error",
    "failures",
    "errors",
    "unmapped",
    "rc_none",
])
def test_run_shard_fail_conditions_and_exit_rc(tmp_path, case):
    out_file = tmp_path / f"s1_{case}.json"
    gh_out = tmp_path / f"gh_{case}.txt"
    logs = []

    def runner(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None):
        if "--collect-only" in cmd:
            return _fake_result(stdout=_make_collect_output())
        junit = cmd[cmd.index("--junitxml") + 1]
        if case == "junit_error":
            return _fake_result(rc=0, stdout=b"NO_JUNIT\n")
        if case == "failures":
            _write_junit(junit, [("scripts.tests.test_a", "test_1", "0.1", None)], failures=1)
            return _fake_result(rc=0)
        if case == "errors":
            _write_junit(junit, [("scripts.tests.test_a", "test_1", "0.1", None)], errors=1)
            return _fake_result(rc=0)
        if case == "unmapped":
            _write_junit(junit, [("other.mod", "test_1", "0.1", None)])
            return _fake_result(rc=0)
        _write_junit(junit, [("scripts.tests.test_a", "test_1", "0.1", None)])
        if case == "rc2":
            return _fake_result(rc=2, stdout=b"PARTIAL_FAILURE_LOG\n")
        if case == "timed_out":
            return _fake_result(rc=0, timed_out=True)
        if case == "launch_error":
            return _fake_result(rc=0, launch_error="OSError")
        return _fake_result(rc=None, launch_error="OSError")

    rc, summary = cws.run_shard(
        tmp_path, 1, 2, output_file=str(out_file), github_output=str(gh_out),
        runner=runner, out=logs.append, tmp_parent=str(tmp_path),
    )
    assert rc == (2 if case == "rc2" else 1)
    assert out_file.is_file() and json.loads(out_file.read_text(encoding="utf-8")) == summary
    assert gh_out.read_text(encoding="utf-8").startswith("summary=")
    assert any("CI_WINDOWS_SHARD_RESULT shard=1/2 status=FAIL " in ln for ln in logs)


def test_run_shard_single_shard_and_invalid_index(tmp_path):
    def runner(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None):
        if "--collect-only" in cmd:
            return _fake_result(stdout=b"scripts/tests/test_a.py::test_1\n1 test collected\n")
        _write_junit(cmd[cmd.index("--junitxml") + 1], [("scripts.tests.test_a", "test_1", "0.1", None)])
        return _fake_result(rc=0)

    rc, summary = cws.run_shard(tmp_path, 1, 1, runner=runner, out=lambda m: None, tmp_parent=str(tmp_path))
    assert rc == 0 and summary["executed_total"] == 1
    for bad_idx, bad_cnt in ((0, 2), (3, 2), (1, 0)):
        with pytest.raises(ValueError, match="INVALID_SHARD_INDEX"):
            cws.run_shard(tmp_path, bad_idx, bad_cnt, runner=lambda *a, **k: _fake_result())


def _sample_summaries(plan_sha="abc123", collected=3):
    s1 = {
        "schema_version": 1, "shard_index": 1, "shard_count": 2,
        "plan_sha256": plan_sha, "collected_total": collected,
        "files": ["scripts/tests/test_a.py"], "rc": 0, "timed_out": False,
        "launch_error": None, "junit_error": None, "elapsed_sec": 12.5,
        "executed_total": 2, "passed": 1, "skipped": 1, "failures": 0, "errors": 0, "unmapped": 0,
        "per_file_counts": {"scripts/tests/test_a.py": 2},
        "per_file_sec": {"scripts/tests/test_a.py": 1.2},
        "skipped_items": [{"nodeid": "scripts/tests/test_a.py::test_2", "reason": "win skip"}],
        "failed_nodeids": [], "failed_raw_count": 0, "failed_nodeids_truncated": False,
    }
    s2 = {
        "schema_version": 1, "shard_index": 2, "shard_count": 2,
        "plan_sha256": plan_sha, "collected_total": collected,
        "files": ["scripts/tests/test_b.py"], "rc": 0, "timed_out": False,
        "launch_error": None, "junit_error": None, "elapsed_sec": 8.0,
        "executed_total": 1, "passed": 1, "skipped": 0, "failures": 0, "errors": 0, "unmapped": 0,
        "per_file_counts": {"scripts/tests/test_b.py": 1},
        "per_file_sec": {"scripts/tests/test_b.py": 0.4},
        "skipped_items": [],
        "failed_nodeids": [], "failed_raw_count": 0, "failed_nodeids_truncated": False,
    }
    return s1, s2


def _fail_if_called(*a, **k):
    raise AssertionError("collect runner must not be called when verify_collect=False")


def test_reconcile_pass_with_verify_collect_and_skip_report(tmp_path):
    timings = tmp_path / "timings.json"
    timings.write_text(json.dumps({"schema_version": 1, "files": {"scripts/tests/test_a.py": 10.0, "scripts/tests/test_b.py": 5.0}}), encoding="utf-8", newline="\n")
    seen_cwds = []

    def runner(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None):
        seen_cwds.append(cwd)
        return _fake_result(stdout=_make_collect_output())

    plan = cws.collect_plan(tmp_path, 2, runner=runner, timings_path=timings)
    s1, s2 = _sample_summaries(plan_sha=plan["plan_sha256"], collected=3)
    s1["skipped_items"] = [{"nodeid": "scripts/tests/test_b.py::test_1", "reason": "z"}]
    s2["skipped_items"] = [{"nodeid": "scripts/tests/test_a.py::test_2", "reason": "a"}]
    s1["per_file_sec"] = {"scripts/tests/test_z_中.py": 1.2, "scripts/tests/test_a.py": 0.3}
    s2["per_file_sec"] = {"scripts/tests/test_z_中.py": 0.36, "scripts/tests/test_a.py": 0.12}
    logs = []
    seen_cwds.clear()
    rc, res = cws.reconcile_shards(
        2, [json.dumps(s1), json.dumps(s2)],
        job_results=["success", "success"], repo_root=tmp_path, verify_collect=True,
        runner=runner, timings_path=timings, out=logs.append,
    )
    assert rc == 0 and res["status"] == "PASS" and res["max_shard_sec"] == 12.5
    assert seen_cwds == [str(tmp_path)]
    skip_lines = [ln for ln in logs if ln.startswith("  SKIPPED ")]
    assert skip_lines == [
        "  SKIPPED scripts/tests/test_a.py::test_2 | a",
        "  SKIPPED scripts/tests/test_b.py::test_1 | z",
    ]
    assert any("CI_WINDOWS_RECONCILE_SKIPPED total=1" in ln for ln in logs)
    assert any(
        'CI_WINDOWS_RECONCILE_TIMINGS max_shard_sec=12.5 per_file={"scripts/tests/test_a.py":0.4,"scripts/tests/test_z_\\u4e2d.py":1.6}' == ln
        for ln in logs
    ), logs
    assert any("CI_WINDOWS_RECONCILE status=PASS " in ln and "reasons=NONE" in ln for ln in logs)

    seen_cwds.clear()
    rc_def_root, _ = cws.reconcile_shards(
        2, [json.dumps(s1), json.dumps(s2)],
        repo_root=None, verify_collect=True, runner=runner, timings_path=timings, out=lambda m: None,
    )
    assert rc_def_root == 0 and seen_cwds == [cws.REPO_ROOT]


def test_reconcile_missing_shard_and_single_shard_and_invalid_count():
    s1, _s2 = _sample_summaries()
    logs = []
    rc, res = cws.reconcile_shards(
        2, [json.dumps(s1), "   "], job_results=["success", ""], runner=_fail_if_called, out=logs.append
    )
    assert rc == 1
    assert "SHARD_2_SUMMARY_MISSING" in res["reasons"]
    assert "MISSING_SHARD_2" in res["reasons"]
    assert "MISSING_SHARD_1" not in res["reasons"]
    assert "SHARD_2_JOB_RESULT_MISSING" in res["reasons"]
    assert any("CI_WINDOWS_RECONCILE status=FAIL " in ln and "SHARD_2_SUMMARY_MISSING" in ln for ln in logs)

    rc_fail, res_fail = cws.reconcile_shards(
        2, [json.dumps(s1), ""], job_results=["success", "failure"], runner=_fail_if_called, out=lambda m: None
    )
    assert rc_fail == 1 and "SHARD_2_JOB_RESULT_failure" in res_fail["reasons"]

    rc_none, res_none = cws.reconcile_shards(2, [None, ""], runner=_fail_if_called, out=lambda m: None)
    assert rc_none == 1
    assert "PLAN_SHA256_MISMATCH" not in res_none["reasons"]
    assert "COLLECTED_TOTAL_MISMATCH" not in res_none["reasons"]
    assert "MISSING_SHARD_1" in res_none["reasons"] and "MISSING_SHARD_2" in res_none["reasons"]

    rc_zero, res_zero = cws.reconcile_shards(0, [], runner=_fail_if_called, out=lambda m: None)
    assert rc_zero == 1 and "INVALID_SHARD_COUNT" in res_zero["reasons"]

    rc_cnt, res_cnt = cws.reconcile_shards(2, [json.dumps(s1)], runner=_fail_if_called, out=lambda m: None)
    assert rc_cnt == 1 and "SUMMARY_COUNT_MISMATCH" in res_cnt["reasons"]

    s_one = dict(s1, shard_count=1, collected_total=2, executed_total=2)
    rc_one, res_one = cws.reconcile_shards(1, [json.dumps(s_one)], runner=_fail_if_called, out=lambda m: None)
    assert rc_one == 0 and res_one["status"] == "PASS"


def test_reconcile_plan_hash_and_verify_collect_mismatches(tmp_path):
    timings = tmp_path / "timings.json"
    timings.write_text(json.dumps({"schema_version": 1, "files": {"scripts/tests/test_a.py": 10.0, "scripts/tests/test_b.py": 5.0}}), encoding="utf-8", newline="\n")
    runner = lambda *a, **k: _fake_result(stdout=_make_collect_output())
    plan = cws.collect_plan(tmp_path, 2, runner=runner, timings_path=timings)

    s1, s2 = _sample_summaries()
    s2["plan_sha256"] = "other"
    rc, res = cws.reconcile_shards(2, [json.dumps(s1), json.dumps(s2)], runner=_fail_if_called, out=lambda m: None)
    assert rc == 1 and "PLAN_SHA256_MISMATCH" in res["reasons"]

    e1, e2 = _sample_summaries(plan_sha="")
    rc_e, res_e = cws.reconcile_shards(2, [json.dumps(e1), json.dumps(e2)], runner=_fail_if_called, out=lambda m: None)
    assert rc_e == 1 and "PLAN_SHA256_MISMATCH" in res_e["reasons"]

    v1, v2 = _sample_summaries(plan_sha="wrong", collected=3)
    rc_v, res_v = cws.reconcile_shards(
        2, [json.dumps(v1), json.dumps(v2)], repo_root=tmp_path, verify_collect=True,
        runner=runner, timings_path=timings, out=lambda m: None,
    )
    assert rc_v == 1 and "VERIFY_COLLECT_PLAN_SHA_MISMATCH" in res_v["reasons"]

    rc_empty, res_empty = cws.reconcile_shards(
        2, ["", ""], repo_root=tmp_path, verify_collect=True,
        runner=runner, timings_path=timings, out=lambda m: None,
    )
    assert rc_empty == 1 and "VERIFY_COLLECT_PLAN_SHA_MISMATCH" in res_empty["reasons"]

    c1, c2 = _sample_summaries(plan_sha=plan["plan_sha256"], collected=3)
    c1["per_file_counts"] = {"scripts/tests/test_a.py": 1}
    c2["per_file_counts"] = {"scripts/tests/test_b.py": 2}
    rc_c, res_c = cws.reconcile_shards(
        2, [json.dumps(c1), json.dumps(c2)], repo_root=tmp_path, verify_collect=True,
        runner=runner, timings_path=timings, out=lambda m: None,
    )
    assert rc_c == 1 and "FILE_COUNT_MISMATCH" in res_c["reasons"]


def test_reconcile_count_mismatch_fails():
    s1, s2 = _sample_summaries()
    s2["executed_total"] = 0
    rc, res = cws.reconcile_shards(2, [json.dumps(s1), json.dumps(s2)], runner=_fail_if_called, out=lambda m: None)
    assert rc == 1 and "TOTAL_COUNT_MISMATCH" in res["reasons"]

    s1_t, s2_t = _sample_summaries()
    s2_t["collected_total"] = 99
    rc_t, res_t = cws.reconcile_shards(2, [json.dumps(s1_t), json.dumps(s2_t)], runner=_fail_if_called, out=lambda m: None)
    assert rc_t == 1 and "COLLECTED_TOTAL_MISMATCH" in res_t["reasons"]

    s1_s, s2_s = _sample_summaries(collected="3")
    rc_s, res_s = cws.reconcile_shards(2, [json.dumps(s1_s), json.dumps(s2_s)], runner=_fail_if_called, out=lambda m: None)
    assert rc_s == 1 and "COLLECTED_TOTAL_MISMATCH" in res_s["reasons"]
    assert "TOTAL_COUNT_MISMATCH" not in res_s["reasons"]


def test_reconcile_invalid_schema_duplicate_overlap_and_flags():
    s1, s2 = _sample_summaries()
    bad_json = "{bad"
    rc, res = cws.reconcile_shards(2, [bad_json, json.dumps({"schema_version": 2})], runner=_fail_if_called, out=lambda m: None)
    assert rc == 1 and "SHARD_1_SUMMARY_INVALID_JSON" in res["reasons"] and "SHARD_2_SUMMARY_SCHEMA_INVALID" in res["reasons"]

    missing_key = dict(s1)
    del missing_key["unmapped"]
    for bad_doc in ([1, 2], missing_key, dict(s1, schema_version=2), dict(s1, shard_count=3)):
        rc_b, res_b = cws.reconcile_shards(2, [json.dumps(bad_doc), json.dumps(s2)], runner=_fail_if_called, out=lambda m: None)
        assert rc_b == 1 and "SHARD_1_SUMMARY_SCHEMA_INVALID" in res_b["reasons"]

    for bad_idx in (True, 0, 3):
        rc_i, res_i = cws.reconcile_shards(2, [json.dumps(dict(s1, shard_index=bad_idx)), json.dumps(s2)], runner=_fail_if_called, out=lambda m: None)
        assert rc_i == 1 and "SHARD_1_INVALID_INDEX" in res_i["reasons"]

    s2_dup = dict(s1)
    rc, res = cws.reconcile_shards(2, [json.dumps(s1), json.dumps(s2_dup)], runner=_fail_if_called, out=lambda m: None)
    assert rc == 1 and "DUPLICATE_SHARD_INDEX_1" in res["reasons"]

    s2_ov = dict(s2, files=["scripts/tests/test_a.py"], rc=1, timed_out=True, launch_error="OSError", junit_error="JUNIT_UNREADABLE", failures=1, unmapped=1, failed_nodeids=["scripts/tests/test_a.py::test_1"], failed_raw_count=1)
    rc, res = cws.reconcile_shards(2, [json.dumps(s1), json.dumps(s2_ov)], runner=_fail_if_called, out=lambda m: None)
    assert rc == 1
    for code in ("FILE_OVERLAP:scripts/tests/test_a.py", "SHARD_2_TIMEOUT", "SHARD_2_LAUNCH_ERROR", "SHARD_2_JUNIT_ERROR", "SHARD_2_NONZERO_RC", "SHARD_2_FAILED_TESTS", "UNMAPPED_TESTS"):
        assert code in res["reasons"], res["reasons"]

    s2_err = dict(s2, errors=1, failed_nodeids=["scripts/tests/test_b.py::test_1"], failed_raw_count=1)
    rc_e, res_e = cws.reconcile_shards(2, [json.dumps(s1), json.dumps(s2_err)], runner=_fail_if_called, out=lambda m: None)
    assert rc_e == 1 and "SHARD_2_FAILED_TESTS" in res_e["reasons"]


def test_run_shard_writes_summary_before_emit_failure(tmp_path):
    out_file = tmp_path / "s1_emit.json"
    gh_out = tmp_path / "gh_emit.txt"

    def runner(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None):
        if "--collect-only" in cmd:
            return _fake_result(stdout=_make_collect_output())
        _write_junit(cmd[cmd.index("--junitxml") + 1], [("scripts.tests.test_a", "test_1", "0.1", None)])
        return _fake_result(rc=1, stdout="中文失敗\n".encode("utf-8"))

    def failing_emit(_msg):
        raise UnicodeEncodeError("cp1252", "中", 0, 1, "cannot encode")

    with pytest.raises(UnicodeEncodeError):
        cws.run_shard(
            tmp_path, 1, 2, output_file=str(out_file), github_output=str(gh_out),
            runner=runner, out=failing_emit, tmp_parent=str(tmp_path),
        )
    assert out_file.is_file() and json.loads(out_file.read_text(encoding="utf-8"))["rc"] == 1
    assert gh_out.is_file() and gh_out.read_text(encoding="utf-8").startswith("summary=")


def test_main_cp1252_stdout_chinese_run_and_reconcile(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stdout", SimpleNamespace())
    monkeypatch.setattr(sys, "stderr", SimpleNamespace())
    cws._configure_stdio()

    out_buf = io.BytesIO()
    err_buf = io.BytesIO()
    out_wrap = io.TextIOWrapper(out_buf, encoding="cp1252", write_through=True)
    err_wrap = io.TextIOWrapper(err_buf, encoding="cp1252", write_through=True)
    monkeypatch.setattr(sys, "stdout", out_wrap)
    monkeypatch.setattr(sys, "stderr", err_wrap)

    def fake_runner(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None):
        if "--collect-only" in cmd:
            return _fake_result(stdout=_make_collect_output())
        _write_junit(
            cmd[cmd.index("--junitxml") + 1],
            [("scripts.tests.test_a", "test_1", "0.1", "僅限 Windows 中文跳過")],
            skipped=1,
        )
        return _fake_result(rc=1, stdout="斷言失敗：中文訊息\n".encode("utf-8"))

    monkeypatch.setattr(cws, "run_bounded", fake_runner)
    out_f = tmp_path / "run_cp1252.json"
    gh_f = tmp_path / "gh_cp1252.txt"
    rc = cws.main(["run", "--repo", str(tmp_path), "--shard-index", "1", "--shard-count", "2", "--output-file", str(out_f), "--github-output", str(gh_f)])
    assert rc == 1
    assert out_f.is_file() and gh_f.is_file()
    assert json.loads(out_f.read_text(encoding="utf-8"))["skipped_items"][0]["reason"] == "僅限 Windows 中文跳過"
    assert "斷言失敗：中文訊息" in out_buf.getvalue().decode("utf-8")
    assert err_wrap.encoding.lower() == "utf-8" and err_wrap.errors == "backslashreplace"

    rec_buf = io.BytesIO()
    rec_err_buf = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(rec_buf, encoding="cp1252", write_through=True))
    monkeypatch.setattr(sys, "stderr", io.TextIOWrapper(rec_err_buf, encoding="cp1252", write_through=True))
    s1, s2 = _sample_summaries()
    s1["skipped_items"] = [{"nodeid": "scripts/tests/test_a.py::test_2", "reason": "中文跳過原因"}]
    f1 = tmp_path / "rec1.json"
    f2 = tmp_path / "rec2.json"
    f1.write_text(json.dumps(s1), encoding="utf-8", newline="\n")
    f2.write_text(json.dumps(s2), encoding="utf-8", newline="\n")
    rc_rec = cws.main(["reconcile", "--shard-count", "2", "--summary-file", str(f1), "--summary-file", str(f2)])
    assert rc_rec == 0
    assert "中文跳過原因" in rec_buf.getvalue().decode("utf-8")


def test_main_cli_reconcile_run_probe_and_required_args(tmp_path, monkeypatch):
    with pytest.raises(SystemExit):
        cws.main([])
    with pytest.raises(SystemExit):
        cws.main(["run"])

    probe_calls = []
    monkeypatch.setattr(cws, "probe_env", lambda repo: probe_calls.append(repo))
    assert cws.main(["probe", "--repo", str(tmp_path)]) == 0
    assert probe_calls == [str(tmp_path)]

    run_calls = []
    monkeypatch.setattr(
        cws,
        "run_shard",
        lambda repo, idx, cnt, output_file=None, github_output=None, pytest_timeout=None: (
            run_calls.append((repo, idx, cnt, output_file, github_output, pytest_timeout)) or (7, {})
        ),
    )
    out_f = str(tmp_path / "o.json")
    gh_f = str(tmp_path / "gh.txt")
    assert cws.main(["run", "--repo", str(tmp_path), "--shard-index", "2", "--shard-count", "3", "--pytest-timeout", "42", "--output-file", out_f, "--github-output", gh_f]) == 7
    assert run_calls == [(str(tmp_path), 2, 3, out_f, gh_f, 42.0)]
    assert cws.main(["run", "--shard-index", "1"]) == 7
    assert run_calls[-1][2] == 4

    s1, s2 = _sample_summaries()
    f1 = tmp_path / "s1.json"
    f2 = tmp_path / "s2.json"
    f1.write_text(json.dumps(s1), encoding="utf-8", newline="\n")
    f2.write_text(json.dumps(s2), encoding="utf-8", newline="\n")
    assert cws.main(["reconcile", "--shard-count", "2", "--summary-file", str(f1), "--summary-file", str(f2)]) == 0
    monkeypatch.setenv("SHARD_1_SUMMARY", json.dumps(s1))
    monkeypatch.setenv("SHARD_2_SUMMARY", json.dumps(s2))
    monkeypatch.setenv("SHARD_1_RESULT", "success")
    monkeypatch.setenv("SHARD_2_RESULT", "success")
    assert cws.main(["reconcile", "--shard-count", "2", "--from-env"]) == 0
    monkeypatch.setenv("SHARD_2_RESULT", "failure")
    assert cws.main(["reconcile", "--shard-count", "2", "--from-env"]) == 1

    rec_calls = []
    monkeypatch.setattr(cws, "reconcile_shards", lambda cnt, raw, **kw: (rec_calls.append((cnt, kw["verify_collect"])) or (0, {})))
    assert cws.main(["reconcile", "--summary-file", str(f1)]) == 0
    assert rec_calls == [(4, False)]


def test_parse_junit_details_failed_nodeids_nb2_nb3_nb4(tmp_path):
    junit = tmp_path / "fail.xml"
    junit.write_text(
        '<testsuite tests="5" failures="2" errors="2" skipped="1">'
        '<testcase classname="scripts.tests.test_a.TestAlpha" name="test_same" time="0.1">'
        '<failure message="body" /></testcase>'
        '<testcase classname="scripts.tests.test_a.TestAlpha" name="test_same" time="0.0">'
        '<error message="teardown" /></testcase>'
        '<testcase classname="scripts.tests.test_a.TestBeta" name="test_same" time="0.2">'
        '<failure message="beta" /></testcase>'
        '<testcase classname="scripts.tests.test_a.Outer.Inner" name="test_skip" time="0.0">'
        '<skipped message="skip cls" /></testcase>'
        '<testcase classname="other.mod" name="test_unmapped" time="0.0">'
        '<error message="unmapped err" /></testcase>'
        '</testsuite>',
        encoding="utf-8",
        newline="\n",
    )
    det = cws.parse_junit_details(str(junit), ["scripts/tests/test_a.py"])
    assert det["failed_raw_count"] == 4
    assert det["failed_nodeids_truncated"] is False
    assert det["failed_nodeids"] == [
        "other.mod::test_unmapped",
        "scripts/tests/test_a.py::TestAlpha::test_same",
        "scripts/tests/test_a.py::TestBeta::test_same",
    ]
    assert det["skipped_items"] == [
        {"nodeid": "scripts/tests/test_a.py::Outer::Inner::test_skip", "reason": "skip cls"},
    ]
    # NB4 truncation guard
    det_trunc = cws.parse_junit_details(str(junit), ["scripts/tests/test_a.py"], max_failed_chars=40)
    assert det_trunc["failed_nodeids_truncated"] is True
    assert det_trunc["failed_nodeids"] == ["other.mod::test_unmapped"]
    assert det_trunc["failed_raw_count"] == 4

    # Exact small boundary: len("scripts/tests/test_a.py::test_len") == 33, cost == 33 + 4 == 37
    junit_len = tmp_path / "len.xml"
    junit_len.write_text(
        '<testsuite tests="1" failures="1" errors="0" skipped="0">'
        '<testcase classname="scripts.tests.test_a" name="test_len" time="0.0">'
        '<failure message="x" /></testcase></testsuite>',
        encoding="utf-8",
        newline="\n",
    )
    det_fit = cws.parse_junit_details(str(junit_len), ["scripts/tests/test_a.py"], max_failed_chars=37)
    assert det_fit["failed_nodeids_truncated"] is False
    assert det_fit["failed_nodeids"] == ["scripts/tests/test_a.py::test_len"]
    det_over = cws.parse_junit_details(str(junit_len), ["scripts/tests/test_a.py"], max_failed_chars=36)
    assert det_over["failed_nodeids_truncated"] is True
    assert det_over["failed_nodeids"] == []

    # Default MAX_FAILED_NODEIDS_CHARS exact boundary: 120 * (96 + 4) == 12000 vs 12001
    def _build_default_xml(last_extra: str) -> str:
        cases = []
        for idx in range(120):
            # len("scripts/tests/test_a.py::t") == 26; 26 + 3 + 67 == 96
            tname = f"t{idx:03d}_" + ("x" * 66) + (last_extra if idx == 119 else "")
            cases.append(
                f'<testcase classname="scripts.tests.test_a" name="{tname}" time="0.0">'
                '<failure message="x" /></testcase>'
            )
        return '<testsuite tests="120" failures="120" errors="0" skipped="0">' + "".join(cases) + "</testsuite>"

    junit_12000 = tmp_path / "b12000.xml"
    junit_12000.write_text(_build_default_xml(""), encoding="utf-8", newline="\n")
    det_12000 = cws.parse_junit_details(str(junit_12000), ["scripts/tests/test_a.py"])
    assert det_12000["failed_nodeids_truncated"] is False and len(det_12000["failed_nodeids"]) == 120
    junit_12001 = tmp_path / "b12001.xml"
    junit_12001.write_text(_build_default_xml("y"), encoding="utf-8", newline="\n")
    det_12001 = cws.parse_junit_details(str(junit_12001), ["scripts/tests/test_a.py"])
    assert det_12001["failed_nodeids_truncated"] is True and len(det_12001["failed_nodeids"]) == 119


def test_reconcile_failed_nodeids_emit_and_fail_closed_guards():
    s1, s2 = _sample_summaries()
    logs_ok = []
    rc_ok, res_ok = cws.reconcile_shards(2, [json.dumps(s1), json.dumps(s2)], runner=_fail_if_called, out=logs_ok.append)
    assert rc_ok == 0 and res_ok["failed_shards"] == [] and res_ok["reasons"] == []
    assert "CI_WINDOWS_RECONCILE_FAILED total=0 raw=0 truncated=false shards=NONE" in logs_ok

    s1_f = dict(
        s1, failures=1, errors=1,
        failed_nodeids=["scripts/tests/test_a.py::TestAlpha::test_1"],
        failed_raw_count=2,
    )
    s2_f = dict(
        s2, failures=1,
        failed_nodeids=["scripts/tests/test_b.py::test_1", "scripts/tests/test_a.py::TestAlpha::test_1"],
        failed_raw_count=1,
    )
    logs = []
    rc, res = cws.reconcile_shards(2, [json.dumps(s1_f), json.dumps(s2_f)], runner=_fail_if_called, out=logs.append)
    assert rc == 1
    assert res["reasons"] == ["SHARD_1_FAILED_TESTS", "SHARD_2_FAILED_TESTS"]
    assert res["failed_shards"] == [1, 2]
    assert res["failed_raw_count"] == 3
    assert res["failed_nodeids_truncated"] is False
    assert res["failed_nodeids"] == [
        "scripts/tests/test_a.py::TestAlpha::test_1",
        "scripts/tests/test_b.py::test_1",
    ]
    assert "CI_WINDOWS_RECONCILE_FAILED total=2 raw=3 truncated=false shards=1,2" in logs
    assert "  FAILED scripts/tests/test_a.py::TestAlpha::test_1" in logs
    assert "  FAILED scripts/tests/test_b.py::test_1" in logs

    # Invalid types
    for bad_patch in (
        {"failed_nodeids": "bad"},
        {"failed_nodeids": [""]},
        {"failed_nodeids": [123]},
        {"failed_raw_count": True},
        {"failed_raw_count": -1},
        {"failed_nodeids_truncated": 1},
    ):
        rc_b, res_b = cws.reconcile_shards(2, [json.dumps(dict(s1, **bad_patch)), json.dumps(s2)], runner=_fail_if_called, out=lambda m: None)
        assert rc_b == 1 and "SHARD_1_FAILED_NODEIDS_INVALID" in res_b["reasons"]

    # Truncated, raw mismatch, missing when failures>0, unexpected when failures==0
    logs_t = []
    rc_t, res_t = cws.reconcile_shards(2, [json.dumps(dict(s1_f, failed_nodeids_truncated=True)), json.dumps(s2)], runner=_fail_if_called, out=logs_t.append)
    assert rc_t == 1 and "SHARD_1_FAILED_NODEIDS_TRUNCATED" in res_t["reasons"] and res_t["failed_nodeids_truncated"] is True
    assert res_t["failed_shards"] == [1]
    assert "CI_WINDOWS_RECONCILE_FAILED total=1 raw=2 truncated=true shards=1" in logs_t

    rc_r, res_r = cws.reconcile_shards(2, [json.dumps(dict(s1_f, failed_raw_count=1)), json.dumps(s2)], runner=_fail_if_called, out=lambda m: None)
    assert rc_r == 1 and "SHARD_1_FAILED_RAW_COUNT_MISMATCH" in res_r["reasons"]

    rc_m, res_m = cws.reconcile_shards(2, [json.dumps(dict(s1, failures=1, failed_nodeids=[], failed_raw_count=1)), json.dumps(s2)], runner=_fail_if_called, out=lambda m: None)
    assert rc_m == 1 and "SHARD_1_FAILED_NODEIDS_MISSING" in res_m["reasons"]

    rc_u, res_u = cws.reconcile_shards(2, [json.dumps(dict(s1, failed_nodeids=["scripts/tests/test_a.py::test_1"])), json.dumps(s2)], runner=_fail_if_called, out=lambda m: None)
    assert rc_u == 1 and "SHARD_1_FAILED_NODEIDS_UNEXPECTED" in res_u["reasons"]


def test_reconcile_failed_tests_gh_annotation_n2():
    s1, s2 = _sample_summaries()
    # 0 failures -> no annotation emitted
    lines_ok = []
    rc_ok, res_ok = cws.reconcile_shards(2, [json.dumps(s1), json.dumps(s2)], runner=_fail_if_called, out=lines_ok.append)
    assert rc_ok == 0 and res_ok["failed_shards"] == [] and res_ok["reasons"] == []
    assert not any(ln.startswith("::error title=FAILED_TESTS::") for ln in lines_ok)

    # Escaping order: % must be escaped before CR/LF
    ann = cws._format_failed_tests_annotation(["t.py::test_a%20b\r\nline2", "t.py::test_c"])
    assert ann == "::error title=FAILED_TESTS::t.py::test_a%2520b%0D%0Aline2%0At.py::test_c"

    # Truncation by max_items (20 exact vs 21 vs 25)
    exact20 = [f"t.py::test_{i:02d}" for i in range(20)]
    ann_20 = cws._format_failed_tests_annotation(exact20)
    assert "more; total=" not in ann_20 and "test_19" in ann_20
    plus1 = [f"t.py::test_{i:02d}" for i in range(21)]
    ann_21 = cws._format_failed_tests_annotation(plus1)
    assert ann_21.endswith("%0A... (+1 more; total=21)")
    many = [f"t.py::test_{i:02d}" for i in range(25)]
    ann_many = cws._format_failed_tests_annotation(many)
    assert ann_many.endswith("%0A... (+5 more; total=25)")
    assert "test_19" in ann_many and "test_20" not in ann_many

    # Single long item exceeding max_chars is still included
    single_long = ["t.py::" + ("z" * 100)]
    ann_single_long = cws._format_failed_tests_annotation(single_long, max_items=20, max_chars=10)
    assert ann_single_long == "::error title=FAILED_TESTS::" + single_long[0]

    # Exact max_chars boundary fits both items (len("a") + 3 + len("b") == 5)
    ann_exact = cws._format_failed_tests_annotation(["a", "b"], max_items=20, max_chars=5)
    assert ann_exact == "::error title=FAILED_TESTS::a%0Ab"
    ann_over1 = cws._format_failed_tests_annotation(["a", "b"], max_items=20, max_chars=4)
    assert ann_over1 == "::error title=FAILED_TESTS::a%0A... (+1 more; total=2)"
    # 3-item boundary (len("a%0Ab%0Ac") == 9 vs 8) kills `if chosen -> if not chosen`
    assert cws._format_failed_tests_annotation(["a", "b", "c"], max_items=20, max_chars=9) == "::error title=FAILED_TESTS::a%0Ab%0Ac"
    assert cws._format_failed_tests_annotation(["a", "b", "c"], max_items=20, max_chars=8) == "::error title=FAILED_TESTS::a%0Ab%0A... (+1 more; total=3)"
    # Default MAX_GH_ANNOTATION_CHARS=3500 exact boundary: 18*194=3492 (18th ends at 3489) + 3 + 8 = 3500 vs 9 = 3501
    items_3500 = ["x" * 191 for _ in range(18)] + ["y" * 8]
    items_3501 = ["x" * 191 for _ in range(18)] + ["y" * 9]
    assert "more; total=" not in cws._format_failed_tests_annotation(items_3500)
    assert cws._format_failed_tests_annotation(items_3501).endswith("%0A... (+1 more; total=19)")

    # Truncation by max_chars
    long_items = ["t.py::" + ("x" * 200) for _ in range(5)]
    ann_long = cws._format_failed_tests_annotation(long_items, max_items=20, max_chars=450)
    assert ann_long.endswith("%0A... (+3 more; total=5)")

    # reconcile_shards emits annotation without changing rc/reasons
    s1_fail = dict(s1, failures=1, failed_nodeids=["scripts/tests/test_a.py::test_x"], failed_raw_count=1)
    lines_fail = []
    rc_f, res_f = cws.reconcile_shards(2, [json.dumps(s1_fail), json.dumps(s2)], runner=_fail_if_called, out=lines_fail.append)
    assert rc_f == 1 and "SHARD_1_FAILED_TESTS" in res_f["reasons"]
    assert "::error title=FAILED_TESTS::scripts/tests/test_a.py::test_x" in lines_fail

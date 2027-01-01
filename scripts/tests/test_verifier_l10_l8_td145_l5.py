#!/usr/bin/env python3
"""Tests for B117-VERIFIER-L10-L8-TD145-L5-R1-261216:
- L10 (TD-192): docker_verify list_host_processes non-empty + check_host_executor_busy self_pid
- L8 (TD-196) + N1: cmd_ci_status completed/success missing job retry -> CI_REQUIRED_JOB_MISSING
- TD-145: cmd_ci_status HTTP 403 + Retry-After secondary rate limit handling
- L5 (TD-197): batch_runner SECRET_SCAN_BLOCK alignment (COMMIT_FAILED pre-commit & CHECK 21)

Fast unit tests are placed at the top; real OS / subprocess integration tests follow at the bottom.
Zero skipped tests; zero bare subprocess returncode accesses.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import batch_runner as br  # noqa: E402
import docker_verify as dv  # noqa: E402
import verification_primitives as vp  # noqa: E402
from tests.test_child_pytest_helper import assert_child_returncode  # noqa: E402


class _FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.t = start
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.t

    def wall(self) -> float:
        return 1700000000.0 + (self.t - 1000.0)

    def sleep(self, secs: float) -> None:
        self.sleeps.append(secs)
        self.t += secs


def _ok_json(doc: dict, *, remaining: str = "30", reset: str = "2000") -> dict:
    raw = json.dumps(doc).encode("utf-8")
    return {
        "kind": "OK",
        "body": base64.b64encode(raw).decode("ascii"),
        "remaining": remaining,
        "reset": reset,
    }


def _http_err(
    code: int,
    *,
    retry_after: str | None = None,
    remaining: str | None = "9",
    reset: str | None = None,
) -> dict:
    return {
        "kind": "HTTP",
        "code": code,
        "retry_after": retry_after,
        "remaining": remaining,
        "reset": reset,
    }


def _ci_args(**overrides) -> argparse.Namespace:
    base = {
        "api_base": "https://api.github.com",
        "repo": "hhai0519/HH.AI_v2",
        "head_sha": "d" * 40,
        "branch": "batch/vfix-test",
        "event": "push",
        "workflow_name": "Verify",
        "require_job": ["verify", "gateway-windows"],
        "max_attempts": 5,
        "interval_seconds": 5,
        "initial_delay_seconds": 0,
        "phase": "candidate",
        "rate_limit_wait_budget": 100,
        "diagnostic_file": None,
    }
    base.update(overrides)
    return argparse.Namespace(**base)


def _run_ci_status(monkeypatch: pytest.MonkeyPatch, capsys, *, responses: list[dict], args=None, wall_step: float = 0.01):
    clock = _FakeClock()
    it = iter(responses)
    monkeypatch.setattr(vp.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(vp.time, "time", clock.wall)
    monkeypatch.setattr(vp.time, "sleep", clock.sleep)
    monkeypatch.setattr(vp, "CI_TOTAL_BUDGET", 1800.0)

    def _fake_get(url: str, remaining: float) -> dict:
        clock.t += wall_step
        return next(it)

    monkeypatch.setattr(vp, "_ci_bounded_get", _fake_get)
    ns = args or _ci_args()
    with pytest.raises(SystemExit) as exc:
        vp.cmd_ci_status(ns)
    out = capsys.readouterr().out.strip()
    return exc.value.code, json.loads(out), clock


def test_fast_unit_l10_host_probe_requires_self_pid_and_nonempty(tmp_path: Path) -> None:
    """L10 (TD-192) + A1/A2/A3 kill targets: empty process tables & missing self_pid fail closed with DOCKER_PROBE_FAILED."""
    # A1 target: Windows PS returning rc=0 with empty or unparseable output must raise DOCKER_PROBE_FAILED
    for win_out in ("", "   \nnotint\tbad\n"):
        with pytest.raises(dv.DockerVerifyError) as ew:
            dv.list_host_processes(is_windows=True, runner_fn=lambda c, w, to, o=win_out: (0, False, None, o))
        assert ew.value.reason_code == "DOCKER_PROBE_FAILED" and ew.value.exit_code == 3

    # A2 target: POSIX /proc empty or unreadable cmdline must raise DOCKER_PROBE_FAILED
    empty_proc = tmp_path / "proc_empty"
    (empty_proc / "999").mkdir(parents=True)  # missing cmdline triggers OSError -> rows == []
    with pytest.raises(dv.DockerVerifyError) as ep:
        dv.list_host_processes(is_windows=False, proc_root=empty_proc)
    assert ep.value.reason_code == "DOCKER_PROBE_FAILED" and ep.value.exit_code == 3

    # POSIX ps returning rc=0 with empty or unparseable output must raise DOCKER_PROBE_FAILED
    for ps_out in ("", "  bad_line_no_pid\n"):
        with pytest.raises(dv.DockerVerifyError) as eps:
            dv.list_host_processes(
                is_windows=False,
                proc_root=tmp_path / "missing_proc",
                runner_fn=lambda c, w, to, o=ps_out: (0, False, None, o),
            )
        assert eps.value.reason_code == "DOCKER_PROBE_FAILED" and eps.value.exit_code == 3

    # POSIX ps valid line parsing vs non-digit / single-token malformed lines (kills docker_verify:186/189 mutants)
    parsed_ps = dv.list_host_processes(
        is_windows=False,
        proc_root=tmp_path / "missing_proc",
        runner_fn=lambda c, w, to: (0, False, None, "  abc bad\n  456\n\n  123  python.exe -B worker\n"),
    )
    assert parsed_ps == [(123, "python.exe -B worker")]

    # A3 target: check_host_executor_busy must check self_pid FIRST even on empty list or when a busy sibling is present
    for bad_procs in (
        [],
        [(999999, "python safe_worker.py")],
        [(999999, "python scripts/batch_runner.py run")],
    ):
        with pytest.raises(dv.DockerVerifyError) as eself:
            dv.check_host_executor_busy(proc_list_fn=lambda bp=bad_procs: bp, current_pid=42)
        assert eself.value.reason_code == "DOCKER_PROBE_FAILED" and eself.value.exit_code == 3

    # With self_pid present and safe sibling -> PASS; with self_pid present and busy sibling -> HOST_EXECUTOR_BUSY (exit 1)
    dv.check_host_executor_busy(proc_list_fn=lambda: [(42, "python self"), (999999, "python safe.py")], current_pid=42)


def test_fast_unit_s1c033_host_proc_probe_retry_and_redaction(capsys, tmp_path: Path) -> None:
    """S1C-033 (M-261231-0705-SO-1 §三): timeout-only retry, 45s timeout, stderr log, and secret-safe errors."""
    fake_tok = "ghp_FakeSecretToken1234567890"
    win_ok = "42\tpython.exe self\n"

    # (a) Windows timeout -> success: 2 calls, timeout==45.0, retry logged on stderr
    seen_a: list[float] = []
    seq_a = [(None, True, None, f"42\tpython.exe --tok={fake_tok}\n"), (0, False, None, win_ok)]
    def _run_a(cmd, cwd, to):
        seen_a.append(to)
        return seq_a.pop(0)
    procs_a = dv.list_host_processes(is_windows=True, runner_fn=_run_a)
    assert procs_a == [(42, "python.exe self")]
    assert seen_a == [dv.HOST_PROC_PROBE_TIMEOUT_SEC, dv.HOST_PROC_PROBE_TIMEOUT_SEC]
    assert "HOST_PROCESS_PROBE_RETRY attempt=2" in capsys.readouterr().err

    # (b) Windows timeout -> timeout: 2 calls, raises DOCKER_PROBE_FAILED without leaking token
    seen_b: list[float] = []
    long_err = "E" * 400
    def _run_b(cmd, cwd, to):
        seen_b.append(to)
        return (None, True, None, f"42\tpython.exe --tok={fake_tok}\n{long_err}\n")
    with pytest.raises(dv.DockerVerifyError) as eb:
        dv.list_host_processes(is_windows=True, runner_fn=_run_b)
    msg_b = str(eb.value)
    assert eb.value.reason_code == "DOCKER_PROBE_FAILED" and len(seen_b) == 2
    assert seen_b == [dv.HOST_PROC_PROBE_TIMEOUT_SEC, dv.HOST_PROC_PROBE_TIMEOUT_SEC]
    assert fake_tok not in msg_b and "attempt=2" in msg_b and "timed_out=True" in msg_b and "out_bytes=" in msg_b
    assert ("E" * 300) in msg_b and ("E" * 301) not in msg_b

    # (c) Windows rc=1: calls once (NO retry), redacts token
    calls_c = []
    def _run_c(cmd, cwd, to):
        calls_c.append(to)
        return (1, False, None, f"42\tpython.exe --tok={fake_tok}\nPS boom\n")
    with pytest.raises(dv.DockerVerifyError) as ec:
        dv.list_host_processes(is_windows=True, runner_fn=_run_c)
    assert len(calls_c) == 1 and fake_tok not in str(ec.value) and "rc=1" in str(ec.value) and "PS boom" in str(ec.value)

    # (d) Windows launch_error: calls once (NO retry)
    calls_d = []
    def _run_d(cmd, cwd, to):
        calls_d.append(to)
        return (None, True, "FileNotFoundError", "")
    with pytest.raises(dv.DockerVerifyError) as ed:
        dv.list_host_processes(is_windows=True, runner_fn=_run_d)
    assert len(calls_d) == 1 and "FileNotFoundError" in str(ed.value)

    # (e) POSIX ps fallback shares helper: timeout -> success + retry log + timeout->timeout token redaction
    seq_ps = [(None, True, None, f"99 python --tok={fake_tok}\n"), (0, False, None, "42 python self\n")]
    assert dv.list_host_processes(is_windows=False, proc_root=tmp_path / "no_proc", runner_fn=lambda c, w, to: seq_ps.pop(0)) == [(42, "python self")]
    assert "HOST_PROCESS_PROBE_RETRY attempt=2" in capsys.readouterr().err
    with pytest.raises(dv.DockerVerifyError) as eps:
        dv.list_host_processes(
            is_windows=False,
            proc_root=tmp_path / "no_proc",
            runner_fn=lambda c, w, to: (1, False, None, f"1234 python --tok={fake_tok}\nps err text\n"),
        )
    assert fake_tok not in str(eps.value) and "ps err text" in str(eps.value) and "attempt=1" in str(eps.value)

    # (f) Empty list on rc=0 calls once (NO retry)
    calls_f = []
    with pytest.raises(dv.DockerVerifyError):
        dv.list_host_processes(is_windows=True, runner_fn=lambda c, w, to: (calls_f.append(1) or (0, False, None, "")))
    assert len(calls_f) == 1
    with pytest.raises(dv.DockerVerifyError) as ebusy:
        dv.check_host_executor_busy(
            proc_list_fn=lambda: [(42, "python self"), (999999, "python scripts/prompt_intake.py")],
            current_pid=42,
        )
    assert ebusy.value.reason_code == "HOST_EXECUTOR_BUSY" and ebusy.value.exit_code == 1

    # (g) Default posix_ps=False preserves non-tab digit-prefix lines; posix_ps=True drops them
    assert dv._safe_probe_err_excerpt("12345 powershell err\n") == "12345 powershell err"
    assert dv._safe_probe_err_excerpt("12345 powershell err\n", posix_ps=True) == ""
    assert dv._run_host_proc_probe(["cmd"], ".", lambda c, w, t: (0, False, None, "12345\tcmd\n"), 45.0, "Win32_Process") == "12345\tcmd\n"
    assert capsys.readouterr().err == ""
    with pytest.raises(dv.DockerVerifyError) as e_def_ps:
        dv._run_host_proc_probe(["cmd"], ".", lambda c, w, t: (1, False, None, "12345 ps msg\n"), 45.0, "Win32_Process")
    assert "12345 ps msg" in str(e_def_ps.value)
    # rc=0 with to=True or err!=None MUST fail closed
    with pytest.raises(dv.DockerVerifyError):
        dv._run_host_proc_probe(["cmd"], ".", lambda c, w, t: (0, True, None, ""), 45.0, "Win32_Process")
    with pytest.raises(dv.DockerVerifyError):
        dv._run_host_proc_probe(["cmd"], ".", lambda c, w, t: (0, False, "launch", ""), 45.0, "Win32_Process")
    with pytest.raises(dv.DockerVerifyError) as ew_dig:
        dv.list_host_processes(is_windows=True, runner_fn=lambda c, w, t: (1, False, None, "12345 ps msg\n"))
    assert "12345 ps msg" in str(ew_dig.value)


def test_fast_unit_l8_completed_run_missing_job_retries_grace_and_reasons(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """L8 (TD-196) + N1 + A4/A5/A6/A7/A8 kill targets: missing job retry, grace cap, rerun reset & failure precedence."""
    sha, branch = "d" * 40, "batch/l8-n1"
    rl_ok = _ok_json({"resources": {"core": {"remaining": 20, "reset": 2000}}}, remaining="20")

    def _run_doc(conc: str | None = "success", attempt: int = 1, status: str = "completed") -> dict:
        return _ok_json({
            "workflow_runs": [{
                "id": 7001, "name": "Verify", "head_sha": sha, "head_branch": branch,
                "event": "push", "status": status, "conclusion": conc, "run_attempt": attempt,
            }]
        })

    jobs_missing = _ok_json({"jobs": [{"name": "verify", "status": "completed", "conclusion": "success"}]})
    jobs_ok = _ok_json({"jobs": [
        {"name": "verify", "status": "completed", "conclusion": "success"},
        {"name": "gateway-windows", "status": "completed", "conclusion": "success"},
    ]})
    jobs_fail = _ok_json({"jobs": [
        {"name": "verify", "status": "completed", "conclusion": "success"},
        {"name": "gateway-windows", "status": "completed", "conclusion": "failure"},
    ]})
    jobs_unsettled_missing = _ok_json({"jobs": [{"name": "verify", "status": "in_progress", "conclusion": None}]})
    jobs_failed_with_missing = _ok_json({"jobs": [{"name": "verify", "status": "completed", "conclusion": "failure"}]})

    # 1. Poll 1 missing gateway-windows -> Poll 2 appears success -> PASS (kills A4)
    rc1, p1, clk1 = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok, _run_doc(), jobs_missing, _run_doc(), jobs_ok],
        args=_ci_args(head_sha=sha, branch=branch, max_attempts=5, interval_seconds=5),
    )
    assert rc1 == 0 and p1["status"] == "PASS" and p1["attempts_used"] == 2 and clk1.sleeps == [5.0]

    # 2. Poll 1 missing gateway-windows -> Poll 2 appears failed -> CANDIDATE_INVALID exit 1
    rc2, p2, clk2 = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok, _run_doc(), jobs_missing, _run_doc(), jobs_fail],
        args=_ci_args(head_sha=sha, branch=branch, max_attempts=5, interval_seconds=5),
    )
    assert rc2 == 1 and p2["status"] == "CANDIDATE_INVALID" and p2["attempts_used"] == 2 and clk2.sleeps == [5.0]

    # 3. Persistent missing job with max_attempts=10 -> stops early at CI_MISSING_JOB_GRACE_POLLS=3 with CI_REQUIRED_JOB_MISSING (kills A6 & A7)
    rc3, p3, clk3 = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok] + [_run_doc(), jobs_missing] * 10,
        args=_ci_args(head_sha=sha, branch=branch, max_attempts=10, interval_seconds=5),
    )
    assert vp.CI_MISSING_JOB_GRACE_POLLS == 3
    assert rc3 == 2 and p3["status"] == "VERIFICATION_TOOL_UNABLE_TO_COMPLETE"
    assert p3["reason"] == "CI_REQUIRED_JOB_MISSING"
    assert p3["attempts_used"] == 3 and clk3.sleeps == [5.0, 5.0]
    assert p3["jobs"]["gateway-windows"] is None

    # 4. max_attempts=2 (< grace 3) exhaustion on missing job -> still CI_REQUIRED_JOB_MISSING
    rc4, p4, clk4 = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok, _run_doc(), jobs_missing, _run_doc(), jobs_missing],
        args=_ci_args(head_sha=sha, branch=branch, max_attempts=2, interval_seconds=5),
    )
    assert rc4 == 2 and p4["reason"] == "CI_REQUIRED_JOB_MISSING" and p4["attempts_used"] == 2 and clk4.sleeps == [5.0]

    # 5. Rerun (run_attempt 1 -> 2) resets missing_job_polls so run_attempt 2 still gets full grace (kills A8)
    rc5, p5, clk5 = _run_ci_status(
        monkeypatch, capsys,
        responses=[
            rl_ok,
            _run_doc(attempt=1), jobs_missing,
            _run_doc(attempt=1), jobs_missing,
            _run_doc(attempt=2), jobs_missing,
            _run_doc(attempt=2), jobs_missing,
            _run_doc(attempt=2), jobs_ok,
        ],
        args=_ci_args(head_sha=sha, branch=branch, max_attempts=6, interval_seconds=5),
    )
    assert rc5 == 0 and p5["status"] == "PASS" and p5["attempts_used"] == 5 and len(clk5.sleeps) == 4

    # 6. Mixed in_progress + missing -> exhaustion reason stays CI_JOBS_NOT_SETTLED (not CI_REQUIRED_JOB_MISSING)
    rc6, p6, _ = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok, _run_doc(), jobs_unsettled_missing, _run_doc(), jobs_unsettled_missing],
        args=_ci_args(head_sha=sha, branch=branch, max_attempts=2, interval_seconds=0),
    )
    assert rc6 == 2 and p6["reason"] == "CI_JOBS_NOT_SETTLED"

    # 7. completed/failure with missing job -> immediate exit 1 CANDIDATE_INVALID (kills A5)
    rc7, p7, clk7 = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok, _run_doc(conc="failure"), jobs_missing],
        args=_ci_args(head_sha=sha, branch=branch, max_attempts=5, interval_seconds=5),
    )
    assert rc7 == 1 and p7["status"] == "CANDIDATE_INVALID" and p7["attempts_used"] == 1 and clk7.sleeps == []

    # 8. Rule A priority: completed failed verify job + missing gateway-windows -> immediate exit 1 CANDIDATE_INVALID
    rc8, p8, clk8 = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok, _run_doc(conc="success"), jobs_failed_with_missing],
        args=_ci_args(head_sha=sha, branch=branch, max_attempts=5, interval_seconds=5),
    )
    assert rc8 == 1 and p8["status"] == "CANDIDATE_INVALID" and p8["attempts_used"] == 1 and clk8.sleeps == []

    # 9. Initial missing_job_polls == 0 allows 2 consecutive missing polls then 3rd PASS (kills L695 0->1)
    rc9, p9, clk9 = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok, _run_doc(), jobs_missing, _run_doc(), jobs_missing, _run_doc(), jobs_ok],
        args=_ci_args(head_sha=sha, branch=branch, max_attempts=5, interval_seconds=5),
    )
    assert rc9 == 0 and p9["attempts_used"] == 3 and clk9.sleeps == [5.0, 5.0]

    # 10. Resets missing_job_polls to 0 on: (a) unsettled job, (b) non-completed run, (c) empty workflow_runs (kills L908/911/915)
    for mid_resp in (
        [_run_doc(), jobs_unsettled_missing],
        [_run_doc(conc=None, status="in_progress")],
        [_ok_json({"workflow_runs": []})],
    ):
        rc_r, p_r, _ = _run_ci_status(
            monkeypatch, capsys,
            responses=[rl_ok, _run_doc(), jobs_missing, _run_doc(), jobs_missing, *mid_resp, _run_doc(), jobs_missing, _run_doc(), jobs_missing, _run_doc(), jobs_ok],
            args=_ci_args(head_sha=sha, branch=branch, max_attempts=6, interval_seconds=5),
        )
        assert rc_r == 0 and p_r["status"] == "PASS" and p_r["attempts_used"] == 6

    # 11. Completed run with unsettled conclusion ("") and missing job on exhaustion -> CI_JOBS_NOT_SETTLED (kills L936)
    rc11, p11, _ = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok, _run_doc(conc=""), jobs_missing],
        args=_ci_args(head_sha=sha, branch=branch, max_attempts=1, interval_seconds=0),
    )
    assert rc11 == 2 and p11["reason"] == "CI_JOBS_NOT_SETTLED"


def test_fast_unit_td145_http403_secondary_rate_limit_retry_after(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """TD-145 + A9/A10 kill targets: 403 + Retry-After waits cleanly; plain/malformed/oversized 403 fail closed."""
    sha, branch = "e" * 40, "batch/td145"
    rl_ok = _ok_json({"resources": {"core": {"remaining": 20, "reset": 2000}}}, remaining="20")
    ok_runs = _ok_json({"workflow_runs": [{
        "id": 7002, "name": "Verify", "head_sha": sha, "head_branch": branch,
        "event": "push", "status": "completed", "conclusion": "success", "run_attempt": 1,
    }]})
    ok_jobs = _ok_json({"jobs": [
        {"name": "verify", "status": "completed", "conclusion": "success"},
        {"name": "gateway-windows", "status": "completed", "conclusion": "success"},
    ]})

    # 1. 403 with X-RateLimit-Remaining != '0' and valid Retry-After='2' -> waits 2.0s and PASS (kills A9)
    rc1, p1, clk1 = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok, _http_err(403, retry_after="2", remaining="9"), ok_runs, ok_jobs],
        args=_ci_args(head_sha=sha, branch=branch, rate_limit_wait_budget=10, phase="candidate"),
    )
    assert rc1 == 0 and p1["status"] == "PASS" and p1["rate_limit_waits"] == 1
    assert clk1.sleeps == [2.0] and p1["min_rate_limit_remaining"] == 9

    # 2. 403 with remaining=None and valid Retry-After='1' -> waits 1.0s and PASS
    rc2, p2, clk2 = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok, _http_err(403, retry_after="1", remaining=None), ok_runs, ok_jobs],
        args=_ci_args(head_sha=sha, branch=branch, rate_limit_wait_budget=10),
    )
    assert rc2 == 0 and p2["rate_limit_waits"] == 1 and clk2.sleeps == [1.0]

    # 3. Plain 403 without Retry-After (remaining != '0', even with reset) -> immediate exit 2 HTTP_ERROR, 0 sleeps (kills A10)
    rc3, p3, clk3 = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok, _http_err(403, retry_after=None, remaining="9", reset="1700000005"), ok_runs, ok_jobs],
        args=_ci_args(head_sha=sha, branch=branch, rate_limit_wait_budget=100),
    )
    assert rc3 == 2 and p3["reason"] == "HTTP_ERROR" and p3["rate_limit_waits"] == 0 and clk3.sleeps == []

    # 4. 401 with Retry-After -> never treated as limited, immediate HTTP_ERROR (0 sleeps)
    rc401, p401, clk401 = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok, _http_err(401, retry_after="1", remaining="9"), ok_runs, ok_jobs],
        args=_ci_args(head_sha=sha, branch=branch, rate_limit_wait_budget=100),
    )
    assert rc401 == 2 and p401["reason"] == "HTTP_ERROR" and clk401.sleeps == []

    # 5. Malformed Retry-After on 403 (even with valid reset) -> fail-closed 0 sleeps, never falls back to reset
    for bad_ra in ("", "-5", "abc", "1.5", " 3", "Wed, 21 Oct 2026 07:28:00 GMT"):
        rc_b, p_b, clk_b = _run_ci_status(
            monkeypatch, capsys,
            responses=[rl_ok, _http_err(403, retry_after=bad_ra, remaining="9", reset="1700000005")],
            args=_ci_args(head_sha=sha, branch=branch, rate_limit_wait_budget=100),
        )
        assert rc_b == 2 and p_b["reason"] == "HTTP_ERROR" and p_b["rate_limit_waits"] == 0 and clk_b.sleeps == []

    # 6. Retry-After exceeding remaining budget & deadline -> fail-closed 0 sleeps
    rc6, p6, clk6 = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok, _http_err(403, retry_after="2000", remaining="9")],
        args=_ci_args(head_sha=sha, branch=branch, max_attempts=1, interval_seconds=0, rate_limit_wait_budget=5),
    )
    assert rc6 == 2 and p6["reason"] == "HTTP_ERROR" and clk6.sleeps == []

    # 7. Repeated 403 Retry-After='0' is bounded by CI_TRANSPORT_K=3
    rc7, p7, clk7 = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok, _http_err(403, retry_after="0", remaining="9"), _http_err(403, retry_after="0", remaining="9"), _http_err(403, retry_after="0", remaining="9")],
        args=_ci_args(head_sha=sha, branch=branch, rate_limit_wait_budget=10),
    )
    assert rc7 == 2 and p7["reason"] == "HTTP_ERROR" and p7["rate_limit_waits"] == 2 and clk7.sleeps == [0.0, 0.0]

    # 8. HTTP 429 + Retry-After='1' retries and succeeds (kills L617 mutants)
    rc8, p8, clk8 = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok, _http_err(429, retry_after="1", remaining="10"), ok_runs, ok_jobs],
        args=_ci_args(head_sha=sha, branch=branch, rate_limit_wait_budget=10),
    )
    assert rc8 == 0 and p8["rate_limit_waits"] == 1 and clk8.sleeps == [1.0]

    # 9. HTTP 403 + remaining='0' (without Retry-After) waits until reset and succeeds (kills L618 remaining=='0')
    rc9, p9, clk9 = _run_ci_status(
        monkeypatch, capsys,
        responses=[rl_ok, _http_err(403, retry_after=None, remaining="0", reset="1700000002"), ok_runs, ok_jobs],
        args=_ci_args(head_sha=sha, branch=branch, rate_limit_wait_budget=10),
    )
    assert rc9 == 0 and p9["rate_limit_waits"] == 1 and len(clk9.sleeps) == 1 and clk9.sleeps[0] > 1.0


def test_fast_unit_l5_secret_scan_classify_failure_formats_and_redaction() -> None:
    """L5 (TD-197) + A11/A12 kill targets: raw secret_scan.py & CHECK 21 formats matched; mid-line prose rejected."""
    raw_line = "SECRET_SCAN BLOCK detector=AWS_ACCESS_KEY_ID path=src/cfg.py line=3\n"
    # Kills A11: both stdout & stderr raw formats classify to SECRET_SCAN_BLOCK
    assert br.classify_failure(1, b"", raw_line.encode("utf-8")) == "exit=1 class=SECRET_SCAN_BLOCK"
    assert br.classify_failure(1, raw_line.encode("utf-8"), b"") == "exit=1 class=SECRET_SCAN_BLOCK"

    # Multi-line output from git commit hook (banner + secret_scan line + stderr hook message)
    hook_out = b"Checking staged files...\nSECRET_SCAN BLOCK detector=GENERIC_HIGH_ENTROPY path=a.txt line=9\n"
    hook_err = b"PRE-COMMIT BLOCK: Secret scanning detected potential credential leak.\n"
    assert br.classify_failure(1, hook_err, hook_out) == "exit=1 class=SECRET_SCAN_BLOCK"

    # Legacy CHECK 21 bracketed form still matches
    assert br.classify_failure(1, b"a.py:1  [SECRET_SCAN BLOCK] (detector=GENERIC)", b"") == "exit=1 class=SECRET_SCAN_BLOCK"

    # Kills A12: mid-line narrative text mentioning SECRET_SCAN BLOCK must NOT match (^ anchor enforced)
    prose = b"info: previously fixed SECRET_SCAN BLOCK parser issue without leaking\n"
    assert br.classify_failure(1, prose, b"") == "exit=1 class=DETAIL_UNAVAILABLE"

    # Non-leakage: no token / path / detector details ever appear in detail string
    assert "AWS_ACCESS_KEY_ID" not in br.classify_failure(1, b"", raw_line.encode("utf-8"))


def test_l10_live_host_processes_includes_current_pid() -> None:
    """Live host OS positive control (Windows Win32_Process / POSIX /proc): list_host_processes returns self PID."""
    procs = dv.list_host_processes()
    self_pid = os.getpid()
    assert len(procs) >= 1
    assert any(pid == self_pid for pid, _ in procs), (self_pid, len(procs))
    # Verify check_host_executor_busy accepts live self_pid (filtering any parent runner cmdline during Gate 4)
    dv.check_host_executor_busy(
        proc_list_fn=lambda: [(p, c) for p, c in procs if not dv.EXECUTOR_CMDLINE_RE.search(c.replace("\\", "/"))],
        current_pid=self_pid,
    )


def test_l5_real_secret_scan_subprocess_classified_and_redacted(tmp_path: Path) -> None:
    """B1 COMMIT_FAILED end-to-end: real secret_scan.py --staged subprocess output classifies as SECRET_SCAN_BLOCK."""
    repo_dir = tmp_path / "l5_repo"
    repo_dir.mkdir(parents=True)
    for git_args in (
        ["init", "-q"],
        ["config", "user.name", "Tester"],
        ["config", "user.email", "tester@example.test"],
    ):
        g = subprocess.run(["git", "-C", str(repo_dir), *git_args], capture_output=True)
        assert_child_returncode(g, 0)

    synthetic_secret = "ghp_" + ("AbCd1234" * 5)
    leaked_file = repo_dir / "leak.txt"
    leaked_file.write_bytes(f"token={synthetic_secret}\n".encode("utf-8"))
    add_cp = subprocess.run(["git", "-C", str(repo_dir), "add", "leak.txt"], capture_output=True)
    assert_child_returncode(add_cp, 0)

    scan_cp = subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "scripts" / "secret_scan.py"), "--staged"],
        cwd=str(repo_dir),
        capture_output=True,
    )
    assert_child_returncode(scan_cp, 1)
    detail = br.classify_failure(1, scan_cp.stderr, scan_cp.stdout)
    assert detail == "exit=1 class=SECRET_SCAN_BLOCK"
    assert synthetic_secret not in detail and "leak.txt" not in detail

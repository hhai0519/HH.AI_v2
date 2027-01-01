# -*- coding: utf-8 -*-
"""Tests and E27 negative controls for scripts/diff_ast_mutate.py (TD-134)."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import bounded_process  # noqa: E402
import diff_ast_mutate as dam  # noqa: E402


def _init_git_repo(repo: Path, files: dict[str, bytes]) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "core.autocrlf", "false"], check=True)
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "base"], check=True)
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()


def _pytest_cmd(test_rel: str = "") -> str:
    extra = f" {test_rel}" if test_rel else ""
    return f"{{python}} -m pytest -p no:cacheprovider -q -x{extra}"


class FakeClock:
    """Deterministic monotonic clock for tests; never raises StopIteration past initial ticks."""

    def __init__(self, ticks: list[float], *, tail_step: float = 0.0) -> None:
        if not ticks:
            raise ValueError("FakeClock requires at least one initial tick")
        self._ticks = [float(t) for t in ticks]
        self._tail_step = float(tail_step)
        self._idx = 0
        self.calls = 0

    def __call__(self) -> float:
        self.calls += 1
        if self._idx < len(self._ticks):
            val = self._ticks[self._idx]
            self._idx += 1
            return val
        extra = self._idx - len(self._ticks) + 1
        self._idx += 1
        return self._ticks[-1] + extra * self._tail_step


# --- Fast In-Memory Unit Tests for TD-144a / M2 / M3 / S5 (placed first for -x) ---


def test_td206_fast_unit_timeout_policy_and_formulas() -> None:
    """Tests #1 & #2: resolve_timeout_policy, compute_dynamic_mutant_timeout, compute_confirm_timeout."""
    assert dam.DEFAULT_PER_MUTANT_TIMEOUT == 300.0
    assert dam.DEFAULT_TIMEOUT_MODE == "dynamic"
    assert dam.DEFAULT_TIMEOUT_FACTOR == 1.5
    assert dam.DEFAULT_TIMEOUT_CONSTANT == 15.0
    assert dam.CONFIRM_MULTIPLIER == 2.0
    assert dam.ENV_SLOW_RATIO_THRESHOLD == 2.5

    assert dam.resolve_timeout_policy() == {"mode": "dynamic", "factor": 1.5, "constant": 15.0, "cap_sec": 300.0}
    assert dam.resolve_timeout_policy(mode=" FIXED ", factor=2, constant=0, cap_sec=60) == {
        "mode": "fixed", "factor": 2.0, "constant": 0.0, "cap_sec": 60.0
    }

    for kw in (
        {"mode": 123},
        {"mode": "bogus"},
        {"factor": True},
        {"factor": False},
        {"factor": "1.5"},
        {"factor": float("nan")},
        {"factor": float("inf")},
        {"factor": float("-inf")},
        {"factor": 0.0},
        {"factor": -1.0},
        {"constant": True},
        {"constant": -0.01},
        {"constant": float("nan")},
        {"cap_sec": False},
        {"cap_sec": 0.0},
        {"cap_sec": -5.0},
        {"cap_sec": float("inf")},
    ):
        with pytest.raises(dam.ToolError) as ei:
            dam.resolve_timeout_policy(**kw)  # type: ignore[arg-type]
        assert ei.value.code == "INVALID_ARGS", f"expected INVALID_ARGS for {kw}, got {ei.value.code}"

    # #2 dynamic formula + hard cap + fixed override + baseline_net validation
    assert dam.compute_dynamic_mutant_timeout(0.0) == 15.0
    assert dam.compute_dynamic_mutant_timeout(10.0) == 30.0
    assert dam.compute_dynamic_mutant_timeout(250.0) == 300.0
    assert dam.compute_dynamic_mutant_timeout(10.0, mode="fixed", cap_sec=42.0) == 42.0
    for bad_net in (True, "x", -0.1, float("nan")):
        with pytest.raises(dam.ToolError) as ei:
            dam.compute_dynamic_mutant_timeout(bad_net)  # type: ignore[arg-type]
        assert ei.value.code == "INVALID_ARGS", f"bad baseline_net_sec={bad_net!r}"

    # N1 confirm timeout formula: both max() arms + cap clamp + fixed + validation
    assert dam.compute_confirm_timeout(30.0, 25.0) == 105.0
    assert dam.compute_confirm_timeout(40.0, 10.0) == 80.0
    assert dam.compute_confirm_timeout(180.0, 180.0, cap_sec=300.0) == 300.0
    assert dam.compute_confirm_timeout(10.0, 0.0, mode="fixed", cap_sec=42.0) == 42.0
    with pytest.raises(dam.ToolError) as ei:
        dam._validate_finite_float("x", 0.0)
    assert ei.value.code == "INVALID_ARGS"
    for bad_mt, bad_fr in ((0.0, 1.0), (-1.0, 1.0), (True, 1.0), (10.0, -0.1), (10.0, float("nan"))):
        with pytest.raises(dam.ToolError) as ei:
            dam.compute_confirm_timeout(bad_mt, bad_fr)  # type: ignore[arg-type]
        assert ei.value.code == "INVALID_ARGS", f"bad confirm args=({bad_mt!r}, {bad_fr!r})"

    # Direct _build_report checks for timeout_policy & env_slow defaults vs explicit override
    r_custom = dam._build_report(
        tool_sha="0" * 64, mode="run", scope={}, baseline={}, mutants_records=[],
        skipped_nodes=0, invalid_count=0, stale_accepted=[], unnecessary_accepted=[],
        exit_code=0, verdict="PASS", reason="OK",
        timeout_policy={"mode": "fixed", "factor": 2.0, "constant": 0.0, "cap_sec": 60.0},
        env_slow={"detected": True, "threshold": 2.5, "triggered_tuples": []},
    )
    assert r_custom["timeout_policy"]["mode"] == "fixed" and r_custom["env_slow"]["detected"] is True
    r_def = dam._build_report(
        tool_sha="0" * 64, mode="run", scope={}, baseline={}, mutants_records=[],
        skipped_nodes=0, invalid_count=0, stale_accepted=[], unnecessary_accepted=[],
        exit_code=0, verdict="PASS", reason="OK",
    )
    assert r_def["timeout_policy"]["mode"] == "dynamic" and r_def["env_slow"]["detected"] is False

    # CLI invalid timeout args produce exit 2 JSON INVALID_ARGS
    rc_bad = dam.main(["--files", "scripts/x.py", "--list", "--timeout-mode", "unknown"])
    assert rc_bad == 2, f"expected exit 2 on invalid --timeout-mode, got {rc_bad}"


def test_td206_fast_unit_multifile_baseline_errors_and_single_fast_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests #3, #4, #5: per-tuple baselines, baseline/total timeout failures, single-tuple clock invariance."""
    repo = tmp_path / "repo_mf"
    src_a = b"def fa(x: int) -> int:\n    return x + 1\n"
    src_b = b"def fb(x: int) -> int:\n    return x + 2\n"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts/fa.py").write_bytes(src_a)
    (repo / "scripts/fb.py").write_bytes(src_b)

    tmap = tmp_path / "tmap_mf.json"
    tmap.write_bytes(json.dumps({
        "schema_version": 1,
        "map": {
            "scripts/fa.py": ["scripts/tests/test_fast.py"],
            "scripts/fb.py": ["scripts/tests/test_slow.py"],
        },
    }).encode("utf-8"))

    def _fake_iso(repo_arg, wp_arg, **kw) -> Path:
        d = wp_arg / f"iso_{len(list(wp_arg.iterdir()))}"
        (d / "scripts").mkdir(parents=True, exist_ok=True)
        (d / "scripts/fa.py").write_bytes(src_a)
        (d / "scripts/fb.py").write_bytes(src_b)
        return d

    monkeypatch.setattr(dam, "prepare_isolated_copy", _fake_iso)

    # #3: Two distinct tuples -> measured once each (fractional timings test 3-decimal rounding)
    cur_time = {"t": 100.0}

    def _clk() -> float:
        return cur_time["t"]

    seen_calls: list[tuple[list[str], float, bool]] = []

    def _stub_mf(cmd, cwd, timeout, env=None, merge_stderr=False, **_kw):
        cwd_p = Path(cwd)
        is_mut = ((cwd_p / "scripts/fa.py").read_bytes() != src_a) or ((cwd_p / "scripts/fb.py").read_bytes() != src_b)
        seen_calls.append((list(cmd), float(timeout), is_mut))
        if not is_mut:
            cur_time["t"] += 2.1234 if "scripts/tests/test_fast.py" in cmd else 40.1234
            return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
        cur_time["t"] += 0.5
        return bounded_process.BoundedResult(1, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_mf)
    rc, rep = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/fa.py", "scripts/fb.py"],
        test_cmd="{python} -m pytest -q {tests}", test_map_path=tmap,
        workers=1, work_parent=tmp_path, monotonic_fn=_clk,
    )
    assert rc == 0, f"expected rc=0, got {rc} {rep['summary']}"
    assert rep["baseline"]["per_file_elapsed_sec"] == {"scripts/fa.py": 2.123, "scripts/fb.py": 40.123}
    assert rep["baseline"]["per_file_timeout_sec"] == {"scripts/fa.py": 18.1845, "scripts/fb.py": 75.1845}
    assert rep["baseline"]["elapsed_sec"] == 42.247
    assert rep["timeout_policy"] == {"mode": "dynamic", "factor": 1.5, "constant": 15.0, "cap_sec": 300.0}
    base_calls = [c for c in seen_calls if not c[2]]
    assert len(base_calls) == 2
    by_file = {m["file"]: m["effective_timeout_sec"] for m in rep["mutants"]}
    assert by_file == {"scripts/fa.py": 18.1845, "scripts/fb.py": 75.1845}
    assert all(m["timeout_confirmed"] is False for m in rep["mutants"])

    # #4a: Second tuple baseline fails -> BASELINE_FAILED with partial per_file_elapsed_sec
    cur_time["t"] = 100.0

    def _stub_b2_fail(cmd, cwd, timeout, env=None, merge_stderr=False, **_kw):
        if "scripts/tests/test_fast.py" in cmd:
            cur_time["t"] += 2.1234
            return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
        cur_time["t"] += 3.1234
        return bounded_process.BoundedResult(1, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_b2_fail)
    rc_bf, rep_bf = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/fa.py", "scripts/fb.py"],
        test_cmd="{python} -m pytest -q {tests}", test_map_path=tmap,
        workers=1, work_parent=tmp_path, monotonic_fn=_clk,
    )
    assert rc_bf == 2 and rep_bf["summary"]["reason"] == "BASELINE_FAILED"
    assert rep_bf["baseline"]["per_file_elapsed_sec"] == {"scripts/fa.py": 2.123, "scripts/fb.py": 3.123}
    assert rep_bf["baseline"]["elapsed_sec"] == 5.247
    assert all(m["status"] == "NOT_RUN" and m["timeout_confirmed"] is False for m in rep_bf["mutants"])

    # Baseline timeout (rc=0, launch_error=None, timed_out=True) -> BASELINE_FAILED
    monkeypatch.setattr(
        dam.bounded_process, "run_bounded",
        lambda cmd, cwd, timeout, env=None, merge_stderr=False, **_kw: (
            bounded_process.BoundedResult(0, True, None, b"", b"", bounded_process.KILL_TREE_SIGNALLED)
        ),
    )
    rc_bto, rep_bto = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/fa.py", "scripts/fb.py"],
        test_cmd="{python} -m pytest -q {tests}", test_map_path=tmap,
        workers=1, work_parent=tmp_path, monotonic_fn=_clk,
    )
    assert rc_bto == 2 and rep_bto["summary"]["reason"] == "BASELINE_FAILED"
    assert rep_bto["baseline"]["timed_out"] is True

    # #4b: Total timeout exceeded between tuple 0 and tuple 1 -> TOTAL_TIMEOUT_EXCEEDED
    cur_time["t"] = 100.0
    tt_calls = {"n": 0}

    def _stub_tt(cmd, cwd, timeout, env=None, merge_stderr=False, **_kw):
        tt_calls["n"] += 1
        cur_time["t"] += 10.1234
        return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_tt)
    rc_tt, rep_tt = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/fa.py", "scripts/fb.py"],
        test_cmd="{python} -m pytest -q {tests}", test_map_path=tmap,
        total_timeout=5.0, workers=1, work_parent=tmp_path, monotonic_fn=_clk,
    )
    assert tt_calls["n"] == 1
    assert rc_tt == 2 and rep_tt["summary"]["reason"] == "TOTAL_TIMEOUT_EXCEEDED"
    assert rep_tt["baseline"]["executed"] is True and rep_tt["baseline"]["timed_out"] is False
    assert rep_tt["baseline"]["elapsed_sec"] == 10.123
    assert all(m["status"] == "NOT_RUN" for m in rep_tt["mutants"])

    # Exact boundary (clock() - run_start == total_timeout, NOT >) runs tuple 1
    cur_time["t"] = 100.0
    tt_calls["n"] = 0
    monkeypatch.setattr(
        dam.bounded_process, "run_bounded",
        lambda cmd, cwd, timeout, env=None, merge_stderr=False, **_kw: (
            tt_calls.__setitem__("n", tt_calls["n"] + 1)
            or cur_time.__setitem__("t", cur_time["t"] + 10.0)
            or bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
        ),
    )
    rc_eq, _rep_eq = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/fa.py", "scripts/fb.py"],
        test_cmd="{python} -m pytest -q {tests}", test_map_path=tmap,
        total_timeout=10.0, workers=1, work_parent=tmp_path, monotonic_fn=_clk,
    )
    assert rc_eq == 2 and tt_calls["n"] == 2

    # #5: Single-tuple shared map keeps exact same clock() call count as no-map
    tmap_same = tmp_path / "tmap_same.json"
    tmap_same.write_bytes(json.dumps({
        "schema_version": 1,
        "map": {"scripts/fa.py": ["scripts/tests/test_fast.py"], "scripts/fb.py": ["scripts/tests/test_fast.py"]},
    }).encode("utf-8"))
    clk_counts: list[int] = []
    for tm in (None, tmap_same):
        cnt = {"n": 0}

        def _counting_clk() -> float:
            cnt["n"] += 1
            return float(cnt["n"]) * 0.1

        monkeypatch.setattr(
            dam.bounded_process, "run_bounded",
            lambda cmd, cwd, timeout, env=None, merge_stderr=False, **_kw: (
                bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
                if ((Path(cwd) / "scripts/fa.py").read_bytes() == src_a and (Path(cwd) / "scripts/fb.py").read_bytes() == src_b)
                else bounded_process.BoundedResult(1, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
            ),
        )
        rc_s, _ = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/fa.py", "scripts/fb.py"],
            test_cmd="{python} -m pytest -q {tests}", test_map_path=tm,
            workers=1, work_parent=tmp_path, monotonic_fn=_counting_clk,
        )
        assert rc_s == 0
        clk_counts.append(cnt["n"])
    assert clk_counts[0] == clk_counts[1], f"single-tuple map added extra clock() calls: {clk_counts}"


@pytest.mark.parametrize("workers", [1, 2])
def test_td206_n1_timeout_confirmation_seq_and_pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workers: int) -> None:
    """Tests #15 & #16 (seq + pool): fresh baseline, confirm_timeout=105, env_slow, caching, error exits."""
    repo = tmp_path / f"repo_n1_w{workers}"
    src_b = b"def fn(x: int) -> bool:\n    return x == 1\n"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts/fn.py").write_bytes(src_b)
    muts, _, _ = dam.collect_mutants_for_file("scripts/fn.py", src_b, None)
    assert len(muts) >= 2

    def _fake_iso(repo_arg, wp_arg, **kw) -> Path:
        d = wp_arg / f"iso_n1_{len(list(wp_arg.iterdir()))}"
        (d / "scripts").mkdir(parents=True, exist_ok=True)
        (d / "scripts/fn.py").write_bytes(src_b)
        return d

    monkeypatch.setattr(dam, "prepare_isolated_copy", _fake_iso)
    # Use 2 mutants so workers=2 genuinely takes pool path
    two_muts = muts[:2]
    monkeypatch.setattr(dam, "collect_mutants_for_file", lambda rel, b, fl: (two_muts, 0, 0))
    m0_bytes = src_b[:two_muts[0].start_byte] + two_muts[0].replacement_bytes + src_b[two_muts[0].end_byte:]

    # #15: net=10 -> m_timeout=30; mutant 0 needs 40s; fresh_net=25 -> confirm_timeout=105 -> SURVIVED!
    lock = dam.threading.Lock()
    state = {"t": 0.0, "base_calls": 0, "m0_timeouts": []}

    def _clk() -> float:
        with lock:
            return state["t"]

    def _stub_15(cmd, cwd, timeout, env=None, merge_stderr=False, **_kw):
        cur = (Path(cwd) / "scripts/fn.py").read_bytes()
        with lock:
            if cur == src_b:
                state["base_calls"] += 1
                state["t"] += 10.0 if state["base_calls"] == 1 else 25.1234
                return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
            if cur == m0_bytes:
                state["m0_timeouts"].append(float(timeout))
                if timeout < 40.0:
                    return bounded_process.BoundedResult(None, True, None, b"", b"", bounded_process.KILL_TREE_SIGNALLED)
                return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
            return bounded_process.BoundedResult(1, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_15)
    rc15, rep15 = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/fn.py"],
        test_cmd="dummy", workers=workers, total_timeout=500.0, work_parent=tmp_path, monotonic_fn=_clk,
    )
    assert rc15 == 1, f"expected SURVIVED rc=1, got {rc15} {rep15['summary']}"
    assert state["m0_timeouts"] == [30.0, 105.369], f"unexpected timeouts: {state['m0_timeouts']}"
    assert state["base_calls"] == 2
    assert rep15["summary"]["survived"] == 1 and rep15["summary"]["caught_timeout"] == 0
    assert rep15["env_slow"]["detected"] is True
    assert rep15["env_slow"]["triggered_tuples"][0]["ratio"] == 2.512
    m0_rec = next(m for m in rep15["mutants"] if m["id"] == two_muts[0].id)
    assert m0_rec["status"] == "SURVIVED"
    assert m0_rec["effective_timeout_sec"] == 30.0
    assert m0_rec["timeout_confirmed"] is True
    assert m0_rec["retried_single_threaded"] is True
    assert m0_rec["confirm_timeout_sec"] == 105.369
    assert m0_rec["fresh_baseline_sec"] == 25.123

    # #16: Both mutants truly stuck -> CAUGHT_TIMEOUT, fresh baseline measured ONCE, timeouts [30.0, 105.0] each
    state2 = {"t": 0.0, "base_calls": 0, "m_timeouts": {two_muts[0].id: [], two_muts[1].id: []}}
    m1_bytes = src_b[:two_muts[1].start_byte] + two_muts[1].replacement_bytes + src_b[two_muts[1].end_byte:]

    def _clk2() -> float:
        with lock:
            return state2["t"]

    def _stub_16(cmd, cwd, timeout, env=None, merge_stderr=False, **_kw):
        cur = (Path(cwd) / "scripts/fn.py").read_bytes()
        with lock:
            if cur == src_b:
                state2["base_calls"] += 1
                state2["t"] += 10.0 if state2["base_calls"] == 1 else 25.0
                return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
            mid = two_muts[0].id if cur == m0_bytes else two_muts[1].id
            state2["m_timeouts"][mid].append(float(timeout))
            return bounded_process.BoundedResult(None, True, None, b"", b"", bounded_process.KILL_TREE_SIGNALLED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_16)
    rc16, rep16 = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/fn.py"],
        test_cmd="dummy", workers=workers, total_timeout=500.0, work_parent=tmp_path, monotonic_fn=_clk2,
    )
    assert rc16 == 1 and rep16["summary"]["caught_timeout"] == 2
    assert rep16["summary"]["verdict"] == "FAIL" and rep16["summary"]["reason"] == "MUTANTS_CAUGHT_TIMEOUT"
    assert state2["base_calls"] == 2, f"fresh baseline must be cached per tuple, got {state2['base_calls']} base calls"
    assert state2["m_timeouts"][two_muts[0].id] == [30.0, 105.0]
    assert state2["m_timeouts"][two_muts[1].id] == [30.0, 105.0]

    # Confirmation env_slow boundary: 2.4 -> False, exact 2.5 -> True, orig_net == 0.0 -> False
    for init_s, fresh_s, want_slow in ((10.0, 24.0, False), (10.0, 25.0, True), (0.0, 5.0, False)):
        st_es = {"t": 0.0, "base_calls": 0}

        def _clk_es() -> float:
            with lock:
                return st_es["t"]

        def _stub_es(cmd, cwd, timeout, env=None, merge_stderr=False, **_kw):
            cur = (Path(cwd) / "scripts/fn.py").read_bytes()
            with lock:
                if cur == src_b:
                    st_es["base_calls"] += 1
                    st_es["t"] += init_s if st_es["base_calls"] == 1 else fresh_s
                    return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
                if cur == m0_bytes and timeout < 40.0:
                    return bounded_process.BoundedResult(None, True, None, b"", b"", bounded_process.KILL_TREE_SIGNALLED)
                return bounded_process.BoundedResult(1, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)

        monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_es)
        rc_es, rep_es = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/fn.py"],
            test_cmd="dummy", workers=workers, total_timeout=500.0, work_parent=tmp_path, monotonic_fn=_clk_es,
        )
        assert rc_es == 0 and rep_es["env_slow"]["detected"] is want_slow

    # Confirmation fresh baseline failure (rc/launch_error/timed_out) -> BASELINE_FAILED & post-fresh TOTAL_TIMEOUT_EXCEEDED
    for mode_err, want_reason in (
        ("fresh_fail", "BASELINE_FAILED"),
        ("fresh_launch", "BASELINE_FAILED"),
        ("fresh_timeout", "BASELINE_FAILED"),
        ("fresh_total_to", "TOTAL_TIMEOUT_EXCEEDED"),
    ):
        st_er = {"t": 0.0, "base_calls": 0}

        def _clk_er() -> float:
            with lock:
                return st_er["t"]

        def _stub_er(cmd, cwd, timeout, env=None, merge_stderr=False, _me=mode_err, **_kw):
            cur = (Path(cwd) / "scripts/fn.py").read_bytes()
            with lock:
                if cur == src_b:
                    st_er["base_calls"] += 1
                    if st_er["base_calls"] == 2:
                        if _me == "fresh_fail":
                            return bounded_process.BoundedResult(1, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
                        if _me == "fresh_launch":
                            return bounded_process.BoundedResult(0, False, "ENOENT", b"", b"", bounded_process.KILL_NOT_NEEDED)
                        if _me == "fresh_timeout":
                            return bounded_process.BoundedResult(0, True, None, b"", b"", bounded_process.KILL_TREE_SIGNALLED)
                        st_er["t"] += 200.0
                    return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
                if cur == m0_bytes:
                    return bounded_process.BoundedResult(None, True, None, b"", b"", bounded_process.KILL_TREE_SIGNALLED)
                return bounded_process.BoundedResult(1, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)

        monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_er)
        rc_er, rep_er = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/fn.py"],
            test_cmd="dummy", workers=workers, total_timeout=100.0, work_parent=tmp_path, monotonic_fn=_clk_er,
        )
        assert rc_er == 2 and rep_er["summary"]["reason"] == want_reason
        assert len(rep_er["mutants"]) == 2
        assert any(m["status"] == "NOT_RUN" for m in rep_er["mutants"])


def test_td206_fast_unit_confirm_checkpoint_accept_and_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify seq checkpoint deferral during confirmation, sha integrity, unnecessary_accepted, and _perr recovery."""
    repo = tmp_path / "repo_cp_n1"
    src_b = b"def fn(a: int, b: int) -> bool:\n    if a == 1 and b > 0:\n        return True\n    return False\n"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts/fn.py").write_bytes(src_b)
    muts, _, _ = dam.collect_mutants_for_file("scripts/fn.py", src_b, None)
    assert len(muts) >= 5
    five = muts[:5]
    m0, m1, m2, m3, m4 = five
    mut_bytes = {m.id: src_b[:m.start_byte] + m.replacement_bytes + src_b[m.end_byte:] for m in five}
    by_bytes = {v: k for k, v in mut_bytes.items()}
    monkeypatch.setattr(dam, "collect_mutants_for_file", lambda rel, b, fl: (five, 0, 0))

    def _fake_iso(repo_arg, wp_arg, **kw) -> Path:
        d = wp_arg / f"iso_cp_{len(list(wp_arg.iterdir()))}"
        (d / "scripts").mkdir(parents=True, exist_ok=True)
        (d / "scripts/fn.py").write_bytes(src_b)
        return d

    monkeypatch.setattr(dam, "prepare_isolated_copy", _fake_iso)
    accept_p = tmp_path / "accept.json"
    accept_p.write_bytes(json.dumps({
        "schema_version": 1,
        "accepted": [
            {"id": m0.id, "reason": "r0", "batch": "B0"},
            {"id": m1.id, "reason": "r1", "batch": "B1"},
        ],
    }).encode("utf-8"))
    cp_dir = tmp_path / "cp_store"
    cp_dir.mkdir()

    # Run 0 (seed): m0 caught (accepted), m1 survived (accepted), m2 timeout->caught, m3 caught, m4 caught
    cp_writes: list[tuple[str, bool, bool]] = []
    orig_append = dam.append_checkpoint_record

    def _spy_append(cp_d, ck_key, *, mutant_id, original_sha256, mutated_sha256, record):
        cp_writes.append((mutant_id, bool(record["timeout_confirmed"]), bool(record["retried_single_threaded"])))
        return orig_append(cp_d, ck_key, mutant_id=mutant_id, original_sha256=original_sha256, mutated_sha256=mutated_sha256, record=record)

    monkeypatch.setattr(dam, "append_checkpoint_record", _spy_append)
    m2_seen = {"n": 0}

    def _stub_seed(cmd, cwd, timeout, env=None, merge_stderr=False, **_kw):
        cur = (Path(cwd) / "scripts/fn.py").read_bytes()
        if cur == src_b:
            return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
        mid = by_bytes[cur]
        if mid == m1.id:
            return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
        if mid == m2.id:
            m2_seen["n"] += 1
            if m2_seen["n"] == 1:
                return bounded_process.BoundedResult(None, True, None, b"", b"", bounded_process.KILL_TREE_SIGNALLED)
        return bounded_process.BoundedResult(1, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_seed)
    rc0, rep0 = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/fn.py"],
        test_cmd="dummy", accept_path=accept_p, checkpoint_dir=cp_dir,
        workers=1, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.1),
    )
    assert rc0 == 0
    assert [w[0] for w in cp_writes] == [m0.id, m1.id, m3.id, m4.id, m2.id]
    assert cp_writes[3] == (m4.id, False, False)
    assert cp_writes[4] == (m2.id, True, True)
    ck_key = rep0["checkpoint"]["checkpoint_key"]
    expected_hashes = {m.id: (dam._sha256_bytes(src_b), dam._sha256_bytes(mut_bytes[m.id])) for m in five}
    reloaded = dam.load_checkpoint_records(cp_dir, ck_key, rep0["tool_sha256"], expected_hashes)
    assert len(reloaded) == 5
    assert reloaded[m2.id]["timeout_confirmed"] is True and reloaded[m2.id]["retried_single_threaded"] is True

    # Keep only m0, m1, m3 lines in checkpoint JSONL for Subcases A and B
    jsonl_p = cp_dir / f"{ck_key}.jsonl"
    kept_bytes = b"\n".join(
        ln for ln in jsonl_p.read_bytes().splitlines()
        if json.loads(ln.decode("utf-8"))["mutant_id"] in (m0.id, m1.id, m3.id)
    ) + b"\n"

    # Subcase A: resumed seq run completes confirmation -> unnecessary_accepted == [m0.id]
    jsonl_p.write_bytes(kept_bytes)
    m2_seen["n"] = 0
    rc_a, rep_a = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/fn.py"],
        test_cmd="dummy", accept_path=accept_p, checkpoint_dir=cp_dir,
        workers=1, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.1),
    )
    assert rc_a == 0 and len(rep_a["mutants"]) == 5
    assert rep_a["unnecessary_accepted"] == [m0.id]
    by_id_a = {r["id"]: r for r in rep_a["mutants"]}
    assert by_id_a[m2.id]["timeout_confirmed"] is True and by_id_a[m4.id]["timeout_confirmed"] is False

    # Subcase B: fresh baseline fails on m4 after m2 ran round-1 caught -> _perr keeps m0/m1/m3/m2 and marks m4 NOT_RUN
    jsonl_p.write_bytes(kept_bytes)
    base_calls_b = {"n": 0}

    def _stub_perr(cmd, cwd, timeout, env=None, merge_stderr=False, **_kw):
        cur = (Path(cwd) / "scripts/fn.py").read_bytes()
        if cur == src_b:
            base_calls_b["n"] += 1
            if base_calls_b["n"] == 2:
                return bounded_process.BoundedResult(1, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
            return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
        mid = by_bytes[cur]
        if mid == m4.id:
            return bounded_process.BoundedResult(None, True, None, b"", b"", bounded_process.KILL_TREE_SIGNALLED)
        return bounded_process.BoundedResult(1, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_perr)
    rc_b, rep_b = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/fn.py"],
        test_cmd="dummy", accept_path=accept_p, checkpoint_dir=cp_dir,
        workers=1, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.1),
    )
    assert rc_b == 2 and rep_b["summary"]["reason"] == "BASELINE_FAILED"
    assert len(rep_b["mutants"]) == 5
    assert rep_b["unnecessary_accepted"] == [m0.id]
    by_id_b = {r["id"]: r for r in rep_b["mutants"]}
    assert by_id_b[m0.id]["status"] == "CAUGHT"
    assert by_id_b[m1.id]["status"] == "ACCEPTED"
    assert by_id_b[m2.id]["status"] == "CAUGHT"
    assert by_id_b[m3.id]["status"] == "CAUGHT"
    assert by_id_b[m4.id]["status"] == "NOT_RUN"


def test_td144b_fast_unit_parse_unified_diff_u0_vs_u3_and_bm4_deletion() -> None:
    """A2/B-M4: -U0 and -U3 parse identically, ignoring context lines while anchoring pure deletions."""
    u3_mod = (
        "diff --git a/pkg/mod.py b/pkg/mod.py\n"
        "+ignored_preamble_line\n"
        "--- a/pkg/mod.py\n"
        "+++ b/pkg/mod.py\n"
        "@@ -8,7 +8,7 @@ def unchanged_and_changed():\n"
        "     a = 1\n"
        "     b = 2\n"
        "     c = 3\n"
        "-    d = 4\n"
        "+    d = 40\n"
        "     e = 5\n"
        "     f = 6\n"
        "     g = 7\n"
    )
    u0_mod = (
        "diff --git a/pkg/mod.py b/pkg/mod.py\n"
        "--- a/pkg/mod.py\n"
        "+++ b/pkg/mod.py\n"
        "@@ -11,1 +11,1 @@\n"
        "-    d = 4\n"
        "+    d = 40\n"
    )
    assert dam.parse_unified_diff(u3_mod) == {"pkg/mod.py": {11}}
    assert dam.parse_unified_diff(u0_mod) == {"pkg/mod.py": {11}}

    # B-M4 pure deletion: middle of file, plus line 1 deletion and EOF deletion + /dev/null deleted file + empty context + no-newline + multi-hunk.
    u3_del = (
        "diff --git a/pkg/del.py b/pkg/del.py\n"
        "--- a/pkg/del.py\n"
        "+++ b/pkg/del.py\n"
        "@@ -1,4 +1,2 @@\n"
        " def f(x):\n"
        "-    if x:\n"
        "-        return 1\n"
        "     return x + 2\n"
    )
    u0_del = (
        "diff --git a/pkg/del.py b/pkg/del.py\n"
        "--- a/pkg/del.py\n"
        "+++ b/pkg/del.py\n"
        "@@ -2,2 +1,0 @@\n"
        "-    if x:\n"
        "-        return 1\n"
    )
    parsed_u3 = dam.parse_unified_diff(u3_del)
    parsed_u0 = dam.parse_unified_diff(u0_del)
    assert parsed_u3 == parsed_u0 == {"pkg/del.py": {1, 2}}

    # Pure deletion at line 1 (cur_new == 1 after +0,0 -> cur_new = 1, cur_new > 1 False -> only {1}; and cur_new == 0 -> {})
    top_del = "--- a/top.py\n+++ b/top.py\n@@ -1,1 +0,0 @@\n-first = 1\n"
    assert dam.parse_unified_diff(top_del) == {"top.py": {1}}
    s0: set[int] = set()
    dam._flush_diff_run(s0, 0, 1, 0)
    assert s0 == set()
    s1: set[int] = set()
    dam._flush_diff_run(s1, 1, 1, 0)
    assert s1 == {1}
    s5: set[int] = set()
    dam._flush_diff_run(s5, 5, 1, 1)
    assert s5 == set()

    # Deleted file (/dev/null) with rogue @@, header-only hunk + single-line no-count hunk, quoted path, empty context '', no-newline alone, top-line +1 & cur_n=0, pure-del flushed by diff --git
    complex_diff = (
        "diff --git a/gone.py b/gone.py\n"
        "--- a/gone.py\n"
        "+++ /dev/null\n"
        "@@ -1,2 +0,0 @@\n"
        "-old = 1\n"
        "-old2 = 2\n"
        "@@ -1,1 +1,1 @@\n"
        "+rogue_under_devnull = 1\n"
        "--- a/plain.py\n"
        "+++ \"plain.py\"\n"
        "@@ -1,0 +0,1 @@\n"
        "+zero_line_ignored = 1\n"
        "@@ -0,0 +1,1 @@\n"
        "+line1 = 1\n"
        "@@ -2,0 +2,2 @@\n"
        "@@ -5 +5 @@\n"
        "@@ -6,4 +6,4 @@\n"
        " a = 1\n"
        "+add1 = 1\n"
        "-del1 = 1\n"
        "@@ -12,1 +12,2 @@\n"
        "+\n"
        "\n"
        "+after_empty_ctx = 1\n"
        "@@ -20,1 +20,2 @@\n"
        "+l20 = 1\n"
        "\\ No newline at end of file\n"
        "+l21_no_empty_ctx = 1\n"
        "diff --git a/del_before_git.py b/del_before_git.py\n"
        "--- a/del_before_git.py\n"
        "+++ b/del_before_git.py\n"
        "@@ -3,1 +2,0 @@\n"
        "-gone_before_git = 1\n"
        "diff --git a/mid_plain.py b/mid_plain.py\n"
        "--- a/mid_plain.py\n"
        "+++ b/mid_plain.py\n"
        "@@ -1,1 +1,1 @@\n"
        " keep = 1\n"
        "--- a/plain_next.py\n"
        "+++ b/plain_next.py\n"
        "@@ -3,1 +2,0 @@\n"
        "-del_before_plain = 1\n"
        "--- a/plain_next2.py\n"
        "+++ b/plain_next2.py\n"
        "@@ -1,1 +1,1 @@\n"
        "+after_plain_next = 1\n"
        "diff --git a/unparsed.py b/unparsed.py\n"
        "+orphan_after_diff_git = 1\n"
    )
    assert dam.parse_unified_diff(complex_diff) == {
        "plain.py": {1, 2, 3, 5, 7, 12, 14, 20, 21},
        "del_before_git.py": {2, 3},
        "plain_next.py": {2, 3},
        "plain_next2.py": {1},
    }

    # Clamp boundary lines: 0 ignored, 1 kept when nlines >= 1, EOF kept, > nlines dropped, empty file -> nlines=1
    assert dam._clamp_file_lines({0, 1, 3, 4}, b"a = 1\nb = 2\nc = 3\n") == {1, 3}
    assert dam._clamp_file_lines({0, 1, 2}, b"") == {1}
    assert dam._clamp_file_lines(None, b"a = 1\n") is None


def test_td144b_fast_unit_parse_unified_diff_triple_plus_minus_nb4() -> None:
    """NB-4: Hunk remaining old/new counts prevent `+++ ` or `--- ` inside Python multiline strings from forging file headers."""
    diff_with_triple = (
        "diff --git a/a.py b/a.py\n"
        "--- a/a.py\n"
        "+++ b/a.py\n"
        "@@ -1,3 +1,3 @@\n"
        ' s = """\n'
        "+++ x\n"
        "--- y\n"
        ' """\n'
        "--- a/b.py\n"
        "+++ b/b.py\n"
        "@@ -1,2 +1,2 @@\n"
        "-old = 1\n"
        "+new = 2\n"
        " keep = 3\n"
    )
    parsed = dam.parse_unified_diff(diff_with_triple)
    assert parsed == {"a.py": {2}, "b.py": {1}}
    present, deleted = dam._parse_diff_touched_paths(diff_with_triple)
    assert present == {"a.py", "b.py"} and deleted == set()

    # Pure deletion of `--- y`, pure insertion of `+++ x`, backslash no-newline before `+++ `, plus deleted/quoted/devnull touched paths
    diff_pure_and_touched = (
        "diff --git a/padd.py b/padd.py\n"
        "--- /dev/null\n"
        '+++ "padd.py"\n'
        "@@ -0,0 +1,2 @@\n"
        "+++ line1\n"
        "\\ No newline at end of file\n"
        "+++ line2\n"
        "--- a/pdel.py\n"
        "+++ b/pdel.py\n"
        "@@ -2,1 +1,0 @@\n"
        "--- removed\n"
        "diff --git a/gone.py b/gone.py\n"
        '--- "a/gone.py"\n'
        "+++ /dev/null\n"
        "@@ -1,1 +0,0 @@\n"
        "-bye\n"
        "--- a/next.py\n"
        "+++ b/next.py\n"
        "@@ -1,1 +1,2 @@\n"
        " k = 1\n"
        "+v = 2\n"
    )
    assert dam.parse_unified_diff(diff_pure_and_touched) == {"padd.py": {1, 2}, "pdel.py": {1, 2}, "next.py": {2}}
    assert dam._parse_diff_touched_paths(diff_pure_and_touched) == ({"padd.py", "pdel.py", "next.py"}, {"gone.py"})

    # Negative check on pure deletion of `--- z` inside hunk (also decrements rem_old cleanly):
    diff_del_minus = (
        "--- a/m.py\n"
        "+++ b/m.py\n"
        "@@ -1,3 +1,2 @@\n"
        ' s = """\n'
        "---- z\n"
        ' """\n'
        "--- a/next.py\n"
        "+++ b/next.py\n"
        "@@ -1,1 +1,2 @@\n"
        " k = 1\n"
        "+v = 2\n"
    )
    assert dam.parse_unified_diff(diff_del_minus) == {"m.py": {1, 2}, "next.py": {2}}
    assert dam._parse_diff_touched_paths(diff_del_minus) == ({"m.py", "next.py"}, set())

    # Additional boundary/mutation-killing checks for parse_unified_diff + _parse_diff_touched_paths:
    # Check _parse_diff_touched_paths starting immediately with a header (kills rem_old=1 init)
    assert dam._parse_diff_touched_paths("--- a/first_del.py\n+++ /dev/null\n") == (set(), {"first_del.py"})

    diff_boundaries = (
        # Leading --- /dev/null then +++ /dev/null -> no /dev/null in deleted
        "--- /dev/null\n"
        "+++ /dev/null\n"
        "--- a/lead_del.py\n"
        "+++ /dev/null\n"
        # Pure insertion where line1 is +normal (saw_body=True) and line2 is +++ inside rem_new only -> kills or False
        "--- a/padd2.py\n"
        "+++ b/padd2.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+normal = 1\n"
        "+++ in_pure_add\n"
        # Omitted old_count in pure deletion -> kills m_hunk.group(1) default 1->0 & False
        "--- a/omit_old.py\n"
        "+++ b/omit_old.py\n"
        "@@ -2 +1,0 @@\n"
        "--- dropped_with_triple\n"
        # Omitted old_count with 1 ctx + 1 pure del inside @@ -1,2 +1,1 @@ -> kills parse_unified_diff group(1) is not None -> False
        "--- a/ctx_then_del.py\n"
        "+++ b/ctx_then_del.py\n"
        "@@ -1,2 +1,1 @@\n"
        " keep = 1\n"
        "--- dropped_after_ctx\n"
        # Context line AT END of hunk before --- a/after_ctx_gone.py (kills max(1, rem_old - 1) in _parse_diff_touched_paths)
        "diff --git a/ctx_del.py b/ctx_del.py\n"
        "--- a/ctx_del.py\n"
        "+++ b/ctx_del.py\n"
        "@@ -1,2 +1,2 @@\n"
        "-old\n"
        "+new\n"
        "\n"
        "--- a/gone_after_empty.py\n"
        "+++ /dev/null\n"
        # Header-only incomplete hunk reset by diff --git
        "--- a/incomp.py\n"
        "+++ b/incomp.py\n"
        "@@ -1,2 +1,2 @@\n"
        "diff --git a/after_incomp.py b/after_incomp.py\n"
        "--- a/after_incomp.py\n"
        "+++ /dev/null\n"
        # Single-quote one-sided paths (not wrapped in matching "...")
        '--- a/"qstart\n'
        '+++ "qstart\n'
        "@@ -1,0 +1,1 @@\n"
        "+qs = 1\n"
        '--- a/qend"\n'
        '+++ qend"\n'
        "@@ -1,0 +1,1 @@\n"
        "+qe = 1\n"
        # rem_old>0 with rem_new==0 where last '-' line is --- spoof_del.py before +++ /dev/null (kills False or rem_new>0 & rem_old>1)
        "--- a/owner_del.py\n"
        "+++ b/owner_del.py\n"
        "@@ -1,2 +1,0 @@\n"
        "-d1\n"
        "--- spoof_del.py\n"
        "+++ /dev/null\n"
        # Omitted old_count with rem_old==1, rem_new==0 before +++ /dev/null (kills L381 else 1->0)
        "--- a/owner_omit.py\n"
        "+++ b/owner_omit.py\n"
        "@@ -1 +1,0 @@\n"
        "--- spoof_omit.py\n"
        "+++ /dev/null\n"
        # Omitted new_count -> +++ body
        "--- a/omit_new.py\n"
        "+++ b/omit_new.py\n"
        "@@ -1,0 +1 @@\n"
        "+++ added_under_omit_new\n"
        "--- a/real_tail_del.py\n"
        "+++ /dev/null\n"
    )
    parsed_b = dam.parse_unified_diff(diff_boundaries)
    assert parsed_b == {
        "padd2.py": {1, 2},
        "omit_old.py": {1, 2},
        "ctx_then_del.py": {1, 2},
        "ctx_del.py": {1},
        "incomp.py": {1, 2},
        '"qstart': {1},
        'qend"': {1},
        "owner_del.py": {1, 2},
        "owner_omit.py": {1, 2},
        "omit_new.py": {1},
    }
    p_pres, p_del = dam._parse_diff_touched_paths(diff_boundaries)
    assert p_pres == {"padd2.py", "omit_old.py", "ctx_then_del.py", "ctx_del.py", "incomp.py", '"qstart', 'qend"', "omit_new.py"}
    assert p_del == {"lead_del.py", "gone_after_empty.py", "after_incomp.py", "owner_del.py", "owner_omit.py", "real_tail_del.py"}


def test_td144b_fast_unit_checkpoint_key_lock_and_jsonl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A3/N-3: checkpoint key binds tool_sha, O_EXCL lock reclaims only stale+dead local PID, JSONL truncates corrupt tail."""
    import os
    import socket

    k1 = dam.compute_checkpoint_key("c" * 64, "t" * 64, ["m1", "m2"])
    k2 = dam.compute_checkpoint_key("c" * 64, "u" * 64, ["m1", "m2"])
    k3 = dam.compute_checkpoint_key("c" * 64, "t" * 64, ["m2", "m1"])
    assert len(k1) == 64 and k1 != k2 and k1 != k3

    cp_dir = tmp_path / "nested" / "cp"
    open_modes: list[int] = []
    flush_calls: list[str] = []
    fsync_fds: list[int] = []
    real_open = os.open
    real_fdopen = os.fdopen
    real_fsync = os.fsync

    class _FlushSpy:
        def __init__(self, inner, tag: str) -> None:
            self._inner = inner
            self._tag = tag

        def write(self, data):
            return self._inner.write(data)

        def flush(self) -> None:
            flush_calls.append(self._tag)
            self._inner.flush()

        def fileno(self) -> int:
            return self._inner.fileno()

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, exc_type, exc, tb):
            return self._inner.__exit__(exc_type, exc, tb)

    def _spy_open(path, flags, mode=0o777):
        if str(path).endswith(".lock"):
            open_modes.append(mode)
        return real_open(path, flags, mode)

    def _spy_fdopen(fd, *a, **kw):
        return _FlushSpy(real_fdopen(fd, *a, **kw), "lock")

    def _spy_fsync(fd):
        fsync_fds.append(fd)
        return real_fsync(fd)

    with monkeypatch.context() as mp:
        mp.setattr(os, "open", _spy_open)
        mp.setattr(os, "fdopen", _spy_fdopen)
        mp.setattr(os, "fsync", _spy_fsync)
        lock_path = dam.acquire_checkpoint_lock(cp_dir, k1)
    assert lock_path.exists() and open_modes == [0o644] and flush_calls == ["lock"] and len(fsync_fds) == 1
    lock_doc = json.loads(lock_path.read_text(encoding="utf-8"))
    assert lock_doc["pid"] == os.getpid() and lock_doc["host"] == socket.gethostname()
    with pytest.raises(dam.ToolError) as exc_active:
        dam.acquire_checkpoint_lock(cp_dir, k1, stale_sec=1800.0)
    assert exc_active.value.code == "CHECKPOINT_LOCKED"

    # Simulate stale started_at from dead PID on same host -> must reclaim via tombstone rename.
    lock_path.write_text(
        json.dumps({"pid": 99999999, "host": socket.gethostname(), "started_at": 1.0}),
        encoding="utf-8",
        newline="\n",
    )
    monkeypatch.setattr(dam, "_is_pid_alive", lambda pid: False)
    reclaimed = dam.acquire_checkpoint_lock(cp_dir, k1, stale_sec=60.0)
    assert reclaimed == lock_path
    assert "heartbeat" not in json.loads(reclaimed.read_text(encoding="utf-8"))
    reclaimed.unlink(missing_ok=True)

    # Stale reclaim losing rename race -> must raise CHECKPOINT_LOCKED without touching winner lock
    stale_payload = json.dumps({"pid": 99999999, "host": socket.gethostname(), "started_at": 1.0})
    lock_path.write_text(stale_payload, encoding="utf-8", newline="\n")
    real_rename = os.rename
    race_renames: list[tuple[str, str]] = []

    def _race_rename(src: str, dst: str) -> None:
        if Path(src) == lock_path and ".tomb-" in dst:
            race_renames.append((src, dst))
            lock_path.write_text(
                json.dumps({"pid": 8888, "host": socket.gethostname(), "started_at": 9999999999.0}),
                encoding="utf-8",
                newline="\n",
            )
        real_rename(src, dst)

    with monkeypatch.context() as mp:
        mp.setattr(os, "rename", _race_rename)
        with pytest.raises(dam.ToolError) as exc_race:
            dam.acquire_checkpoint_lock(cp_dir, k1, stale_sec=60.0)
        assert exc_race.value.code == "CHECKPOINT_LOCKED" and "checkpoint lock changed during reclaim:" in str(exc_race.value)
        assert len(race_renames) == 1 and list(cp_dir.glob("*.tomb-*")) == []
    lock_path.unlink(missing_ok=True)

    # Active PID even with old started_at -> must fail-closed; unreadable lock -> fail-closed.
    lock_path.write_text(
        json.dumps({"pid": 4242, "host": socket.gethostname(), "started_at": 1.0}),
        encoding="utf-8",
        newline="\n",
    )
    monkeypatch.setattr(dam, "_is_pid_alive", lambda pid: True)
    with pytest.raises(dam.ToolError):
        dam.acquire_checkpoint_lock(cp_dir, k1, stale_sec=60.0)
    lock_path.write_text("{corrupt", encoding="utf-8", newline="\n")
    with pytest.raises(dam.ToolError):
        dam.acquire_checkpoint_lock(cp_dir, k1, stale_sec=60.0)
    lock_path.unlink(missing_ok=True)

    # Checkpoint meta/jsonl load & validation branches
    expected = {"m1": ("orig1", "mut1"), "m2": ("orig2", "mut2")}
    jsonl_p = cp_dir / f"{k1}.jsonl"
    meta_p = cp_dir / f"{k1}.meta.json"

    # Missing meta while stale jsonl exists -> must truncate jsonl to b"" and recreate meta
    jsonl_p.write_bytes(b"stale\n")
    assert dam.load_checkpoint_records(cp_dir, k1, "t" * 64, expected) == {}
    assert jsonl_p.read_bytes() == b"" and meta_p.is_file()

    # Missing jsonl while valid meta exists -> must recreate empty jsonl
    jsonl_p.unlink()
    assert dam.load_checkpoint_records(cp_dir, k1, "t" * 64, expected) == {}
    assert jsonl_p.read_bytes() == b""

    # Missing jsonl AND missing meta on fresh dir -> must recreate empty jsonl AND meta_p
    meta_p.unlink()
    jsonl_p.unlink()
    assert dam.load_checkpoint_records(cp_dir, k1, "t" * 64, expected) == {}
    assert jsonl_p.read_bytes() == b"" and meta_p.is_file()

    # Corrupt meta -> resets
    meta_p.write_bytes(b"{bad")
    jsonl_p.write_bytes(b"stale\n")
    assert dam.load_checkpoint_records(cp_dir, k1, "t" * 64, expected) == {}
    assert jsonl_p.read_bytes() == b""

    # Individual meta field mismatches each reset jsonl & rewrite meta
    for bad_field, bad_val in (
        ("schema_version", 999),
        ("checkpoint_key", "other"),
        ("tool_sha256", "u" * 64),
        ("mutant_ids_sha256", "0" * 64),
    ):
        dam._write_checkpoint_meta(cp_dir, k1, "t" * 64, ["m1", "m2"])
        meta_obj = json.loads(meta_p.read_text(encoding="utf-8"))
        meta_obj[bad_field] = bad_val
        meta_p.write_text(json.dumps(meta_obj), encoding="utf-8", newline="\n")
        jsonl_p.write_bytes(b"stale\n")
        assert dam.load_checkpoint_records(cp_dir, k1, "t" * 64, expected) == {}
        assert jsonl_p.read_bytes() == b""
        assert json.loads(meta_p.read_text(encoding="utf-8"))[bad_field] != bad_val

    # Append record + flush + fsync verification
    import builtins
    real_builtin_open = builtins.open
    flush_calls.clear()
    fsync_fds.clear()

    def _spy_builtin_open(file, mode="r", *a, **kw):
        f = real_builtin_open(file, mode, *a, **kw)
        if str(file).endswith(".jsonl") and mode == "ab":
            return _FlushSpy(f, "jsonl")
        return f

    with monkeypatch.context() as mp:
        mp.setattr(builtins, "open", _spy_builtin_open)
        mp.setattr(os, "fsync", _spy_fsync)
        dam.append_checkpoint_record(
            cp_dir, k1, mutant_id="m1", original_sha256="orig1", mutated_sha256="mut1",
            record={"id": "m1", "status": "CAUGHT", "file": "a.py", "line": 1},
        )
    assert flush_calls == ["jsonl"] and len(fsync_fds) == 1
    valid_line = jsonl_p.read_bytes()

    # Valid non-truncated load must NOT rewrite jsonl_path
    wb_calls: list[Path] = []
    real_write_bytes = Path.write_bytes

    def _spy_write_bytes(self: Path, data: bytes) -> int:
        wb_calls.append(self)
        return real_write_bytes(self, data)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "write_bytes", _spy_write_bytes)
        loaded_clean = dam.load_checkpoint_records(cp_dir, k1, "t" * 64, expected)
    assert list(loaded_clean.keys()) == ["m1"] and wb_calls == []

    # Blank line skipped + valid preserved + corrupt tail truncated with trailing \n
    jsonl_p.write_bytes(b"\n" + valid_line + b'{"mutant_id": "m2", "truncated')
    loaded = dam.load_checkpoint_records(cp_dir, k1, "t" * 64, expected)
    assert list(loaded.keys()) == ["m1"] and loaded["m1"]["status"] == "CAUGHT"
    assert jsonl_p.read_bytes() == valid_line

    # First line invalid -> empty valid dict & jsonl truncated to b""
    def _signed_line(obj: dict) -> bytes:
        cp = dict(obj)
        h = dam._sha256_bytes(json.dumps(cp, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        cp["record_sha256"] = h
        return (json.dumps(cp, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")

    bad_entries = [
        b"[1, 2]\n",
        b'{"mutant_id":"m1","original_sha256":"orig1","mutated_sha256":"mut1","record":{"status":"CAUGHT"},"record_sha256":"bad"}\n',
        _signed_line({"mutant_id": [1, 2], "original_sha256": "orig1", "mutated_sha256": "mut1", "record": {"status": "CAUGHT"}}),
        _signed_line({"mutant_id": "unknown", "original_sha256": "orig1", "mutated_sha256": "mut1", "record": {"status": "CAUGHT"}}),
        _signed_line({"mutant_id": "m1", "original_sha256": "wrong", "mutated_sha256": "mut1", "record": {"status": "CAUGHT"}}),
        _signed_line({"mutant_id": "m1", "original_sha256": "orig1", "mutated_sha256": "wrong", "record": {"status": "CAUGHT"}}),
        _signed_line({"mutant_id": "m1", "original_sha256": "orig1", "mutated_sha256": "mut1", "record": "not-dict"}),
        _signed_line({"mutant_id": "m1", "original_sha256": "orig1", "mutated_sha256": "mut1", "record": {"status": "ERROR"}}),
    ]
    for bad_ln in bad_entries:
        jsonl_p.write_bytes(bad_ln)
        assert dam.load_checkpoint_records(cp_dir, k1, "t" * 64, expected) == {}
        assert jsonl_p.read_bytes() == b""


def test_td144b_fast_unit_checkpoint_lock_reclaim_race_and_remote_host_nb3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NB-3: Tombstone rename ensures at most one reclaimer wins an interleaved race; remote host emits manual message."""
    import os
    import socket

    cp_dir = tmp_path / "cp_race"
    cp_dir.mkdir()
    ck = "d" * 64
    lock_path = cp_dir / f"{ck}.lock"
    lock_path.write_text(
        json.dumps({"pid": 777777, "host": socket.gethostname(), "started_at": 1.0}),
        encoding="utf-8",
        newline="\n",
    )
    monkeypatch.setattr(dam, "_is_pid_alive", lambda pid: False)

    real_rename = os.rename
    reclaimers_log: list[str] = []
    competitor_ran = False

    # Case (a1): Competitor wins tombstone rename while loser is about to rename -> loser hits FileNotFoundError, only winner gets lock.
    def _racer_rename_fnf(src: str, dst: str) -> None:
        nonlocal competitor_ran
        if not competitor_ran and Path(src) == lock_path and ".tomb-" in dst:
            competitor_ran = True
            tomb_winner = cp_dir / f"{ck}.lock.tomb-winner"
            real_rename(src, str(tomb_winner))
            tomb_winner.unlink(missing_ok=True)
            winner_p = dam.acquire_checkpoint_lock(cp_dir, ck, stale_sec=60.0)
            reclaimers_log.append(f"WINNER:{winner_p.name}")
            raise FileNotFoundError(src)
        real_rename(src, dst)

    with monkeypatch.context() as mp:
        mp.setattr(os, "rename", _racer_rename_fnf)
        with pytest.raises(dam.ToolError) as e_loser:
            dam.acquire_checkpoint_lock(cp_dir, ck, stale_sec=60.0)
        assert e_loser.value.code == "CHECKPOINT_LOCKED"
    assert reclaimers_log == [f"WINNER:{ck}.lock"]
    assert lock_path.is_file() and json.loads(lock_path.read_text(encoding="utf-8"))["pid"] == os.getpid()
    assert list(cp_dir.glob("*.tomb-*")) == []

    # Case (a2): Tombstone read-back mismatch (file swapped before rename completed) -> fail-closed & restore newer lock via os.link
    lock_path.write_text(
        json.dumps({"pid": 777778, "host": socket.gethostname(), "started_at": 1.0}),
        encoding="utf-8",
        newline="\n",
    )
    swapped = False

    def _racer_swap(src: str, dst: str) -> None:
        nonlocal swapped
        if not swapped and Path(src) == lock_path and ".tomb-" in dst:
            swapped = True
            Path(src).write_text(
                json.dumps({"pid": 777779, "host": socket.gethostname(), "started_at": 1.0}),
                encoding="utf-8",
                newline="\n",
            )
        real_rename(src, dst)

    with monkeypatch.context() as mp:
        mp.setattr(os, "rename", _racer_swap)
        with pytest.raises(dam.ToolError) as e_swap:
            dam.acquire_checkpoint_lock(cp_dir, ck, stale_sec=60.0)
        assert e_swap.value.code == "CHECKPOINT_LOCKED"
    assert lock_path.is_file() and json.loads(lock_path.read_text(encoding="utf-8"))["pid"] == 777779
    assert list(cp_dir.glob("*.tomb-*")) == []

    # (b) Remote host lock must never reclaim and error must explain manual removal path + condition
    remote_lock = cp_dir / "remote_ck.lock"
    remote_lock.write_text(
        json.dumps({"pid": 123, "host": "docker-container-node9", "started_at": 1.0}),
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(dam.ToolError) as e_rem:
        dam.acquire_checkpoint_lock(cp_dir, "remote_ck", stale_sec=60.0)
    assert e_rem.value.code == "CHECKPOINT_LOCKED"
    msg = str(e_rem.value)
    assert "remote host" in msg and str(remote_lock) in msg and "started_at=1.0" in msg and "remove lock manually" in msg

    # Case (a3): Attempt #2 retry hits FileExistsError (competitor created lock between tombstone rename and retry O_EXCL) -> must fail closed after 2 opens
    lock_path.write_text(
        json.dumps({"pid": 777776, "host": socket.gethostname(), "started_at": 1.0}),
        encoding="utf-8",
        newline="\n",
    )
    real_open = os.open
    open_calls = 0

    def _retry_collide_open(path, flags, mode=0o777):
        nonlocal open_calls
        if Path(path) == lock_path:
            open_calls += 1
            if open_calls == 2:
                lock_path.write_text(
                    json.dumps({"pid": 6666, "host": socket.gethostname(), "started_at": 1.0}),
                    encoding="utf-8",
                    newline="\n",
                )
        return real_open(path, flags, mode)

    with monkeypatch.context() as mp:
        mp.setattr(os, "open", _retry_collide_open)
        with pytest.raises(dam.ToolError) as e_retry:
            dam.acquire_checkpoint_lock(cp_dir, ck, stale_sec=60.0)
        assert e_retry.value.code == "CHECKPOINT_LOCKED" and "checkpoint lock active:" in str(e_retry.value)
    assert open_calls == 2


def test_td144a_fast_unit_workers_discover_and_cache_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kill every branch of resolve_workers, discover_changed_qualnames, and validate_cache_dir in milliseconds."""
    assert dam.resolve_workers(None) == 1
    for i in range(1, 9):
        assert dam.resolve_workers(i) == i
        assert dam.resolve_workers(str(i)) == i
    assert dam.resolve_workers(" 4 ") == 4
    for cpus, want in ((None, 1), (0, 1), (1, 1), (2, 1), (3, 1), (4, 2), (5, 2), (6, 3), (8, 4), (10, 4), (12, 4)):
        monkeypatch.setattr(dam.os, "cpu_count", lambda c=cpus: c)
        assert dam.resolve_workers("auto") == want
        assert dam.resolve_workers("AUTO") == want
    for bad in (True, False, "", "   ", "0", "-1", "9", 0, 9, "xyz", 1.5):
        with pytest.raises(dam.ToolError) as ei:
            dam.resolve_workers(bad)  # type: ignore[arg-type]
        assert ei.value.code == "INVALID_ARGS"

    # discover_changed_qualnames exact order and counts
    assert dam.discover_changed_qualnames([]) == ([], {})
    m1 = dam.MutantCandidate("M-1", "a::fn1::OP#1", "a.py", "fn1", 1, 1, 0, "OP", "1", "2", 0, 1, b"2")
    m2 = dam.MutantCandidate("M-2", "a::fn1::OP#2", "a.py", "fn1", 2, 2, 0, "OP", "1", "2", 0, 1, b"2")
    m3 = dam.MutantCandidate("M-3", "b::fn0::OP#1", "b.py", "fn0", 1, 1, 0, "OP", "1", "2", 0, 1, b"2")
    qns, cnts = dam.discover_changed_qualnames([m1, m2, m3])
    assert qns == ["fn0", "fn1"]
    assert cnts == {"fn0": 1, "fn1": 2}

    # validate_cache_dir: repo itself, inside repo, existing file, and valid outside path
    repo_dir = tmp_path / "repo_vcd"
    repo_dir.mkdir()
    for bad_cd in (repo_dir, repo_dir / "sub"):
        with pytest.raises(dam.ToolError) as ei:
            dam.validate_cache_dir(bad_cd, repo_dir)
        assert ei.value.code == "INVALID_ARGS"
    file_cd = tmp_path / "not_a_dir.txt"
    file_cd.write_bytes(b"hi")
    with pytest.raises(dam.ToolError) as ei:
        dam.validate_cache_dir(file_cd, repo_dir)
    assert ei.value.code == "INVALID_ARGS"
    valid_cd = tmp_path / "valid_cache"
    assert dam.validate_cache_dir(valid_cd, repo_dir) == valid_cd.resolve()


def test_td144a_fast_unit_load_survived_from_file_all_branches(tmp_path: Path) -> None:
    """Exhaustively exercise every S5 fail-closed branch in load_survived_from_file without subprocesses."""
    tsha = "a" * 64
    base_doc = {
        "schema_version": dam.SCHEMA_VERSION,
        "tool": dam.TOOL_NAME,
        "mode": "run",
        "tool_sha256": tsha,
        "scope": {
            "kind": "git_diff",
            "base_oid": "b" * 40,
            "changed_files": ["scripts/a.py", "scripts/b.py"],
            "qualname_filter": ["fn_b", "fn_a"],
        },
        "mutants": [
            {"id": "M-1111111111", "status": "SURVIVED"},
            {"id": "M-2222222222", "status": "CAUGHT"},
        ],
    }

    def _call(raw: bytes | None, path_override: Path | None = None) -> set[str]:
        p = path_override or (tmp_path / "src.json")
        if raw is not None:
            p.write_bytes(raw)
        return dam.load_survived_from_file(
            p,
            expected_base_oid="b" * 40,
            expected_scope_kind="git_diff",
            expected_changed_files=["scripts/b.py", "scripts/a.py"],
            expected_qualname_filter=["fn_a", "fn_b"],
            expected_tool_sha=tsha,
            full_catalog_ids={"M-1111111111", "M-2222222222", "M-3333333333"},
        )

    assert _call(json.dumps(base_doc).encode("utf-8")) == {"M-1111111111"}

    # Missing file & corrupt JSON
    with pytest.raises(dam.ToolError) as ei:
        _call(None, tmp_path / "missing.json")
    assert ei.value.code == "SURVIVED_SOURCE_INVALID"
    with pytest.raises(dam.ToolError) as ei:
        _call(b"{bad")
    assert ei.value.code == "SURVIVED_SOURCE_INVALID"

    import copy as _copy
    bad_mutations: list[object] = [
        [],
        {**base_doc, "schema_version": 999},
        {**base_doc, "tool": "other"},
        {**base_doc, "mode": "list"},
        {**base_doc, "tool_sha256": "f" * 64},
        {**base_doc, "scope": "not-dict"},
        {**base_doc, "scope": {**base_doc["scope"], "kind": "patch"}},  # type: ignore[dict-item]
        {**base_doc, "scope": {**base_doc["scope"], "base_oid": "c" * 40}},  # type: ignore[dict-item]
        {**base_doc, "scope": {**base_doc["scope"], "changed_files": "not-list"}},  # type: ignore[dict-item]
        {**base_doc, "scope": {**base_doc["scope"], "changed_files": {"scripts/a.py": 1, "scripts/b.py": 2}}},  # type: ignore[dict-item]
        {**base_doc, "scope": {**base_doc["scope"], "changed_files": ["scripts/only.py"]}},  # type: ignore[dict-item]
        {**base_doc, "scope": {**base_doc["scope"], "qualname_filter": "not-list"}},  # type: ignore[dict-item]
        {**base_doc, "scope": {**base_doc["scope"], "qualname_filter": {"fn_a": 1, "fn_b": 2}}},  # type: ignore[dict-item]
        {**base_doc, "scope": {**base_doc["scope"], "qualname_filter": ["other_fn"]}},  # type: ignore[dict-item]
        {**base_doc, "mutants": "not-list"},
        {**base_doc, "mutants": {}},
        {**base_doc, "mutants": ["not-dict"]},
        {**base_doc, "mutants": [{"id": 123, "status": "SURVIVED"}]},
        {**base_doc, "mutants": [{"id": ["M-1"], "status": "SURVIVED"}]},
        {**base_doc, "mutants": [{"id": "M-1111111111", "status": 99}]},
        {**base_doc, "mutants": [{"id": "M-deadbeef00", "status": "SURVIVED"}]},
    ]
    for bad_obj in bad_mutations:
        with pytest.raises(dam.ToolError) as ei:
            _call(_copy.deepcopy(bad_obj) if isinstance(bad_obj, bytes) else json.dumps(bad_obj).encode("utf-8"))  # type: ignore[arg-type]
        assert ei.value.code == "SURVIVED_SOURCE_INVALID"


def test_td144a_fast_unit_cache_key_store_load_and_build_report(tmp_path: Path) -> None:
    """Exercise every branch of compute_cache_key, _store_cache, _try_load_cache, and _build_report."""
    kw = dict(
        base_oid="a" * 40,
        scope_kind="patch",
        author_bytes={"scripts/m.py": b"x = 1\r\n"},
        related_files_sha={"scripts/tests/test_m.py": "1" * 64},
        qualnames=["fn"],
        test_map_bytes=b'{"schema_version":1,"map":{}}\r\n',
        accept_bytes=b'{"schema_version":1,"accepted":[]}\r\n',
        cmd_template=[sys.executable, "-m", "pytest"],
        max_mutants=120,
        per_mutant_timeout=60.0,
        include_globs=["*.py"],
        exclude_globs=["tests/*"],
        tool_sha="2" * 64,
        caller_tool_sha="3" * 64,
        lockfiles_sha={"uv.lock": "4" * 64},
        installed_pkgs_sha="5" * 64,
        encoding_env={"PYTHONUTF8": "1"},
    )
    k0 = dam.compute_cache_key(**kw)  # type: ignore[arg-type]
    # CRLF normalization & sys.executable -> {python} invariance
    kw_lf = {
        **kw,
        "author_bytes": {"scripts/m.py": b"x = 1\n"},
        "test_map_bytes": b'{"schema_version":1,"map":{}}\n',
        "accept_bytes": b'{"schema_version":1,"accepted":[]}\n',
        "cmd_template": ["{python}", "-m", "pytest"],
    }
    assert dam.compute_cache_key(**kw_lf) == k0  # type: ignore[arg-type]
    # Non-sys.executable token stays distinct; empty test_map/accept differs from non-empty
    assert dam.compute_cache_key(**{**kw, "cmd_template": ["python3", "-m", "pytest"]}) != k0  # type: ignore[arg-type]
    assert dam.compute_cache_key(**{**kw, "test_map_bytes": b""}) != k0  # type: ignore[arg-type]
    assert dam.compute_cache_key(**{**kw, "accept_bytes": b""}) != k0  # type: ignore[arg-type]
    assert dam.compute_cache_key(**{**kw, "test_map_bytes": b"x"}) != dam.compute_cache_key(**{**kw, "test_map_bytes": b"y"})  # type: ignore[arg-type]
    assert dam.compute_cache_key(**{**kw, "accept_bytes": b"x"}) != dam.compute_cache_key(**{**kw, "accept_bytes": b"y"})  # type: ignore[arg-type]
    assert dam.compute_cache_key(**{**kw, "caller_tool_sha": ""}) != k0  # type: ignore[arg-type]
    # #7: Timeout policy bound into cache key; runtime elapsed NOT in key signature
    assert dam.compute_cache_key(**{**kw, "timeout_mode": "fixed"}) != k0  # type: ignore[arg-type]
    assert dam.compute_cache_key(**{**kw, "timeout_factor": 2.0}) != k0  # type: ignore[arg-type]
    assert dam.compute_cache_key(**{**kw, "timeout_constant": 30.0}) != k0  # type: ignore[arg-type]

    # _build_report checks
    rep = dam._build_report(
        tool_sha="2" * 64,
        mode="run",
        scope={"kind": "files"},
        baseline={"executed": True, "rc": 0, "elapsed_sec": 0.1, "timed_out": False, "cmd": ["x"]},
        mutants_records=[
            {"id": "M-1", "status": "CAUGHT"},
            {"id": "M-2", "status": "CAUGHT_TIMEOUT"},
            {"id": "M-3", "status": "SURVIVED"},
            {"id": "M-4", "status": "ACCEPTED"},
        ],
        skipped_nodes=2,
        invalid_count=0,
        stale_accepted=[],
        unnecessary_accepted=["M-5"],
        out_of_scope_accepted=["M-6"],
        exit_code=1,
        verdict="FAIL",
        reason="MUTANTS_SURVIVED",
        full_run=False,
        workers=4,
    )
    assert rep["full_run"] is False and rep["summary"]["full_run"] is False
    assert rep["workers"] == 4 and rep["cache"] == {"enabled": False, "hit": False, "cache_key": None, "source_report_sha256": None}
    assert rep["summary"]["caught"] == 1 and rep["summary"]["caught_timeout"] == 1
    assert rep["summary"]["survived"] == 1 and rep["summary"]["accepted"] == 1
    assert rep["summary"]["out_of_scope_accepted_count"] == 1 and rep["out_of_scope_accepted"] == ["M-6"]

    # _store_cache & _try_load_cache roundtrip & fail-closed rejection branches (C2: strict rejects caught_timeout > 0)
    cdir = tmp_path / "nested_p" / "cache_u"
    assert dam._try_load_cache(cdir, k0) is None
    rep_ok = {**rep, "full_run": True, "summary": {**rep["summary"], "full_run": True, "exit_code": 1}}
    sha_s = dam._store_cache(cdir, k0, rep_ok)
    sha_s2 = dam._store_cache(cdir, k0, rep_ok)
    assert sha_s == sha_s2
    cpath = cdir / f"{k0}.json"
    assert "cache" not in json.loads(cpath.read_bytes())["report"]
    # Strict mode (allow_timeout_dev=False) rejects cached report with caught_timeout=1 / verdict != PASS
    assert dam._try_load_cache(cdir, k0) is None
    loaded = dam._try_load_cache(cdir, k0, allow_timeout_dev=True)
    assert loaded is not None and loaded[0] == 1 and loaded[2] == sha_s
    assert loaded[1]["cache"] == {"enabled": True, "hit": True, "cache_key": k0, "source_report_sha256": sha_s}
    # Strict mode matrix: (ct=0, PASS) loads, (ct omitted, PASS) loads, (ct=1, PASS) & (ct=0, FAIL) reject
    for lbl, s_patch, want_hit in (
        ("pass_0", {"caught_timeout": 0, "verdict": "PASS"}, True),
        ("pass_omit", {"verdict": "PASS"}, True),
        ("pass_ct1", {"caught_timeout": 1, "verdict": "PASS"}, False),
        ("fail_ct0", {"caught_timeout": 0, "verdict": "FAIL"}, False),
    ):
        sm_c = {k: v for k, v in rep_ok["summary"].items() if k != "caught_timeout"}
        sm_c.update(s_patch)
        r_c = {**rep_ok, "summary": sm_c}
        dam._store_cache(cdir, f"k_{lbl}", r_c)
        assert (dam._try_load_cache(cdir, f"k_{lbl}") is not None) is want_hit, lbl

    orig_raw = cpath.read_bytes()
    orig_env = json.loads(orig_raw)
    cpath.write_bytes(b"{bad")
    assert dam._try_load_cache(cdir, k0) is None
    for bad_env in (
        [],
        {**orig_env, "schema_version": 999},
        {**orig_env, "cache_key": "0" * 64},
        {**orig_env, "source_report_sha256": 123},
        {**orig_env, "source_report_sha256": dam._report_digest("not-dict"), "report": "not-dict"},
        {**orig_env, "source_report_sha256": "f" * 64},
        {**orig_env, "report": {**rep_ok, "full_run": False}},
        {**orig_env, "report": {**rep_ok, "summary": "bad"}},
        {**orig_env, "report": {**rep_ok, "summary": {**rep_ok["summary"], "exit_code": 2}}},
    ):
        if isinstance(bad_env, dict) and isinstance(bad_env.get("report"), dict) and bad_env.get("source_report_sha256") not in ("f" * 64, 123):
            bad_env["source_report_sha256"] = dam._report_digest(bad_env["report"])
        cpath.write_bytes(json.dumps(bad_env).encode("utf-8"))
        assert dam._try_load_cache(cdir, k0) is None


def test_td144a_fast_unit_execute_pool_cache_and_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fast in-memory verification of execute_mutation_run pool, cache, M2 retry errors, and precedence."""
    repo = tmp_path / "repo_exec_u"
    src_b = b"def mfn(x: int) -> int:\n    if x == 0:\n        return 99\n    return x + 1\n"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts/mfn.py").write_bytes(src_b)

    # 1. Mutual exclusions & invalid caller_tool_sha256
    surv_p = tmp_path / "surv_stub.json"
    with pytest.raises(dam.ToolError) as ei:
        dam.execute_mutation_run(repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"], caller_tool_sha256="bad", list_only=True)
    assert ei.value.code == "INVALID_ARGS"
    with pytest.raises(dam.ToolError) as ei:
        dam.execute_mutation_run(repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"], only_survived_from=surv_p, list_only=True)
    assert ei.value.code == "INVALID_ARGS"
    with pytest.raises(dam.ToolError) as ei:
        dam.execute_mutation_run(repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"], only_survived_from=surv_p, cache_dir=tmp_path / "cd", test_cmd="d")
    assert ei.value.code == "INVALID_ARGS"

    # 2. --only-survived-from empty survived -> PASS_NO_MUTANTS with full_run=False & exact default cache block
    rc_list, rep_list = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
        include_globs=["scripts/mfn.py"], exclude_globs=["scripts/unused.py"], list_only=True,
    )
    assert rc_list == 0 and rep_list["mode"] == "list" and rep_list["summary"]["reason"] == "LIST_OK" and rep_list["summary"]["exit_code"] == 0
    assert rep_list["baseline"] == {"executed": False, "rc": None, "elapsed_sec": 0.0, "timed_out": False, "cmd": []}
    assert rep_list["cache"] == {"enabled": False, "hit": False, "cache_key": None, "source_report_sha256": None}
    assert rep_list["scope"]["include_glob"] == ["scripts/mfn.py"]
    assert rep_list["workers"] == 1 and rep_list["summary"]["invalid"] == 0

    # Excluded globs -> NO_MUTANTS (0 mutants); skipped_nodes accumulation + qualname unmatched / cap exceeded / syntax invalid / stale accept
    rc_exc, rep_exc = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
        exclude_globs=["scripts/mfn.py"], test_cmd="dummy",
    )
    assert rc_exc == 0 and rep_exc["summary"]["reason"] == "NO_MUTANTS"

    rc_qu, rep_qu = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
        qualnames=["no_such_fn"], test_cmd="dummy",
    )
    assert rc_qu == 2 and rep_qu["summary"]["reason"] == "QUALNAME_UNMATCHED" and rep_qu["summary"]["exit_code"] == 2

    rc_cap, rep_cap = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
        max_mutants=1, test_cmd="dummy",
    )
    assert rc_cap == 2 and rep_cap["summary"]["reason"] == "MUTANT_CAP_EXCEEDED" and rep_cap["summary"]["exit_code"] == 2

    with monkeypatch.context() as mp:
        mp.setattr(dam, "collect_mutants_for_file", lambda rel, b, fl: (
            [dam.MutantCandidate("M-1", f"{rel}::mfn::OP#1", rel, "mfn", 1, 1, 0, "OP", "a", "b", 0, 1, b"x")],
            3, 1,
        ))
        rc_inv, rep_inv = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"], test_cmd="dummy",
        )
        assert rc_inv == 2 and rep_inv["summary"]["reason"] == "MUTANT_SYNTAX_INVALID"
        assert rep_inv["summary"]["skipped_nodes"] == 3 and rep_inv["summary"]["invalid"] == 1 and rep_inv["summary"]["exit_code"] == 2

    stale_acc = tmp_path / "stale_acc.json"
    stale_acc.write_bytes(json.dumps({
        "schema_version": 1,
        "accepted": [{"id": "M-deadbeef00", "reason": "r", "batch": "b"}],
    }).encode("utf-8"))
    rc_st, rep_st = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
        accept_path=stale_acc, test_cmd="dummy",
    )
    assert rc_st == 2 and rep_st["summary"]["reason"] == "ACCEPT_STALE_ENTRIES" and rep_st["summary"]["exit_code"] == 2 and rep_st["stale_accepted"] == ["M-deadbeef00"]

    zero_surv = {
        "schema_version": dam.SCHEMA_VERSION,
        "tool": dam.TOOL_NAME,
        "mode": "run",
        "tool_sha256": rep_list["tool_sha256"],
        "scope": rep_list["scope"],
        "mutants": [{"id": m["id"], "status": "CAUGHT"} for m in rep_list["mutants"]],
    }
    surv_p.write_bytes(json.dumps(zero_surv).encode("utf-8"))
    rc_ns, rep_ns = dam.execute_mutation_run(repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"], only_survived_from=surv_p, test_cmd="dummy")
    assert rc_ns == 0 and rep_ns["summary"]["reason"] == "NO_MUTANTS" and rep_ns["full_run"] is False
    assert rep_ns["cache"] == {"enabled": False, "hit": False, "cache_key": None, "source_report_sha256": None}

    # 3. Pool with cache store + warm hit + test_map/accept invalidation + sequential vs pool dispatch
    (repo / "scripts/tests").mkdir(exist_ok=True)
    (repo / "scripts/tests/test_mfn_u.py").write_bytes(b"def test_ok(): assert True\n")
    tmap_u = tmp_path / "tmap_u.json"
    tmap_u.write_bytes(json.dumps({"schema_version": 1, "map": {"scripts/mfn.py": ["scripts/tests/test_mfn_u.py"]}}).encode("utf-8"))
    all_ids = [m["id"] for m in rep_list["mutants"]]
    acc_u = tmp_path / "acc_u.json"
    acc_u.write_bytes(json.dumps({"schema_version": 1, "accepted": [{"id": all_ids[0], "reason": "r1", "batch": "B1"}]}).encode("utf-8"))

    one_b = b"def o(x: int) -> int:\n    return 1\n"
    seen_rb_cmds: list[list[str]] = []
    seen_rb_temps: list[str] = []
    def _fake_iso(repo_arg, wp_arg, **kw) -> Path:
        d = Path(dam.tempfile.mkdtemp(prefix="fiso-", dir=str(wp_arg)))
        (d / "scripts/tests").mkdir(parents=True, exist_ok=True)
        (d / "scripts/mfn.py").write_bytes(src_b)
        (d / "scripts/one.py").write_bytes(one_b)
        return d

    monkeypatch.setattr(dam, "prepare_isolated_copy", _fake_iso)
    monkeypatch.setattr(dam.bounded_process, "run_bounded", lambda cmd, cwd, to, env=None, merge_stderr=False, **_kw: (
        seen_rb_cmds.append(list(cmd)) or seen_rb_temps.append((env or {}).get("TEMP", "")) or (
            dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
            if (Path(cwd) / "scripts/mfn.py").read_bytes() == src_b
            else dam.bounded_process.BoundedResult(1, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        )
    ))
    cd = tmp_path / "ext_c_exec"
    rc_w2, rep_w2 = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
        test_cmd="{python} -m pytest -q", test_map_path=tmap_u, accept_path=acc_u,
        workers=2, cache_dir=cd, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.1),
    )
    assert rc_w2 == 0 and rep_w2["workers"] == 2 and rep_w2["baseline"]["executed"] is True and rep_w2["baseline"]["timed_out"] is False
    assert rep_w2["cache"]["enabled"] is True and rep_w2["cache"]["hit"] is False
    assert isinstance(rep_w2["cache"]["cache_key"], str) and isinstance(rep_w2["cache"]["source_report_sha256"], str)
    assert rep_w2["unnecessary_accepted"] == [all_ids[0]]
    assert all(m["retried_single_threaded"] is False for m in rep_w2["mutants"])
    assert any("--basetemp" in c for c in seen_rb_cmds)
    assert any(Path(t).name == "tmp_w0" for t in seen_rb_temps) and any(Path(t).name == "tmp_w1" for t in seen_rb_temps)
    # Warm hit returns cached without invoking prepare_isolated_copy
    with monkeypatch.context() as mp:
        mp.setattr(dam, "prepare_isolated_copy", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("hit should skip clone")))
        rc_hit, rep_hit = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
            test_cmd="{python} -m pytest -q", test_map_path=tmap_u, accept_path=acc_u,
            workers=2, cache_dir=cd, work_parent=tmp_path,
        )
        assert rc_hit == 0 and rep_hit["cache"]["hit"] is True

    # Test single-mutant sequential dispatch even with workers=2 (len(selected_mutants) == 1 -> sequential hhai-mutate-tmp-* + bt)
    one_p = repo / "scripts/one.py"
    one_p.write_bytes(one_b)
    seen_rb_cmds.clear()
    seen_rb_temps.clear()
    monkeypatch.setattr(dam.bounded_process, "run_bounded", lambda cmd, cwd, to, env=None, merge_stderr=False, **_kw: (
        (_ for _ in ()).throw(AssertionError("merge_stderr must be True")) if not merge_stderr else (
            seen_rb_cmds.append(list(cmd)) or seen_rb_temps.append((env or {}).get("TEMP", "")) or (
                dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
                if (Path(cwd) / "scripts/one.py").read_bytes() == one_b
                else dam.bounded_process.BoundedResult(1, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
            )
        )
    ))
    with monkeypatch.context() as mp:
        mp.setattr(dam, "collect_mutants_for_file", lambda rel, b, fl: (
            [dam.MutantCandidate("M-one", f"{rel}::o::CONST_INT_DELTA#1", rel, "o", 2, 2, 11, "CONST_INT_DELTA", "1", "2", len(b) - 2, len(b) - 1, b"2")],
            0, 0,
        ))
        rc_1w2, rep_1w2 = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/one.py"],
            test_cmd="{python} -m pytest -q", workers=2, work_parent=tmp_path, monotonic_fn=FakeClock([10.0, 10.0, 10.5, 11.0, 11.5, 12.0], tail_step=0.1),
        )
        assert rc_1w2 == 0 and rep_1w2["mode"] == "run" and rep_1w2["summary"]["invalid"] == 0 and rep_1w2["stale_accepted"] == []
        assert rep_1w2["baseline"]["elapsed_sec"] == 0.5 and rep_1w2["mutants"][0]["elapsed_sec"] == 0.5
        assert len(seen_rb_cmds) == 2 and len(seen_rb_temps) == 2
        assert all(Path(t).name.startswith("hhai-mutate-tmp-") for t in seen_rb_temps)
        assert all("--basetemp" in c and Path(c[c.index("--basetemp") + 1]) == Path(t) / "bt" for c, t in zip(seen_rb_cmds, seen_rb_temps))

    # Sequential worker=1: baseline failure modes + SURVIVED + pool SURVIVED + pool RESTORE_FAILED beats TOTAL_TIMEOUT
    monkeypatch.setattr(dam.bounded_process, "run_bounded", lambda *a, **kw: dam.bounded_process.BoundedResult(None, True, None, b"", b"", dam.bounded_process.KILL_TREE_SIGNALLED))
    rc_b1t, rep_b1t = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
        test_cmd="dummy", workers=1, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.1),
    )
    assert rc_b1t == 2 and rep_b1t["summary"]["reason"] == "BASELINE_FAILED" and rep_b1t["baseline"]["timed_out"] is True

    monkeypatch.setattr(dam.bounded_process, "run_bounded", lambda cmd, cwd, to, env=None, merge_stderr=False, **_kw: dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED))
    rc_s2, rep_s2 = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
        test_cmd="dummy", workers=2, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.1),
    )
    assert rc_s2 == 1 and rep_s2["summary"]["reason"] == "MUTANTS_SURVIVED" and rep_s2["summary"]["verdict"] == "FAIL"

    # Pool launch error & pool baseline launch_error & pool total_timeout
    monkeypatch.setattr(dam.bounded_process, "run_bounded", lambda *a, **kw: dam.bounded_process.BoundedResult(None, False, "bl-err", b"", b"", dam.bounded_process.KILL_NOT_NEEDED))
    rc_bl2, rep_bl2 = dam.execute_mutation_run(repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"], test_cmd="dummy", workers=2, work_parent=tmp_path)
    assert rc_bl2 == 2 and rep_bl2["summary"]["reason"] == "BASELINE_FAILED" and rep_bl2["summary"]["invalid"] == 0 and rep_bl2["summary"]["exit_code"] == 2

    def _mbytes(m):
        return src_b[: m.start_byte] + m.replacement_bytes + src_b[m.end_byte :]

    raw_three, _, _ = dam.collect_mutants_for_file("scripts/mfn.py", src_b, None)
    mb3 = [_mbytes(m) for m in raw_three[:3]]
    raw_two, mb2 = raw_three[:2], [_mbytes(m) for m in raw_three[:2]]

    # Pool partial TEST_LAUNCH_ERROR with completed first mutant (hits L2190 partial_records & workers=1 runtime check)
    def _stub_pool_le(cmd, cwd, to, env=None, merge_stderr=False, **_kw):
        cur_b = (Path(cwd) / "scripts/mfn.py").read_bytes()
        if cur_b == src_b:
            return dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        if cur_b == mb2[0]:
            return dam.bounded_process.BoundedResult(1, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        import time
        time.sleep(0.05)
        return dam.bounded_process.BoundedResult(None, False, "pool-spawn-err", b"", b"", dam.bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_pool_le)
    with monkeypatch.context() as mp:
        mp.setattr(dam, "collect_mutants_for_file", lambda rel, b, fl: (raw_two, 0, 0))
        rc_ple, rep_ple = dam.execute_mutation_run(repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"], test_cmd="dummy", workers=2, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.1))
    assert rc_ple == 2 and rep_ple["summary"]["reason"] == "TEST_LAUNCH_ERROR" and rep_ple["summary"]["invalid"] == 0 and rep_ple["summary"]["exit_code"] == 2
    assert any(r["status"] == "CAUGHT" and isinstance(r["elapsed_sec"], float) for r in rep_ple["mutants"])

    # Deterministic RESTORE_FAILED > TEST_LAUNCH_ERROR precedence (abort_errors = [TEST_LAUNCH_ERROR, RESTORE_FAILED])
    orig_sha_fn = dam._sha256_bytes
    prec_barrier = dam.threading.Barrier(2)
    bad_tid: dict[str, int | None] = {"tid": None}
    def _stub_restore_vs_le(cmd, cwd, to, env=None, merge_stderr=False, **_kw):
        cur_b = (Path(cwd) / "scripts/mfn.py").read_bytes()
        if cur_b == src_b:
            return dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        if cur_b == mb2[0]:
            prec_barrier.wait(timeout=5.0)
            return dam.bounded_process.BoundedResult(None, False, "other-err", b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        bad_tid["tid"] = dam.threading.get_ident()
        prec_barrier.wait(timeout=5.0)
        import time
        time.sleep(0.03)
        return dam.bounded_process.BoundedResult(1, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)

    with monkeypatch.context() as mp:
        mp.setattr(dam, "collect_mutants_for_file", lambda rel, b, fl: (raw_two, 0, 0))
        mp.setattr(dam.bounded_process, "run_bounded", _stub_restore_vs_le)
        mp.setattr(dam, "_sha256_bytes", lambda data: "bad-sha" if dam.threading.get_ident() == bad_tid["tid"] else orig_sha_fn(data))
        with pytest.raises(dam.ToolError, match="failed to restore") as ei_prec:
            dam.execute_mutation_run(repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"], test_cmd="dummy", workers=2, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.1))
        assert ei_prec.value.code == "RESTORE_FAILED"

    # Unexpected exception inside _run_slot propagates via fut.result() (kills L2173 STMT_CALL_DELETE)
    monkeypatch.setattr(dam.bounded_process, "run_bounded", lambda cmd, cwd, to, env=None, merge_stderr=False, **_kw: (
        dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        if (Path(cwd) / "scripts/mfn.py").read_bytes() == src_b
        else (_ for _ in ()).throw(RuntimeError("slot-boom"))
    ))
    with pytest.raises(RuntimeError, match="slot-boom"):
        dam.execute_mutation_run(repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"], test_cmd="dummy", workers=2, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.1))

    monkeypatch.setattr(dam.bounded_process, "run_bounded", lambda cmd, cwd, to, env=None, merge_stderr=False, **_kw: (
        dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
    ))
    rc_ptt, rep_ptt = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
        test_cmd="dummy", workers=2, total_timeout=0.05, work_parent=tmp_path, monotonic_fn=FakeClock([0.0, 0.01, 0.02, 5.0], tail_step=1.0),
    )
    assert rc_ptt == 2 and rep_ptt["summary"]["reason"] == "TOTAL_TIMEOUT_EXCEEDED" and any(r["status"] == "NOT_RUN" for r in rep_ptt["mutants"])

    # Retry hits TOTAL_TIMEOUT_EXCEEDED with j < idx prior caught record & exact boundary (== total_timeout NOT exceeded!)
    # Use 3 mutants: mutant 0 caught in pool, mutant 1 & 2 time out in pool -> mutant 1 succeeds in retry (retried=True), mutant 2 hits total_timeout!
    rt_lock = dam.threading.Lock()
    rt_seen: set[bytes] = set()
    def _stub_timeout_jlt(cmd, cwd, to, env=None, merge_stderr=False, **_kw):
        cur_b = (Path(cwd) / "scripts/mfn.py").read_bytes()
        if cur_b == src_b:
            return dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        if cur_b == mb3[0]:
            return dam.bounded_process.BoundedResult(1, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        with rt_lock:
            first = cur_b not in rt_seen
            rt_seen.add(cur_b)
        if first:
            return dam.bounded_process.BoundedResult(None, True, None, b"", b"", dam.bounded_process.KILL_TREE_SIGNALLED)
        return dam.bounded_process.BoundedResult(1, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_timeout_jlt)
    with monkeypatch.context() as mp:
        mp.setattr(dam, "collect_mutants_for_file", lambda rel, b, fl: (raw_three[:3], 0, 0))
        # Boundary test: retry check at exact clock() - run_start == 1.0 (total_timeout=1.0) MUST NOT abort; next retry check 1.5 > 1.0 DOES abort!
        # Shifted +10.0 so clock() - run_start != clock() + run_start!
        clk_rt = FakeClock([10.0, 10.0, 10.1, 10.1, 10.2, 10.2, 10.3, 10.3, 10.4, 10.5, 10.6, 10.7, 10.8, 10.9, 11.0, 11.0, 11.0, 11.0, 11.0, 11.12349, 11.5], tail_step=0.1)
        rc_rt, rep_rt = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
            test_cmd="dummy", workers=2, total_timeout=1.0, work_parent=tmp_path, monotonic_fn=clk_rt,
        )
        assert rc_rt == 2 and rep_rt["summary"]["reason"] == "TOTAL_TIMEOUT_EXCEEDED"
        assert rep_rt["summary"]["invalid"] == 0 and rep_rt["summary"]["exit_code"] == 2
        assert rep_rt["mutants"][0]["status"] == "CAUGHT" and rep_rt["mutants"][0]["retried_single_threaded"] is False and isinstance(rep_rt["mutants"][0]["elapsed_sec"], float)
        assert rep_rt["mutants"][1]["status"] == "CAUGHT" and rep_rt["mutants"][1]["retried_single_threaded"] is True and isinstance(rep_rt["mutants"][1]["elapsed_sec"], float)
        assert rep_rt["mutants"][2]["status"] == "NOT_RUN"

    # Deterministic M2 retry TEST_LAUNCH_ERROR with j < idx caught + test_map_path + --basetemp tmp_w0 + TEMP tmp_w0 check
    retry_seen: list[tuple[list[str], str, str]] = []
    rl2_lock = dam.threading.Lock()
    rl2_seen: set[bytes] = set()
    def _stub_retry_launch(cmd, cwd, to, env=None, merge_stderr=False, **_kw):
        assert merge_stderr is True
        cur_b = (Path(cwd) / "scripts/mfn.py").read_bytes()
        if cur_b == src_b:
            return dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        retry_seen.append((list(cmd), Path(cwd).name, Path((env or {}).get("TEMP", "")).name))
        if cur_b == mb2[0]:
            return dam.bounded_process.BoundedResult(1, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        with rl2_lock:
            first = cur_b not in rl2_seen
            rl2_seen.add(cur_b)
        if first:
            return dam.bounded_process.BoundedResult(None, True, None, b"", b"", dam.bounded_process.KILL_TREE_SIGNALLED)
        # In single-threaded retry on timed-out mutant -> spawn fail!
        return dam.bounded_process.BoundedResult(None, False, "spawn fail", b"", b"", dam.bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_retry_launch)
    with monkeypatch.context() as mp:
        mp.setattr(dam, "collect_mutants_for_file", lambda rel, b, fl: (raw_two[:2], 0, 0))
        rc_le, rep_le = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
            test_cmd="{python} -m pytest -q {tests}", test_map_path=tmap_u,
            workers=2, total_timeout=100.0, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.1),
        )
        assert rc_le == 2 and rep_le["summary"]["reason"] == "TEST_LAUNCH_ERROR" and rep_le["summary"]["invalid"] == 0 and rep_le["summary"]["exit_code"] == 2
        assert len(rep_le["mutants"]) == 1 and rep_le["mutants"][0]["status"] == "CAUGHT" and isinstance(rep_le["mutants"][0]["elapsed_sec"], float)
        # Last retry_seen ran in work_w0 with tmp_w0 TEMP & tmap_u test file & --basetemp tmp_w0/bt
        rcmd, _rcwd, rtemp = retry_seen[-1]
        assert rtemp == "tmp_w0" and "scripts/tests/test_mfn_u.py" in rcmd
        assert any(tok.endswith(str(Path("tmp_w0") / "bt")) for tok in rcmd)

    # Exact retry round(clock() - r0, 3) & selective skip (only timed_out=True is retried)
    r3_lock = dam.threading.Lock()
    r3_seen: set[bytes] = set()
    def _stub_retry_ok(cmd, cwd, to, env=None, merge_stderr=False, **_kw):
        cur_b = (Path(cwd) / "scripts/mfn.py").read_bytes()
        if cur_b == src_b:
            return dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        if cur_b == mb2[0]:
            return dam.bounded_process.BoundedResult(1, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        with r3_lock:
            first = cur_b not in r3_seen
            r3_seen.add(cur_b)
        if first:
            return dam.bounded_process.BoundedResult(None, True, None, b"", b"", dam.bounded_process.KILL_TREE_SIGNALLED)
        return dam.bounded_process.BoundedResult(1, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)

    wp_clean = tmp_path / "wp_pool_clean"
    wp_clean.mkdir()
    monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_retry_ok)
    with monkeypatch.context() as mp:
        mp.setattr(dam, "collect_mutants_for_file", lambda rel, b, fl: (raw_two[:2], 0, 0))
        # Exact retry elapsed test: every clock() advance is 0.12349 so round(..., 3) == 0.123 (vs round(..., 4) == 0.1235)
        clk_r3 = FakeClock([0.0], tail_step=0.12349)
        rc_r3, rep_r3 = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
            test_cmd="dummy", workers=2, total_timeout=100.0, work_parent=wp_clean, monotonic_fn=clk_r3,
        )
        assert rc_r3 == 0 and rep_r3["baseline"]["elapsed_sec"] == 0.123
        assert rep_r3["summary"]["exit_code"] == 0 and rep_r3["summary"]["verdict"] == "PASS" and rep_r3["summary"]["reason"] == "OK"
        assert [m["retried_single_threaded"] for m in rep_r3["mutants"]] == [False, True]
        assert rep_r3["mutants"][1]["elapsed_sec"] == 0.123
        assert list(wp_clean.iterdir()) == []

    # Parallel workers=2 mixed 1 SURVIVED + 1 CAUGHT -> exit_code=1, verdict='FAIL', reason='MUTANTS_SURVIVED', survived=1
    with monkeypatch.context() as mp:
        mp.setattr(dam, "collect_mutants_for_file", lambda rel, b, fl: (raw_two, 0, 0))
        mp.setattr(dam.bounded_process, "run_bounded", lambda cmd, cwd, to, env=None, merge_stderr=False, **_kw: (
            dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
            if (Path(cwd) / "scripts/mfn.py").read_bytes() in (src_b, mb2[0])
            else dam.bounded_process.BoundedResult(1, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        ))
        rc_s2m, rep_s2m = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
            test_cmd="dummy", workers=2, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.1),
        )
        assert rc_s2m == 1 and rep_s2m["summary"]["exit_code"] == 1 and rep_s2m["summary"]["verdict"] == "FAIL"
        assert rep_s2m["summary"]["reason"] == "MUTANTS_SURVIVED" and rep_s2m["summary"]["survived"] == 1

    # Pool baseline fail with cache enabled (kills cache_meta_default & exact FakeClock b_elapsed = 0.5)
    monkeypatch.setattr(dam.bounded_process, "run_bounded", lambda *a, **kw: (
        (_ for _ in ()).throw(AssertionError("merge_stderr must be True")) if not kw.get("merge_stderr")
        else dam.bounded_process.BoundedResult(1, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
    ))
    tmap_u2 = tmp_path / "tmap_u2.json"
    (repo / "scripts/tests/test_mfn_u2.py").write_bytes(b"def test_ok2(): assert True\n")
    tmap_u2.write_bytes(json.dumps({"schema_version": 1, "map": {"scripts/mfn.py": ["scripts/tests/test_mfn_u2.py"]}}).encode("utf-8"))
    acc_u2 = tmp_path / "acc_u2.json"
    acc_u2.write_bytes(json.dumps({"schema_version": 1, "accepted": [{"id": all_ids[1], "reason": "r2", "batch": "B2"}]}).encode("utf-8"))
    rc_bf_c, rep_bf_c = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
        test_cmd="dummy", test_map_path=tmap_u2, accept_path=acc_u2,
        workers=2, cache_dir=cd, work_parent=tmp_path, monotonic_fn=FakeClock([10.0, 10.0, 10.5], tail_step=0.1),
    )
    assert rc_bf_c == 2 and rep_bf_c["summary"]["reason"] == "BASELINE_FAILED" and rep_bf_c["summary"]["invalid"] == 0
    assert rep_bf_c["baseline"]["elapsed_sec"] == 0.5
    assert rep_bf_c["cache"]["enabled"] is True and rep_bf_c["cache"]["hit"] is False
    assert rep_bf_c["cache"]["cache_key"] != rep_w2["cache"]["cache_key"]

    # Isolating test_map_path alone (same file_tests, different tmap bytes) & accept_path alone vs None (kills L1868 & L1869)
    monkeypatch.setattr(dam.bounded_process, "run_bounded", lambda cmd, cwd, to, env=None, merge_stderr=False, **_kw: (
        dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        if (Path(cwd) / "scripts/mfn.py").read_bytes() == src_b
        else dam.bounded_process.BoundedResult(1, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
    ))
    tmap_u_ws = tmp_path / "tmap_u_ws.json"
    tmap_u_ws.write_bytes(tmap_u.read_bytes() + b"\n  \n")
    cd2 = tmp_path / "ext_c_exec2"
    rc_tm1, rep_tm1 = dam.execute_mutation_run(repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"], test_cmd="dummy", test_map_path=tmap_u, cache_dir=cd2, work_parent=tmp_path)
    rc_tm_ws, rep_tm_ws = dam.execute_mutation_run(repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"], test_cmd="dummy", test_map_path=tmap_u_ws, cache_dir=cd2, work_parent=tmp_path)
    assert rc_tm1 == 0 and rc_tm_ws == 0 and rep_tm_ws["cache"]["hit"] is False and rep_tm1["cache"]["cache_key"] != rep_tm_ws["cache"]["cache_key"]
    rc_ac0, rep_ac0 = dam.execute_mutation_run(repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"], test_cmd="dummy", accept_path=None, cache_dir=cd2, work_parent=tmp_path)
    rc_ac1, rep_ac1 = dam.execute_mutation_run(repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"], test_cmd="dummy", accept_path=acc_u2, cache_dir=cd2, work_parent=tmp_path)
    assert rc_ac0 == 0 and rc_ac1 == 0 and rep_ac1["cache"]["hit"] is False and rep_ac0["cache"]["cache_key"] != rep_ac1["cache"]["cache_key"]

    # Sequential worker=1: launch_error with rc=0, timed_out with rc=0, TOTAL_TIMEOUT_EXCEEDED, TEST_LAUNCH_ERROR, normal with cache store + elapsed
    for br in (
        dam.bounded_process.BoundedResult(0, False, "bl-err-0", b"", b"", dam.bounded_process.KILL_NOT_NEEDED),
        dam.bounded_process.BoundedResult(0, True, None, b"", b"", dam.bounded_process.KILL_TREE_SIGNALLED),
    ):
        monkeypatch.setattr(dam.bounded_process, "run_bounded", lambda *a, _br=br, **kw: (
            (_ for _ in ()).throw(AssertionError("merge_stderr must be True")) if not kw.get("merge_stderr") else _br
        ))
        rc_b1, rep_b1 = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
            test_cmd="dummy", workers=1, work_parent=tmp_path, monotonic_fn=FakeClock([10.0, 10.0, 10.5], tail_step=0.1),
        )
        assert rc_b1 == 2 and rep_b1["summary"]["reason"] == "BASELINE_FAILED" and rep_b1["summary"]["invalid"] == 0
        assert rep_b1["baseline"]["executed"] is True and rep_b1["baseline"]["elapsed_sec"] == 0.5

    # Sequential TOTAL_TIMEOUT_EXCEEDED after baseline
    monkeypatch.setattr(dam.bounded_process, "run_bounded", lambda cmd, cwd, to, env=None, merge_stderr=False, **_kw: (
        dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
    ))
    rc_s1to, rep_s1to = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
        test_cmd="dummy", workers=1, total_timeout=0.5, work_parent=tmp_path, monotonic_fn=FakeClock([0.0, 0.1, 0.2, 5.0], tail_step=1.0),
    )
    assert rc_s1to == 2 and rep_s1to["summary"]["reason"] == "TOTAL_TIMEOUT_EXCEEDED" and rep_s1to["summary"]["invalid"] == 0 and rep_s1to["summary"]["exit_code"] == 2
    assert len(rep_s1to["mutants"]) == len(rep_list["mutants"]) and all(m["status"] == "NOT_RUN" for m in rep_s1to["mutants"])

    # Sequential TEST_LAUNCH_ERROR after baseline
    def _stub_s1_le(cmd, cwd, to, env=None, merge_stderr=False, **_kw):
        assert merge_stderr is True
        if (Path(cwd) / "scripts/mfn.py").read_bytes() == src_b:
            return dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        return dam.bounded_process.BoundedResult(None, False, "s1-spawn-err", b"", b"", dam.bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_s1_le)
    rc_s1le, rep_s1le = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
        test_cmd="dummy", workers=1, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.1),
    )
    assert rc_s1le == 2 and rep_s1le["summary"]["reason"] == "TEST_LAUNCH_ERROR" and rep_s1le["summary"]["invalid"] == 0 and rep_s1le["summary"]["exit_code"] == 2

    # Sequential normal complete with cache_dir stores cache (0 -> 1 hit) and records invalid=0 & elapsed + isolated TEMP/TMP/TMPDIR cleanup
    cd3 = tmp_path / "ext_c_seq"
    seq_envs: list[tuple[str, str, str, bool]] = []

    def _rec_seq_run(cmd, cwd, to, env=None, merge_stderr=False, **_kw):
        if not merge_stderr:
            raise AssertionError("merge_stderr must be True")
        e = env or {}
        seq_envs.append((e.get("TEMP", ""), e.get("TMP", ""), e.get("TMPDIR", ""), Path(e.get("TEMP", "")).is_dir()))
        if (Path(cwd) / "scripts/mfn.py").read_bytes() == src_b:
            return dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        return dam.bounded_process.BoundedResult(1, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _rec_seq_run)
    rc_s1ok, rep_s1ok = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
        test_cmd="dummy", workers=1, cache_dir=cd3, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.25),
    )
    assert rc_s1ok == 0 and rep_s1ok["summary"]["invalid"] == 0 and rep_s1ok["cache"]["hit"] is False
    assert rep_s1ok["baseline"]["executed"] is True
    assert seq_envs and all(
        t1 and t1 == t2 == t3 and Path(t1).name.startswith("hhai-mutate-tmp-") and existed
        for t1, t2, t3, existed in seq_envs
    )
    assert all(not Path(t1).exists() for t1, _, _, _ in seq_envs)
    with monkeypatch.context() as mp:
        mp.setattr(dam, "collect_mutants_for_file", lambda rel, b, fl: (raw_two, 0, 0))
        mp.setattr(dam.bounded_process, "run_bounded", lambda cmd, cwd, to, env=None, merge_stderr=False, **_kw: (
            dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
            if (Path(cwd) / "scripts/mfn.py").read_bytes() in (src_b, mb2[0])
            else dam.bounded_process.BoundedResult(1, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        ))
        rc_s1m, rep_s1m = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
            test_cmd="dummy", workers=1, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.1),
        )
        assert rc_s1m == 1 and rep_s1m["summary"]["exit_code"] == 1 and rep_s1m["summary"]["verdict"] == "FAIL"
        assert rep_s1m["summary"]["reason"] == "MUTANTS_SURVIVED" and rep_s1m["summary"]["survived"] == 1
    with monkeypatch.context() as mp:
        mp.setattr(dam, "prepare_isolated_copy", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("seq hit should skip clone")))
        rc_s1h, rep_s1h = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
            test_cmd="dummy", workers=1, cache_dir=cd3, work_parent=tmp_path,
        )
        assert rc_s1h == 0 and rep_s1h["cache"]["hit"] is True

    # Pool RESTORE_FAILED during retry ONLY (pool succeeds with timed_out=True on 2 mutants, then 3rd call=retry corrupts!)
    real_rb_read = Path.read_bytes
    seq_r_lock = dam.threading.Lock()
    seq_r = {"n": 0, "in_retry": False}
    def _stub_pool_restore(cmd, cwd, to, env=None, merge_stderr=False, **_kw):
        if (Path(cwd) / "scripts/mfn.py").read_bytes() == src_b:
            return dam.bounded_process.BoundedResult(0, False, None, b"", b"", dam.bounded_process.KILL_NOT_NEEDED)
        with seq_r_lock:
            seq_r["n"] += 1
            if seq_r["n"] == 3:
                seq_r["in_retry"] = True
        return dam.bounded_process.BoundedResult(None, True, None, b"", b"", dam.bounded_process.KILL_TREE_SIGNALLED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_pool_restore)
    with monkeypatch.context() as mp:
        raw_one_r, _, _ = dam.collect_mutants_for_file("scripts/mfn.py", src_b, None)
        mp.setattr(dam, "collect_mutants_for_file", lambda rel, b, fl: (raw_one_r[:2], 0, 0))
        mp.setattr(Path, "read_bytes", lambda self: b"corrupt-r" if self.name == "mfn.py" and seq_r["in_retry"] else real_rb_read(self))
        with pytest.raises(dam.ToolError, match="during timeout recheck") as ei:
            dam.execute_mutation_run(repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"], test_cmd="dummy", workers=2, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.1))
        assert ei.value.code == "RESTORE_FAILED"


def test_td144a_resolve_workers_bounds_and_inject_basetemp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert dam.resolve_workers(None) == 1
    assert dam.resolve_workers("1") == 1
    assert dam.resolve_workers(" 8 ") == 8
    assert dam.resolve_workers(4) == 4
    monkeypatch.setattr(dam.os, "cpu_count", lambda: 12)
    assert dam.resolve_workers("auto") == 4
    monkeypatch.setattr(dam.os, "cpu_count", lambda: 2)
    assert dam.resolve_workers("AUTO") == 1
    monkeypatch.setattr(dam.os, "cpu_count", lambda: None)
    assert dam.resolve_workers("auto") == 1

    for bad_w in (True, False, "", "   ", "0", "-2", "9", 0, 9, "xyz", 1.5):
        with pytest.raises(dam.ToolError) as ei:
            dam.resolve_workers(bad_w)  # type: ignore[arg-type]
        assert ei.value.code == "INVALID_ARGS"

    bt = tmp_path / "bt0"
    assert dam._inject_pytest_basetemp(["py", "-m", "pytest", "-q"], bt) == ["py", "-m", "pytest", "--basetemp", str(bt), "-q"]
    assert dam._inject_pytest_basetemp(["pytest", "-q"], bt) == ["pytest", "--basetemp", str(bt), "-q"]
    already = ["py", "-m", "pytest", "--basetemp", "custom", "-q"]
    assert dam._inject_pytest_basetemp(already, bt) == already
    already2 = ["py", "-m", "pytest", "--basetemp=custom", "-q"]
    assert dam._inject_pytest_basetemp(already2, bt) == already2
    assert dam._inject_pytest_basetemp(["dummy_runner", "-q"], bt) == ["dummy_runner", "-q"]


def test_td144a_m2_parallel_timeout_retry_same_timeout_and_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo_m2"
    src_b = b"def mfn(x: int) -> int:\n    if x == 0:\n        return 1\n    return x + 1\n"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts/mfn.py").write_bytes(src_b)

    def _fake_iso(repo_arg, wp_arg, **kw) -> Path:
        idx = len([p for p in wp_arg.iterdir() if p.name.startswith("fake_iso_")])
        d = wp_arg / f"fake_iso_{idx}"
        (d / "scripts").mkdir(parents=True, exist_ok=True)
        (d / "scripts/mfn.py").write_bytes(src_b)
        return d

    monkeypatch.setattr(dam, "prepare_isolated_copy", _fake_iso)
    monkeypatch.setattr(dam, "_DEFAULT_MONOTONIC", dam.time.monotonic if hasattr(dam, "time") else FakeClock([0.0], tail_step=0.1))
    # Use deterministic FakeClock (also covers _DEFAULT_MONOTONIC usage)
    clk = FakeClock([10.0], tail_step=0.1)

    seen_timeouts: list[tuple[str, float, bool]] = []
    seen_slots: list[tuple[str, str | None, str | None, bool]] = []
    stub_lock = threading.Lock()
    triggered = {"done": False}

    def _stub_contention_timeout(cmd, cwd, timeout, env=None, merge_stderr=False, **_kw):
        content = (Path(cwd) / "scripts/mfn.py").read_bytes()
        is_base = content == src_b
        bt_val = next((cmd[i + 1] for i, tok in enumerate(cmd) if tok == "--basetemp" and i + 1 < len(cmd)), None)
        with stub_lock:
            seen_timeouts.append((Path(cwd).name, float(timeout), is_base))
            seen_slots.append((str(cwd), bt_val, (env or {}).get("TEMP"), is_base))
        if is_base:
            return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
        # Mutant in work slot: first mutant execution times out; single-threaded confirmation in slot 0 catches it!
        with stub_lock:
            if not triggered["done"]:
                triggered["done"] = True
                return bounded_process.BoundedResult(None, True, None, b"", b"", bounded_process.KILL_TREE_SIGNALLED)
        return bounded_process.BoundedResult(1, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_contention_timeout)
    rc, rep = dam.execute_mutation_run(
        repo=repo,
        scope_kind="files",
        explicit_files=["scripts/mfn.py"],
        test_cmd="dummy",
        per_mutant_timeout=42.0,
        timeout_mode="fixed",
        total_timeout=500.0,
        workers=2,
        work_parent=tmp_path,
        monotonic_fn=clk,
    )
    assert rc == 0
    assert rep["summary"]["caught"] == rep["summary"]["total"] and rep["summary"]["caught_timeout"] == 0
    assert any(m["retried_single_threaded"] is True and m["timeout_confirmed"] is True for m in rep["mutants"])
    # Fixed mode invariant: every mutant & retry uses EXACT cap_sec (42.0), NEVER 1.5x (63.0)
    mutant_timeouts = [t for _cwd, t, is_base in seen_timeouts if not is_base]
    assert all(t == 42.0 for t in mutant_timeouts), f"Expected exact 42.0 timeouts, got {mutant_timeouts}"
    # Confirmation fresh-baseline and retry MUST execute in slot 0 (same cwd, --basetemp, TEMP as initial baseline)
    base_slots = [s[:3] for s in seen_slots if s[3]]
    assert len(base_slots) == 2 and base_slots[1] == base_slots[0]
    assert seen_slots[-1][:3] == base_slots[0]

    # Dynamic mode invariant (#6): round-1 uses 15.15 (net=0.1*1.5+15), confirmation uses 2.0*15.15=30.3
    seen_timeouts.clear()
    triggered["done"] = False
    rc_dyn, rep_dyn = dam.execute_mutation_run(
        repo=repo,
        scope_kind="files",
        explicit_files=["scripts/mfn.py"],
        test_cmd="dummy",
        per_mutant_timeout=300.0,
        timeout_mode="dynamic",
        total_timeout=500.0,
        workers=2,
        work_parent=tmp_path,
        monotonic_fn=FakeClock([10.0], tail_step=0.1),
    )
    assert rc_dyn == 0
    assert any(m["timeout_confirmed"] is True and m["confirm_timeout_sec"] == 30.3 for m in rep_dyn["mutants"])
    # 2. Both parallel and single-threaded retry time out -> CAUGHT_TIMEOUT, retried_single_threaded=True
    def _stub_dual_timeout(cmd, cwd, timeout, env=None, merge_stderr=False, **_kw):
        if (Path(cwd) / "scripts/mfn.py").read_bytes() == src_b:
            return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
        return bounded_process.BoundedResult(None, True, None, b"", b"", bounded_process.KILL_TREE_SIGNALLED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_dual_timeout)
    rc_to, rep_to = dam.execute_mutation_run(
        repo=repo,
        scope_kind="files",
        explicit_files=["scripts/mfn.py"],
        test_cmd="dummy",
        per_mutant_timeout=15.0,
        total_timeout=500.0,
        workers=2,
        work_parent=tmp_path,
        monotonic_fn=FakeClock([0.0], tail_step=0.1),
    )
    assert rc_to == 1 and rep_to["summary"]["caught_timeout"] == rep_to["summary"]["total"]
    assert rep_to["summary"]["verdict"] == "FAIL" and rep_to["summary"]["reason"] == "MUTANTS_CAUGHT_TIMEOUT"
    assert all(m["retried_single_threaded"] is True and m["status"] == "CAUGHT_TIMEOUT" for m in rep_to["mutants"])
    # Explicit dev flag allows rc=0, never PASS verdict
    rc_to_dev, rep_to_dev = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
        test_cmd="dummy", per_mutant_timeout=15.0, total_timeout=500.0,
        workers=2, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.1),
        allow_timeout_dev=True,
    )
    assert rc_to_dev == 0 and rep_to_dev["summary"]["verdict"] == "TIMEOUT_ALLOWED_DEV"
    assert rep_to_dev["summary"]["reason"] == "TIMEOUT_ALLOWED_DEV"

    # 3. Retry finds rc=0 -> SURVIVED -> exit 1
    retry_step = {"n": 0}

    def _stub_retry_survived(cmd, cwd, timeout, env=None, merge_stderr=False, **_kw):
        if (Path(cwd) / "scripts/mfn.py").read_bytes() == src_b:
            return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
        retry_step["n"] += 1
        if retry_step["n"] == 1:
            return bounded_process.BoundedResult(None, True, None, b"", b"", bounded_process.KILL_TREE_SIGNALLED)
        return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _stub_retry_survived)
    rc_rs, rep_rs = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["scripts/mfn.py"],
        test_cmd="dummy", workers=2, work_parent=tmp_path, monotonic_fn=FakeClock([0.0], tail_step=0.1),
    )
    assert rc_rs == 1 and rep_rs["summary"]["survived"] >= 1


def test_pure_stdlib_imports_only() -> None:
    src = (REPO_ROOT / "scripts" / "diff_ast_mutate.py").read_bytes().decode("utf-8")
    tree = ast.parse(src)
    allowed_local = {"bounded_process"}
    stdlib = sys.stdlib_module_names
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    bad = sorted(m for m in imported if m not in stdlib and m not in allowed_local)
    assert bad == [], f"Unexpected non-stdlib imports: {bad}"


def test_td137_no_bare_time_monotonic_calls_in_diff_ast_mutate() -> None:
    """Assert diff_ast_mutate.py binds time.monotonic once to _DEFAULT_MONOTONIC with 0 direct calls."""
    dam_path = Path(dam.__file__).resolve()
    src = dam_path.read_bytes().decode("utf-8")
    tree = ast.parse(src)

    bare_calls: list[int] = []
    monotonic_attrs: list[int] = []
    bound_targets: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) and fn.value.id == "time" and fn.attr == "monotonic":
                bare_calls.append(node.lineno)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "time" and node.attr == "monotonic":
            monotonic_attrs.append(node.lineno)
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            val = node.value
            if isinstance(val, ast.Attribute) and isinstance(val.value, ast.Name) and val.value.id == "time" and val.attr == "monotonic":
                bound_targets.append(node.target.id)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            val = node.value
            if isinstance(val, ast.Attribute) and isinstance(val.value, ast.Name) and val.value.id == "time" and val.attr == "monotonic":
                bound_targets.append(node.targets[0].id)

    assert bare_calls == [], f"Unexpected bare time.monotonic() calls at lines {bare_calls}"
    assert len(monotonic_attrs) == 1, f"Expected single time.monotonic binding, saw lines {monotonic_attrs}"
    assert bound_targets == ["_DEFAULT_MONOTONIC"], f"Unexpected binding targets: {bound_targets}"


def test_list_and_run_mode_error_reports_and_cap_exact_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = tmp_path / "scripts/mod.py"
    mod.parent.mkdir(parents=True, exist_ok=True)
    mod.write_bytes(b"def f(x: int) -> int:\n    if x == 1:\n        return 2\n    return 3\n")
    muts, _, _ = dam.collect_mutants_for_file("scripts/mod.py", mod.read_bytes(), None)
    assert len(muts) >= 4

    # Exact boundary: max_mutants == len(muts) MUST pass (exit 0)
    rep_eq = tmp_path / "cap_eq.json"
    rc_eq = dam.main([
        "--repo", str(tmp_path), "--files", "scripts/mod.py", "--list",
        "--max-mutants", str(len(muts)), "--json-out", str(rep_eq), "--work-parent", str(tmp_path),
    ])
    assert rc_eq == 0
    assert json.loads(rep_eq.read_bytes())["summary"]["verdict"] == "PASS"

    # Exceeded by 1 in BOTH --list (mode=list) and run (mode=run)
    for list_flag, expected_mode in ((True, "list"), (False, "run")):
        rep_cap = tmp_path / f"cap_{expected_mode}.json"
        argv = ["--repo", str(tmp_path), "--files", "scripts/mod.py", "--max-mutants", str(len(muts) - 1), "--json-out", str(rep_cap), "--work-parent", str(tmp_path)]
        argv.append("--list" if list_flag else "--test-cmd")
        if not list_flag:
            argv.append("{python} -c pass")
        assert dam.main(argv) == 2
        d = json.loads(rep_cap.read_bytes())
        assert d["mode"] == expected_mode and d["summary"]["reason"] == "MUTANT_CAP_EXCEEDED"

    # ACCEPT_STALE_ENTRIES in BOTH --list (mode=list) and run (mode=run)
    stale = tmp_path / "stale.json"
    stale.write_bytes(json.dumps({"schema_version": 1, "accepted": [{"id": "M-deadbeef00", "reason": "r", "batch": "B"}]}).encode("utf-8"))
    for list_flag, expected_mode in ((True, "list"), (False, "run")):
        rep_st = tmp_path / f"stale_{expected_mode}.json"
        argv = ["--repo", str(tmp_path), "--files", "scripts/mod.py", "--accept", str(stale), "--json-out", str(rep_st), "--work-parent", str(tmp_path)]
        argv.append("--list" if list_flag else "--test-cmd")
        if not list_flag:
            argv.append("{python} -c pass")
        assert dam.main(argv) == 2
        d = json.loads(rep_st.read_bytes())
        assert d["mode"] == expected_mode and d["summary"]["reason"] == "ACCEPT_STALE_ENTRIES" and d["stale_accepted"] == ["M-deadbeef00"]

    # MUTANT_SYNTAX_INVALID in BOTH --list (mode=list) and run (mode=run)
    monkeypatch.setattr(dam, "collect_mutants_for_file", lambda _r, _b, _c: ([], 0, 1))
    for list_flag, expected_mode in ((True, "list"), (False, "run")):
        rep_inv = tmp_path / f"syn_{expected_mode}.json"
        argv = ["--repo", str(tmp_path), "--files", "scripts/mod.py", "--json-out", str(rep_inv), "--work-parent", str(tmp_path)]
        argv.append("--list" if list_flag else "--test-cmd")
        if not list_flag:
            argv.append("{python} -c pass")
        assert dam.main(argv) == 2
        d = json.loads(rep_inv.read_bytes())
        assert d["mode"] == expected_mode and d["summary"]["reason"] == "MUTANT_SYNTAX_INVALID" and d["summary"]["invalid"] == 1


def test_monkeypatched_timeouts_restore_launch_accept_and_summary_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src_bytes = b"def f(x: int) -> bool:\n    return x == 1\n"
    (tmp_path / "scripts").mkdir(exist_ok=True)
    (tmp_path / "scripts/f.py").write_bytes(src_bytes)
    muts, _, _ = dam.collect_mutants_for_file("scripts/f.py", src_bytes, None)
    assert len(muts) == 3

    def _fake_iso(*a, **kw) -> Path:
        d = tmp_path / "iso"
        (d / "scripts").mkdir(parents=True, exist_ok=True)
        (d / "scripts/f.py").write_bytes(src_bytes)
        return d

    monkeypatch.setattr(dam, "prepare_isolated_copy", _fake_iso)

    # 1. RESTORE_FAILED (exit 2)
    orig_sha = dam._sha256_bytes
    calls = {"sha": 0}

    def bad_restore_sha(b: bytes) -> str:
        calls["sha"] += 1
        return ("a" * 64) if calls["sha"] <= 2 else ("b" * 64)

    monkeypatch.setattr(dam, "_sha256_bytes", bad_restore_sha)
    monkeypatch.setattr(
        dam.bounded_process,
        "run_bounded",
        lambda *a, **kw: bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED),
    )
    rep_res = tmp_path / "restore.json"
    assert dam.main([
        "--repo", str(tmp_path), "--files", "scripts/f.py",
        "--test-cmd", "dummy", "--json-out", str(rep_res), "--work-parent", str(tmp_path),
    ]) == 2
    assert json.loads(rep_res.read_bytes())["summary"]["reason"] == "RESTORE_FAILED"
    monkeypatch.setattr(dam, "_sha256_bytes", orig_sha)

    # 2. TEST_LAUNCH_ERROR on mutant (exit 2)
    launch_n = {"i": 0}

    def launch_err_run(*a, **kw):
        launch_n["i"] += 1
        if launch_n["i"] == 1:
            return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
        return bounded_process.BoundedResult(None, False, "FileNotFoundError", b"", b"", bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", launch_err_run)
    rep_launch = tmp_path / "launch.json"
    assert dam.main([
        "--repo", str(tmp_path), "--files", "scripts/f.py",
        "--test-cmd", "dummy", "--json-out", str(rep_launch), "--work-parent", str(tmp_path),
    ]) == 2
    d_launch = json.loads(rep_launch.read_bytes())
    assert d_launch["summary"]["reason"] == "TEST_LAUNCH_ERROR" and d_launch["summary"]["caught"] == 0

    # 3. TOTAL_TIMEOUT_EXCEEDED (> vs == boundary) via module FakeClock (TD-137)
    import time as _stdlib_time
    real_monotonic = _stdlib_time.monotonic
    monkeypatch.setattr(dam, "_DEFAULT_MONOTONIC", FakeClock([100.0, 100.1, 100.2, 105.0], tail_step=1.0))
    assert dam.time.monotonic is real_monotonic
    monkeypatch.setattr(
        dam.bounded_process,
        "run_bounded",
        lambda *a, **kw: bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED),
    )
    rep_to = tmp_path / "tt_over.json"
    assert dam.main([
        "--repo", str(tmp_path), "--files", "scripts/f.py",
        "--test-cmd", "dummy", "--total-timeout", "4.0", "--json-out", str(rep_to), "--work-parent", str(tmp_path),
    ]) == 2
    d_to = json.loads(rep_to.read_bytes())
    assert d_to["summary"]["reason"] == "TOTAL_TIMEOUT_EXCEEDED"
    assert all(m["status"] == "NOT_RUN" for m in d_to["mutants"])

    # Exact boundary: elapsed == total_timeout (104.0 - 100.0 == 4.0) MUST NOT trip total timeout
    monkeypatch.setattr(dam, "_DEFAULT_MONOTONIC", FakeClock([100.0, 100.1, 100.2, 104.0], tail_step=0.0))
    assert dam.time.monotonic is real_monotonic
    seq_i = {"i": 0}

    def all_caught_run(*a, **kw):
        seq_i["i"] += 1
        rc = 0 if seq_i["i"] == 1 else 1
        return bounded_process.BoundedResult(rc, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", all_caught_run)
    rep_eq = tmp_path / "tt_eq.json"
    assert dam.main([
        "--repo", str(tmp_path), "--files", "scripts/f.py",
        "--test-cmd", "dummy", "--total-timeout", "4.0", "--json-out", str(rep_eq), "--work-parent", str(tmp_path),
    ]) == 0
    d_eq = json.loads(rep_eq.read_bytes())
    assert d_eq["summary"]["verdict"] == "PASS" and d_eq["summary"]["reason"] == "OK" and d_eq["summary"]["caught"] == 3

    # 4. --test-map per-mutant argv + unnecessary_accepted + accept_reason/accept_batch + summary counts
    acc_p = tmp_path / "acc3.json"
    acc_p.write_bytes(json.dumps({
        "schema_version": 1,
        "accepted": [
            {"id": muts[0].id, "reason": "r0", "batch": "B0"},
            {"id": muts[1].id, "reason": "r1", "batch": "B1"},
            {"id": muts[2].id, "reason": "r2", "batch": "B2"},
        ],
    }).encode("utf-8"))
    tmap_p = tmp_path / "tmap3.json"
    tmap_p.write_bytes(json.dumps({
        "schema_version": 1,
        "map": {"scripts/f.py": ["scripts/tests/test_f_only.py"]},
    }).encode("utf-8"))

    recorded_cmds: list[list[str]] = []

    m0_b = src_bytes[:muts[0].start_byte] + muts[0].replacement_bytes + src_bytes[muts[0].end_byte:]
    m1_b = src_bytes[:muts[1].start_byte] + muts[1].replacement_bytes + src_bytes[muts[1].end_byte:]

    def mixed_run(cmd, cwd, *a, **kw):
        recorded_cmds.append(list(cmd))
        cur_b = (Path(cwd) / "scripts/f.py").read_bytes()
        if cur_b == src_bytes:
            return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
        if cur_b == m0_b:
            return bounded_process.BoundedResult(None, True, None, b"", b"", bounded_process.KILL_TREE_SIGNALLED)
        if cur_b == m1_b:
            return bounded_process.BoundedResult(1, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
        return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam, "_DEFAULT_MONOTONIC", FakeClock([100.0], tail_step=0.1))
    monkeypatch.setattr(dam.bounded_process, "run_bounded", mixed_run)
    rep_mix = tmp_path / "mix.json"
    rc_mix = dam.main([
        "--repo", str(tmp_path), "--files", "scripts/f.py",
        "--test-cmd", "dummy_runner", "--test-map", str(tmap_p), "--accept", str(acc_p),
        "--json-out", str(rep_mix), "--work-parent", str(tmp_path),
    ])
    assert rc_mix == 1
    assert all(cmd[-1] == "scripts/tests/test_f_only.py" for cmd in recorded_cmds)
    d_mix = json.loads(rep_mix.read_bytes())
    sm = d_mix["summary"]
    assert sm["total"] == 3 and sm["caught"] == 1 and sm["caught_timeout"] == 1 and sm["accepted"] == 1 and sm["survived"] == 0
    assert sm["unnecessary_accepted_count"] == 2
    assert sm["exit_code"] == 1 and sm["verdict"] == "FAIL" and sm["reason"] == "MUTANTS_CAUGHT_TIMEOUT"
    assert sorted(d_mix["unnecessary_accepted"]) == sorted([muts[0].id, muts[1].id])
    by_id = {m["id"]: m for m in d_mix["mutants"]}
    assert by_id[muts[0].id]["status"] == "CAUGHT_TIMEOUT" and by_id[muts[0].id]["accept_reason"] is None and by_id[muts[0].id]["accept_batch"] is None
    assert by_id[muts[1].id]["status"] == "CAUGHT" and by_id[muts[1].id]["accept_reason"] is None and by_id[muts[1].id]["accept_batch"] is None
    assert by_id[muts[2].id]["status"] == "ACCEPTED" and by_id[muts[2].id]["accept_reason"] == "r2" and by_id[muts[2].id]["accept_batch"] == "B2"

    # 5. FAIL summary contract when survived > 0
    seq_fail = {"i": 0}

    def all_survived_run(*a, **kw):
        seq_fail["i"] += 1
        return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam, "_DEFAULT_MONOTONIC", FakeClock([100.0], tail_step=0.1))
    monkeypatch.setattr(dam.bounded_process, "run_bounded", all_survived_run)
    rep_fail = tmp_path / "fail_sum.json"
    assert dam.main([
        "--repo", str(tmp_path), "--files", "scripts/f.py",
        "--test-cmd", "dummy", "--json-out", str(rep_fail), "--work-parent", str(tmp_path),
    ]) == 1
    df = json.loads(rep_fail.read_bytes())["summary"]
    assert df["survived"] == 3 and df["exit_code"] == 1 and df["verdict"] == "FAIL" and df["reason"] == "MUTANTS_SURVIVED"


_N1_PRECEDENCE_CASES = [
    ("blank_qualname_vs_accept_invalid", "INVALID_ARGS"),
    ("accept_invalid_vs_test_map_invalid", "ACCEPT_FILE_INVALID"),
    ("test_map_invalid_vs_missing_test_cmd", "TEST_MAP_INVALID"),
    ("missing_test_cmd_vs_git_error", "INVALID_ARGS"),
    ("git_error_vs_target_parse_error", "GIT_ERROR"),
    ("patch_error_vs_qualname_unmatched", "PATCH_ERROR"),
    ("target_parse_vs_qualname_unmatched", "TARGET_PARSE_ERROR"),
    ("qualname_unmatched_vs_accept_stale", "QUALNAME_UNMATCHED"),
    ("accept_stale_vs_test_map_unmapped", "ACCEPT_STALE_ENTRIES"),
    ("test_map_unmapped_vs_cap_exceeded", "TEST_MAP_UNMAPPED"),
    ("cap_exceeded_vs_syntax_invalid", "MUTANT_CAP_EXCEEDED"),
    ("syntax_invalid_vs_baseline_failed", "MUTANT_SYNTAX_INVALID"),
    ("baseline_failed_vs_total_timeout", "BASELINE_FAILED"),
    ("total_timeout_vs_restore_failed", "TOTAL_TIMEOUT_EXCEEDED"),
    ("restore_failed_vs_test_launch_error", "RESTORE_FAILED"),
]


@pytest.mark.parametrize("case_name,expected_reason", _N1_PRECEDENCE_CASES)
def test_n1_exit2_precedence_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case_name: str, expected_reason: str) -> None:
    """Lock the exact exit-2 reason precedence chain documented in docs/ops/td134-diff-ast-mutate.md."""
    repo = tmp_path / f"repo_{case_name}"
    ok_py = b"def f(x: int) -> int:\n    if x == 0:\n        return 1\n    return x\n"
    bad_accept = tmp_path / "bad_accept.json"
    bad_accept.write_bytes(b"{bad")
    bad_tmap = tmp_path / "bad_tmap.json"
    bad_tmap.write_bytes(b"{bad")
    stale_accept = tmp_path / "stale_accept.json"
    stale_accept.write_bytes((json.dumps({"schema_version": 1, "accepted": [{"id": "M-deadbeef00", "reason": "r", "batch": "b"}]}) + "\n").encode("utf-8"))
    unmapped_tmap = tmp_path / "unmapped_tmap.json"
    unmapped_tmap.write_bytes((json.dumps({"schema_version": 1, "map": {"scripts/other.py": ["scripts/tests/test_ok.py"]}}) + "\n").encode("utf-8"))

    if case_name in ("blank_qualname_vs_accept_invalid", "accept_invalid_vs_test_map_invalid", "test_map_invalid_vs_missing_test_cmd", "missing_test_cmd_vs_git_error"):
        kw: dict[str, object] = {"repo": repo, "scope_kind": "git_diff", "base_ref": "HEAD", "work_parent": tmp_path}
        if case_name == "blank_qualname_vs_accept_invalid":
            kw.update({"qualnames": ["   "], "accept_path": bad_accept})
        elif case_name == "accept_invalid_vs_test_map_invalid":
            kw.update({"accept_path": bad_accept, "test_map_path": bad_tmap})
        elif case_name == "test_map_invalid_vs_missing_test_cmd":
            kw.update({"test_map_path": bad_tmap, "test_cmd": None})
        elif case_name == "missing_test_cmd_vs_git_error":
            kw.update({"test_cmd": None, "base_ref": "refs/heads/no_such_ref"})
        with pytest.raises(dam.ToolError) as ei:
            dam.execute_mutation_run(**kw)  # type: ignore[arg-type]
        assert ei.value.code == expected_reason
        return

    if case_name == "git_error_vs_target_parse_error":
        _init_git_repo(repo, {"scripts/m.py": b"def broken(:"})
        with pytest.raises(dam.ToolError) as ei:
            dam.execute_mutation_run(
                repo=repo, scope_kind="git_diff", base_ref="HEAD", target_ref="no_such_ref",
                test_cmd="dummy", work_parent=tmp_path,
            )
        assert ei.value.code == expected_reason
        return

    if case_name == "patch_error_vs_qualname_unmatched":
        _init_git_repo(repo, {"scripts/m.py": ok_py})
        bad_patch = tmp_path / "missing.patch"
        with pytest.raises(dam.ToolError) as ei:
            dam.execute_mutation_run(
                repo=repo, scope_kind="patch", patch_path=bad_patch,
                qualnames=["nonexistent_fn"], test_cmd="dummy", work_parent=tmp_path,
            )
        assert ei.value.code == expected_reason
        return

    if case_name == "target_parse_vs_qualname_unmatched":
        _init_git_repo(repo, {"scripts/m.py": b"def broken(:"})
        with pytest.raises(dam.ToolError) as ei:
            dam.execute_mutation_run(
                repo=repo, scope_kind="files", explicit_files=["scripts/m.py"],
                qualnames=["nonexistent_fn"], test_cmd="dummy", work_parent=tmp_path,
            )
        assert ei.value.code == expected_reason
        return

    _init_git_repo(repo, {"scripts/m.py": ok_py})
    if case_name == "qualname_unmatched_vs_accept_stale":
        rc, rep = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/m.py"],
            qualnames=["nonexistent_fn"], accept_path=stale_accept, test_cmd="dummy", work_parent=tmp_path,
        )
        assert rc == 2 and rep["summary"]["reason"] == expected_reason
        return

    if case_name == "accept_stale_vs_test_map_unmapped":
        rc, rep = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/m.py"],
            accept_path=stale_accept, test_map_path=unmapped_tmap, test_cmd="dummy", work_parent=tmp_path,
        )
        assert rc == 2 and rep["summary"]["reason"] == expected_reason
        return

    if case_name == "test_map_unmapped_vs_cap_exceeded":
        with pytest.raises(dam.ToolError) as ei:
            dam.execute_mutation_run(
                repo=repo, scope_kind="files", explicit_files=["scripts/m.py"],
                test_map_path=unmapped_tmap, max_mutants=1, test_cmd="dummy", work_parent=tmp_path,
            )
        assert ei.value.code == expected_reason
        return

    if case_name == "cap_exceeded_vs_syntax_invalid":
        monkeypatch.setattr(dam, "collect_mutants_for_file", lambda rel, b, fl: (
            [dam.MutantCandidate("M-1", f"{rel}::f::OP#1", rel, "f", 1, 1, 0, "OP", "a", "b", 0, 1, b"x"),
             dam.MutantCandidate("M-2", f"{rel}::f::OP#2", rel, "f", 2, 2, 0, "OP", "a", "b", 0, 1, b"y")],
            0, 1,
        ))
        rc, rep = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/m.py"],
            max_mutants=1, test_cmd="dummy", work_parent=tmp_path,
        )
        assert rc == 2 and rep["summary"]["reason"] == expected_reason
        return

    if case_name == "syntax_invalid_vs_baseline_failed":
        monkeypatch.setattr(dam, "collect_mutants_for_file", lambda rel, b, fl: ([], 0, 1))
        rc, rep = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/m.py"],
            test_cmd="dummy", work_parent=tmp_path,
        )
        assert rc == 2 and rep["summary"]["reason"] == expected_reason
        return

    if case_name == "baseline_failed_vs_total_timeout":
        iso_b = tmp_path / "iso_base_fail"
        (iso_b / "scripts").mkdir(parents=True)
        (iso_b / "scripts/m.py").write_bytes(ok_py)
        monkeypatch.setattr(dam, "prepare_isolated_copy", lambda *a, **k: iso_b)
        monkeypatch.setattr(dam.bounded_process, "run_bounded", lambda *a, **k: bounded_process.BoundedResult(1, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED))
        rc, rep = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/m.py"],
            test_cmd="dummy", total_timeout=0.0, monotonic_fn=FakeClock([0.0, 1.0, 2.0, 999.0]), work_parent=tmp_path,
        )
        assert rc == 2 and rep["summary"]["reason"] == expected_reason
        return

    if case_name == "total_timeout_vs_restore_failed":
        iso_t = tmp_path / "iso_tot_to"
        (iso_t / "scripts").mkdir(parents=True)
        (iso_t / "scripts/m.py").write_bytes(ok_py)
        monkeypatch.setattr(dam, "prepare_isolated_copy", lambda *a, **k: iso_t)
        monkeypatch.setattr(dam.bounded_process, "run_bounded", lambda *a, **k: bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED))
        rc, rep = dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/m.py"],
            test_cmd="dummy", total_timeout=1.0, monotonic_fn=FakeClock([0.0, 0.1, 0.2, 5.0]), work_parent=tmp_path,
        )
        assert rc == 2 and rep["summary"]["reason"] == expected_reason
        return

    # restore_failed_vs_test_launch_error: run_bounded returns launch_error AND restore fails -> RESTORE_FAILED wins
    iso = tmp_path / "iso_restore"
    (iso / "scripts").mkdir(parents=True)
    (iso / "scripts/m.py").write_bytes(ok_py)
    monkeypatch.setattr(dam, "prepare_isolated_copy", lambda *a, **k: iso)
    seq = {"n": 0}
    def _rb(*a, **k):
        seq["n"] += 1
        if seq["n"] == 1:
            return bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)
        return bounded_process.BoundedResult(None, False, "spawn failed", b"", b"", bounded_process.KILL_NOT_NEEDED)
    monkeypatch.setattr(dam.bounded_process, "run_bounded", _rb)
    monkeypatch.setattr(Path, "read_bytes", lambda self: b"corrupt" if self.name == "m.py" and seq["n"] >= 2 else ok_py)
    with pytest.raises(dam.ToolError) as ei:
        dam.execute_mutation_run(
            repo=repo, scope_kind="files", explicit_files=["scripts/m.py"],
            test_cmd="dummy", total_timeout=60.0, work_parent=tmp_path,
        )
    assert ei.value.code == expected_reason


def test_td137_fake_clock_and_monotonic_fn_injection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clk0 = FakeClock([5.0, 6.0], tail_step=0.0)
    assert [clk0() for _ in range(5)] == [5.0, 6.0, 6.0, 6.0, 6.0]
    assert clk0.calls == 5

    clk_step = FakeClock([10.0], tail_step=0.5)
    assert [clk_step() for _ in range(4)] == [10.0, 10.5, 11.0, 11.5]

    with pytest.raises(ValueError):
        FakeClock([])

    repo = tmp_path / "repo_clk"
    (repo / "scripts").mkdir(parents=True, exist_ok=True)
    c_src = b"def c(x: int) -> int:\n    if x == 0:\n        return 1\n    return x\n"
    (repo / "scripts/c.py").write_bytes(c_src)

    def _fake_clk_iso(*a, **kw) -> Path:
        d = tmp_path / "iso_clk"
        (d / "scripts").mkdir(parents=True, exist_ok=True)
        (d / "scripts/c.py").write_bytes(c_src)
        return d

    # Default clock would not time out, but explicit monotonic_fn overrides _DEFAULT_MONOTONIC
    monkeypatch.setattr(dam, "_DEFAULT_MONOTONIC", FakeClock([0.0], tail_step=0.0))
    monkeypatch.setattr(dam, "prepare_isolated_copy", _fake_clk_iso)
    monkeypatch.setattr(
        dam.bounded_process,
        "run_bounded",
        lambda *a, **kw: bounded_process.BoundedResult(0, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED),
    )
    injected = FakeClock([10.0, 10.1, 10.2, 20.0], tail_step=1.0)
    rc, rep = dam.execute_mutation_run(
        repo=repo,
        scope_kind="files",
        explicit_files=["scripts/c.py"],
        test_cmd="dummy",
        total_timeout=5.0,
        work_parent=tmp_path,
        monotonic_fn=injected,
    )
    assert rc == 2 and rep["summary"]["reason"] == "TOTAL_TIMEOUT_EXCEEDED"
    assert injected.calls == 4

    # Passing run via explicit monotonic_fn verifies subtraction & 3-decimal rounding for baseline/mutant elapsed_sec
    step_calls = {"n": 0}

    def _pass_base_catch_mut(*a, **kw):
        step_calls["n"] += 1
        rc_val = 0 if step_calls["n"] == 1 else 1
        return bounded_process.BoundedResult(rc_val, False, None, b"", b"", bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _pass_base_catch_mut)
    timing_clk = FakeClock([100.0, 100.0, 100.1234, 100.2, 100.2, 100.4567], tail_step=0.01)
    rc_ok, rep_ok = dam.execute_mutation_run(
        repo=repo,
        scope_kind="files",
        explicit_files=["scripts/c.py"],
        test_cmd="dummy",
        total_timeout=5.0,
        work_parent=tmp_path,
        monotonic_fn=timing_clk,
    )
    assert rc_ok == 0 and rep_ok["summary"]["verdict"] == "PASS"
    assert rep_ok["baseline"]["elapsed_sec"] == 0.123
    assert rep_ok["mutants"][0]["elapsed_sec"] == 0.257


def test_td136a_matches_qualname_case_sensitive_and_globs() -> None:
    assert dam._matches_qualname("keep_fn", ["keep_fn"]) is True
    assert dam._matches_qualname("Keep_Fn", ["keep_fn"]) is False
    assert dam._matches_qualname("Keep_Fn", ["keep_*"]) is False
    assert dam._matches_qualname("keep_alpha", ["keep_*"]) is True
    assert dam._matches_qualname("Box.value", ["Box.*"]) is True
    assert dam._matches_qualname("Box.value", ["other", "Box.val?e"]) is True
    assert dam._matches_qualname("other_fn", ["keep_*", "Box.*"]) is False


def test_td136a_qualname_filter_stability_cap_and_test_map(tmp_path: Path) -> None:
    repo = tmp_path / "repo_qn"
    base = _init_git_repo(repo, {
        "scripts/target.py": b"def keep_one(x: int) -> int:\n    return x\n",
        "scripts/extra_unmapped.py": b"def extra_fn(y: int) -> int:\n    return y\n",
        "scripts/tests/test_target.py": (
            b"from scripts.target import keep_one\n"
            b"def test_keep():\n"
            b"    assert keep_one(0) == 1\n"
            b"    assert keep_one(2) == 2\n"
        ),
    })
    (repo / "scripts/target.py").write_bytes(
        b"def skip_first(z: int) -> int:\n"
        b"    if z == 0:\n"
        b"        return 1\n"
        b"    return z + 1\n\n"
        b"def keep_one(x: int) -> int:\n"
        b"    if x == 0:\n"
        b"        return 1\n"
        b"    return x\n\n"
        b"class Box:\n"
        b"    def Keep_Case(self, v: int) -> int:\n"
        b"        return v + 1\n"
        b"    def other_method(self, v: int) -> int:\n"
        b"        return v + 2\n"
    )
    (repo / "scripts/extra_unmapped.py").write_bytes(
        b"def extra_fn(y: int) -> int:\n"
        b"    if y == 0:\n"
        b"        return 1\n"
        b"    return y\n"
    )

    full_p = tmp_path / "full.json"
    assert dam.main(["--repo", str(repo), "--base", base, "--list", "--json-out", str(full_p)]) == 0
    full_doc = json.loads(full_p.read_bytes())
    assert full_doc["scope"]["qualname_filter"] == []
    assert full_doc["summary"]["out_of_scope_accepted_count"] == 0
    assert full_doc["out_of_scope_accepted"] == []
    full_muts = full_doc["mutants"]
    total_all = len(full_muts)
    assert total_all >= 10

    # Unfiltered with small cap fails with MUTANT_CAP_EXCEEDED
    rc_cap, rep_cap = dam.execute_mutation_run(
        repo=repo, scope_kind="git_diff", base_ref=base, list_only=True, max_mutants=4,
    )
    assert rc_cap == 2 and rep_cap["summary"]["reason"] == "MUTANT_CAP_EXCEEDED"

    # Filtered with --qualname keep_one + Box.Keep_* filters BEFORE cap and BEFORE --test-map unmapped check
    tmap_p = tmp_path / "tmap_qn.json"
    tmap_p.write_bytes((json.dumps({
        "schema_version": 1,
        "map": {"scripts/target.py": ["scripts/tests/test_target.py"]},
    }) + "\n").encode("utf-8"))

    sub_p = tmp_path / "sub_list.json"
    assert dam.main([
        "--repo", str(repo), "--base", base, "--list",
        "--qualname", "keep_one", "--qualname", "Box.Keep_*",
        "--test-map", str(tmap_p), "--max-mutants", "8",
        "--json-out", str(sub_p),
    ]) == 0
    sub_doc = json.loads(sub_p.read_bytes())
    assert sub_doc["scope"]["qualname_filter"] == ["keep_one", "Box.Keep_*"]
    sub_muts = sub_doc["mutants"]
    assert 0 < len(sub_muts) <= 8
    expected_pairs = [
        (m["id"], m["display_id"])
        for m in full_muts
        if m["qualname"] in {"keep_one", "Box.Keep_Case"}
    ]
    assert [(m["id"], m["display_id"]) for m in sub_muts] == expected_pairs

    # Filtered run on keep_one passes (exit 0) even with small max_mutants=5 and unmapped extra_unmapped.py
    run_p = tmp_path / "sub_run.json"
    rc_run = dam.main([
        "--repo", str(repo), "--base", base,
        "--qualname", "keep_one",
        "--test-cmd", _pytest_cmd(),
        "--test-map", str(tmap_p),
        "--max-mutants", "5",
        "--json-out", str(run_p),
        "--work-parent", str(tmp_path),
    ])
    assert rc_run == 0
    run_doc = json.loads(run_p.read_bytes())
    assert run_doc["tool_version"] == dam.TOOL_VERSION
    assert run_doc["full_run"] is True
    assert run_doc["summary"]["full_run"] is True
    assert run_doc["summary"]["verdict"] == "PASS" and run_doc["summary"]["total"] == 5 and run_doc["summary"]["caught"] == 5


def test_td136a_qualname_fail_closed_invalid_and_unmatched(tmp_path: Path) -> None:
    repo = tmp_path / "repo_qfail"
    base = _init_git_repo(repo, {"scripts/mod.py": b"def alpha(x: int) -> int:\n    return x\n"})
    (repo / "scripts/mod.py").write_bytes(b"def alpha(x: int) -> int:\n    if x == 0:\n        return 1\n    return x\n")

    # 1. Empty, whitespace, or non-str --qualname -> INVALID_ARGS (exit 2) in CLI and API, list and run
    for bad_q in ("", "   "):
        err_p = tmp_path / f"bad_q_{len(bad_q)}.json"
        assert dam.main(["--repo", str(repo), "--base", base, "--list", "--qualname", bad_q, "--json-out", str(err_p)]) == 2
        assert json.loads(err_p.read_bytes())["summary"]["reason"] == "INVALID_ARGS"
        with pytest.raises(dam.ToolError) as ei:
            dam.execute_mutation_run(repo=repo, scope_kind="git_diff", base_ref=base, test_cmd="dummy", qualnames=[bad_q])
        assert ei.value.code == "INVALID_ARGS"
    with pytest.raises(dam.ToolError) as ei_non_str:
        dam.execute_mutation_run(
            repo=repo, scope_kind="git_diff", base_ref=base, test_cmd="dummy", qualnames=[123],  # type: ignore[list-item]
        )
    assert ei_non_str.value.code == "INVALID_ARGS"

    # 2. Unmatched pattern (including case mismatch Alpha vs alpha) -> QUALNAME_UNMATCHED exit 2 (list & run)
    for pat in ("does_not_exist", "Alpha"):
        unm_list = tmp_path / f"unm_list_{pat}.json"
        assert dam.main(["--repo", str(repo), "--base", base, "--list", "--qualname", pat, "--json-out", str(unm_list)]) == 2
        d_ul = json.loads(unm_list.read_bytes())
        assert d_ul["mode"] == "list"
        assert d_ul["summary"]["exit_code"] == 2 and d_ul["summary"]["verdict"] == "ERROR"
        assert d_ul["summary"]["reason"] == "QUALNAME_UNMATCHED" and d_ul["summary"]["total"] == 0
        assert d_ul["baseline"]["executed"] is False and d_ul["baseline"]["timed_out"] is False
        assert d_ul["baseline"]["elapsed_sec"] == 0.0
        assert d_ul["stale_accepted"] == [] and d_ul["out_of_scope_accepted"] == []

        unm_run = tmp_path / f"unm_run_{pat}.json"
        assert dam.main([
            "--repo", str(repo), "--base", base,
            "--qualname", pat, "--test-cmd", "dummy", "--json-out", str(unm_run),
        ]) == 2
        d_ur = json.loads(unm_run.read_bytes())
        assert d_ur["mode"] == "run"
        assert d_ur["summary"]["exit_code"] == 2 and d_ur["summary"]["verdict"] == "ERROR"
        assert d_ur["summary"]["reason"] == "QUALNAME_UNMATCHED"

    # 3. 0-mutant diff + --qualname -> MUST fail-closed QUALNAME_UNMATCHED (exit 2), NOT PASS_NO_MUTANTS (SO N-B #2)
    repo_empty = tmp_path / "repo_qempty"
    base_e = _init_git_repo(repo_empty, {"scripts/clean.py": b"def clean() -> int:\n    return 1\n"})
    (repo_empty / "scripts/clean.py").write_bytes(b"def clean() -> int:\n    # comment only\n    return 1\n")
    unm_empty = tmp_path / "unm_empty.json"
    assert dam.main([
        "--repo", str(repo_empty), "--base", base_e,
        "--qualname", "clean", "--test-cmd", "dummy", "--json-out", str(unm_empty),
    ]) == 2
    d_ue = json.loads(unm_empty.read_bytes())
    assert d_ue["summary"]["verdict"] == "ERROR" and d_ue["summary"]["reason"] == "QUALNAME_UNMATCHED"


def test_td136a_qualname_with_accept_out_of_scope_and_stale(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = tmp_path / "repo_qacc"
    base = _init_git_repo(repo, {
        "scripts/qa.py": b"def f_a(x: int) -> int:\n    return x\n",
        "scripts/tests/test_qa.py": b"from scripts.qa import f_a\ndef test_fa():\n    assert f_a(0) == 1\n    assert f_a(2) == 2\n",
    })
    (repo / "scripts/qa.py").write_bytes(
        b"def f_a(x: int) -> int:\n"
        b"    if x == 0:\n"
        b"        return 1\n"
        b"    return x\n\n"
        b"def f_b(y: int) -> int:\n"
        b"    if y == 0:\n"
        b"        return 2\n"
        b"    return y\n"
    )
    capsys.readouterr()
    list_all = tmp_path / "all_qacc.json"
    assert dam.main(["--repo", str(repo), "--base", base, "--list", "--json-out", str(list_all)]) == 0
    assert "OUT_OF_SCOPE_ACCEPTED" not in capsys.readouterr().out
    muts = json.loads(list_all.read_bytes())["mutants"]
    mut_a = [m["id"] for m in muts if m["qualname"] == "f_a"]
    mut_b = [m["id"] for m in muts if m["qualname"] == "f_b"]
    assert mut_a and mut_b

    # Accept ID belonging to f_b while filtering --qualname f_a -> in out_of_scope_accepted, rc=0
    acc_oos = tmp_path / "acc_oos.json"
    acc_oos.write_bytes(json.dumps({
        "schema_version": 1,
        "accepted": [{"id": mut_b[0], "reason": "Excluded slice exemption", "batch": "B117-TD136A"}],
    }).encode("utf-8"))

    capsys.readouterr()
    list_sub = tmp_path / "sub_qacc.json"
    assert dam.main([
        "--repo", str(repo), "--base", base, "--list",
        "--qualname", "f_a", "--accept", str(acc_oos), "--json-out", str(list_sub),
    ]) == 0
    out_list = capsys.readouterr().out
    assert f"OUT_OF_SCOPE_ACCEPTED {mut_b[0]}" in out_list
    d_ls = json.loads(list_sub.read_bytes())
    assert d_ls["summary"]["out_of_scope_accepted_count"] == 1
    assert d_ls["out_of_scope_accepted"] == [mut_b[0]]
    assert d_ls["stale_accepted"] == []

    # Mixed in-scope (f_a) + out-of-scope (f_b) -> only mut_b[0] is in out_of_scope_accepted, stale_accepted empty
    acc_both = tmp_path / "acc_both.json"
    acc_both.write_bytes(json.dumps({
        "schema_version": 1,
        "accepted": [
            {"id": mut_a[0], "reason": "In-scope exemption", "batch": "B117-TD136A"},
            {"id": mut_b[0], "reason": "Excluded slice exemption", "batch": "B117-TD136A"},
        ],
    }).encode("utf-8"))
    list_both = tmp_path / "both_qacc.json"
    assert dam.main([
        "--repo", str(repo), "--base", base, "--list",
        "--qualname", "f_a", "--accept", str(acc_both), "--json-out", str(list_both),
    ]) == 0
    d_lb = json.loads(list_both.read_bytes())
    assert d_lb["out_of_scope_accepted"] == [mut_b[0]]
    assert mut_a[0] not in d_lb["out_of_scope_accepted"]
    assert d_lb["stale_accepted"] == []

    run_sub = tmp_path / "run_qacc.json"
    assert dam.main([
        "--repo", str(repo), "--base", base,
        "--qualname", "f_a", "--accept", str(acc_oos),
        "--test-cmd", _pytest_cmd("scripts/tests/test_qa.py"),
        "--json-out", str(run_sub), "--work-parent", str(tmp_path),
    ]) == 0
    d_rs = json.loads(run_sub.read_bytes())
    assert d_rs["summary"]["out_of_scope_accepted_count"] == 1
    assert d_rs["out_of_scope_accepted"] == [mut_b[0]]

    # Mixed out-of-scope + nonexistent ID -> still fail-closed ACCEPT_STALE_ENTRIES (exit 2)
    acc_mix = tmp_path / "acc_mix.json"
    acc_mix.write_bytes(json.dumps({
        "schema_version": 1,
        "accepted": [
            {"id": mut_b[0], "reason": "Excluded slice exemption", "batch": "B117-TD136A"},
            {"id": "M-deadbeef99", "reason": "Truly gone", "batch": "B117-OLD"},
        ],
    }).encode("utf-8"))
    stale_out = tmp_path / "stale_qacc.json"
    assert dam.main([
        "--repo", str(repo), "--base", base, "--list",
        "--qualname", "f_a", "--accept", str(acc_mix), "--json-out", str(stale_out),
    ]) == 2
    d_st = json.loads(stale_out.read_bytes())
    assert d_st["summary"]["reason"] == "ACCEPT_STALE_ENTRIES"
    assert d_st["stale_accepted"] == ["M-deadbeef99"]
    assert d_st["out_of_scope_accepted"] == [mut_b[0]]
    assert d_st["summary"]["out_of_scope_accepted_count"] == 1


def test_accept_file_invalid_variants_all_exit_2(tmp_path: Path) -> None:
    src = tmp_path / "m.py"
    src.write_bytes(b"def f(x: int) -> int:\n    return x + 1\n")
    bad_payloads = [
        b"{not json\n",
        b"[]\n",
        b'{"schema_version": 2, "accepted": []}\n',
        b'{"schema_version": 1, "accepted": {}}\n',
        b'{"schema_version": 1, "accepted": ["not-an-object"]}\n',
        b'{"schema_version": 1, "accepted": [{"id": "M-1"}]}\n',
        b'{"schema_version": 1, "accepted": [{"id": 123, "reason": "a", "batch": "B1"}]}\n',
        b'{"schema_version": 1, "accepted": [{"id": "   ", "reason": "a", "batch": "B1"}]}\n',
        b'{"schema_version": 1, "accepted": [{"id": "M-1", "reason": "   ", "batch": "B1"}]}\n',
        b'{"schema_version": 1, "accepted": [{"id": "M-1", "reason": "a", "batch": 456}]}\n',
        b'{"schema_version": 1, "accepted": [{"id": "M-1", "reason": "a", "batch": "   "}]}\n',
        b'{"schema_version": 1, "accepted": [{"id": "M-dup", "reason": "a", "batch": "B1"}, {"id": "M-dup", "reason": "b", "batch": "B2"}]}\n',
    ]
    for idx, payload in enumerate(bad_payloads):
        acc = tmp_path / f"bad_acc_{idx}.json"
        rep = tmp_path / f"bad_rep_{idx}.json"
        acc.write_bytes(payload)
        rc = dam.main([
            "--repo", str(tmp_path), "--files", "m.py", "--list",
            "--accept", str(acc), "--json-out", str(rep), "--work-parent", str(tmp_path),
        ])
        assert rc == 2
        d = json.loads(rep.read_bytes())
        assert d["summary"]["verdict"] == "ERROR"
        assert d["summary"]["exit_code"] == 2
        assert d["summary"]["reason"] == "ACCEPT_FILE_INVALID"


def test_invalid_args_test_map_invalid_target_parse_and_git_patch_errors(tmp_path: Path) -> None:
    repo = tmp_path / "repo_err"
    base = _init_git_repo(repo, {"scripts/ok.py": b"def ok(x: int) -> int:\n    return x + 1\n"})
    (repo / "scripts/broken.py").write_bytes(b"def broken(:\n    pass\n")

    # 1. INVALID_ARGS: missing --test-cmd in run mode (must exit 2, mode=run)
    rep_nocmd = tmp_path / "nocmd.json"
    rc = dam.main(["--repo", str(repo), "--files", "scripts/ok.py", "--json-out", str(rep_nocmd), "--work-parent", str(tmp_path)])
    assert rc == 2
    d = json.loads(rep_nocmd.read_bytes())
    assert d["mode"] == "run" and d["summary"]["reason"] == "INVALID_ARGS"

    # 2. INVALID_ARGS: missing scope, negative --max-mutants, broken quote
    for idx, argv in enumerate([
        ["--repo", str(repo), "--list"],
        ["--repo", str(repo), "--files", "scripts/ok.py", "--list", "--max-mutants", "-1"],
        ["--repo", str(repo), "--files", "scripts/ok.py", "--test-cmd", '"unterminated'],
    ]):
        rp = tmp_path / f"inv_{idx}.json"
        assert dam.main([*argv, "--json-out", str(rp), "--work-parent", str(tmp_path)]) == 2
        assert json.loads(rp.read_bytes())["summary"]["reason"] == "INVALID_ARGS"

    # 3. TARGET_PARSE_ERROR
    rep_parse = tmp_path / "parse.json"
    assert dam.main(["--repo", str(repo), "--files", "scripts/broken.py", "--list", "--json-out", str(rep_parse)]) == 2
    assert json.loads(rep_parse.read_bytes())["summary"]["reason"] == "TARGET_PARSE_ERROR"

    # 4. GIT_ERROR
    rep_git = tmp_path / "git_err.json"
    assert dam.main(["--repo", str(repo), "--base", "nonexistent_ref_xyz", "--list", "--json-out", str(rep_git)]) == 2
    assert json.loads(rep_git.read_bytes())["summary"]["reason"] == "GIT_ERROR"

    # 5. PATCH_ERROR (missing file + unapplicable patch)
    rep_pm = tmp_path / "patch_missing.json"
    assert dam.main(["--repo", str(repo), "--patch", str(tmp_path / "no.patch"), "--list", "--json-out", str(rep_pm)]) == 2
    assert json.loads(rep_pm.read_bytes())["summary"]["reason"] == "PATCH_ERROR"

    bad_patch = tmp_path / "bad.patch"
    bad_patch.write_bytes(
        b"diff --git a/scripts/ok.py b/scripts/ok.py\n--- a/scripts/ok.py\n+++ b/scripts/ok.py\n"
        b"@@ -99,1 +99,1 @@\n-does not exist\n+nope\n"
    )
    rep_pb = tmp_path / "patch_bad.json"
    assert dam.main(["--repo", str(repo), "--patch", str(bad_patch), "--list", "--json-out", str(rep_pb)]) == 2
    assert json.loads(rep_pb.read_bytes())["summary"]["reason"] == "PATCH_ERROR"

    # 6. TEST_MAP_INVALID
    for idx, raw_tm in enumerate([
        b"{bad\n",
        b'{"schema_version": 2, "map": {}}\n',
        b'{"schema_version": 1, "map": {"scripts/ok.py": []}}\n',
        b'{"schema_version": 1, "map": {"scripts/ok.py": ["t.py"]}, "default": []}\n',
    ]):
        tm = tmp_path / f"tm_{idx}.json"
        rp = tmp_path / f"tm_rep_{idx}.json"
        tm.write_bytes(raw_tm)
        assert dam.main(["--repo", str(repo), "--files", "scripts/ok.py", "--list", "--test-map", str(tm), "--json-out", str(rp)]) == 2
        assert json.loads(rp.read_bytes())["summary"]["reason"] == "TEST_MAP_INVALID"


def test_pass_no_mutants_skips_baseline_and_exits_0(tmp_path: Path) -> None:
    repo = tmp_path / "repo_nomut"
    base = _init_git_repo(repo, {"scripts/only_comment.py": b"# old\n"})
    (repo / "scripts/only_comment.py").write_bytes(b"# new comment only\n")
    rep_p = tmp_path / "nomut.json"
    # Deliberately failing --test-cmd proves baseline is skipped when total == 0
    rc = dam.main([
        "--repo", str(repo), "--base", base,
        "--test-cmd", '{python} -c "import sys; sys.exit(9)"',
        "--json-out", str(rep_p), "--work-parent", str(tmp_path),
    ])
    assert rc == 0
    d = json.loads(rep_p.read_bytes())
    assert d["summary"]["total"] == 0
    assert d["summary"]["exit_code"] == 0
    assert d["summary"]["verdict"] == "PASS_NO_MUTANTS"
    assert d["summary"]["reason"] == "NO_MUTANTS"
    assert d["baseline"]["executed"] is False


def test_all_14_operators_collected_and_valid() -> None:
    code = (
        '"""Module docstring ignored."""\n'
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    X: int = 1\n"
        "def f(a: int, b: int, items: list[int], flag: bool) -> int:\n"
        '    """Function docstring ignored."""\n'
        "    if a == 0:\n"
        "        return 1\n"
        "    if a < 5:\n"
        "        a += 2\n"
        "    if a in items and (flag is True or not flag):\n"
        "        items.append(a + 3)\n"
        "    if flag:\n"
        '        print("noise" + str(a))\n'
        "    while False:\n"
        "        break\n"
        "    res = a if flag else 0\n"
        "    return res\n"
        'if __name__ == "__main__":\n'
        "    f(1, 2, [], False)\n"
    ).encode("utf-8")
    muts, skipped, invalid = dam.collect_mutants_for_file("scripts/mod.py", code, None)
    assert invalid == 0
    assert skipped >= 4  # 2 docstrings + TYPE_CHECKING + print + __main__
    ops_seen = {m.op for m in muts}
    expected_ops = {
        "CMP_EQ_NE",
        "CMP_BOUNDARY",
        "CMP_IN_NOTIN",
        "CMP_IS_ISNOT",
        "BOOL_AND_OR",
        "BOOL_DROP_OPERAND",
        "UNARY_DROP_NOT",
        "IF_COND_FALSE",
        "IF_NEGATE_COND",
        "CONST_BOOL_FLIP",
        "CONST_INT_DELTA",
        "RET_NONE_OR_EMPTY",
        "AUG_OR_BIN_ARITH",
        "STMT_CALL_DELETE",
    }
    assert ops_seen == expected_ops
    assert all(m.id.startswith("M-") and len(m.id) == 12 for m in muts)
    assert all("::" in m.display_id and "#" in m.display_id for m in muts)
    # Never mutate while False -> True
    while_muts = [m for m in muts if m.lineno == 15]
    assert while_muts == []


def test_raise_and_logging_args_and_string_concat_skipped() -> None:
    code = (
        "import logging\n"
        "logger = logging.getLogger(__name__)\n"
        "def g(x: int) -> str:\n"
        "    if x == 0:\n"
        '        raise ValueError("bad value " + str(1 == 1))\n'
        '    logger.info("val=%s", x + 1)\n'
        '    return "a" + "b"\n'
    ).encode("utf-8")
    muts, skipped, invalid = dam.collect_mutants_for_file("scripts/g.py", code, None)
    assert invalid == 0
    assert skipped >= 2  # raise + logger.info
    assert not any(m.op == "AUG_OR_BIN_ARITH" for m in muts)
    assert not any(m.lineno == 5 for m in muts)
    assert not any(m.lineno == 6 for m in muts)


def test_unchanged_outer_if_not_mutated_when_only_body_changed(tmp_path: Path) -> None:
    repo = tmp_path / "repo_scope"
    v1 = (
        "def h(x: int, y: int) -> int:\n"
        "    if x > 10:\n"
        "        return y + 1\n"
        "    return 0\n"
    ).encode("utf-8")
    base = _init_git_repo(repo, {
        "scripts/h.py": v1,
        "scripts/tests/test_h.py": b"from scripts.h import h\ndef test_h():\n    assert h(20, 3) == 4\n",
    })
    v2 = (
        "def h(x: int, y: int) -> int:\n"
        "    if x > 10:\n"
        "        return y + 2\n"
        "    return 0\n"
    ).encode("utf-8")
    (repo / "scripts/h.py").write_bytes(v2)
    rc, rep = dam.execute_mutation_run(
        repo=repo,
        scope_kind="git_diff",
        base_ref=base,
        list_only=True,
        work_parent=tmp_path,
    )
    assert rc == 0
    assert rep["summary"]["total"] > 0
    assert all(m["lineno"] == 3 for m in rep["mutants"])


def test_boundary_survived_exits_1_and_killed_exits_0(tmp_path: Path) -> None:
    repo2 = tmp_path / "repo_surv2"
    base2 = _init_git_repo(repo2, {
        "scripts/b2.py": b"def check(x: int) -> bool:\n    return False\n",
        "scripts/tests/test_b2.py": b"from scripts.b2 import check\ndef test_check():\n    assert check(10) is True\n    assert check(1) is False\n",
    })
    (repo2 / "scripts/b2.py").write_bytes(b"def check(x: int) -> bool:\n    return x >= 5\n")
    rep_surv = tmp_path / "surv.json"
    rc_surv = dam.main([
        "--repo", str(repo2), "--base", base2,
        "--test-cmd", _pytest_cmd("scripts/tests/test_b2.py"),
        "--json-out", str(rep_surv),
        "--work-parent", str(tmp_path),
    ])
    assert rc_surv == 1
    data = json.loads(rep_surv.read_bytes())
    assert data["summary"]["exit_code"] == 1
    assert data["summary"]["verdict"] == "FAIL"
    assert data["summary"]["reason"] == "MUTANTS_SURVIVED"
    assert data["summary"]["survived"] >= 1
    assert any(m["op"] == "CMP_BOUNDARY" and m["status"] == "SURVIVED" for m in data["mutants"])

    (repo2 / "scripts/tests/test_b2.py").write_bytes(
        b"from scripts.b2 import check\ndef test_check():\n    assert check(10) is True\n    assert check(5) is True\n    assert check(4) is False\n"
    )
    rep_pass = tmp_path / "pass.json"
    rc_pass = dam.main([
        "--repo", str(repo2), "--base", base2,
        "--test-cmd", _pytest_cmd("scripts/tests/test_b2.py"),
        "--json-out", str(rep_pass),
        "--work-parent", str(tmp_path),
    ])
    assert rc_pass == 0
    dp = json.loads(rep_pass.read_bytes())
    assert dp["summary"]["exit_code"] == 0
    assert dp["summary"]["verdict"] == "PASS"
    assert dp["summary"]["reason"] == "OK"
    assert dp["summary"]["survived"] == 0 and dp["summary"]["caught"] == dp["summary"]["total"]


def test_infinite_loop_mutant_caught_timeout(tmp_path: Path) -> None:
    repo2 = tmp_path / "repo_to2"
    base2 = _init_git_repo(repo2, {
        "scripts/cnt.py": b"def countdown(n: int) -> int:\n    return 0\n",
        "scripts/tests/test_cnt.py": b"from scripts.cnt import countdown\ndef test_cnt():\n    assert countdown(2) == 0\n",
    })
    (repo2 / "scripts/cnt.py").write_bytes(
        b"def countdown(n: int) -> int:\n    while n > 0:\n        n -= 1\n    return n\n"
    )
    rep_p2 = tmp_path / "to2.json"
    rc = dam.main([
        "--repo", str(repo2), "--base", base2,
        "--test-cmd", _pytest_cmd("scripts/tests/test_cnt.py"),
        "--per-mutant-timeout", "2.0",
        "--json-out", str(rep_p2),
        "--work-parent", str(tmp_path),
    ])
    assert rc == 1
    d2 = json.loads(rep_p2.read_bytes())
    assert d2["baseline"]["rc"] == 0
    assert d2["summary"]["caught_timeout"] >= 1
    assert d2["summary"]["verdict"] == "FAIL" and d2["summary"]["reason"] == "MUTANTS_CAUGHT_TIMEOUT"
    assert any(m["op"] == "AUG_OR_BIN_ARITH" and m["status"] == "CAUGHT_TIMEOUT" for m in d2["mutants"])


def test_c2_resolve_mutation_outcome_and_cache_key_separation() -> None:
    assert dam._resolve_mutation_outcome(survived_cnt=0, timeout_cnt=0, allow_timeout_dev=False) == (0, "PASS", "OK")
    assert dam._resolve_mutation_outcome(survived_cnt=1, timeout_cnt=0, allow_timeout_dev=False) == (1, "FAIL", "MUTANTS_SURVIVED")
    assert dam._resolve_mutation_outcome(survived_cnt=0, timeout_cnt=1, allow_timeout_dev=False) == (1, "FAIL", "MUTANTS_CAUGHT_TIMEOUT")
    assert dam._resolve_mutation_outcome(survived_cnt=1, timeout_cnt=2, allow_timeout_dev=False) == (1, "FAIL", "MUTANTS_SURVIVED_AND_TIMEOUT")
    assert dam._resolve_mutation_outcome(survived_cnt=0, timeout_cnt=1, allow_timeout_dev=True) == (0, "TIMEOUT_ALLOWED_DEV", "TIMEOUT_ALLOWED_DEV")
    assert dam._resolve_mutation_outcome(survived_cnt=1, timeout_cnt=1, allow_timeout_dev=True) == (1, "FAIL", "MUTANTS_SURVIVED_AND_TIMEOUT")
    base_kw = dict(
        base_oid="a" * 40, scope_kind="diff", author_bytes={"scripts/a.py": b"x=1\n"},
        related_files_sha={}, qualnames=[], test_map_bytes=b"", accept_bytes=b"",
        cmd_template=["{python}", "-m", "pytest"], max_mutants=100, per_mutant_timeout=30.0,
        include_globs=[], exclude_globs=[], tool_sha="d" * 64, caller_tool_sha="e" * 64,
        lockfiles_sha={}, installed_pkgs_sha="f" * 64, encoding_env={},
    )
    assert dam.compute_cache_key(**base_kw) == dam.compute_cache_key(**base_kw, allow_timeout_dev=False)
    assert dam.compute_cache_key(**base_kw, allow_timeout_dev=False) != dam.compute_cache_key(**base_kw, allow_timeout_dev=True)


def test_c2_main_stdout_verdict_labels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    for rc_v, verdict, reason, want in (
        (0, "PASS", "OK", "DIFF_AST_MUTATE PASS "),
        (1, "FAIL", "MUTANTS_CAUGHT_TIMEOUT", "DIFF_AST_MUTATE FAIL "),
        (0, "TIMEOUT_ALLOWED_DEV", "TIMEOUT_ALLOWED_DEV", "DIFF_AST_MUTATE TIMEOUT_ALLOWED_DEV "),
        (2, "ERROR", "BOOM", "DIFF_AST_MUTATE ERROR "),
    ):
        rep = {"mode": "run", "summary": {"total": 1, "caught": 0, "caught_timeout": 1 if "TIMEOUT" in verdict else 0, "survived": 0, "accepted": 0, "invalid": 0, "exit_code": rc_v, "verdict": verdict, "reason": reason}, "mutants": [], "stale_accepted": [], "unnecessary_accepted": [], "out_of_scope_accepted": []}
        monkeypatch.setattr(dam, "execute_mutation_run", lambda **_kw: (rc_v, rep))
        assert dam.main(["--repo", str(tmp_path), "--files", "scripts/a.py", "--test-cmd", "dummy", "--work-parent", str(tmp_path)]) == rc_v
        assert capsys.readouterr().out.startswith(want)


def test_mutant_cap_exceeded_fails_closed(tmp_path: Path) -> None:
    repo = tmp_path / "repo_cap"
    base = _init_git_repo(repo, {
        "scripts/cap.py": b"def c(x: int) -> int:\n    return 0\n",
    })
    (repo / "scripts/cap.py").write_bytes(
        b"def c(x: int) -> int:\n    if x == 1 or x == 2:\n        return x + 3\n    return 0\n"
    )
    rep_p = tmp_path / "cap.json"
    rc = dam.main([
        "--repo", str(repo), "--base", base,
        "--list", "--max-mutants", "2",
        "--json-out", str(rep_p),
        "--work-parent", str(tmp_path),
    ])
    assert rc == 2
    data = json.loads(rep_p.read_bytes())
    assert data["summary"]["reason"] == "MUTANT_CAP_EXCEEDED"
    assert data["summary"]["total"] > 2


def test_caller_repo_untouched_and_temp_cleaned(tmp_path: Path) -> None:
    repo = tmp_path / "repo_clean"
    base = _init_git_repo(repo, {
        "scripts/u.py": b"def u(x: int) -> int:\n    return 0\n",
        "scripts/tests/test_u.py": b"from scripts.u import u\ndef test_u():\n    assert u(3) == 4\n",
    })
    src = b"def u(x: int) -> int:\n    return x + 1\n"
    (repo / "scripts/u.py").write_bytes(src)
    wp = tmp_path / "work_iso"
    wp.mkdir()
    before_status = subprocess.check_output(["git", "-C", str(repo), "status", "--porcelain"], text=True)
    rc = dam.main([
        "--repo", str(repo), "--base", base,
        "--test-cmd", _pytest_cmd("scripts/tests/test_u.py"),
        "--work-parent", str(wp),
    ])
    assert rc == 0
    after_status = subprocess.check_output(["git", "-C", str(repo), "status", "--porcelain"], text=True)
    assert after_status == before_status
    assert (repo / "scripts/u.py").read_bytes() == src
    assert list(wp.iterdir()) == []


def test_windows_patch_crlf_and_backslash_files_deterministic(tmp_path: Path) -> None:
    repo = tmp_path / "repo_win"
    _init_git_repo(repo, {
        "scripts/w.py": b"def w(a: int) -> bool:\n    return False\n",
    })
    patch = tmp_path / "win.patch"
    patch.write_bytes(
        b"diff --git a/scripts/w.py b/scripts/w.py\n"
        b"--- a/scripts/w.py\n"
        b"+++ b/scripts/w.py\n"
        b"@@ -1,2 +1,2 @@\n"
        b" def w(a: int) -> bool:\n"
        b"-    return False\n"
        b"+    return a == 7\n"
    )
    out1 = tmp_path / "l1.json"
    out2 = tmp_path / "l2.json"
    rc1 = dam.main(["--repo", str(repo), "--patch", str(patch), "--list", "--json-out", str(out1)])
    (repo / "scripts/w.py").write_bytes(b"def w(a: int) -> bool:\n    return a == 7\n")
    rc2 = dam.main(["--repo", str(repo), "--files", "scripts\\w.py", "--list", "--json-out", str(out2)])
    assert rc1 == 0 and rc2 == 0
    d1 = json.loads(out1.read_bytes())
    d2 = json.loads(out2.read_bytes())
    assert d1["schema_version"] == 1 and d1["tool"] == "diff_ast_mutate.py"
    assert [m["id"] for m in d1["mutants"]] == [m["id"] for m in d2["mutants"]]

    crlf_py = repo / "scripts/crlf_mod.py"
    crlf_py.write_bytes(b"def cr(x: int) -> int:\r\n    return x + 1\r\n")
    out3 = tmp_path / "l3.json"
    rc3 = dam.main(["--repo", str(repo), "--files", "scripts\\crlf_mod.py", "--list", "--json-out", str(out3)])
    assert rc3 == 0
    assert json.loads(out3.read_bytes())["summary"]["total"] >= 2


def test_so_neg1_single_condition_guard_untested_caught_by_if_cond_false(tmp_path: Path) -> None:
    repo = tmp_path / "repo_guard"
    base = _init_git_repo(repo, {
        "scripts/guard.py": b"def validate(x: int) -> int:\n    return x\n",
        "scripts/tests/test_guard.py": b"from scripts.guard import validate\ndef test_ok():\n    assert validate(5) == 5\n",
    })
    (repo / "scripts/guard.py").write_bytes(
        b"def validate(x: int) -> int:\n"
        b"    if x == 0:\n"
        b'        raise ValueError("zero")\n'
        b"    return x\n"
    )
    rep_p = tmp_path / "guard.json"
    rc = dam.main([
        "--repo", str(repo), "--base", base,
        "--test-cmd", _pytest_cmd("scripts/tests/test_guard.py"),
        "--json-out", str(rep_p),
        "--work-parent", str(tmp_path),
    ])
    assert rc == 1
    data = json.loads(rep_p.read_bytes())
    assert any(m["op"] == "IF_COND_FALSE" and m["status"] == "SURVIVED" for m in data["mutants"])


def test_so_neg2_accept_exemption_valid_and_stale_fail_closed(tmp_path: Path) -> None:
    repo = tmp_path / "repo_acc"
    base = _init_git_repo(repo, {
        "scripts/acc.py": b"def f(x: int) -> int:\n    return 0\n",
        "scripts/tests/test_acc.py": (
            b"from scripts.acc import f\n"
            b"def test_f():\n"
            b"    assert f(10) == 10\n"
            b"    assert f(4) == 4\n"
        ),
    })
    (repo / "scripts/acc.py").write_bytes(
        b"def f(x: int) -> int:\n"
        b"    if x >= 5:\n"
        b"        return x\n"
        b"    return x\n"
    )
    list_p = tmp_path / "acc_list.json"
    assert dam.main(["--repo", str(repo), "--base", base, "--list", "--json-out", str(list_p)]) == 0
    muts = json.loads(list_p.read_bytes())["mutants"]
    acc_p = tmp_path / "accept.json"
    acc_doc = {
        "schema_version": 1,
        "accepted": [
            {"id": m["id"], "reason": "Equivalent for test", "batch": "B117-TD134-DIFF-AST-MUTATE-R2-261125"}
            for m in muts
        ],
    }
    acc_p.write_bytes((json.dumps(acc_doc, indent=2) + "\n").encode("utf-8"))
    run_p = tmp_path / "acc_run.json"
    rc = dam.main([
        "--repo", str(repo), "--base", base,
        "--test-cmd", _pytest_cmd("scripts/tests/test_acc.py"),
        "--accept", str(acc_p),
        "--json-out", str(run_p),
        "--work-parent", str(tmp_path),
    ])
    assert rc == 0
    d = json.loads(run_p.read_bytes())
    assert d["summary"]["survived"] == 0
    assert d["summary"]["accepted"] >= 1
    assert d["summary"]["caught"] >= 1
    assert d["summary"]["unnecessary_accepted_count"] == d["summary"]["caught"]
    acc_recs = [m for m in d["mutants"] if m["status"] == "ACCEPTED"]
    assert acc_recs and all(m["accept_reason"] == "Equivalent for test" and m["accept_batch"] == "B117-TD134-DIFF-AST-MUTATE-R2-261125" for m in acc_recs)

    stale_p = tmp_path / "stale_accept.json"
    stale_p.write_bytes((json.dumps({
        "schema_version": 1,
        "accepted": [{"id": "M-deadbeef00", "reason": "Old id", "batch": "B117-OLD"}],
    }) + "\n").encode("utf-8"))
    stale_rep = tmp_path / "stale_rep.json"
    rc_stale = dam.main([
        "--repo", str(repo), "--base", base, "--list",
        "--accept", str(stale_p), "--json-out", str(stale_rep),
    ])
    assert rc_stale == 2
    assert json.loads(stale_rep.read_bytes())["summary"]["reason"] == "ACCEPT_STALE_ENTRIES"


def test_so_neg3_offset_free_id_unchanged_after_unrelated_lines_inserted(tmp_path: Path) -> None:
    fn_src = (
        "def target_fn(val: int) -> int:\n"
        "    if val == 0:\n"
        "        return 1\n"
        "    return val + 2\n"
    )
    v1 = ("def helper_before() -> int:\n    return 0\n\n" + fn_src).encode("utf-8")
    v2 = (
        "# Added header comment\n\n\n"
        "def another_helper(z: int) -> int:\n"
        "    if z == 0:\n"
        "        return 9\n"
        "    return z\n\n\n"
        + fn_src
    ).encode("utf-8")
    m1, _, _ = dam.collect_mutants_for_file("scripts/stable.py", v1, None)
    m2, _, _ = dam.collect_mutants_for_file("scripts/stable.py", v2, None)
    id1 = [(m.display_id, m.id) for m in m1 if m.qualname == "target_fn"]
    id2 = [(m.display_id, m.id) for m in m2 if m.qualname == "target_fn"]
    assert len(id1) >= 4
    assert id1 == id2


def test_so_neg4_missing_git_fails_baseline_exit_2_whereas_preserved_git_passes(tmp_path: Path) -> None:
    repo = tmp_path / "repo_git"
    test_body = (
        b"import subprocess\n"
        b"from pathlib import Path\n"
        b"from scripts.gmod import check_pos\n"
        b"def test_git_and_logic():\n"
        b"    rc = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=str(Path(__file__).resolve().parents[2])).returncode\n"
        b"    assert rc == 0\n"
        b"    assert check_pos(1) is True\n"
        b"    assert check_pos(0) is False\n"
    )
    base = _init_git_repo(repo, {
        "scripts/gmod.py": b"def check_pos(x: int) -> bool:\n    return False\n",
        "scripts/tests/test_gmod.py": test_body,
    })
    (repo / "scripts/gmod.py").write_bytes(b"def check_pos(x: int) -> bool:\n    return x > 0\n")

    rc_ok, rep_ok = dam.execute_mutation_run(
        repo=repo,
        scope_kind="git_diff",
        base_ref=base,
        test_cmd=_pytest_cmd("scripts/tests/test_gmod.py"),
        work_parent=tmp_path,
        preserve_git=True,
    )
    assert rep_ok["baseline"]["rc"] == 0
    assert rep_ok["summary"]["total"] >= 1
    assert rc_ok == 0

    rc_nogit, rep_nogit = dam.execute_mutation_run(
        repo=repo,
        scope_kind="git_diff",
        base_ref=base,
        test_cmd=_pytest_cmd("scripts/tests/test_gmod.py"),
        work_parent=tmp_path,
        preserve_git=False,
    )
    assert rc_nogit == 2
    assert rep_nogit["summary"]["verdict"] == "ERROR"
    assert rep_nogit["summary"]["exit_code"] == 2
    assert rep_nogit["summary"]["reason"] == "BASELINE_FAILED"
    assert rep_nogit["summary"]["caught"] == 0
    assert all(m["status"] == "NOT_RUN" for m in rep_nogit["mutants"])


def test_test_map_routing_and_unmapped_fail_closed(tmp_path: Path) -> None:
    repo = tmp_path / "repo_map"
    base = _init_git_repo(repo, {
        "scripts/m1.py": b"def m1(x: int) -> bool:\n    return False\n",
        "scripts/tests/test_m1.py": b"from scripts.m1 import m1\ndef test_m1():\n    assert m1(1) is True\n    assert m1(0) is False\n",
        "scripts/tests/test_fail.py": b"def test_bad():\n    assert False\n",
    })
    (repo / "scripts/m1.py").write_bytes(b"def m1(x: int) -> bool:\n    return x > 0\n")
    tmap = tmp_path / "tmap.json"
    tmap.write_bytes((json.dumps({
        "schema_version": 1,
        "map": {"scripts/m1.py": ["scripts/tests/test_m1.py"]},
    }) + "\n").encode("utf-8"))
    rc = dam.main([
        "--repo", str(repo), "--base", base,
        "--test-cmd", _pytest_cmd(),
        "--test-map", str(tmap),
        "--work-parent", str(tmp_path),
    ])
    assert rc == 0

    tmap2 = tmp_path / "tmap2.json"
    tmap2.write_bytes((json.dumps({"schema_version": 1, "map": {"scripts/other.py": ["scripts/tests/test_m1.py"]}}) + "\n").encode("utf-8"))
    rep_unm = tmp_path / "unm.json"
    rc_unm = dam.main([
        "--repo", str(repo), "--base", base,
        "--test-cmd", _pytest_cmd(),
        "--test-map", str(tmap2),
        "--json-out", str(rep_unm),
        "--work-parent", str(tmp_path),
    ])
    assert rc_unm == 2
    assert json.loads(rep_unm.read_bytes())["summary"]["reason"] == "TEST_MAP_UNMAPPED"

    tmap3 = tmp_path / "tmap3.json"
    tmap3.write_bytes((json.dumps({
        "schema_version": 1,
        "map": {"scripts/other.py": ["scripts/tests/test_fail.py"]},
        "default": ["scripts/tests/test_m1.py"],
    }) + "\n").encode("utf-8"))
    rc_def = dam.main([
        "--repo", str(repo), "--base", base,
        "--test-cmd", _pytest_cmd(),
        "--test-map", str(tmap3),
        "--work-parent", str(tmp_path),
    ])
    assert rc_def == 0

# --- TD-136b (N1): Table-driven exit-2 precedence order lock matching diff_ast_mutate.py 1.1.0 ---


def test_td144a_discover_changed_qualnames_preserved_under_filter(tmp_path: Path) -> None:
    repo = tmp_path / "repo_qn_disc"
    base = _init_git_repo(repo, {"scripts/mod.py": b"def a(x: int) -> int:\n    return x\n"})
    (repo / "scripts/mod.py").write_bytes(
        b"def a(x: int) -> int:\n    if x == 0:\n        return 1\n    return x + 1\n\n"
        b"def b(y: int) -> int:\n    return y + 2\n"
    )
    rep = tmp_path / "disc_list.json"
    rc = dam.main([
        "--repo", str(repo), "--base", base, "--list",
        "--qualname", "a", "--json-out", str(rep),
    ])
    assert rc == 0
    doc = json.loads(rep.read_bytes())
    assert doc["scope"]["qualname_filter"] == ["a"]
    assert doc["scope"]["touched_qualnames"] == ["a", "b"]
    assert set(doc["scope"]["qualname_counts"]) == {"a", "b"}
    assert doc["scope"]["qualname_counts"]["a"] > 0 and doc["scope"]["qualname_counts"]["b"] > 0
    assert {m["qualname"] for m in doc["mutants"]} == {"a"}


def test_td144a_only_survived_from_s5_checks_and_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = tmp_path / "repo_surv_only"
    base = _init_git_repo(repo, {
        "scripts/smod.py": b"def f(x: int) -> int:\n    return 0\n",
        "scripts/other.py": b"def g(y: int) -> int:\n    return 0\n",
        "scripts/tests/test_smod.py": b"from scripts.smod import f\ndef test_f():\n    assert f(5) == 5\n",
    })
    (repo / "scripts/smod.py").write_bytes(
        b"def f(x: int) -> int:\n    if x == 0:\n        return 99\n    return x\n"
    )
    capsys.readouterr()
    full_p = tmp_path / "full_surv.json"
    rc_full = dam.main([
        "--repo", str(repo), "--base", base,
        "--test-cmd", _pytest_cmd("scripts/tests/test_smod.py"),
        "--json-out", str(full_p), "--work-parent", str(tmp_path),
    ])
    assert rc_full == 1
    out_full = capsys.readouterr().out
    assert "full_run=false" not in out_full
    full_doc = json.loads(full_p.read_bytes())
    assert full_doc["full_run"] is True and full_doc["summary"]["full_run"] is True
    survived_ids = [m["id"] for m in full_doc["mutants"] if m["status"] == "SURVIVED"]
    assert len(survived_ids) >= 1 and len(survived_ids) < full_doc["summary"]["total"]

    # Mutually exclusive with --list and --cache-dir -> INVALID_ARGS exit 2
    ext_c = tmp_path / "ext_c"
    for bad_argv in (
        ["--repo", str(repo), "--base", base, "--list", "--only-survived-from", str(full_p)],
        ["--repo", str(repo), "--base", base, "--test-cmd", "dummy", "--cache-dir", str(ext_c), "--only-survived-from", str(full_p)],
    ):
        err_p = tmp_path / f"err_{len(bad_argv)}.json"
        assert dam.main([*bad_argv, "--json-out", str(err_p)]) == 2
        assert json.loads(err_p.read_bytes())["summary"]["reason"] == "INVALID_ARGS"

    # Rerun ONLY survived mutants before fixing test -> exits 1, full_run=False, CLI prints full_run=false
    capsys.readouterr()
    sub1_p = tmp_path / "sub_surv1.json"
    rc_sub1 = dam.main([
        "--repo", str(repo), "--base", base,
        "--only-survived-from", str(full_p),
        "--test-cmd", _pytest_cmd("scripts/tests/test_smod.py"),
        "--json-out", str(sub1_p), "--work-parent", str(tmp_path),
    ])
    assert rc_sub1 == 1
    assert "full_run=false" in capsys.readouterr().out
    d_sub1 = json.loads(sub1_p.read_bytes())
    assert d_sub1["full_run"] is False and d_sub1["summary"]["full_run"] is False
    assert [m["id"] for m in d_sub1["mutants"]] == survived_ids

    # Fix test -> rerun ONLY survived mutants passes with full_run=False
    (repo / "scripts/tests/test_smod.py").write_bytes(
        b"from scripts.smod import f\ndef test_f():\n    assert f(0) == 99\n    assert f(5) == 5\n"
    )
    sub2_p = tmp_path / "sub_surv2.json"
    assert dam.main([
        "--repo", str(repo), "--base", base,
        "--only-survived-from", str(full_p),
        "--test-cmd", _pytest_cmd("scripts/tests/test_smod.py"),
        "--json-out", str(sub2_p), "--work-parent", str(tmp_path),
    ]) == 0
    d_sub2 = json.loads(sub2_p.read_bytes())
    assert d_sub2["full_run"] is False and d_sub2["summary"]["verdict"] == "PASS"

    # Zero SURVIVED in source -> PASS_NO_MUTANTS exit 0, still full_run=False
    sub3_p = tmp_path / "sub_nomut.json"
    assert dam.main([
        "--repo", str(repo), "--base", base,
        "--only-survived-from", str(sub2_p),
        "--test-cmd", _pytest_cmd("scripts/tests/test_smod.py"),
        "--json-out", str(sub3_p), "--work-parent", str(tmp_path),
    ]) == 0
    d_sub3 = json.loads(sub3_p.read_bytes())
    assert d_sub3["full_run"] is False and d_sub3["summary"]["verdict"] == "PASS_NO_MUTANTS"

    # S5 negative controls -> all must fail with SURVIVED_SOURCE_INVALID exit 2
    list_src = tmp_path / "list_src.json"
    assert dam.main(["--repo", str(repo), "--base", base, "--list", "--json-out", str(list_src)]) == 0
    bad_mutations = [
        ("missing_file", None),
        ("bad_json", b"{not json"),
        ("mode_list", json.loads(list_src.read_bytes())),
        ("wrong_tool_sha", {**full_doc, "tool_sha256": "0" * 64}),
        ("wrong_base_oid", {**full_doc, "scope": {**full_doc["scope"], "base_oid": "0" * 40}}),
        ("wrong_scope_kind", {**full_doc, "scope": {**full_doc["scope"], "kind": "files"}}),
        ("wrong_changed_files", {**full_doc, "scope": {**full_doc["scope"], "changed_files": ["scripts/other.py"]}}),
        ("wrong_qualname", {**full_doc, "scope": {**full_doc["scope"], "qualname_filter": ["f"]}}),
        ("unknown_id", {**full_doc, "mutants": [{"id": "M-deadbeef99", "status": "SURVIVED"}]}),
    ]
    for label, payload in bad_mutations:
        sp = tmp_path / f"bad_src_{label}.json"
        if isinstance(payload, bytes):
            sp.write_bytes(payload)
        elif payload is not None:
            sp.write_bytes(json.dumps(payload).encode("utf-8"))
        out_p = tmp_path / f"bad_out_{label}.json"
        rc_b = dam.main([
            "--repo", str(repo), "--base", base,
            "--only-survived-from", str(sp),
            "--test-cmd", _pytest_cmd("scripts/tests/test_smod.py"),
            "--json-out", str(out_p), "--work-parent", str(tmp_path),
        ])
        assert rc_b == 2, f"Expected exit 2 for {label}, got {rc_b}"
        assert json.loads(out_p.read_bytes())["summary"]["reason"] == "SURVIVED_SOURCE_INVALID"


def test_td144a_parallel_workers_windows_isolation_and_order(tmp_path: Path) -> None:
    repo = tmp_path / "repo_par"
    base = _init_git_repo(repo, {
        "scripts/pmod.py": b"def calc(x: int) -> int:\n    return 0\n",
        "scripts/tests/test_pmod.py": (
            b"import os, sys\n"
            b"from pathlib import Path\n"
            b"from scripts.pmod import calc\n"
            b"def test_calc_and_iso(tmp_path: Path):\n"
            b"    assert os.environ.get('PYTHONDONTWRITEBYTECODE') == '1'\n"
            b"    assert Path(os.environ['TEMP']) == Path(os.environ['TMP']) == Path(os.environ['TMPDIR'])\n"
            b"    assert Path(os.environ['TEMP']).is_dir()\n"
            b"    assert Path(os.environ['TEMP']).name.startswith(('tmp_w', 'hhai-mutate-tmp-'))\n"
            b"    assert tmp_path.parent == Path(os.environ['TEMP']) / 'bt'\n"
            b"    (tmp_path / 'probe.txt').write_text(os.environ.get('TEMP', ''), encoding='utf-8')\n"
            b"    assert calc(0) == 10\n"
            b"    assert calc(2) == 4\n"
        ),
    })
    (repo / "scripts/pmod.py").write_bytes(
        b"def calc(x: int) -> int:\n    if x == 0:\n        return 10\n    return x + 2\n"
    )
    rep1 = tmp_path / "w1.json"
    rep2 = tmp_path / "w2.json"
    rc1 = dam.main([
        "--repo", str(repo), "--base", base, "--workers", "1",
        "--test-cmd", _pytest_cmd("scripts/tests/test_pmod.py"),
        "--json-out", str(rep1), "--work-parent", str(tmp_path),
    ])
    rc2 = dam.main([
        "--repo", str(repo), "--base", base, "--workers", "2",
        "--test-cmd", _pytest_cmd("scripts/tests/test_pmod.py"),
        "--json-out", str(rep2), "--work-parent", str(tmp_path),
    ])
    assert rc1 == 0 and rc2 == 0
    d1 = json.loads(rep1.read_bytes())
    d2 = json.loads(rep2.read_bytes())
    assert d1["workers"] == 1 and d2["workers"] == 2
    assert [(m["id"], m["display_id"], m["status"]) for m in d1["mutants"]] == [
        (m["id"], m["display_id"], m["status"]) for m in d2["mutants"]
    ]
    assert d1["summary"]["total"] == d2["summary"]["total"] >= 4
    assert d1["summary"]["caught"] == d2["summary"]["caught"] == d1["summary"]["total"]
    assert not list(tmp_path.glob("hhai-mutate-*"))


def test_td144a_m3_cache_hit_invalidation_corruption_and_bounds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    repo = tmp_path / "repo_cache"
    base = _init_git_repo(repo, {
        "uv.lock": b"version = 1\n",
        "scripts/cmod.py": b"def cfn(x: int) -> int:\n    return 0\n",
        "scripts/tests/test_cmod.py": b"from scripts.cmod import cfn\ndef test_cfn():\n    assert cfn(5) == 6\n",
    })
    (repo / "scripts/cmod.py").write_bytes(b"def cfn(x: int) -> int:\n    return x + 1\n")

    # Reject cache_dir inside repo
    bad_rep = tmp_path / "bad_c.json"
    assert dam.main([
        "--repo", str(repo), "--base", base,
        "--test-cmd", _pytest_cmd("scripts/tests/test_cmod.py"),
        "--cache-dir", str(repo / "inner_cache"),
        "--json-out", str(bad_rep),
    ]) == 2
    assert json.loads(bad_rep.read_bytes())["summary"]["reason"] == "INVALID_ARGS"

    # Reject invalid caller_tool_sha256
    bad_caller = tmp_path / "bad_caller.json"
    assert dam.main([
        "--repo", str(repo), "--base", base,
        "--test-cmd", _pytest_cmd("scripts/tests/test_cmod.py"),
        "--caller-tool-sha256", "not-hex",
        "--json-out", str(bad_caller),
    ]) == 2
    assert json.loads(bad_caller.read_bytes())["summary"]["reason"] == "INVALID_ARGS"

    ext_cache = tmp_path / "ext_cache"
    caller_sha = "a" * 64
    c1_out = tmp_path / "c1.json"
    rc1 = dam.main([
        "--repo", str(repo), "--base", base,
        "--test-cmd", _pytest_cmd("scripts/tests/test_cmod.py"),
        "--cache-dir", str(ext_cache),
        "--caller-tool-sha256", caller_sha,
        "--json-out", str(c1_out), "--work-parent", str(tmp_path),
    ])
    assert rc1 == 0
    d1 = json.loads(c1_out.read_bytes())
    assert d1["cache"]["enabled"] is True and d1["cache"]["hit"] is False
    ckey1 = d1["cache"]["cache_key"]
    assert isinstance(ckey1, str) and len(ckey1) == 64
    assert isinstance(d1["cache"]["source_report_sha256"], str) and len(d1["cache"]["source_report_sha256"]) == 64

    # Warm hit: monkeypatch prepare_isolated_copy to raise so we PROVE zero test execution occurs!
    with monkeypatch.context() as mp:
        mp.setattr(dam, "prepare_isolated_copy", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not clone on cache hit")))
        capsys.readouterr()
        c2_out = tmp_path / "c2.json"
        rc2 = dam.main([
            "--repo", str(repo), "--base", base,
            "--test-cmd", _pytest_cmd("scripts/tests/test_cmod.py"),
            "--cache-dir", str(ext_cache),
            "--caller-tool-sha256", caller_sha,
            "--json-out", str(c2_out), "--work-parent", str(tmp_path),
        ])
        assert rc2 == 0
        assert "cache_hit=true" in capsys.readouterr().out
    d2 = json.loads(c2_out.read_bytes())
    assert d2["cache"]["hit"] is True and d2["cache"]["cache_key"] == ckey1
    assert d2["cache"]["source_report_sha256"] == d1["cache"]["source_report_sha256"]
    assert [(m["id"], m["status"]) for m in d2["mutants"]] == [(m["id"], m["status"]) for m in d1["mutants"]]

    # M3(b) encoding env var change MUST miss & produce different cache_key!
    with monkeypatch.context() as mp:
        mp.setenv("PYTHONHASHSEED", "12345")
        c3_out = tmp_path / "c3_env.json"
        rc3 = dam.main([
            "--repo", str(repo), "--base", base,
            "--test-cmd", _pytest_cmd("scripts/tests/test_cmod.py"),
            "--cache-dir", str(ext_cache),
            "--caller-tool-sha256", caller_sha,
            "--json-out", str(c3_out), "--work-parent", str(tmp_path),
        ])
        assert rc3 == 0
        d3 = json.loads(c3_out.read_bytes())
        assert d3["cache"]["hit"] is False and d3["cache"]["cache_key"] != ckey1

    # M3(a) uv.lock change & installed packages change MUST miss & produce different cache_key!
    (repo / "uv.lock").write_bytes(b"version = 2\n")
    c4_out = tmp_path / "c4_lock.json"
    assert dam.main([
        "--repo", str(repo), "--base", base,
        "--test-cmd", _pytest_cmd("scripts/tests/test_cmod.py"),
        "--cache-dir", str(ext_cache),
        "--caller-tool-sha256", caller_sha,
        "--json-out", str(c4_out), "--work-parent", str(tmp_path),
    ]) == 0
    d4 = json.loads(c4_out.read_bytes())
    assert d4["cache"]["hit"] is False and d4["cache"]["cache_key"] != ckey1

    with monkeypatch.context() as mp:
        mp.setattr(dam, "_installed_packages_sha256", lambda: "f" * 64)
        c5_out = tmp_path / "c5_pkgs.json"
        assert dam.main([
            "--repo", str(repo), "--base", base,
            "--test-cmd", _pytest_cmd("scripts/tests/test_cmod.py"),
            "--cache-dir", str(ext_cache),
            "--caller-tool-sha256", caller_sha,
            "--json-out", str(c5_out), "--work-parent", str(tmp_path),
        ]) == 0
        d5 = json.loads(c5_out.read_bytes())
        assert d5["cache"]["hit"] is False and d5["cache"]["cache_key"] != d4["cache"]["cache_key"]

    # Corrupt cache entry -> fail-closed cache miss & overwrite
    ckey_now = d4["cache"]["cache_key"]
    cache_file = ext_cache / f"{ckey_now}.json"
    env_doc = json.loads(cache_file.read_bytes())
    env_doc["source_report_sha256"] = "0" * 64
    cache_file.write_bytes(json.dumps(env_doc).encode("utf-8"))
    c6_out = tmp_path / "c6_corrupt.json"
    assert dam.main([
        "--repo", str(repo), "--base", base,
        "--test-cmd", _pytest_cmd("scripts/tests/test_cmod.py"),
        "--cache-dir", str(ext_cache),
        "--caller-tool-sha256", caller_sha,
        "--json-out", str(c6_out), "--work-parent", str(tmp_path),
    ]) == 0
    d6 = json.loads(c6_out.read_bytes())
    assert d6["cache"]["hit"] is False and d6["cache"]["cache_key"] == ckey_now
    assert json.loads(cache_file.read_bytes())["source_report_sha256"] == d6["cache"]["source_report_sha256"]


def test_td144a_s1c026_stripped_temp_env_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S1C-026 regression: workers=1 and workers=2 both isolate TEMP/TMP/TMPDIR even when parent lacks them."""
    for var in ("TEMP", "TMP", "TMPDIR", "PYTHONDONTWRITEBYTECODE"):
        monkeypatch.delenv(var, raising=False)
    repo = tmp_path / "repo_s1c026"
    base = _init_git_repo(repo, {
        "scripts/smod26.py": b"def calc26(x: int) -> int:\n    return 0\n",
        "scripts/tests/test_smod26.py": (
            b"import os\n"
            b"from pathlib import Path\n"
            b"from scripts.smod26 import calc26\n"
            b"def test_smod26_env_and_logic():\n"
            b"    assert os.environ.get('PYTHONDONTWRITEBYTECODE') == '1'\n"
            b"    t_env = os.environ['TEMP']\n"
            b"    assert Path(t_env) == Path(os.environ['TMP']) == Path(os.environ['TMPDIR'])\n"
            b"    assert Path(t_env).is_dir()\n"
            b"    assert Path(t_env).name.startswith(('hhai-mutate-tmp-', 'tmp_w'))\n"
            b"    assert calc26(0) == 10\n"
            b"    assert calc26(3) == 5\n"
        ),
    })
    (repo / "scripts/smod26.py").write_bytes(
        b"def calc26(x: int) -> int:\n    if x == 0:\n        return 10\n    return x + 2\n"
    )
    rep1 = tmp_path / "s26_w1.json"
    rep2 = tmp_path / "s26_w2.json"
    rc1 = dam.main([
        "--repo", str(repo), "--base", base, "--workers", "1",
        "--test-cmd", _pytest_cmd("scripts/tests/test_smod26.py"),
        "--json-out", str(rep1), "--work-parent", str(tmp_path),
    ])
    rc2 = dam.main([
        "--repo", str(repo), "--base", base, "--workers", "2",
        "--test-cmd", _pytest_cmd("scripts/tests/test_smod26.py"),
        "--json-out", str(rep2), "--work-parent", str(tmp_path),
    ])
    assert rc1 == 0 and rc2 == 0
    d1 = json.loads(rep1.read_bytes())
    d2 = json.loads(rep2.read_bytes())
    assert d1["workers"] == 1 and d2["workers"] == 2
    assert [(m["id"], m["display_id"], m["status"]) for m in d1["mutants"]] == [
        (m["id"], m["display_id"], m["status"]) for m in d2["mutants"]
    ]
    assert d1["summary"]["total"] == d2["summary"]["total"] >= 4
    assert d1["summary"]["caught"] == d2["summary"]["caught"] == d1["summary"]["total"]
    assert not list(tmp_path.glob("hhai-mutate-*"))


def test_td144b_r3_explicit_basetemp_and_mkdtemp_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R3 §5: preserve caller-supplied --basetemp and clean iso_dir if mkdtemp fails later."""
    bt = tmp_path / "custom_bt"
    cmd_eq = dam._inject_pytest_basetemp(["python", "-m", "pytest", f"--basetemp={bt}", "-q"], tmp_path / "ign")
    cmd_sp = dam._inject_pytest_basetemp(["python", "-m", "pytest", "--basetemp", str(bt), "-q"], tmp_path / "ign")
    assert cmd_eq.count(f"--basetemp={bt}") == 1 and str(tmp_path / "ign") not in cmd_eq
    assert cmd_sp.count("--basetemp") == 1 and str(tmp_path / "ign") not in cmd_sp

    repo = tmp_path / "repo"
    wp = tmp_path / "wp"
    wp.mkdir()
    _init_git_repo(repo, {"app.py": b"def fn(x):\n    return x + 1\n", "test_app.py": b"from app import fn\ndef test_f():\n    assert fn(1) == 2\n"})
    real_mkdtemp = dam.tempfile.mkdtemp
    created_dirs: list[Path] = []
    calls = {"n": 0}

    def flaky_mkdtemp(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] >= 2:
            raise OSError("simulated mkdtemp exhaustion")
        p = Path(real_mkdtemp(*args, **kwargs))
        created_dirs.append(p)
        return str(p)

    monkeypatch.setattr(dam.tempfile, "mkdtemp", flaky_mkdtemp)
    with pytest.raises(OSError, match="simulated mkdtemp exhaustion"):
        dam.execute_mutation_run(
            repo=repo,
            scope_kind="files",
            base_ref=None,
            target_ref=None,
            patch_path=None,
            explicit_files=["app.py"],
            include_globs=[],
            exclude_globs=[],
            include_untracked=False,
            list_only=False,
            test_cmd=_pytest_cmd("test_app.py"),
            test_map_path=None,
            accept_path=None,
            max_mutants=20,
            per_mutant_timeout=10.0,
            total_timeout=30.0,
            baseline_timeout=15.0,
            work_parent=wp,
            preserve_git=False,
            qualnames=None,
            monotonic_fn=None,
            workers=1,
            only_survived_from=None,
            cache_dir=None,
            checkpoint_dir=None,
            caller_tool_sha256=None,
        )
    assert created_dirs and not created_dirs[0].exists()
    assert not list(wp.glob("hhai-mutate-*"))


def test_td144b_a2_bm4_n1_u0_scope_and_crosscheck_e2e(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A2 + B-M4 + N-1: unchanged neighbor functions stay unmutated, pure deletion emits anchors, and Myers mismatch takes union."""
    repo = tmp_path / "repo"
    base_src = (
        "def untouched_top(a, b):\n"
        "    if a > 0 and b > 0:\n"
        "        return a + b + 1\n"
        "    return 0\n"
        "\n"
        "\n"
        "def guarded_target(x):\n"
        "    if x < 0:\n"
        "        return -1\n"
        "    return x + 10\n"
    ).encode("utf-8")
    test_src = (
        "from mod import untouched_top, guarded_target\n"
        "def test_all():\n"
        "    assert untouched_top(1, 2) == 4\n"
        "    assert guarded_target(5) == 15\n"
    ).encode("utf-8")
    base_oid = _init_git_repo(repo, {"mod.py": base_src, "test_mod.py": test_src})
    new_src = (
        "def untouched_top(a, b):\n"
        "    if a > 0 and b > 0:\n"
        "        return a + b + 1\n"
        "    return 0\n"
        "\n"
        "\n"
        "def guarded_target(x):\n"
        "    return x + 10\n"
    )
    (repo / "mod.py").write_text(new_src, encoding="utf-8", newline="\n")
    patch_bytes = subprocess.check_output(["git", "-C", str(repo), "diff", "-U3"])
    patch_p = tmp_path / "del.patch"
    patch_p.write_bytes(patch_bytes)
    subprocess.run(["git", "-C", str(repo), "checkout", "--", "mod.py"], check=True)

    rep_out = tmp_path / "list.json"
    code = dam.main(
        ["--repo", str(repo), "--patch", str(patch_p), "--list", "--work-parent", str(tmp_path), "--json-out", str(rep_out)]
    )
    assert code == 0
    rep = json.loads(rep_out.read_text(encoding="utf-8"))
    assert rep["scope"]["scope_crosscheck"] == "match"
    assert rep["scope"]["scope_crosscheck_diff"] == {}
    qualnames = {m["qualname"] for m in rep["mutants"]}
    assert "guarded_target" in qualnames
    assert "untouched_top" not in qualnames

    # Simulate Myers mismatch (N-1): Myers returns extra changed line in untouched_top.
    orig_run_git = dam._run_git

    def fake_run_git(r: Path, args: list[str], *, env=None):
        res = orig_run_git(r, args, env=env)
        if "--diff-algorithm=myers" in args and "-U0" in args:
            extra = (
                b"diff --git a/mod.py b/mod.py\n"
                b"--- a/mod.py\n+++ b/mod.py\n"
                b"@@ -2,1 +2,1 @@\n-    if a > 0 and b > 0:\n+    if a > 0 and b > 0:\n"
            )
            return res + extra
        return res

    monkeypatch.setattr(dam, "_run_git", fake_run_git)
    rep_mis = tmp_path / "list_mis.json"
    assert dam.main(
        ["--repo", str(repo), "--patch", str(patch_p), "--list", "--work-parent", str(tmp_path), "--json-out", str(rep_mis)]
    ) == 0
    mis = json.loads(rep_mis.read_text(encoding="utf-8"))
    assert mis["scope"]["scope_crosscheck"] == "mismatch"
    assert mis["scope"]["scope_crosscheck_diff"].get("mod.py") == [2]
    assert "untouched_top" in {m["qualname"] for m in mis["mutants"]}


def test_td144b_a3_n3_checkpoint_resume_canonical_parity(tmp_path: Path) -> None:
    """A3 + N-3: resuming from partial checkpoint re-runs baseline, skips done mutants, and matches clean canonical_sha256."""
    import os

    repo = tmp_path / "repo"
    hit_log = tmp_path / "hits.log"
    wp = tmp_path / "wp"
    wp.mkdir()
    base_oid = _init_git_repo(
        repo,
        {
            "calc.py": b"def calc(a, b):\n    return 0\n",
            "test_calc.py": (
                "import os\n"
                "from pathlib import Path\n"
                "from calc import calc\n"
                "def test_c():\n"
                "    p = os.environ.get('MUTATE_HIT_LOG')\n"
                "    if p:\n"
                "        Path(p).open('a', encoding='utf-8').write('hit\\n')\n"
                "    assert calc(5, 2) == 8\n"
                "    assert calc(3, 3) == 6\n"
                "    assert calc(1, 5) == 2\n"
            ).encode("utf-8"),
        },
    )
    (repo / "calc.py").write_text(
        "def calc(a, b):\n    if a > b:\n        return a + b + 1\n    return a * 2\n",
        encoding="utf-8",
        newline="\n",
    )
    subprocess.run(["git", "-C", str(repo), "add", "calc.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "impl calc"], check=True)
    head_oid = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

    clean_out = tmp_path / "clean.json"
    tcmd = _pytest_cmd("test_calc.py")
    rc_clean = dam.main(
        ["--repo", str(repo), "--base", base_oid, "--target", head_oid, "--test-cmd", tcmd, "--work-parent", str(wp), "--json-out", str(clean_out)]
    )
    assert rc_clean == 0
    clean = json.loads(clean_out.read_text(encoding="utf-8"))
    assert clean["summary"]["total"] >= 4

    cp_dir = tmp_path / "cp_store"
    first_out = tmp_path / "first.json"
    assert (
        dam.main(
            [
                "--repo", str(repo), "--base", base_oid, "--target", head_oid,
                "--test-cmd", tcmd, "--checkpoint-dir", str(cp_dir), "--work-parent", str(wp), "--json-out", str(first_out),
            ]
        )
        == 0
    )
    jsonl_files = list(cp_dir.glob("*.jsonl"))
    assert len(jsonl_files) == 1
    lines = jsonl_files[0].read_bytes().splitlines()
    assert len(lines) == clean["summary"]["total"]
    half = max(1, len(lines) // 2)
    jsonl_files[0].write_bytes(b"\n".join(lines[:half]) + b"\n{corrupt_tail")

    old_log = os.environ.get("MUTATE_HIT_LOG")
    os.environ["MUTATE_HIT_LOG"] = str(hit_log)
    try:
        resumed_out = tmp_path / "resumed.json"
        rc_res = dam.main(
            [
                "--repo", str(repo), "--base", base_oid, "--target", head_oid,
                "--test-cmd", tcmd, "--checkpoint-dir", str(cp_dir), "--work-parent", str(wp), "--json-out", str(resumed_out),
            ]
        )
    finally:
        if old_log is None:
            os.environ.pop("MUTATE_HIT_LOG", None)
        else:
            os.environ["MUTATE_HIT_LOG"] = old_log
    assert rc_res == 0
    resumed = json.loads(resumed_out.read_text(encoding="utf-8"))
    assert resumed["summary"] == clean["summary"]
    assert [(m["id"], m["display_id"], m["qualname"], m["file"], m["lineno"], m["op"], m["rc"], m["status"]) for m in resumed["mutants"]] == [
        (m["id"], m["display_id"], m["qualname"], m["file"], m["lineno"], m["op"], m["rc"], m["status"]) for m in clean["mutants"]
    ]
    assert resumed["checkpoint"]["enabled"] is True
    assert resumed["checkpoint"]["resumed"] is True
    assert resumed["checkpoint"]["reused_mutants"] == half
    assert resumed["checkpoint"]["total_mutants"] == clean["summary"]["total"]
    assert not list(cp_dir.glob("*.lock"))
    hits = len(hit_log.read_text(encoding="utf-8").splitlines())
    assert hits == 1 + (clean["summary"]["total"] - half)


# ---- TD-212(a)(b) / B2 / B4 / NB3 tests ----

def test_td212_memory_limit_validation_and_cache_key_b2(tmp_path: Path) -> None:
    assert dam.DEFAULT_MUTANT_MEMORY_LIMIT_MB == 1024
    assert dam.resolve_memory_limit_mb(0) == 0
    assert dam.resolve_memory_limit_mb(512) == 512
    for bad in (-1, True, False, 1.5, "1024"):
        with pytest.raises(dam.ToolError) as ei:
            dam.resolve_memory_limit_mb(bad)
        assert ei.value.code == "INVALID_ARGS"

    kw = dict(
        base_oid="a" * 40, scope_kind="patch", author_bytes={"m.py": b"x=1\n"},
        related_files_sha={}, qualnames=[], test_map_bytes=b"", accept_bytes=b"",
        cmd_template=["{python}", "-m", "pytest"], max_mutants=10, per_mutant_timeout=30.0,
        include_globs=[], exclude_globs=[], tool_sha="b" * 64, caller_tool_sha="",
        lockfiles_sha={}, installed_pkgs_sha="c" * 64, encoding_env={},
    )
    k1024 = dam.compute_cache_key(**kw, memory_limit_mb=1024)
    k512 = dam.compute_cache_key(**kw, memory_limit_mb=512)
    assert k1024 != k512


def test_td212_baseline_same_memory_limit_and_oom_mutant_caught_b2_b4(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_bytes(b"def f(x):\n    return x + 1\n")
    (repo / "test_m.py").write_bytes(
        b"import m, time\n"
        b"def test_ok():\n"
        b"    time.sleep(0.3)\n"
        b"    buf = bytearray(128 * 1024 * 1024)\n"
        b"    assert m.f(1) == 2 and len(buf) > 0\n"
        b"if __name__ == '__main__':\n"
        b"    test_ok()\n"
    )
    subprocess.check_call(["git", "init", "-q", str(repo)])
    subprocess.check_call(["git", "-C", str(repo), "config", "user.email", "t@example.com"])
    subprocess.check_call(["git", "-C", str(repo), "config", "user.name", "t"])
    subprocess.check_call(["git", "-C", str(repo), "add", "."])
    subprocess.check_call(["git", "-C", str(repo), "commit", "-q", "-m", "init"])

    # B2: tight memory limit makes baseline itself fail -> BASELINE_FAILED, 0 CAUGHT mutants
    rc, rep = dam.execute_mutation_run(
        repo=repo,
        scope_kind="files",
        explicit_files=["m.py"],
        test_cmd="{python} -B test_m.py",
        mutant_memory_limit_mb=64,
        work_parent=tmp_path,
    )
    assert rc == 2 and rep["summary"]["reason"] == "BASELINE_FAILED"
    assert rep["summary"]["caught"] == 0 and rep["memory_limit_mb"] == 64

    # B4: mutant that triggers MemoryError is recorded as CAUGHT with memory_limit_exceeded=True
    (repo / "test_m.py").write_bytes(
        b"import m\n"
        b"def test_ok():\n"
        b"    assert m.f(1) == 2\n"
        b"if __name__ == '__main__':\n"
        b"    test_ok()\n"
    )
    (repo / "m.py").write_bytes(b"def f(x):\n    return x + 1\n")
    subprocess.check_call(["git", "-C", str(repo), "commit", "-q", "-am", "ok"])
    (repo / "m.py").write_bytes(
        b"import time\n"
        b"def f(x):\n"
        b"    if x == 1:\n"
        b"        return x + 1\n"
        b"    time.sleep(0.3)\n"
        b"    buf = bytearray(128 * 1024 * 1024)\n"
        b"    return len(buf)\n"
    )
    rc2, rep2 = dam.execute_mutation_run(
        repo=repo,
        scope_kind="git_diff",
        base_ref="HEAD",
        test_cmd="{python} -B test_m.py",
        mutant_memory_limit_mb=64,
        work_parent=tmp_path,
    )
    assert rep2["memory_limit_mb"] == 64
    assert rep2["summary"]["caught"] >= 1
    assert rep2["summary"]["memory_limit_exceeded_count"] == sum(1 for r in rep2["mutants"] if r["memory_limit_exceeded"] is True)
    # Normal AssertionError mutant is NOT tagged memory_limit_exceeded=True
    assert rep2["summary"]["memory_limit_exceeded_count"] >= 1
    assert any(r["memory_limit_exceeded"] is True for r in rep2["mutants"] if r["status"] == "CAUGHT")
    assert any(r["memory_limit_exceeded"] is None for r in rep2["mutants"] if r["status"] == "CAUGHT")


def test_td212_memory_limit_spy_all_phases_b2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert dam.parse_args(["--repo", ".", "--files", "a.py", "--mutant-memory-limit-mb", "512"]).mutant_memory_limit_mb == 512
    repo = tmp_path / "repo_spy"
    repo.mkdir()
    (repo / "m.py").write_bytes(b"def f(x):\n    if x > 0:\n        return x + 1\n    return 0\n")
    (repo / "test_m.py").write_bytes(b"def test_ok(): pass\n")
    subprocess.check_call(["git", "init", "-q", str(repo)])
    subprocess.check_call(["git", "-C", str(repo), "config", "user.email", "t@example.com"])
    subprocess.check_call(["git", "-C", str(repo), "config", "user.name", "t"])
    subprocess.check_call(["git", "-C", str(repo), "add", "."])
    subprocess.check_call(["git", "-C", str(repo), "commit", "-q", "-m", "init"])

    def _real_git(cmd, cwd, timeout, env=None, merge_stderr=False):
        p = subprocess.run(cmd, cwd=cwd, env=env, timeout=timeout, capture_output=True, check=False)
        out = (p.stdout + p.stderr) if merge_stderr else p.stdout
        return dam.bounded_process.BoundedResult(p.returncode, False, None, out, b"" if merge_stderr else p.stderr, "NOT_NEEDED")

    seen = []
    call_n = {"i": 0}

    def _spy(cmd, cwd, timeout, env=None, merge_stderr=False, memory_limit_bytes=None):
        if Path(str(cmd[0])).name.lower().startswith("git"):
            return _real_git(cmd, cwd, timeout, env=env, merge_stderr=merge_stderr)
        seen.append((merge_stderr, memory_limit_bytes))
        call_n["i"] += 1
        if call_n["i"] == 2:
            # First mutant times out to exercise _confirm_timed_out fresh baseline + confirm rerun
            return dam.bounded_process.BoundedResult(None, True, None, b"", b"", "TIMEOUT")
        return dam.bounded_process.BoundedResult(0, False, None, b"", b"", "NOT_NEEDED")

    monkeypatch.setattr(dam.bounded_process, "run_bounded", _spy)
    _rc0, rep0 = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["m.py"],
        test_cmd="{python} -B test_m.py", mutant_memory_limit_mb=0, work_parent=tmp_path,
    )
    assert rep0["memory_limit_mb"] == 0 and seen and all(ms is True and mb is None for ms, mb in seen)

    seen.clear()
    call_n["i"] = 0
    _rc1, rep1 = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["m.py"],
        test_cmd="{python} -B test_m.py", mutant_memory_limit_mb=1, work_parent=tmp_path,
    )
    assert rep1["memory_limit_mb"] == 1 and len(seen) >= 4
    assert all(ms is True and mb == 1024 * 1024 for ms, mb in seen)

    # Parallel workers=2 receives identical memory_limit_bytes + merge_stderr=True
    seen.clear()
    call_n["i"] = 10
    _rc2, rep2 = dam.execute_mutation_run(
        repo=repo, scope_kind="files", explicit_files=["m.py"],
        test_cmd="{python} -B test_m.py", mutant_memory_limit_mb=2, workers=2, work_parent=tmp_path,
    )
    assert rep2["memory_limit_mb"] == 2 and len(seen) >= 2
    assert all(ms is True and mb == 2 * 1024 * 1024 for ms, mb in seen)


def test_td212_while_loop_step_flag_nb3_and_id_invariance(tmp_path: Path) -> None:
    empty_col = dam._FileMutantCollector("a.py", b"", None)
    assert empty_col._in_while_step is False
    assert empty_col._is_while_step_stmt(ast.Pass()) is False
    src = (
        "def scan(lines, hdr_idx):\n"
        "    pos = hdr_idx + 1\n"
        "    other = 0\n"
        "    while pos < len(lines) and lines[pos].startswith('  FAILED '):\n"
        "        def nested():\n"
        "            pos += 1\n"
        "        other += 1\n"
        "        pos += 1\n"
        "        pos = pos + 1\n"
        "        pos: int = pos + 1\n"
        "        while other < 2:\n"
        "            pos += 1\n"
        "            break\n"
        "        for _ in range(1):\n"
        "            if fake_g:\n"
        "                break\n"
        "        fake_g += 1\n"
        "        if harmless:\n"
        "            pass\n"
        "        harmless += 1\n"
        "        arr[pos] = arr[pos] + 1\n"
        "    pos += 1\n"
        "    idx = 0\n"
        "    while True:\n"
        "        try:\n"
        "            if t_outer:\n"
        "                if idx >= len(lines):\n"
        "                    break\n"
        "        except Exception:\n"
        "            pass\n"
        "        if outer_try_brk:\n"
        "            if direct_ok:\n"
        "                break\n"
        "            try:\n"
        "                pass\n"
        "            except Exception:\n"
        "                pass\n"
        "        if ok_flag:\n"
        "            pass\n"
        "        else:\n"
        "            break\n"
        "        idx += 1\n"
        "        t_outer += 1\n"
        "        outer_try_brk += 1\n"
        "        ok_flag = False\n"
        "    return pos, other, idx\n"
    )
    ln = {line.strip(): i for i, line in enumerate(src.splitlines(), 1)}
    muts, _sk, _inv = dam.collect_mutants_for_file("sample.py", src.encode("utf-8"), None)
    pos_step = [m for m in muts if m.lineno == ln["pos += 1"] and m.op in ("AUG_OR_BIN_ARITH", "CONST_INT_DELTA")]
    # Wait: pos += 1 appears 4 times; verify specifically the line between other += 1 and pos = pos + 1
    l_pos_aug = ln["pos = pos + 1"] - 1
    pos_step = [m for m in muts if m.lineno == l_pos_aug and m.op in ("AUG_OR_BIN_ARITH", "CONST_INT_DELTA")]
    assert len(pos_step) == 2 and all(m.risk_flags == ("while_loop_step",) for m in pos_step)
    assign_step = [m for m in muts if m.lineno == ln["pos = pos + 1"]]
    assert assign_step and all(m.risk_flags == ("while_loop_step",) for m in assign_step)
    ann_step = [m for m in muts if m.lineno == ln["pos: int = pos + 1"]]
    assert ann_step and all(m.risk_flags == ("while_loop_step",) for m in ann_step)
    assert all(m.risk_flags == () for m in muts if m.lineno == ln["while other < 2:"])
    assert all(m.risk_flags == () for m in muts if m.lineno == ln["arr[pos] = arr[pos] + 1"])
    assert all(m.risk_flags == () for m in muts if m.lineno == ln["idx = 0"] - 1)  # after while pop() resets
    idx_step = [m for m in muts if m.lineno == ln["idx += 1"] and m.op in ("AUG_OR_BIN_ARITH", "CONST_INT_DELTA")]
    assert len(idx_step) == 2 and all(m.risk_flags == ("while_loop_step",) for m in idx_step)
    assert all(m.risk_flags == ("while_loop_step",) for m in muts if m.lineno == ln["t_outer += 1"] and m.op in ("AUG_OR_BIN_ARITH", "CONST_INT_DELTA"))
    assert all(m.risk_flags == ("while_loop_step",) for m in muts if m.lineno == ln["outer_try_brk += 1"] and m.op in ("AUG_OR_BIN_ARITH", "CONST_INT_DELTA"))
    assert all(m.risk_flags == ("while_loop_step",) for m in muts if m.lineno == ln["ok_flag = False"])
    assert all(m.risk_flags == () for m in muts if m.lineno in (ln["other += 1"] - 1, ln["other += 1"], ln["fake_g += 1"], ln["harmless += 1"]))

    # Nested class inside while also resets risk flags
    src_cls = (
        "def outer(n):\n"
        "    i = 0\n"
        "    while i < n:\n"
        "        class Inner:\n"
        "            i = i + 1\n"
        "        i += 1\n"
        "    return i\n"
    )
    muts_cls, _s2, _i2 = dam.collect_mutants_for_file("sample_cls.py", src_cls.encode("utf-8"), None)
    assert all(m.risk_flags == () for m in muts_cls if m.lineno == 5)
    assert all(m.risk_flags == ("while_loop_step",) for m in muts_cls if m.lineno == 6 and m.op in ("AUG_OR_BIN_ARITH", "CONST_INT_DELTA"))

    # Direct break inside with block
    src_with = (
        "def w(ctx, limit):\n"
        "    k = 0\n"
        "    while True:\n"
        "        with ctx:\n"
        "            if k >= limit:\n"
        "                break\n"
        "        k += 1\n"
        "    return k\n"
    )
    muts_w, _s3, _i3 = dam.collect_mutants_for_file("sample_w.py", src_with.encode("utf-8"), None)
    assert all(m.risk_flags == ("while_loop_step",) for m in muts_w if m.lineno == 7 and m.op in ("AUG_OR_BIN_ARITH", "CONST_INT_DELTA"))

    # End-to-end M-8119ef286f snippet via execute_mutation_run(list_only=True) (SO M-261225-0608-SO-1)
    repo_w = tmp_path / "repo_m8119"
    repo_w.mkdir()
    (repo_w / "wf.py").write_text(
        "def parse(lines, hdr_idx):\n"
        "    pos = hdr_idx + 1\n"
        "    failed = []\n"
        "    while pos < len(lines) and lines[pos].startswith('  FAILED '):\n"
        "        failed.append(lines[pos])\n"
        "        pos += 1\n"
        "    return failed\n",
        encoding="utf-8", newline="\n",
    )
    subprocess.check_call(["git", "init", "-q", str(repo_w)])
    subprocess.check_call(["git", "-C", str(repo_w), "config", "user.email", "t@example.com"])
    subprocess.check_call(["git", "-C", str(repo_w), "config", "user.name", "t"])
    subprocess.check_call(["git", "-C", str(repo_w), "add", "."])
    subprocess.check_call(["git", "-C", str(repo_w), "commit", "-q", "-m", "init"])
    rc_l, rep_l = dam.execute_mutation_run(repo=repo_w, scope_kind="files", explicit_files=["wf.py"], list_only=True)
    assert rc_l == 0 and rep_l["summary"]["while_loop_step_count"] >= 2
    assert len(rep_l["summary"]["while_loop_step_ids"]) == rep_l["summary"]["while_loop_step_count"]

    # _build_report handles risk_flags=None cleanly
    rep_rf = dam._build_report(
        tool_sha="0" * 64, mode="list", scope={}, baseline={"executed": False, "rc": None, "elapsed_sec": 0.0, "timed_out": False, "cmd": []},
        mutants_records=[{"id": "M-1", "status": "LISTED", "risk_flags": None}],
        skipped_nodes=0, invalid_count=0, stale_accepted=[], unnecessary_accepted=[], out_of_scope_accepted=[],
        exit_code=0, verdict="PASS", reason="LIST_OK", full_run=True,
    )
    assert rep_rf["summary"]["while_loop_step_count"] == 0

    # ID invariance: matches hash without risk_flags
    m0 = pos_step[0]
    exp_id, _ = dam._make_mutant_id(m0.file, m0.qualname, m0.op, m0.original, m0.mutated, 1)
    assert m0.id == exp_id

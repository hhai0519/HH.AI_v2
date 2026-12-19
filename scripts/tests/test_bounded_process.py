# -*- coding: utf-8 -*-
"""
scripts/tests/test_bounded_process.py

Positive and negative controls for scripts/bounded_process.py (B-107 slice 2): exit codes and
separate output capture, launch errors, whole-tree termination on timeout (including a nested
run_bounded call whose descendants run in their own process group or session), a bounded
return when a descendant survives and keeps the inherited output handle open, the POSIX
deadline, namespace and PID-identity guards, and a liveness probe that never reports a failed
query as a dead process.
"""

import os
import signal
import sys
import time
import types

import pytest

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import bounded_process as bp  # noqa: E402
import os as _td161_os
import sys as _td161_sys
if _td161_os.path.dirname(_td161_os.path.abspath(__file__)) not in _td161_sys.path:
    _td161_sys.path.insert(0, _td161_os.path.dirname(_td161_os.path.abspath(__file__)))
from test_child_pytest_helper import assert_child_returncode, format_child_output  # noqa: E402

PY = sys.executable

# A child that starts a long-lived grandchild, records its PID and keeps running.
TREE_CHILD = (
    "import subprocess, sys, time\n"
    "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
    "open(sys.argv[1], 'w').write(str(g.pid))\n"
    "print('tree started', flush=True)\n"
    "time.sleep(120)\n"
)


# A child that runs a long-lived worker through a nested run_bounded call (its own group or session),
# as gate_runner -> verify_all -> pytest -> gateway referee does; the worker records its PID.
NESTED_CHILD = (
    "import sys\n"
    "sys.path.insert(0, sys.argv[2])\n"
    "from bounded_process import run_bounded\n"
    "worker = \"import os, sys, time\\nopen(sys.argv[1], 'w').write(str(os.getpid()))\\ntime.sleep(120)\\n\"\n"
    "print('nested started', flush=True)\n"
    "run_bounded([sys.executable, '-c', worker, sys.argv[1]], cwd='.', timeout=120)\n"
)


def alive(pid):
    # Shared probe: a failed platform query raises instead of reporting the process as dead.
    return bp.process_alive(pid)


def wait_dead(pid, seconds):
    deadline = time.monotonic() + seconds
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    return not alive(pid)


# ---- S1C-030: Windows kill_tree post-kill verification & kill_returncode diagnostics (deterministic, 0-skip) ----

class _FakeProc:
    def __init__(self, pid, poll_values):
        self.pid = pid
        self._polls = list(poll_values)

    def poll(self):
        if len(self._polls) > 1:
            return self._polls.pop(0)
        return self._polls[0]


def _call_bounded_steps(fn, *args, max_lines=5000):
    import sys as _sys
    count = [0]

    def _trace(_frame, event, _arg):
        if event == "line":
            count[0] += 1
            if count[0] > max_lines:
                raise AssertionError(f"{fn.__name__} exceeded {max_lines} steps (infinite loop)")
        return _trace

    old = _sys.gettrace()
    _sys.settrace(_trace)
    try:
        return fn(*args)
    finally:
        _sys.settrace(old)


def _make_fake_clock_and_sleep(step_after=0.0):
    now = [100.0]
    sleeps = []
    clock_calls = [0]

    def clock():
        clock_calls[0] += 1
        assert clock_calls[0] <= 500, "fake clock runaway loop"
        return now[0]

    def sleep_fn(dt):
        sleeps.append(dt)
        now[0] = round(now[0] + dt + step_after, 9)

    return clock, sleep_fn, sleeps


def test_win_kill_tree_nonzero_rc_but_tree_dead_is_signalled(monkeypatch):
    # D-A6 (S1C-030 primary root cause) + kills A1; also covers D-A2, D-A9, D-A1 and kill_tree delegation
    proc = _FakeProc(100, [128])
    tables = [{100: 1, 200: 100}, {1: 0}]
    clock, sleep_fn, sleeps = _make_fake_clock_and_sleep()
    seen_runs = []

    def fake_run(*a, **kw):
        seen_runs.append((a, kw))
        return types.SimpleNamespace(returncode=128)

    ok, rc = bp.kill_tree_detail(
        proc,
        grace=30,
        run_fn=fake_run,
        table_fn=lambda: tables.pop(0),
        sleep_fn=sleep_fn,
        clock=clock,
        is_windows=True,
    )
    assert ok is True and rc == 128 and sleeps == []
    assert seen_runs == [
        (
            (["taskkill", "/T", "/F", "/PID", "100"],),
            {
                "stdin": bp.subprocess.DEVNULL,
                "stdout": bp.subprocess.DEVNULL,
                "stderr": bp.subprocess.DEVNULL,
                "timeout": 30,
            },
        )
    ]

    # D-A2: rc == 0 fast path does not take post-kill snapshot
    calls = [0]
    def only_pre():
        calls[0] += 1
        assert calls[0] == 1
        return {100: 1}
    ok2, rc2 = bp.kill_tree_detail(
        _FakeProc(100, [None]),
        grace=30,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=0),
        table_fn=only_pre,
        sleep_fn=sleep_fn,
        clock=clock,
        is_windows=True,
    )
    assert ok2 is True and rc2 == 0

    # D-A9: TimeoutExpired with dead tree vs surviving tree
    def raise_timeout(*a, **kw):
        raise bp.subprocess.TimeoutExpired(cmd="taskkill", timeout=30)

    t_dead = [{100: 1, 200: 100}, {1: 0}]
    ok3, rc3 = bp.kill_tree_detail(
        _FakeProc(100, [1]), grace=10, run_fn=raise_timeout,
        table_fn=lambda: t_dead.pop(0), sleep_fn=sleep_fn, clock=clock, is_windows=True,
    )
    assert ok3 is True and rc3 is None

    c4, s4, _ = _make_fake_clock_and_sleep()
    ok4, rc4 = bp.kill_tree_detail(
        _FakeProc(100, [None]), grace=0.1, run_fn=raise_timeout,
        table_fn=lambda: {100: 1, 200: 100}, sleep_fn=s4, clock=c4, is_windows=True,
    )
    assert ok4 is False and rc4 is None

    # D-A1: is_windows=False routes strictly to POSIX tree-kill
    seen_posix = []
    monkeypatch.setattr(bp, "_kill_posix_tree", lambda pid, g: seen_posix.append((pid, g)) or True)
    ok_p, rc_p = bp.kill_tree_detail(_FakeProc(777, [0]), grace=5, is_windows=False)
    assert ok_p is True and rc_p is None and seen_posix == [(777, 5)]

    # kill_tree delegates cleanly to kill_tree_detail
    seen_kt = []
    with monkeypatch.context() as mp_kt:
        mp_kt.setattr(bp, "kill_tree_detail", lambda p, g=bp.KILL_GRACE_SECONDS: seen_kt.append((p.pid, g)) or (True, 128))
        assert bp.kill_tree(_FakeProc(333, [0]), grace=7) is True
        mp_kt.setattr(bp, "kill_tree_detail", lambda p, g=bp.KILL_GRACE_SECONDS: seen_kt.append((p.pid, g)) or (False, 5))
        assert bp.kill_tree(_FakeProc(334, [0]), grace=9) is False
    assert seen_kt == [(333, 7), (334, 9)]

    # Default is_windows=None + table_fn=None dispatch guards (kills L313 / L316 mutants on Linux & Windows)
    seen_pos_def = []
    with monkeypatch.context() as mp:
        mp.setattr(bp, "os", types.SimpleNamespace(name="posix"))
        mp.setattr(bp, "_kill_posix_tree", lambda pid, g: seen_pos_def.append((pid, g)) or True)
        assert bp.kill_tree_detail(_FakeProc(888, [0]), grace=4) == (True, None)
        assert seen_pos_def == [(888, 4)]

    with monkeypatch.context() as mp:
        mp.setattr(bp, "os", types.SimpleNamespace(name="nt"))
        tbl_seq = [{100: 1}, {1: 0}]
        mp.setattr(bp, "win32_process_table", lambda: tbl_seq.pop(0))
        ok_nt, rc_nt = bp.kill_tree_detail(
            _FakeProc(100, [128]),
            grace=10,
            run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=128),
            sleep_fn=lambda _dt: None,
            clock=lambda: 100.0,
        )
        assert ok_nt is True and rc_nt == 128


def test_win_kill_tree_nonzero_rc_surviving_descendant_is_failed():
    # D-A7 (root alive via table or poll() is None) & D-A8 (direct child dead, grandchild alive); kills A2
    c1, s1, _ = _make_fake_clock_and_sleep()
    ok_gc, rc_gc = bp.kill_tree_detail(
        _FakeProc(100, [1]),
        grace=0.05,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=1),
        table_fn=lambda: {100: 1, 200: 100, 300: 200} if c1() == 100.0 else {300: 1},
        sleep_fn=s1,
        clock=c1,
        is_windows=True,
    )
    assert ok_gc is False and rc_gc == 1

    # D-A7a: root PID still in post_table
    c2, s2, _ = _make_fake_clock_and_sleep()
    ok_root_tbl, rc_rt = bp.kill_tree_detail(
        _FakeProc(100, [1]),
        grace=0.05,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=5),
        table_fn=lambda: {100: 1},
        sleep_fn=s2,
        clock=c2,
        is_windows=True,
    )
    assert ok_root_tbl is False and rc_rt == 5

    # D-A7b: root missing from post_table, but proc.poll() is None
    c3, s3, _ = _make_fake_clock_and_sleep()
    tbls = [{100: 1}, {1: 0}, {1: 0}]
    ok_poll_none, rc_pn = bp.kill_tree_detail(
        _FakeProc(100, [None]),
        grace=0.05,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=5),
        table_fn=lambda: tbls.pop(0) if tbls else {1: 0},
        sleep_fn=s3,
        clock=c3,
        is_windows=True,
    )
    assert ok_poll_none is False and rc_pn == 5


def test_win_kill_tree_fixed_point_tracks_grandchild_of_dead_child():
    # N1 / D-A10 (intermediate child died before post_table while grandchild born after pre_table lives); kills A9
    pre_table = {100: 1, 200: 100}
    post_table = {300: 200, 400: 300, 999: 1}
    assert _call_bounded_steps(bp.descendants_from_table, 100, post_table) == set()
    pre_desc = _call_bounded_steps(bp.descendants_from_table, 100, pre_table)
    tracked = _call_bounded_steps(bp._tracked_descendants_fixed_point, 100, pre_desc, post_table)
    assert tracked == {200, 300, 400}
    # Bound-tightness guards for M-261218-2203-SO-1 N1(a) (range(len(post_table) + 1))
    assert bp._tracked_descendants_fixed_point(100, {200}, {}) == {200}
    assert bp._tracked_descendants_fixed_point(100, {200}, {300: 200, 400: 300}) == {200, 300, 400}

    clock, sleep_fn, _ = _make_fake_clock_and_sleep()
    tables = [pre_table, post_table, post_table]
    ok, rc = bp.kill_tree_detail(
        _FakeProc(100, [1]),
        grace=0.02,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=128),
        table_fn=lambda: tables.pop(0) if tables else post_table,
        sleep_fn=sleep_fn,
        clock=clock,
        is_windows=True,
    )
    assert ok is False and rc == 128


def test_win_kill_tree_delayed_exit_within_verify_window_is_signalled():
    # N3 / D-A11 (1st post_table has survivor, 2nd post_table clean within poll window); kills A10
    clock, sleep_fn, sleeps = _make_fake_clock_and_sleep()
    tables = [{100: 1, 200: 100}, {100: 1, 200: 100}, {1: 0}]
    ok, rc = bp.kill_tree_detail(
        _FakeProc(100, [128, 128]),
        grace=30,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=128),
        table_fn=lambda: tables.pop(0),
        sleep_fn=sleep_fn,
        clock=clock,
        is_windows=True,
    )
    assert ok is True and rc == 128
    assert sleeps == [bp.WIN_POST_KILL_POLL_SEC]


def test_win_kill_tree_persisting_descendant_past_verify_window_is_failed():
    # N3 / D-A12 + constant & poll boundary guards
    assert bp.WIN_POST_KILL_VERIFY_SEC == 10.0
    assert bp.WIN_POST_KILL_POLL_SEC == 0.05

    clock, sleep_fn, sleeps = _make_fake_clock_and_sleep()
    ok, rc = bp.kill_tree_detail(
        _FakeProc(100, [1]),
        grace=30,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=1),
        table_fn=lambda: {100: 1, 200: 100},
        sleep_fn=sleep_fn,
        clock=clock,
        is_windows=True,
    )
    assert ok is False and rc == 1
    assert sum(sleeps) == pytest.approx(10.0)
    assert len(sleeps) == 200 and all(s == pytest.approx(0.05) for s in sleeps)

    # Partial remainder sleep & zero-grace single-probe guard (kills remaining <= 0 -> < 0 and grace clamping)
    c_short, s_short, sleeps_short = _make_fake_clock_and_sleep()
    ok_s, rc_s = bp.kill_tree_detail(
        _FakeProc(100, [1]),
        grace=0.07,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=9),
        table_fn=lambda: {100: 1},
        sleep_fn=s_short,
        clock=c_short,
        is_windows=True,
    )
    assert ok_s is False and rc_s == 9
    assert len(sleeps_short) == 2 and sleeps_short[0] == pytest.approx(0.05) and sleeps_short[1] == pytest.approx(0.02)

    c_zero, s_zero, sleeps_zero = _make_fake_clock_and_sleep()
    ok_z, rc_z = bp.kill_tree_detail(
        _FakeProc(100, [1]),
        grace=0.0,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=7),
        table_fn=lambda: {100: 1},
        sleep_fn=s_zero,
        clock=c_zero,
        is_windows=True,
    )
    assert ok_z is False and rc_z == 7 and sleeps_zero == []

    # D-A12b: M-261218-2203-SO-1 N1(b) frozen-clock max_polls exact-count guard (kills +2 => +3 / -2)
    frozen_sleeps = []
    ok_f, rc_f = bp.kill_tree_detail(
        _FakeProc(100, [1]),
        grace=0.05,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=11),
        table_fn=lambda: {100: 1},
        sleep_fn=frozen_sleeps.append,
        clock=lambda: 100.0,
        is_windows=True,
    )
    assert ok_f is False and rc_f == 11
    assert len(frozen_sleeps) == 3 and all(s == pytest.approx(0.05) for s in frozen_sleeps)


class _NotADict:
    def __init__(self, data):
        self._d = dict(data)
    def __len__(self):
        return len(self._d)
    def items(self):
        return self._d.items()
    def keys(self):
        return self._d.keys()
    def __contains__(self, k):
        return k in self._d


def test_win_kill_tree_presnapshot_error_fails_closed():
    # D-A4 / N2 / kills A3
    calls = [0]

    def pre_fail_then_empty():
        calls[0] += 1
        if calls[0] == 1:
            raise RuntimeError("snapshot blocked")
        return {1: 0}

    ok, rc = bp.kill_tree_detail(
        _FakeProc(100, [1]),
        grace=30,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=128),
        table_fn=pre_fail_then_empty,
        sleep_fn=lambda _dt: None,
        clock=lambda: 100.0,
        is_windows=True,
    )
    assert ok is False and rc == 128

    # Non-dict return from pre-snapshot also fails closed (both list and duck-typed dict-like object)
    ok2, rc2 = bp.kill_tree_detail(
        _FakeProc(100, [1]),
        grace=30,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=42),
        table_fn=lambda: [1, 2, 3],
        sleep_fn=lambda _dt: None,
        clock=lambda: 100.0,
        is_windows=True,
    )
    assert ok2 is False and rc2 == 42

    pre_duck = [_NotADict({100: 1}), {1: 0}]
    ok3, rc3 = bp.kill_tree_detail(
        _FakeProc(100, [0]),
        grace=30,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=43),
        table_fn=lambda: pre_duck.pop(0),
        sleep_fn=lambda _dt: None,
        clock=lambda: 100.0,
        is_windows=True,
    )
    assert ok3 is False and rc3 == 43


def test_win_kill_tree_postsnapshot_error_fails_closed(monkeypatch):
    # D-A5 / N3 / kills A4 + M-261218-2203-SO-1 N1(a) fixed-point RuntimeError fails closed
    calls = [0]

    def pre_ok_then_post_fail():
        calls[0] += 1
        if calls[0] == 1:
            return {100: 1}
        raise RuntimeError("post snapshot failed")

    ok, rc = bp.kill_tree_detail(
        _FakeProc(100, [0]),
        grace=30,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=1),
        table_fn=pre_ok_then_post_fail,
        sleep_fn=lambda _dt: None,
        clock=lambda: 100.0,
        is_windows=True,
    )
    assert ok is False and rc == 1
    assert calls[0] == 2

    # M-261218-2348-SO-1 N1 (B12): 1st post-snapshot fails, 2nd shows tree dead -> must still fail closed immediately
    calls_b12 = [0]

    def pre_ok_first_post_fail_second_dead():
        calls_b12[0] += 1
        if calls_b12[0] == 1:
            return {100: 1}
        if calls_b12[0] == 2:
            raise RuntimeError("transient post snapshot failed")
        return {1: 0}

    ok_b12, rc_b12 = bp.kill_tree_detail(
        _FakeProc(100, [0]),
        grace=30,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=5),
        table_fn=pre_ok_first_post_fail_second_dead,
        sleep_fn=lambda _dt: None,
        clock=lambda: 100.0,
        is_windows=True,
    )
    assert ok_b12 is False and rc_b12 == 5 and calls_b12[0] == 2

    calls2 = [0]
    def pre_ok_then_nondict():
        calls2[0] += 1
        return {100: 1} if calls2[0] == 1 else "bad"

    ok2, rc2 = bp.kill_tree_detail(
        _FakeProc(100, [0]),
        grace=30,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=2),
        table_fn=pre_ok_then_nondict,
        sleep_fn=lambda _dt: None,
        clock=lambda: 100.0,
        is_windows=True,
    )
    assert ok2 is False and rc2 == 2

    with monkeypatch.context() as mp:
        mp.setattr(bp, "_tracked_descendants_fixed_point", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("non-convergent")))
        ok3, rc3 = bp.kill_tree_detail(
            _FakeProc(100, [0]),
            grace=30,
            run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=3),
            table_fn=lambda: {100: 1},
            sleep_fn=lambda _dt: None,
            clock=lambda: 100.0,
            is_windows=True,
        )
        assert ok3 is False and rc3 == 3

    post_duck = [{100: 1}, _NotADict({1: 0})]
    ok4, rc4 = bp.kill_tree_detail(
        _FakeProc(100, [0]),
        grace=30,
        run_fn=lambda *a, **kw: types.SimpleNamespace(returncode=4),
        table_fn=lambda: post_duck.pop(0),
        sleep_fn=lambda _dt: None,
        clock=lambda: 100.0,
        is_windows=True,
    )
    assert ok4 is False and rc4 == 4


def test_win_kill_tree_launch_oserror_fails_closed():
    # D-A3 / N4 / kills A5
    def raise_oserror(*a, **kw):
        raise FileNotFoundError("taskkill missing")

    ok, rc = bp.kill_tree_detail(
        _FakeProc(100, [0]),
        grace=30,
        run_fn=raise_oserror,
        table_fn=lambda: {1: 0},
        sleep_fn=lambda _dt: None,
        clock=lambda: 100.0,
        is_windows=True,
    )
    assert ok is False and rc is None


def test_run_bounded_preserves_kill_returncode(tmp_path, monkeypatch):
    # P6 / kills A6
    # 0. Normal exit & launch error -> kill_returncode is None (real subprocess)
    res_ok = bp.run_bounded([PY, "-c", "print('ok')"], cwd=str(tmp_path), timeout=30)
    assert (
        res_ok.returncode == 0
        and res_ok.kill_status == bp.KILL_NOT_NEEDED
        and res_ok.kill_returncode is None
    ), f"unexpected normal exit result: {res_ok!r}"
    res_err = bp.run_bounded([os.path.join(str(tmp_path), "missing-exe")], cwd=str(tmp_path), timeout=30)
    assert res_err.launch_error is not None and res_err.kill_returncode is None

    # Deterministic timeout simulation with explicit timeout=10 (>=10 deadline guard)
    class _TimeoutProc:
        pid = 54321
        def __init__(self, *a, **kw):
            self.killed = False
        def wait(self, timeout=None):
            if self.killed:
                return -9
            raise bp.subprocess.TimeoutExpired("fake", timeout)
        def kill(self):
            self.killed = True

    times = iter([0.0, 0.5, 15.0] * 4)
    monkeypatch.setattr(bp.subprocess, "Popen", lambda *a, **kw: _TimeoutProc())
    monkeypatch.setattr(bp.time, "monotonic", lambda: next(times))

    # 1. Default kill_tree path delegates to kill_tree_detail and preserves kill_returncode
    monkeypatch.setattr(bp, "kill_tree_detail", lambda proc, grace=bp.KILL_GRACE_SECONDS: (proc.kill() or True, 128))
    res = bp.run_bounded([PY, "-c", "import time; time.sleep(60)"], cwd=str(tmp_path), timeout=10, grace=1)
    assert res.timed_out and res.kill_status == bp.KILL_TREE_SIGNALLED and res.kill_returncode == 128

    # 2. Custom tuple killer (False, 5)
    def tuple_fail_killer(proc, grace):
        proc.kill()
        return (False, 5)
    res2 = bp.run_bounded([PY, "-c", "import time; time.sleep(60)"], cwd=str(tmp_path), timeout=10, grace=1,
                          killer=tuple_fail_killer)
    assert res2.timed_out and res2.kill_status == bp.KILL_TREE_FAILED and res2.kill_returncode == 5

    # 3. Legacy bool killer & wrong-length tuple killer -> kill_returncode stays None
    def legacy_bool_killer(proc, grace):
        proc.kill()
        return True
    res3 = bp.run_bounded([PY, "-c", "import time; time.sleep(60)"], cwd=str(tmp_path), timeout=10, grace=1,
                          killer=legacy_bool_killer)
    assert res3.timed_out and res3.kill_status == bp.KILL_TREE_SIGNALLED and res3.kill_returncode is None

    def one_tuple_killer(proc, grace):
        proc.kill()
        return (True,)
    res3b = bp.run_bounded([PY, "-c", "import time; time.sleep(60)"], cwd=str(tmp_path), timeout=10, grace=1,
                           killer=one_tuple_killer)
    assert res3b.timed_out and res3b.kill_status == bp.KILL_TREE_SIGNALLED and res3b.kill_returncode is None


def test_win32_process_table_and_descendants_live(tmp_path, monkeypatch):
    # P7 + SO N2 ctypes declarations + descendants_from_table; zero skips on Windows AND Linux
    import ctypes
    from ctypes import wintypes

    expected_fields = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]
    assert bp._PROCESSENTRY32W._fields_ == expected_fields
    assert bp.TH32CS_SNAPPROCESS == 0x00000002
    assert bp.INVALID_HANDLE_VALUE == ctypes.c_void_p(-1).value
    assert bp.ERROR_NO_MORE_FILES == 18

    # Cycle-safe descendants_from_table (bounded against runaway loops)
    assert _call_bounded_steps(bp.descendants_from_table, 10, {10: 1, 20: 10, 30: 20, 40: 20, 99: 88}) == {20, 30, 40}
    assert _call_bounded_steps(bp.descendants_from_table, 10, {10: 30, 20: 10, 30: 20}) == {20, 30}
    assert _call_bounded_steps(bp.descendants_from_table, 10, {10: 10, 20: 10}) == {20}

    # Injected kernel32 mock verifying N2 argtypes, restype, dwSize, handle=0 safety, ERROR_NO_MORE_FILES vs error, CloseHandle
    class _MockFn:
        def __init__(self, impl):
            self.argtypes = None
            self.restype = None
            self._impl = impl
        def __call__(self, *args):
            return self._impl(*args)

    class _MockKernel32:
        def __init__(self, snap_val=0, rows=None, next_err=18, first_ok=True):
            self.closed = []
            self.seen_snap_args = None
            self.seen_dwsize = None
            self._rows = list(rows or [])
            self._idx = 0
            self._eof_calls = 0
            self._next_err = next_err
            self._first_ok = first_ok
            self.CreateToolhelp32Snapshot = _MockFn(self._snap)
            self.Process32FirstW = _MockFn(self._first)
            self.Process32NextW = _MockFn(self._next)
            self.CloseHandle = _MockFn(self._close)
            self._snap_val = snap_val

        def _snap(self, flags, pid):
            self.seen_snap_args = (flags, pid)
            return self._snap_val

        def _fill(self, entry_ptr, row):
            pid, ppid = row
            entry_ptr._obj.th32ProcessID = pid
            entry_ptr._obj.th32ParentProcessID = ppid

        def _first(self, snap, entry_ptr):
            self.seen_dwsize = entry_ptr._obj.dwSize
            if not self._first_ok:
                return 0
            self._fill(entry_ptr, self._rows[0])
            self._idx = 1
            return 1

        def _next(self, snap, entry_ptr):
            if self._idx < len(self._rows):
                self._fill(entry_ptr, self._rows[self._idx])
                self._idx += 1
                return 1
            self._eof_calls += 1
            assert self._eof_calls <= 5, "Process32NextW runaway loop"
            return 0

        def _close(self, snap):
            self.closed.append(snap)
            return 1

    mk = _MockKernel32(snap_val=1234, rows=[(10, 1), (20, 10)], next_err=18)
    tbl = _call_bounded_steps(lambda: bp.win32_process_table(kernel32=mk, get_last_error=lambda: mk._next_err))
    assert tbl == {10: 1, 20: 10}
    assert mk.seen_snap_args == (2, 0)
    assert mk.seen_dwsize == ctypes.sizeof(bp._PROCESSENTRY32W)
    assert mk.closed == [1234]
    assert mk.CreateToolhelp32Snapshot.argtypes == (wintypes.DWORD, wintypes.DWORD)
    assert mk.CreateToolhelp32Snapshot.restype == wintypes.HANDLE
    assert mk.Process32FirstW.argtypes == (wintypes.HANDLE, ctypes.POINTER(bp._PROCESSENTRY32W))
    assert mk.Process32FirstW.restype == wintypes.BOOL
    assert mk.Process32NextW.argtypes == (wintypes.HANDLE, ctypes.POINTER(bp._PROCESSENTRY32W))
    assert mk.Process32NextW.restype == wintypes.BOOL
    assert mk.CloseHandle.argtypes == (wintypes.HANDLE,)
    assert mk.CloseHandle.restype == wintypes.BOOL

    # INVALID_HANDLE_VALUE raises RuntimeError without CloseHandle (also covers default get_last_error=None)
    mk_bad_snap = _MockKernel32(snap_val=bp.INVALID_HANDLE_VALUE)
    with pytest.raises(RuntimeError, match="CreateToolhelp32Snapshot"):
        bp.win32_process_table(kernel32=mk_bad_snap, get_last_error=lambda: 5)
    assert mk_bad_snap.closed == []
    with monkeypatch.context() as mp:
        mp.setattr(ctypes, "get_last_error", lambda: 9, raising=False)
        with pytest.raises(RuntimeError, match=r"CreateToolhelp32Snapshot failed: 9"):
            bp.win32_process_table(kernel32=mk_bad_snap)

    # Process32FirstW failure raises RuntimeError AND still closes handle
    mk_first_fail = _MockKernel32(snap_val=55, first_ok=False)
    with pytest.raises(RuntimeError, match="Process32FirstW"):
        bp.win32_process_table(kernel32=mk_first_fail, get_last_error=lambda: 8)
    assert mk_first_fail.closed == [55]

    # Process32NextW non-ERROR_NO_MORE_FILES failure raises RuntimeError AND closes handle
    mk_next_fail = _MockKernel32(snap_val=77, rows=[(10, 1)], next_err=5)
    with pytest.raises(RuntimeError, match="Process32NextW"):
        bp.win32_process_table(kernel32=mk_next_fail, get_last_error=lambda: 5)
    assert mk_next_fail.closed == [77]

    # dll_factory / missing ctypes.WinDLL -> fail-closed RuntimeError (runs on both Windows and Linux)
    with monkeypatch.context() as mp:
        mp.delattr(ctypes, "WinDLL", raising=False)
        with pytest.raises(RuntimeError, match="requires Windows"):
            bp.win32_process_table()
    seen_dll_call = []
    mk_factory_target = _MockKernel32(snap_val=88, rows=[(500, 1)], next_err=18)
    def fake_dll_factory(name, use_last_error=False):
        seen_dll_call.append((name, use_last_error))
        return mk_factory_target
    assert _call_bounded_steps(lambda: bp.win32_process_table(dll_factory=fake_dll_factory, get_last_error=lambda: 18)) == {500: 1}
    assert seen_dll_call == [("kernel32", True)]
    mk_windll_target = _MockKernel32(snap_val=89, rows=[(600, 1)], next_err=18)
    with monkeypatch.context() as mp:
        mp.setattr(ctypes, "WinDLL", lambda name, use_last_error=False: mk_windll_target, raising=False)
        assert _call_bounded_steps(lambda: bp.win32_process_table(get_last_error=lambda: 18)) == {600: 1}

    if os.name == "nt":
        live = bp.win32_process_table()
        assert os.getpid() in live
        child = bp.subprocess.Popen([PY, "-c", "import time; time.sleep(30)"], cwd=str(tmp_path))
        try:
            live2 = bp.win32_process_table()
            assert child.pid in bp.descendants_from_table(os.getpid(), live2)
        finally:
            child.kill()
            child.wait(timeout=10)
    else:
        with pytest.raises(RuntimeError, match="requires Windows"):
            bp.win32_process_table()


def test_exit_code_and_separate_streams(tmp_path):
    res = bp.run_bounded([PY, "-c", "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"],
                         cwd=str(tmp_path), timeout=60)
    assert_child_returncode(res, 3)
    assert not res.timed_out and res.launch_error is None
    assert res.stdout.strip() == b"out" and res.stderr.strip() == b"err"
    assert res.kill_status == bp.KILL_NOT_NEEDED


def test_merged_streams(tmp_path):
    res = bp.run_bounded([PY, "-c", "import sys; print('a', flush=True); print('b', file=sys.stderr)"],
                         cwd=str(tmp_path), timeout=60, merge_stderr=True)
    assert_child_returncode(res, 0)
    assert b"a" in res.stdout and b"b" in res.stdout and res.stderr == b""


def test_stdin_is_not_inherited(tmp_path):
    res = bp.run_bounded([PY, "-c", "import sys; print(repr(sys.stdin.read()))"], cwd=str(tmp_path), timeout=60)
    assert_child_returncode(res, 0)
    assert res.stdout.strip() == b"''"


def test_launch_error_is_reported_not_raised(tmp_path):
    res = bp.run_bounded([os.path.join(str(tmp_path), "no-such-program")], cwd=str(tmp_path), timeout=60)
    assert res.launch_error is not None and res.returncode is None and not res.timed_out, format_child_output(res)


def test_timeout_terminates_whole_tree(tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    started = time.monotonic()
    # The limit leaves room for two interpreter start-ups on slow Windows hosts before the tree is terminated.
    res = bp.run_bounded([PY, "-c", TREE_CHILD, str(pid_file)], cwd=str(tmp_path), timeout=10)
    assert time.monotonic() - started < 90
    assert res.timed_out and res.returncode is None and res.kill_status == bp.KILL_TREE_SIGNALLED, format_child_output(res)
    assert b"tree started" in res.stdout, "output written before the timeout must be kept"
    assert pid_file.exists(), "grandchild must have started before the timeout"
    assert wait_dead(int(pid_file.read_text()), 15), "grandchild must be terminated with the tree"


def test_timeout_terminates_nested_bounded_tree(tmp_path):
    # Counterexample for a group-only kill: the nested worker runs in its own process group or session.
    pid_file = tmp_path / "nested.pid"
    started = time.monotonic()
    res = bp.run_bounded([PY, "-c", NESTED_CHILD, str(pid_file), SCRIPTS_DIR], cwd=str(tmp_path), timeout=15)
    assert time.monotonic() - started < 90
    assert res.timed_out and res.kill_status == bp.KILL_TREE_SIGNALLED
    assert pid_file.exists(), "nested worker must have started before the timeout"
    worker = int(pid_file.read_text())
    try:
        assert wait_dead(worker, 15), "nested worker in its own group must be terminated with the tree"
    finally:
        try:
            still_running = alive(worker)
        except RuntimeError:
            still_running = True
        if still_running:
            try:
                os.kill(worker, signal.SIGKILL if hasattr(signal, "SIGKILL") else signal.SIGTERM)
            except OSError:
                pass


def test_surviving_descendant_cannot_block_return(tmp_path):
    # Counterexample: the tree kill fails and the grandchild survives with the inherited output handle.
    # A pipe-based implementation would wait for end-of-file until the grandchild exits.
    pid_file = tmp_path / "grandchild.pid"
    started = time.monotonic()
    res = bp.run_bounded([PY, "-c", TREE_CHILD, str(pid_file)], cwd=str(tmp_path), timeout=10, grace=5,
                         killer=lambda proc, grace: False)
    elapsed = time.monotonic() - started
    grandchild = int(pid_file.read_text())
    try:
        assert elapsed < 60, "return must be bounded by timeout and grace"
        assert res.timed_out and res.kill_status == bp.KILL_TREE_FAILED
        assert alive(grandchild), "the counterexample requires a surviving descendant"
    finally:
        try:
            os.kill(grandchild, signal.SIGTERM)
        except OSError:
            pass
        wait_dead(grandchild, 15)


def _fake_tasklist(returncode, stdout, timed_out=False, launch_error=None):
    def runner(cmd, cwd, timeout):
        assert cmd[:5] == ["tasklist", "/FO", "CSV", "/NH", "/FI"]
        return types.SimpleNamespace(returncode=returncode, stdout=stdout, timed_out=timed_out, launch_error=launch_error)
    return runner


def test_tasklist_query_failure_is_not_death():
    # Counterexample for the substring probe: a failed query with empty output must not mean "dead".
    for runner in (_fake_tasklist(1, b""), _fake_tasklist(None, b"", timed_out=True),
                   _fake_tasklist(None, b"", launch_error="FileNotFoundError")):
        with pytest.raises(RuntimeError):
            bp.tasklist_alive(4321, runner=runner)


def test_tasklist_requires_exact_pid_column():
    row = b'"python.exe","4321","Console","1","10,000 K"\r\n'
    assert bp.tasklist_alive(4321, runner=_fake_tasklist(0, row)) is True
    assert bp.tasklist_alive(432, runner=_fake_tasklist(0, row)) is False
    assert bp.tasklist_alive(21, runner=_fake_tasklist(0, b"INFO: No tasks are running which match the specified criteria.\r\n")) is False


posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX tree-kill internals")


@posix_only
def test_posix_discovery_past_deadline_is_reported_as_failed(tmp_path, monkeypatch):
    # Counterexample for a round-limited loop: slow discovery must not end in TREE_SIGNALLED.
    def slow(root_pid, deadline=None):
        time.sleep(0.3)
        return {}, True
    monkeypatch.setattr(bp, "posix_descendants", slow)
    res = bp.run_bounded([PY, "-c", "import time; time.sleep(60)"], cwd=str(tmp_path), timeout=2, grace=0.05)
    assert res.timed_out and res.kill_status == bp.KILL_TREE_FAILED


@posix_only
def test_posix_foreign_proc_namespace_is_reported_as_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(bp, "proc_describes_own_namespace", lambda: False)
    assert bp.posix_descendants(os.getpid()) == ({}, False)
    res = bp.run_bounded([PY, "-c", "import time; time.sleep(60)"], cwd=str(tmp_path), timeout=2)
    assert res.timed_out and res.kill_status == bp.KILL_TREE_FAILED


@posix_only
def test_posix_reused_pid_is_not_signalled(tmp_path):
    # A process whose start time differs from the one first seen stands for a reused PID.
    res_dir = tmp_path
    proc = bp.subprocess.Popen([PY, "-c", "import time; time.sleep(60)"], cwd=str(res_dir))
    try:
        start = bp._start_time(proc.pid)
        assert start is not None
        assert bp._signal_identified(proc.pid, start + 1, signal.SIGKILL) is True
        time.sleep(0.5)
        assert proc.poll() is None, "a process with another start time must not be signalled"
        assert bp._signal_identified(proc.pid, start, signal.SIGKILL) is True
        assert proc.wait(timeout=15) is not None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=15)


def _assert_g11_live_fsync_barrier(tmp_path, monkeypatch, spawn_delay, disable_sync=False):
    """A real fsync of a capture fd must be observed while the child lives.

    Signal release only after that event. Replacing the production os.fsync call
    with a no-op cannot satisfy this test because our callback is never invoked.
    """
    import threading
    capture = tmp_path / 'durable.raw'
    release = tmp_path / 'release.signal'
    fsynced_while_live = threading.Event()
    child_pid = []
    result = []
    original_spawn = bp.subprocess.Popen
    original_fsync = bp.os.fsync

    def monitored_spawn(*args, **kwargs):
        if spawn_delay:
            time.sleep(spawn_delay)
        proc = original_spawn(*args, **kwargs)
        child_pid.append(proc.pid)
        return proc

    def observed_fsync(fd):
        if disable_sync:
            return  # deliberate negative mutant: never performs a real fsync
        original_fsync(fd)
        if (child_pid and bp.process_alive(child_pid[0]) and capture.exists()
                and b'DURABLE_EARLY' in capture.read_bytes()):
            fsynced_while_live.set()

    monkeypatch.setattr(bp.subprocess, 'Popen', monitored_spawn)
    monkeypatch.setattr(bp.os, 'fsync', observed_fsync)
    child = ("import pathlib,time; print('DURABLE_EARLY',flush=True); "
             "p=pathlib.Path(" + repr(str(release)) + "); "
             "exec('while not p.exists(): time.sleep(0.02)'); "
             "print('DURABLE_LATE',flush=True)")

    def work():
        result.append(bp.run_bounded([PY, '-c', child], cwd=str(tmp_path), timeout=12,
                                     merge_stderr=True, capture_path=str(capture), flush_interval=0.1))
    thread = threading.Thread(target=work)
    thread.start()
    try:
        deadline = time.monotonic() + (7 if disable_sync else 10)
        while not fsynced_while_live.is_set():
            assert thread.is_alive(), 'child finished before live fsync evidence'
            assert time.monotonic() < deadline, 'live fsync of capture fd not observed'
            time.sleep(0.02)
        assert child_pid and bp.process_alive(child_pid[0])
    finally:
        release.touch(exist_ok=True)
        thread.join(timeout=5)
    assert not thread.is_alive() and len(result) == 1
    assert_child_returncode(result[0], 0)
    assert b'DURABLE_EARLY' in capture.read_bytes() and b'DURABLE_LATE' in capture.read_bytes()


@pytest.mark.parametrize('spawn_delay', [0, 1.7])
def test_g11_durable_output_while_child_is_running(tmp_path, monkeypatch, spawn_delay):
    _assert_g11_live_fsync_barrier(tmp_path, monkeypatch, spawn_delay)


def test_g11_durable_output_no_fsync_mutant_is_rejected(tmp_path, monkeypatch):
    with pytest.raises(AssertionError, match='live fsync of capture fd not observed'):
        _assert_g11_live_fsync_barrier(tmp_path, monkeypatch, 0, disable_sync=True)

def test_g11_raw_capture_timeout_remains_nonzero(tmp_path):
    capture = tmp_path / 'time.raw'
    res = bp.run_bounded([PY, '-c', "import time; print('ALIVE',flush=True); time.sleep(12)"],
                         cwd=str(tmp_path), timeout=1, merge_stderr=True, capture_path=str(capture))
    assert res.timed_out and res.returncode is None, format_child_output(res)
    assert b'ALIVE' in capture.read_bytes()

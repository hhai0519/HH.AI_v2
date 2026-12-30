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

import ctypes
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



# ---- G6: Windows Job Object helpers & lifecycle (deterministic, 0-skip; M-261221-0928-SO-1 N1/N3/N5/N6) ----

class _JobMockFn:
    def __init__(self, impl):
        self.argtypes = None
        self.restype = None
        self._impl = impl

    def __call__(self, *args):
        return self._impl(*args)


def _make_fake_job_kernel32(
    *,
    job_handle=1001,
    set_info_ok=1,
    assign_ok=1,
    terminate_ok=1,
    active_seq=(1, 0),
    query_ok=1,
    snap_handle=2002,
    threads=((100, 777), (200, 888)),
    thread_first_ok=1,
    thread_next_err=bp.ERROR_NO_MORE_FILES,
    open_thread_handle=3003,
    resume_ret=1,
    events=None,
):
    import ctypes
    ev = [] if events is None else events
    idx = {"t": 0, "q": 0}
    captured = {"limit_flags": None, "set_size": None, "query_size": None, "closed": []}

    class _K32:
        pass

    k32 = _K32()

    def _create_job(sa, name):
        ev.append(("CreateJobObjectW", sa, name))
        return job_handle

    def _set_info(jh, cls, ptr, size):
        ev.append(("SetInformationJobObject", jh, cls, size))
        captured["set_size"] = size
        raw = ctypes.cast(ptr, ctypes.POINTER(bp._JOBOBJECT_EXTENDED_LIMIT_INFORMATION)).contents
        captured["limit_flags"] = int(raw.BasicLimitInformation.LimitFlags)
        return set_info_ok

    def _assign(jh, ph):
        ev.append(("AssignProcessToJobObject", jh, ph))
        return assign_ok

    def _term(jh, code):
        ev.append(("TerminateJobObject", jh, code))
        return terminate_ok

    def _query(jh, cls, ptr, size, ret_len_ptr):
        ev.append(("QueryInformationJobObject", jh, cls, size))
        captured["query_size"] = size
        if not query_ok:
            return 0
        seq = list(active_seq)
        val = seq[idx["q"]] if idx["q"] < len(seq) else seq[-1]
        idx["q"] += 1
        info = ctypes.cast(ptr, ctypes.POINTER(bp._JOBOBJECT_BASIC_ACCOUNTING_INFORMATION)).contents
        info.ActiveProcesses = val
        return 1

    def _snap(flags, pid):
        ev.append(("CreateToolhelp32Snapshot", flags, pid))
        return snap_handle

    def _tfirst(sh, ptr):
        if not thread_first_ok or not threads:
            return 0
        te = ctypes.cast(ptr, ctypes.POINTER(bp._THREADENTRY32)).contents
        te.th32OwnerProcessID, te.th32ThreadID = threads[0]
        idx["t"] = 1
        return 1

    def _tnext(sh, ptr):
        if idx["t"] >= len(threads):
            return 0
        te = ctypes.cast(ptr, ctypes.POINTER(bp._THREADENTRY32)).contents
        te.th32OwnerProcessID, te.th32ThreadID = threads[idx["t"]]
        idx["t"] += 1
        return 1

    def _open_thread(access, inherit, tid):
        ev.append(("OpenThread", access, inherit, tid))
        return open_thread_handle

    def _resume_thread(ht):
        ev.append(("ResumeThread", ht))
        return resume_ret

    def _close(h):
        ev.append(("CloseHandle", h))
        captured["closed"].append(h)
        return 1

    k32.CreateJobObjectW = _JobMockFn(_create_job)
    k32.SetInformationJobObject = _JobMockFn(_set_info)
    k32.AssignProcessToJobObject = _JobMockFn(_assign)
    k32.TerminateJobObject = _JobMockFn(_term)
    k32.QueryInformationJobObject = _JobMockFn(_query)
    k32.CreateToolhelp32Snapshot = _JobMockFn(_snap)
    k32.Thread32First = _JobMockFn(_tfirst)
    k32.Thread32Next = _JobMockFn(_tnext)
    k32.OpenThread = _JobMockFn(_open_thread)
    k32.ResumeThread = _JobMockFn(_resume_thread)
    k32.CloseHandle = _JobMockFn(_close)
    return k32, captured, ev, (lambda: thread_next_err)


def test_g6_fast_unit_job_structs_and_limits_n1():
    # Tests #1, #2 + N1 fixed-width ctypes ABI (identical 28/48/64/144/48 on 64-bit Linux & Windows)
    import ctypes
    ptr_sz = ctypes.sizeof(ctypes.c_void_p)
    assert ptr_sz in (4, 8)
    assert ctypes.sizeof(bp._THREADENTRY32) == 28
    assert ctypes.sizeof(bp._IO_COUNTERS) == 48
    assert ctypes.sizeof(bp._JOBOBJECT_BASIC_ACCOUNTING_INFORMATION) == 48
    if ptr_sz == 8:
        assert ctypes.sizeof(bp._JOBOBJECT_BASIC_LIMIT_INFORMATION) == 64
        assert ctypes.sizeof(bp._JOBOBJECT_EXTENDED_LIMIT_INFORMATION) == 144

    # All fields must use fixed-width ctypes (never platform-variable wintypes.DWORD/LONG/BOOL)
    for cls in (
        bp._THREADENTRY32,
        bp._IO_COUNTERS,
        bp._JOBOBJECT_BASIC_LIMIT_INFORMATION,
        bp._JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        bp._JOBOBJECT_BASIC_ACCOUNTING_INFORMATION,
    ):
        for fname, ftype in cls._fields_:
            assert ctypes.sizeof(ftype) in (4, 8, 48, 64), f"unexpected size for {cls.__name__}.{fname}: {ftype}"

    assert bp.CREATE_NEW_PROCESS_GROUP == 0x00000200
    if os.name == "nt":
        assert bp.CREATE_NEW_PROCESS_GROUP == bp.subprocess.CREATE_NEW_PROCESS_GROUP
    assert bp.CREATE_SUSPENDED == 0x00000004
    assert bp.TH32CS_SNAPTHREAD == 0x00000004
    assert bp.THREAD_SUSPEND_RESUME == 0x0002
    assert bp.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE == 0x00002000
    assert bp.JobObjectBasicAccountingInformation == 1
    assert bp.JobObjectExtendedLimitInformation == 9
    assert bp.WIN_JOB_TERMINATE_EXIT_CODE == 1
    assert bp.RESUME_THREAD_FAILED == 0xFFFFFFFF
    assert bp.WIN_MAX_THREAD_ENUM == 65536
    assert not (bp.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE & 0x0800)  # no BREAKAWAY_OK
    assert not (bp.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE & 0x1000)  # no SILENT_BREAKAWAY_OK

    k32, cap, ev, _ = _make_fake_job_kernel32()
    jh = bp._win32_create_kill_on_close_job(kernel32=k32)
    assert jh == 1001
    assert ("CreateJobObjectW", None, None) in ev
    assert (
        "SetInformationJobObject",
        1001,
        bp.JobObjectExtendedLimitInformation,
        ctypes.sizeof(bp._JOBOBJECT_EXTENDED_LIMIT_INFORMATION),
    ) in ev
    assert cap["limit_flags"] == bp.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    assert cap["set_size"] == ctypes.sizeof(bp._JOBOBJECT_EXTENDED_LIMIT_INFORMATION)
    assert k32.CreateJobObjectW.argtypes == (ctypes.c_void_p, ctypes.c_wchar_p)
    assert k32.SetInformationJobObject.argtypes == (ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32)
    assert k32.QueryInformationJobObject.argtypes[3] is ctypes.c_uint32

    # SetInformationJobObject failure closes job handle once and returns None
    k32_sf, _cap_sf, ev_sf, _ = _make_fake_job_kernel32(set_info_ok=0)
    assert bp._win32_create_kill_on_close_job(kernel32=k32_sf) is None
    assert [e for e in ev_sf if e[0] == "CloseHandle"] == [("CloseHandle", 1001)]

    # CreateJobObjectW failure returns None with zero close
    k32_cf, _cap_cf, ev_cf, _ = _make_fake_job_kernel32(job_handle=0)
    assert bp._win32_create_kill_on_close_job(kernel32=k32_cf) is None
    assert [e for e in ev_cf if e[0] == "CloseHandle"] == []

    # ActiveProcesses query checks sizeof(BASIC_ACCOUNTING_INFORMATION)
    assert bp._win32_query_job_active_processes(1001, kernel32=k32) == 1
    assert (
        "QueryInformationJobObject",
        1001,
        bp.JobObjectBasicAccountingInformation,
        ctypes.sizeof(bp._JOBOBJECT_BASIC_ACCOUNTING_INFORMATION),
    ) in ev
    assert cap["query_size"] == ctypes.sizeof(bp._JOBOBJECT_BASIC_ACCOUNTING_INFORMATION)
    assert bp._win32_resume_process_threads(100, kernel32=k32, get_last_error=lambda: bp.ERROR_NO_MORE_FILES) is True
    assert [e[0] for e in ev if e[0] in ("OpenThread", "ResumeThread", "CloseHandle")] == [
        "CloseHandle", "OpenThread", "ResumeThread", "CloseHandle"
    ]

    # Resume error branches: invalid snap, empty tids, failed next, failed OpenThread, RESUME_THREAD_FAILED, prev_count=0
    k_bad_s, _, _, err_s = _make_fake_job_kernel32(snap_handle=bp.INVALID_HANDLE_VALUE)
    assert bp._win32_resume_process_threads(100, kernel32=k_bad_s, get_last_error=err_s) is False
    k_no_t, _, _, err_nt = _make_fake_job_kernel32(threads=((999, 111),))
    assert bp._win32_resume_process_threads(100, kernel32=k_no_t, get_last_error=err_nt) is False
    k_bad_n, _, _, err_bn = _make_fake_job_kernel32(thread_next_err=5)
    assert bp._win32_resume_process_threads(100, kernel32=k_bad_n, get_last_error=err_bn) is False
    k_bad_o, _, _, err_bo = _make_fake_job_kernel32(open_thread_handle=0)
    assert bp._win32_resume_process_threads(100, kernel32=k_bad_o, get_last_error=err_bo) is False
    k_bad_r, _, _, err_br = _make_fake_job_kernel32(resume_ret=bp.RESUME_THREAD_FAILED)
    assert bp._win32_resume_process_threads(100, kernel32=k_bad_r, get_last_error=err_br) is False
    k_zero_r, _, _, err_zr = _make_fake_job_kernel32(resume_ret=0)
    assert bp._win32_resume_process_threads(100, kernel32=k_zero_r, get_last_error=err_zr) is False


def test_g6_fast_unit_job_terminate_poll_and_sweep_n5():
    # Tests #8, #9, #10 + N5 synchronous normal-exit orphan sweep
    clock, sleep_fn, sleeps = _make_fake_clock_and_sleep()
    k_ok, _cap_ok, ev_ok, _ = _make_fake_job_kernel32(active_seq=(1, 0))
    ok, krc, used = bp._win32_terminate_job_and_verify(1001, grace=10, kernel32=k_ok, clock=clock, sleep_fn=sleep_fn)
    assert (ok, krc, used) == (True, 0, True)
    assert sleeps == [bp.WIN_POST_KILL_POLL_SEC]

    # ActiveProcesses stays > 0 past verify_window -> fail-closed (False, None, True)
    clock2, sleep_fn2, sleeps2 = _make_fake_clock_and_sleep()
    k_stuck, _, _, _ = _make_fake_job_kernel32(active_seq=(2,))
    ok2, krc2, used2 = bp._win32_terminate_job_and_verify(1001, grace=0.12, kernel32=k_stuck, clock=clock2, sleep_fn=sleep_fn2)
    assert (ok2, krc2, used2) == (False, None, True) and len(sleeps2) >= 1

    # QueryInformationJobObject fails -> fail-closed (False, None, True) with immediate return (no sleep, single query)
    k_qf, _, ev_qf, _ = _make_fake_job_kernel32(query_ok=0)
    sleeps_qf = []
    assert bp._win32_terminate_job_and_verify(
        1001, grace=10, kernel32=k_qf, clock=lambda: 0.0, sleep_fn=lambda s: sleeps_qf.append(s)
    ) == (False, None, True)
    assert sleeps_qf == [] and len([e for e in ev_qf if e[0] == "QueryInformationJobObject"]) == 1

    # TerminateJobObject returns 0 -> caller must fall back to win32_taskkill
    k_tf, _, _, _ = _make_fake_job_kernel32(terminate_ok=0)
    assert bp._win32_terminate_job_and_verify(1001, grace=10, kernel32=k_tf) == (False, None, False)

    # N5: sweep when ActiveProcesses == 0 returns False and does NOT call TerminateJobObject
    k_clean, _, ev_c, _ = _make_fake_job_kernel32(active_seq=(0,))
    assert bp._win32_sweep_job_if_active(1001, grace=10, kernel32=k_clean) is None
    assert not any(e[0] == "TerminateJobObject" for e in ev_c)

    # N5: sweep when ActiveProcesses > 0 terminates and returns True
    k_orp, _, ev_o, _ = _make_fake_job_kernel32(active_seq=(1, 1, 0))
    assert bp._win32_sweep_job_if_active(1001, grace=10, kernel32=k_orp, clock=clock, sleep_fn=sleep_fn) == bp.KILL_METHOD_WIN32_JOB_SWEEP
    assert any(e[0] == "TerminateJobObject" for e in ev_o)


def test_g6_fast_unit_run_bounded_job_lifecycle_and_base_exc_n3(tmp_path, monkeypatch):
    # Tests #3, #4, #5, #6, #7, #10, #11, #13 (N3 KeyboardInterrupt), #14 (N5 sweep)
    class _SimProc:
        def __init__(self, *, normal_rc=0):
            self.pid = 4321
            self._handle = 9009
            self.killed = False
            self.normal_rc = normal_rc

        def wait(self, timeout=None):
            if self.killed:
                return -9
            if self.normal_rc is None:
                raise bp.subprocess.TimeoutExpired("fake", timeout)
            return self.normal_rc

        def kill(self):
            self.killed = True

    def _run_case(
        *,
        create_ret=777,
        popen_raises=None,
        assign_ret=True,
        assign_raises=None,
        resume_ret=True,
        resume_raises=None,
        normal_rc=0,
        term_result=(True, 0, True),
        sweep_ret=None,
        killer=bp.kill_tree,
        taskkill_detail=(True, 0),
    ):
        ev = []
        proc_holder = []

        def _fake_popen(*a, **kw):
            ev.append(("Popen", kw.get("creationflags", 0)))
            if popen_raises is not None:
                raise popen_raises
            p = _SimProc(normal_rc=normal_rc)
            proc_holder.append(p)
            return p

        def _create():
            ev.append(("create",))
            return create_ret

        def _assign(jh, ph):
            ev.append(("assign", jh, ph))
            if assign_raises is not None:
                raise assign_raises
            return assign_ret

        def _resume(pid):
            ev.append(("resume", pid))
            if resume_raises is not None:
                raise resume_raises
            return resume_ret

        def _term_verify(jh, grace):
            ev.append(("terminate_and_verify", jh, grace))
            return term_result

        def _term_quick(jh):
            ev.append(("terminate_quick", jh))

        def _sweep(jh, grace):
            ev.append(("sweep_if_active", jh))
            return sweep_ret

        def _close(jh):
            ev.append(("close", jh))

        ops = {
            "create": _create,
            "assign": _assign,
            "resume": _resume,
            "terminate_and_verify": _term_verify,
            "terminate_quick": _term_quick,
            "sweep_if_active": _sweep,
            "close": _close,
        }
        times = iter([0.0, 0.5, 20.0, 25.0])
        with monkeypatch.context() as mp:
            mp.setattr(bp.subprocess, "Popen", _fake_popen)
            mp.setattr(bp.time, "monotonic", lambda: next(times, 30.0))
            mp.setattr(bp, "kill_tree_detail", lambda p, g=30: (ev.append(("kill_tree_detail",)), taskkill_detail)[1])
            try:
                res = bp.run_bounded(
                    [PY, "-c", "pass"], str(tmp_path), 10,
                    killer=killer, is_windows=True, job_ops=ops,
                )
            except BaseException as exc:
                return None, ev, proc_holder, exc
        return res, ev, proc_holder, None

    # #3: exact call order with CREATE_SUSPENDED on normal clean exit
    res3, ev3, _, _ = _run_case(normal_rc=0, sweep_ret=None)
    assert_child_returncode(res3, 0)
    assert res3.kill_method is None and res3.kill_status == bp.KILL_NOT_NEEDED
    assert [e[0] for e in ev3] == ["create", "Popen", "assign", "resume", "sweep_if_active", "close"]
    assert ev3[1][1] & bp.CREATE_SUSPENDED

    # #14 (N5): normal exit with leaked orphan -> kill_method == win32_job_sweep
    res14, ev14, _, _ = _run_case(normal_rc=0, sweep_ret=bp.KILL_METHOD_WIN32_JOB_SWEEP)
    assert_child_returncode(res14, 0)
    assert res14.kill_method == bp.KILL_METHOD_WIN32_JOB_SWEEP
    assert [e for e in ev14 if e[0] == "close"] == [("close", 777)]

    # #4: create failure -> no CREATE_SUSPENDED, no assign/resume/close, timeout uses win32_taskkill
    res4, ev4, _, _ = _run_case(create_ret=None, normal_rc=None, taskkill_detail=(True, 0))
    assert res4.timed_out and res4.kill_method == bp.KILL_METHOD_WIN32_TASKKILL
    assert ev4[1][1] == bp.CREATE_NEW_PROCESS_GROUP
    assert not any(e[0] in ("assign", "resume", "close") for e in ev4)

    # #5: assign failure -> close once, STILL resume child, timeout falls back to win32_taskkill
    res5, ev5, _, _ = _run_case(assign_ret=False, normal_rc=None, taskkill_detail=(True, 128))
    assert res5.timed_out and res5.kill_method == bp.KILL_METHOD_WIN32_TASKKILL and res5.kill_returncode == 128
    assert [e for e in ev5 if e[0] == "close"] == [("close", 777)]
    assert any(e[0] == "resume" for e in ev5)

    # #6: resume returns False -> terminate_quick + kill + close once + Win32ResumeThreadError
    res6, ev6, ph6, _ = _run_case(resume_ret=False)
    assert res6.launch_error == "Win32ResumeThreadError" and res6.returncode is None and res6.timed_out is False, format_child_output(res6)
    assert ph6[0].killed is True
    assert any(e[0] == "terminate_quick" for e in ev6)
    assert [e for e in ev6 if e[0] == "close"] == [("close", 777)]

    # #7: Popen OSError -> job closed exactly once
    res7, ev7, _, _ = _run_case(popen_raises=FileNotFoundError("no exe"))
    assert res7.launch_error == "FileNotFoundError"
    assert [e for e in ev7 if e[0] == "close"] == [("close", 777)]

    # #8 + #10: timeout via Job Object vs fallback when TerminateJobObject returns 0 (used_job=False)
    res8, ev8, _, _ = _run_case(normal_rc=None, term_result=(True, 0, True))
    assert res8.timed_out and res8.kill_status == bp.KILL_TREE_SIGNALLED and res8.kill_method == bp.KILL_METHOD_WIN32_JOB
    assert not any(e[0] == "sweep_if_active" for e in ev8)
    assert [e for e in ev8 if e[0] == "close"] == [("close", 777)]
    res10, ev10, _, _ = _run_case(normal_rc=None, term_result=(False, None, False), taskkill_detail=(True, 0))
    assert res10.timed_out and res10.kill_method == bp.KILL_METHOD_WIN32_TASKKILL
    assert any(e[0] == "kill_tree_detail" for e in ev10)

    # #11: custom killer never creates/attaches Job Object and records kill_method="custom"
    res11, ev11, _, _ = _run_case(normal_rc=None, killer=lambda p, g: (p.kill() or False))
    assert res11.timed_out and res11.kill_status == bp.KILL_TREE_FAILED and res11.kill_method == bp.KILL_METHOD_CUSTOM
    assert not any(e[0] in ("create", "assign", "resume", "close") for e in ev11)

    # #13 (N3): KeyboardInterrupt in AssignProcessToJobObject AND ResumeThread kills child, closes job once, re-raises
    _, ev_ka, ph_ka, exc_ka = _run_case(assign_raises=KeyboardInterrupt("assign-ki"))
    assert isinstance(exc_ka, KeyboardInterrupt) and ph_ka[0].killed is True
    assert any(e[0] == "terminate_quick" for e in ev_ka)
    assert [e for e in ev_ka if e[0] == "close"] == [("close", 777)]

    _, ev_kr, ph_kr, exc_kr = _run_case(resume_raises=KeyboardInterrupt("resume-ki"))
    assert isinstance(exc_kr, KeyboardInterrupt) and ph_kr[0].killed is True
    assert any(e[0] == "terminate_quick" for e in ev_kr)
    assert [e for e in ev_kr if e[0] == "close"] == [("close", 777)]

    # #13b (N3): assign_ret=False + resume_ret=False or KeyboardInterrupt -> terminate_quick NOT called, proc killed, close once
    res_af_rf, ev_af_rf, ph_af_rf, _ = _run_case(assign_ret=False, resume_ret=False)
    assert res_af_rf.launch_error == "Win32ResumeThreadError" and ph_af_rf[0].killed is True
    assert not any(e[0] == "terminate_quick" for e in ev_af_rf)
    assert [e for e in ev_af_rf if e[0] == "close"] == [("close", 777)]

    _, ev_af_ki, ph_af_ki, exc_af_ki = _run_case(assign_ret=False, resume_raises=KeyboardInterrupt("assign-false-ki"))
    assert isinstance(exc_af_ki, KeyboardInterrupt) and ph_af_ki[0].killed is True
    assert not any(e[0] == "terminate_quick" for e in ev_af_ki)
    assert [e for e in ev_af_ki if e[0] == "close"] == [("close", 777)]

    # Preemptive mutation-kill coverage: grace forwarding, custom 2-tuple killer, POSIX kill_method, monkeypatched Popen skip
    assert next(e[2] for e in ev8 if e[0] == "terminate_and_verify") == 30
    times_g = iter([0.0, 0.5, 20.0, 25.0])
    ev_g = []
    with monkeypatch.context() as mp:
        mp.setattr(bp.subprocess, "Popen", lambda *a, **kw: _SimProc(normal_rc=None))
        mp.setattr(bp.time, "monotonic", lambda: next(times_g, 30.0))
        res_g = bp.run_bounded(
            [PY, "-c", "pass"], str(tmp_path), 10, grace=17, is_windows=True,
            job_ops={
                "create": lambda: 777,
                "assign": lambda jh, ph: True,
                "resume": lambda pid: True,
                "terminate_and_verify": lambda jh, gr: (ev_g.append(("tv", gr)) or (True, 0, True)),
                "terminate_quick": lambda jh: None,
                "sweep_if_active": lambda jh, gr: None,
                "close": lambda jh: None,
            },
        )
    assert res_g.kill_method == bp.KILL_METHOD_WIN32_JOB and ev_g == [("tv", 17)]

    ev_sg = []
    with monkeypatch.context() as mp:
        mp.setattr(bp.subprocess, "Popen", lambda *a, **kw: _SimProc(normal_rc=0))
        res_sg = bp.run_bounded(
            [PY, "-c", "pass"], str(tmp_path), 10, grace=19, is_windows=True,
            job_ops={
                "create": lambda: 777,
                "assign": lambda jh, ph: True,
                "resume": lambda pid: True,
                "terminate_and_verify": lambda jh, gr: (True, 0, True),
                "terminate_quick": lambda jh: None,
                "sweep_if_active": lambda jh, gr: (ev_sg.append(("sw", gr)) or bp.KILL_METHOD_WIN32_JOB_SWEEP),
                "close": lambda jh: None,
            },
        )
    assert res_sg.kill_method == bp.KILL_METHOD_WIN32_JOB_SWEEP and ev_sg == [("sw", 19)]

    res_c2, _, _, _ = _run_case(normal_rc=None, killer=lambda p, g: (True, 42))
    assert res_c2.timed_out and res_c2.kill_status == bp.KILL_TREE_SIGNALLED
    assert res_c2.kill_returncode == 42 and res_c2.kill_method == bp.KILL_METHOD_CUSTOM

    times_p = iter([0.0, 0.5, 20.0, 25.0])
    with monkeypatch.context() as mp:
        mp.setattr(bp.subprocess, "Popen", lambda *a, **kw: _SimProc(normal_rc=None))
        mp.setattr(bp.time, "monotonic", lambda: next(times_p, 30.0))
        mp.setattr(bp, "kill_tree_detail", lambda p, g=30: (True, None))
        res_px = bp.run_bounded([PY, "-c", "pass"], str(tmp_path), 10, is_windows=False)
    assert res_px.timed_out and res_px.kill_method == bp.KILL_METHOD_POSIX_PROC

    with monkeypatch.context() as mp:
        mp.setattr(bp.subprocess, "Popen", lambda *a, **kw: _SimProc(normal_rc=0))
        mp.setattr(bp, "_default_win32_job_ops", lambda: (_ for _ in ()).throw(AssertionError("should not attach job")))
        res_mp = bp.run_bounded([PY, "-c", "pass"], str(tmp_path), 10, is_windows=True)
    assert_child_returncode(res_mp, 0)
    assert res_mp.kill_method is None

    # is_windows=False with job_ops supplied must NOT invoke Job Object
    ev_no_win = []
    with monkeypatch.context() as mp:
        mp.setattr(bp.subprocess, "Popen", lambda *a, **kw: _SimProc(normal_rc=0))
        res_nw = bp.run_bounded(
            [PY, "-c", "pass"], str(tmp_path), 10, is_windows=False,
            job_ops={
                "create": lambda: (ev_no_win.append("create") or 777),
                "assign": lambda jh, ph: True,
                "resume": lambda pid: True,
                "terminate_and_verify": lambda jh, gr: (True, 0, True),
                "terminate_quick": lambda jh: None,
                "sweep_if_active": lambda jh, gr: None,
                "close": lambda jh: None,
            },
        )
    assert_child_returncode(res_nw, 0)
    assert ev_no_win == []

    # job_ops=None with Popen matching _ORIG_POPEN must use _default_win32_job_ops (kills L714/L715 mutations on Linux & Windows)
    ev_def = []
    def _spy_popen(*a, **kw):
        return _SimProc(normal_rc=0)
    spy_ops = {
        "create": lambda: (ev_def.append("create") or 777),
        "assign": lambda jh, ph: (ev_def.append("assign") or True),
        "resume": lambda pid: (ev_def.append("resume") or True),
        "terminate_and_verify": lambda jh, gr: (True, 0, True),
        "terminate_quick": lambda jh: None,
        "sweep_if_active": lambda jh, gr: (ev_def.append("sweep_if_active") or None),
        "close": lambda jh: ev_def.append("close"),
    }
    with monkeypatch.context() as mp:
        mp.setattr(bp, "_ORIG_POPEN", _spy_popen)
        mp.setattr(bp.subprocess, "Popen", _spy_popen)
        mp.setattr(bp, "_default_win32_job_ops", lambda: spy_ops)
        res_def = bp.run_bounded([PY, "-c", "pass"], str(tmp_path), 10, is_windows=True)
    assert_child_returncode(res_def, 0)
    assert ev_def == ["create", "assign", "resume", "sweep_if_active", "close"]

    # is_windows=None reads bp.os.name (kills M-6c6d1a5fd1 on Linux; capture_path+merge_stderr avoids os.O_TEMPORARY)
    ev_osnt = []
    cwd_str = str(tmp_path)
    cap_path = str(tmp_path / "os_nt_cap.bin")
    spy_ops2 = {
        "create": lambda: (ev_osnt.append("create") or 777),
        "assign": lambda jh, ph: (ev_osnt.append("assign") or True),
        "resume": lambda pid: (ev_osnt.append("resume") or True),
        "terminate_and_verify": lambda jh, gr: (True, 0, True),
        "terminate_quick": lambda jh: None,
        "sweep_if_active": lambda jh, gr: (ev_osnt.append("sweep_if_active") or None),
        "close": lambda jh: ev_osnt.append("close"),
    }
    with monkeypatch.context() as mp:
        mp.setattr(bp.os, "name", "nt")
        mp.setattr(bp.subprocess, "Popen", lambda *a, **kw: _SimProc(normal_rc=0))
        res_osnt = bp.run_bounded(
            [PY, "-c", "pass"], cwd_str, 10, merge_stderr=True, capture_path=cap_path, is_windows=None, job_ops=spy_ops2
        )
    assert_child_returncode(res_osnt, 0)
    assert ev_osnt == ["create", "assign", "resume", "sweep_if_active", "close"]


def test_g6_fast_unit_job_helpers_branches_and_bounds(monkeypatch):
    # Preemptive mutation-kill coverage for every helper branch in scripts/bounded_process.py (0 skip)
    import ctypes

    # _win32_get_kernel32_job: factory->None, missing WinDLL, and valid dll_factory("kernel32", use_last_error=True)
    assert bp._win32_get_kernel32_job(dll_factory=lambda *a, **kw: None) is None
    with monkeypatch.context() as mp:
        mp.delattr(ctypes, "WinDLL", raising=False)
        assert bp._win32_get_kernel32_job() is None
    dll_calls = []
    k_cfg, _, _, _ = _make_fake_job_kernel32()
    def _fake_dll(name, use_last_error=False):
        dll_calls.append((name, use_last_error))
        return k_cfg
    assert bp._win32_get_kernel32_job(dll_factory=_fake_dll) is k_cfg
    assert dll_calls == [("kernel32", True)]
    # Default dll_factory=None falls back to ctypes.WinDLL("kernel32", use_last_error=True)
    dll_calls_def = []
    k_cfg2, _, _, _ = _make_fake_job_kernel32()
    def _fake_windll(name, use_last_error=False):
        dll_calls_def.append((name, use_last_error))
        return k_cfg2
    with monkeypatch.context() as mp:
        mp.setattr(bp.ctypes, "WinDLL", _fake_windll, raising=False)
        assert bp._win32_get_kernel32_job() is k_cfg2
    assert dll_calls_def == [("kernel32", True)]
    for fn_name in (
        "CreateJobObjectW", "SetInformationJobObject", "AssignProcessToJobObject",
        "TerminateJobObject", "QueryInformationJobObject", "CreateToolhelp32Snapshot",
        "Thread32First", "Thread32Next", "OpenThread", "ResumeThread", "CloseHandle",
    ):
        fn_obj = getattr(k_cfg, fn_name)
        assert fn_obj.argtypes is not None and fn_obj.restype is not None

    # _win32_close_handle: handle=0 no-op, factory->None no-op, valid handle closed once
    called_none = []
    bp._win32_close_handle(0, dll_factory=lambda *a, **kw: called_none.append(1) or k_cfg)
    assert called_none == []
    bp._win32_close_handle(1234, dll_factory=lambda *a, **kw: None)
    k_cl, cap_cl, _, _ = _make_fake_job_kernel32()
    bp._win32_close_handle(1234, kernel32=k_cl)
    assert cap_cl["closed"] == [1234]

    # _win32_create_kill_on_close_job / assign / query / terminate / sweep with dll_factory->None
    none_dll = lambda *a, **kw: None
    assert bp._win32_create_kill_on_close_job(dll_factory=none_dll) is None
    assert bp._win32_assign_process_to_job(1001, 2002, dll_factory=none_dll) is False
    assert bp._win32_resume_process_threads(100, dll_factory=none_dll) is False
    assert bp._win32_query_job_active_processes(1001, dll_factory=none_dll) is None
    assert bp._win32_terminate_job_and_verify(1001, dll_factory=none_dll) == (False, None, False)
    with monkeypatch.context() as mp:
        mp.setattr(
            bp, "_win32_query_job_active_processes",
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not query when k32 is None")),
        )
        assert bp._win32_sweep_job_if_active(1001, dll_factory=none_dll) == bp.KILL_METHOD_WIN32_JOB_SWEEP_QUERY_FAILED

    # _win32_assign_process_to_job True and False
    k_a1, _, _, _ = _make_fake_job_kernel32(assign_ok=1)
    k_a0, _, _, _ = _make_fake_job_kernel32(assign_ok=0)
    assert bp._win32_assign_process_to_job(1001, 2002, kernel32=k_a1) is True
    assert bp._win32_assign_process_to_job(1001, 2002, kernel32=k_a0) is False

    # _win32_resume_process_threads: snap=0, Thread32First=0, multi-thread same-pid matching
    k_s0, _, ev_s0, err_s0 = _make_fake_job_kernel32(snap_handle=0)
    assert bp._win32_resume_process_threads(100, kernel32=k_s0, get_last_error=err_s0) is False
    assert not any(e[0] == "CloseHandle" for e in ev_s0)

    k_tf0, _, ev_tf0, err_tf0 = _make_fake_job_kernel32(thread_first_ok=0)
    assert bp._win32_resume_process_threads(100, kernel32=k_tf0, get_last_error=err_tf0) is False
    assert [e for e in ev_tf0 if e[0] == "CloseHandle"] == [("CloseHandle", 2002)]

    # _group_kwargs default (both nt and posix via bp.os.name) and explicit is_windows branches
    expected_default = {"creationflags": bp.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    assert bp._group_kwargs() == expected_default
    with monkeypatch.context() as mp:
        mp.setattr(bp.os, "name", "nt")
        assert bp._group_kwargs() == {"creationflags": bp.CREATE_NEW_PROCESS_GROUP}
        mp.setattr(bp.os, "name", "posix")
        assert bp._group_kwargs() == {"start_new_session": True}
    assert bp._group_kwargs(is_windows=True) == {"creationflags": bp.CREATE_NEW_PROCESS_GROUP}
    assert bp._group_kwargs(bp.CREATE_SUSPENDED, is_windows=True) == {
        "creationflags": bp.CREATE_NEW_PROCESS_GROUP | bp.CREATE_SUSPENDED
    }
    assert bp._group_kwargs(is_windows=False) == {"start_new_session": True}

    k_mt, _, ev_mt, err_mt = _make_fake_job_kernel32(threads=((100, 777), (100, 778), (200, 888)))
    assert bp._win32_resume_process_threads(100, kernel32=k_mt, get_last_error=err_mt) is True
    assert ("CreateToolhelp32Snapshot", bp.TH32CS_SNAPTHREAD, 0) in ev_mt
    assert ("OpenThread", bp.THREAD_SUSPEND_RESUME, 0, 777) in ev_mt
    assert [e[3] for e in ev_mt if e[0] == "OpenThread"] == [777, 778]
    assert len([e for e in ev_mt if e[0] == "ResumeThread"]) == 2
    assert len([e for e in ev_mt if e[0] == "CloseHandle"]) == 3

    # get_last_error=None uses ctypes.get_last_error
    k_gle, _, _, _ = _make_fake_job_kernel32(threads=((100, 777),))
    with monkeypatch.context() as mp:
        mp.setattr(bp.ctypes, "get_last_error", lambda: bp.ERROR_NO_MORE_FILES, raising=False)
        assert bp._win32_resume_process_threads(100, kernel32=k_gle, get_last_error=None) is True

    # Bounded thread enumeration (prevents OOM on infinite Thread32Next mutant)
    k_bm2, _, _, err_bm2 = _make_fake_job_kernel32(threads=((100, 1), (100, 2), (100, 3)))
    assert bp._win32_resume_process_threads(100, kernel32=k_bm2, get_last_error=err_bm2, max_threads=2) is False
    k_bm3, _, _, err_bm3 = _make_fake_job_kernel32(threads=((100, 1), (100, 2), (100, 3)))
    assert bp._win32_resume_process_threads(100, kernel32=k_bm3, get_last_error=err_bm3, max_threads=3) is True

    k_bn, _, ev_bn, err_bn = _make_fake_job_kernel32(thread_next_err=5)
    assert bp._win32_resume_process_threads(100, kernel32=k_bn, get_last_error=err_bn) is False
    assert [e for e in ev_bn if e[0] == "CloseHandle"] == [("CloseHandle", 2002)]

    k_ot, _, ev_ot, err_ot = _make_fake_job_kernel32(open_thread_handle=0)
    assert bp._win32_resume_process_threads(100, kernel32=k_ot, get_last_error=err_ot) is False
    assert [e for e in ev_ot if e[0] == "CloseHandle"] == [("CloseHandle", 2002)]

    # _win32_query_job_active_processes failure
    k_q0, _, _, _ = _make_fake_job_kernel32(query_ok=0)
    assert bp._win32_query_job_active_processes(1001, kernel32=k_q0) is None

    # _win32_terminate_job_and_verify: grace=0 immediate break, grace=0.03 min(poll, remaining), frozen clock max_polls
    sleeps_0 = []
    k_g0, _, _, _ = _make_fake_job_kernel32(active_seq=(1,))
    assert bp._win32_terminate_job_and_verify(
        1001, grace=0, kernel32=k_g0, clock=lambda: 0.0, sleep_fn=lambda s: sleeps_0.append(s)
    ) == (False, None, True)
    assert sleeps_0 == []

    sleeps_03 = []
    k_g03, _, _, _ = _make_fake_job_kernel32(active_seq=(1, 0))
    assert bp._win32_terminate_job_and_verify(
        1001, grace=0.03, kernel32=k_g03, clock=lambda: 0.0, sleep_fn=lambda s: sleeps_03.append(s)
    ) == (True, 0, True)
    assert len(sleeps_03) == 1 and sleeps_03[0] == pytest.approx(0.03)

    sleeps_fr = []
    k_fr, _, ev_fr, _ = _make_fake_job_kernel32(active_seq=(1,))
    assert bp._win32_terminate_job_and_verify(
        1001, grace=0.05, kernel32=k_fr, clock=lambda: 0.0, sleep_fn=lambda s: sleeps_fr.append(s)
    ) == (False, None, True)
    q_calls = len([e for e in ev_fr if e[0] == "QueryInformationJobObject"])
    assert q_calls == 3 and len(sleeps_fr) == 3

    # Non-zero clock ensures deadline - clock() (not deadline + clock())
    t_nz = iter([10.0, 10.05])
    sleeps_nz = []
    k_nz, _, _, _ = _make_fake_job_kernel32(active_seq=(1,))
    assert bp._win32_terminate_job_and_verify(
        1001, grace=0.05, kernel32=k_nz, clock=lambda: next(t_nz, 10.05), sleep_fn=lambda s: sleeps_nz.append(s)
    ) == (False, None, True)
    assert sleeps_nz == []

    # _win32_sweep_job_if_active: query_ok=0 -> QUERY_FAILED, active=(2, 0) -> SWEEP
    k_sq0, _, ev_sq0, _ = _make_fake_job_kernel32(query_ok=0)
    assert bp._win32_sweep_job_if_active(1001, kernel32=k_sq0) == bp.KILL_METHOD_WIN32_JOB_SWEEP_QUERY_FAILED
    assert not any(e[0] == "TerminateJobObject" for e in ev_sq0)
    k_s2, _, ev_s2, _ = _make_fake_job_kernel32(active_seq=(2, 0))
    clk2, slp2, _ = _make_fake_clock_and_sleep()
    assert bp._win32_sweep_job_if_active(1001, kernel32=k_s2, clock=clk2, sleep_fn=slp2) == bp.KILL_METHOD_WIN32_JOB_SWEEP
    assert [e for e in ev_s2 if e[0] == "TerminateJobObject"] == [("TerminateJobObject", 1001, bp.WIN_JOB_TERMINATE_EXIT_CODE)]

    # _default_win32_job_ops keys and terminate_quick
    ops = bp._default_win32_job_ops()
    assert set(ops.keys()) == {
        "create", "assign", "resume", "terminate_and_verify", "terminate_quick", "sweep_if_active", "query_peak_memory", "close",
    }
    k_tq, _, ev_tq, _ = _make_fake_job_kernel32()
    with monkeypatch.context() as mp:
        mp.setattr(bp, "_win32_get_kernel32_job", lambda: k_tq)
        ops["terminate_quick"](1001)
    assert [e for e in ev_tq if e[0] == "TerminateJobObject"] == [("TerminateJobObject", 1001, bp.WIN_JOB_TERMINATE_EXIT_CODE)]
    with monkeypatch.context() as mp:
        mp.setattr(bp, "_win32_get_kernel32_job", lambda: None)
        ops["terminate_quick"](1001)

    # _kill_reap_proc swallows OSError on kill and TimeoutExpired on wait, forwarding grace
    wait_timeouts = []
    class _FailReapProc:
        def kill(self):
            raise OSError("already dead")
        def wait(self, timeout=None):
            wait_timeouts.append(timeout)
            raise bp.subprocess.TimeoutExpired("fake", timeout)
    bp._kill_reap_proc(_FailReapProc(), 13)
    assert wait_timeouts == [13]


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
    if os.name == "nt":
        assert res.kill_method == bp.KILL_METHOD_WIN32_JOB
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
    if os.name == "nt":
        assert res.kill_method == bp.KILL_METHOD_WIN32_JOB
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


@pytest.mark.skipif(os.name != "nt", reason="live Win32 Job Object tests")
def test_g6_win32_live_job_timeout_broken_parent_chain_kills_orphan(tmp_path):
    # #12a / N2: intermediate child spawns orphan grandchild and exits; parent still sleeps until timeout.
    # Taskkill by parent chain cannot reach grandchild, whereas Win32 Job Object kills it atomically.
    pid_file = tmp_path / "orphan_to.pid"
    child = (
        "import subprocess, sys, time\n"
        "inter = (\n"
        "  \"import subprocess, sys\\n\"\n"
        "  \"g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\\n\"\n"
        "  \"open(sys.argv[1], 'w', encoding='utf-8', newline='\\\\n').write(str(g.pid))\\n\"\n"
        ")\n"
        "p = subprocess.Popen([sys.executable, '-c', inter, sys.argv[1]])\n"
        "p.wait(timeout=30)\n"
        "print('orphan armed', flush=True)\n"
        "time.sleep(120)\n"
    )
    res = bp.run_bounded([PY, "-c", child, str(pid_file)], cwd=str(tmp_path), timeout=12)
    assert res.timed_out and res.kill_status == bp.KILL_TREE_SIGNALLED, format_child_output(res)
    assert res.kill_method == bp.KILL_METHOD_WIN32_JOB
    assert pid_file.exists(), "orphan grandchild PID file missing"
    grandchild = int(pid_file.read_text(encoding="utf-8").strip())
    assert wait_dead(grandchild, bp.WIN_POST_KILL_VERIFY_SEC), "orphan grandchild survived Job Object terminate"


@pytest.mark.skipif(os.name != "nt", reason="live Win32 Job Object tests")
def test_g6_win32_live_job_normal_exit_sweeps_orphan_grandchild(tmp_path):
    # #12b / N2(c) / N5: child spawns long-lived grandchild then exits normally (rc=0).
    # Job Object must synchronously sweep grandchild (kill_method == win32_job_sweep) and terminate it.
    pid_file = tmp_path / "orphan_ok.pid"
    child = (
        "import subprocess, sys\n"
        "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "open(sys.argv[1], 'w', encoding='utf-8', newline=chr(10)).write(str(g.pid))\n"
        "print('exiting normal', flush=True)\n"
    )
    res = bp.run_bounded([PY, "-c", child, str(pid_file)], cwd=str(tmp_path), timeout=60)
    assert_child_returncode(res, 0)
    assert res.kill_status == bp.KILL_NOT_NEEDED
    assert res.kill_method == bp.KILL_METHOD_WIN32_JOB_SWEEP
    assert pid_file.exists(), "orphan grandchild PID file missing"
    grandchild = int(pid_file.read_text(encoding="utf-8").strip())
    assert wait_dead(grandchild, bp.WIN_POST_KILL_VERIFY_SEC), "orphan grandchild survived Job Object normal-exit sweep"


# ---- TD-212(a) / B1 / B4 memory limit tests ----

def test_classify_memory_limit_exceeded_b4():
    assert bp.classify_memory_limit_exceeded(0, False, b"MemoryError") is False
    assert bp.classify_memory_limit_exceeded(1, False, b"Traceback\nMemoryError\n") is True
    assert bp.classify_memory_limit_exceeded(1, False, b"fatal: out of memory") is True
    assert bp.classify_memory_limit_exceeded(1, False, b"AssertionError") is None
    assert bp.classify_memory_limit_exceeded(-9, False, b"") is None
    assert bp.classify_memory_limit_exceeded(None, True, b"MemoryError") is None
    assert bp.classify_memory_limit_exceeded(None, False, b"MemoryError") is None
    assert bp.classify_memory_limit_exceeded(1, True, b"MemoryError") is None


def test_run_bounded_memory_limit_validation_and_posix_prlimit(tmp_path, monkeypatch):
    for bad in (0, -1, True, False, 1.5, "64"):
        with pytest.raises(ValueError, match="memory_limit_bytes"):
            bp.run_bounded([sys.executable, "-c", "pass"], str(tmp_path), 10.0, memory_limit_bytes=bad)

    calls = []

    def _prl_ok(pid, res_id, limits):
        calls.append((pid, res_id, limits))

    monkeypatch.setattr(bp, "resource", types.SimpleNamespace(RLIMIT_DATA=2))
    r_ok = bp.run_bounded(
        [sys.executable, "-c", "print('ok')"], str(tmp_path), 10.0,
        is_windows=False, memory_limit_bytes=64 * 1024 * 1024, prlimit_fn=_prl_ok,
    )
    assert_child_returncode(r_ok, 0)
    assert r_ok.launch_error is None and r_ok.timed_out is False
    assert r_ok.memory_limit_exceeded is False
    assert len(calls) == 1 and calls[0][1] == 2 and calls[0][2] == (64 * 1024 * 1024, 64 * 1024 * 1024)

    class _FakeProcPosix:
        def __init__(self, sink):
            self.pid = 54321
            self._handle = 222
            self._sink = sink

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self._sink.append(1)

    with monkeypatch.context() as mp_min:
        mp_min.setattr(bp.subprocess, "Popen", lambda *a, **kw: _FakeProcPosix([]))
        r_min = bp.run_bounded(
            [sys.executable, "-c", "pass"], str(tmp_path), 10.0,
            is_windows=False, memory_limit_bytes=1, prlimit_fn=_prl_ok,
        )
        assert_child_returncode(r_min, 0)
        assert calls[-1][2] == (1, 1)

    with monkeypatch.context() as mp_none:
        mp_none.setattr(bp, "resource", types.SimpleNamespace())
        mp_none.setattr(bp.subprocess, "Popen", lambda *a, **kw: _FakeProcPosix([]))
        r_none = bp.run_bounded(
            [sys.executable, "-c", "pass"], str(tmp_path), 10.0,
            is_windows=False, memory_limit_bytes=None,
        )
        assert_child_returncode(r_none, 0)
        assert r_none.launch_error is None and r_none.memory_limit_exceeded is None

    def _prl_gone(pid, res_id, limits):
        raise ProcessLookupError("gone")

    r_gone = bp.run_bounded(
        [sys.executable, "-c", "pass"], str(tmp_path), 10.0,
        is_windows=False, memory_limit_bytes=64 * 1024 * 1024, prlimit_fn=_prl_gone,
    )
    assert_child_returncode(r_gone, 0)
    assert r_gone.launch_error is None

    def _prl_err(pid, res_id, limits):
        raise PermissionError("denied")

    killed_err = []
    with monkeypatch.context() as mp_err:
        mp_err.setattr(bp.subprocess, "Popen", lambda *a, **kw: _FakeProcPosix(killed_err))
        r_err = bp.run_bounded(
            [sys.executable, "-c", "import time; time.sleep(5)"], str(tmp_path), 10.0,
            is_windows=False, memory_limit_bytes=64 * 1024 * 1024, prlimit_fn=_prl_err,
        )
    assert r_err.returncode is None and r_err.launch_error == "MemoryLimitError:PermissionError", format_child_output(r_err)
    assert r_err.timed_out is False and len(killed_err) == 1

    monkeypatch.undo()
    # Real child OOM check on current OS (Win32 Job Object or Linux RLIMIT_DATA)
    r_oom = bp.run_bounded(
        [sys.executable, "-c", "import time; time.sleep(0.3); buf = bytearray(128 * 1024 * 1024); print(len(buf))"],
        str(tmp_path), 15.0, merge_stderr=True, memory_limit_bytes=64 * 1024 * 1024,
    )
    assert r_oom.launch_error is None and r_oom.returncode != 0, format_child_output(r_oom)
    assert r_oom.memory_limit_exceeded is True


def test_run_bounded_win32_job_memory_fail_closed_b4(tmp_path, monkeypatch):
    killed = []

    class _FakeProc:
        pid = 12345
        _handle = 111

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            killed.append(1)

    assert bp.JOB_OBJECT_LIMIT_JOB_MEMORY == 0x200
    assert bp._default_win32_job_ops()["query_peak_memory"] is bp._win32_query_job_peak_memory
    monkeypatch.setattr(bp.subprocess, "Popen", lambda *a, **kw: _FakeProc())
    create_kwargs = []

    def _create_fail(**kw):
        create_kwargs.append(kw)
        return None

    ops_create_fail = {
        "create": _create_fail,
        "assign": lambda j, p: True,
        "resume": lambda pid: True,
        "terminate_and_verify": lambda j, g: (True, 0, True),
        "terminate_quick": lambda j: None,
        "sweep_if_active": lambda j, g: None,
        "close": lambda j: None,
    }
    r1 = bp.run_bounded(
        [sys.executable, "-c", "pass"], str(tmp_path), 10.0,
        is_windows=True, job_ops=ops_create_fail, memory_limit_bytes=64 * 1024 * 1024,
    )
    assert r1.launch_error == "Win32JobMemoryLimitError" and r1.returncode is None and r1.timed_out is False, format_child_output(r1)
    assert create_kwargs == [{"memory_limit_bytes": 64 * 1024 * 1024}]

    r1_none = bp.run_bounded(
        [sys.executable, "-c", "pass"], str(tmp_path), 10.0,
        is_windows=True, job_ops=ops_create_fail, memory_limit_bytes=None,
    )
    assert_child_returncode(r1_none, 0)
    assert r1_none.launch_error is None

    r_nk_none = bp.run_bounded(
        [sys.executable, "-c", "pass"], str(tmp_path), 10.0,
        is_windows=True, killer=lambda p, g: True, memory_limit_bytes=None,
    )
    assert_child_returncode(r_nk_none, 0)
    assert r_nk_none.launch_error is None

    # Mocked non-default killer with memory_limit_bytes on Windows must fail closed
    r_nokiller = bp.run_bounded(
        [sys.executable, "-c", "pass"], str(tmp_path), 10.0,
        is_windows=True, killer=lambda p, g: True, memory_limit_bytes=64 * 1024 * 1024,
    )
    assert r_nokiller.launch_error == "Win32JobMemoryLimitError" and r_nokiller.timed_out is False

    # Assign failure with memory_limit_bytes must kill child and return Win32JobMemoryLimitError
    closed = []
    ops_assign_fail = {
        "create": lambda **kw: 999,
        "assign": lambda j, p: False,
        "resume": lambda pid: True,
        "terminate_and_verify": lambda j, g: (True, 0, True),
        "terminate_quick": lambda j: None,
        "sweep_if_active": lambda j, g: None,
        "close": lambda j: closed.append(j),
    }
    killed.clear()
    r2 = bp.run_bounded(
        [sys.executable, "-c", "pass"], str(tmp_path), 10.0,
        is_windows=True, job_ops=ops_assign_fail, memory_limit_bytes=64 * 1024 * 1024,
    )
    assert r2.launch_error == "Win32JobMemoryLimitError" and closed == [999] and r2.timed_out is False and len(killed) >= 1

    def _fake_k32(set_fn=None, query_fn=None):
        return types.SimpleNamespace(
            CreateJobObjectW=lambda *a: 42,
            SetInformationJobObject=set_fn or (lambda *a: 1),
            AssignProcessToJobObject=lambda *a: 1,
            TerminateJobObject=lambda *a: 1,
            QueryInformationJobObject=query_fn or (lambda *a: 1),
            CreateToolhelp32Snapshot=lambda *a: 1,
            Thread32First=lambda *a: 0,
            Thread32Next=lambda *a: 0,
            OpenThread=lambda *a: 0,
            ResumeThread=lambda *a: 1,
            CloseHandle=lambda *a: 1,
        )

    # Unit check: _win32_create_kill_on_close_job sets JOB_OBJECT_LIMIT_JOB_MEMORY & JobMemoryLimit
    seen_info = {}
    job = bp._win32_create_kill_on_close_job(kernel32=_fake_k32(
        set_fn=lambda j, c, p, s: (seen_info.update({
            "flags": int(ctypes.cast(p, ctypes.POINTER(bp._JOBOBJECT_EXTENDED_LIMIT_INFORMATION)).contents.BasicLimitInformation.LimitFlags),
            "job_mem": int(ctypes.cast(p, ctypes.POINTER(bp._JOBOBJECT_EXTENDED_LIMIT_INFORMATION)).contents.JobMemoryLimit),
        }) or 1),
    ), memory_limit_bytes=128 * 1024 * 1024)
    assert job == 42
    assert seen_info["flags"] == (bp.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | bp.JOB_OBJECT_LIMIT_JOB_MEMORY)
    assert seen_info["job_mem"] == 128 * 1024 * 1024

    # _win32_query_job_peak_memory: k32 None, ok=0, ok=1
    assert bp._win32_query_job_peak_memory(42, dll_factory=lambda *a, **kw: None) is None
    assert bp._win32_query_job_peak_memory(42, kernel32=_fake_k32(query_fn=lambda *a: 0)) is None

    def _query_ok(j, cls, ptr, sz, ret):
        ctypes.cast(ptr, ctypes.POINTER(bp._JOBOBJECT_EXTENDED_LIMIT_INFORMATION)).contents.PeakJobMemoryUsed = 123456
        return 1

    assert bp._win32_query_job_peak_memory(42, kernel32=_fake_k32(query_fn=_query_ok)) == 123456

    # query_peak_memory wired into run_bounded result
    ops_peak = {
        "create": lambda **kw: 777,
        "assign": lambda j, p: True,
        "resume": lambda pid: True,
        "terminate_and_verify": lambda j, g: (True, 0, True),
        "terminate_quick": lambda j: None,
        "sweep_if_active": lambda j, g: None,
        "query_peak_memory": lambda j: 654321,
        "close": lambda j: None,
    }
    r_peak = bp.run_bounded(
        [sys.executable, "-c", "pass"], str(tmp_path), 10.0,
        is_windows=True, job_ops=ops_peak,
    )
    assert_child_returncode(r_peak, 0)
    assert r_peak.peak_memory_bytes == 654321

    ops_no_peak = {k: v for k, v in ops_peak.items() if k != "query_peak_memory"}
    r_nopeak = bp.run_bounded(
        [sys.executable, "-c", "pass"], str(tmp_path), 10.0,
        is_windows=True, job_ops=ops_no_peak,
    )
    assert_child_returncode(r_nopeak, 0)
    assert r_nopeak.peak_memory_bytes is None


def test_run_bounded_posix_unsupported_platform(tmp_path, monkeypatch):
    killed = []

    class _FakeProc:
        pid = 9999
        _handle = 333

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            killed.append(1)

    assert bp.JOB_OBJECT_LIMIT_JOB_MEMORY == 0x200
    assert bp._default_win32_job_ops()["query_peak_memory"] is bp._win32_query_job_peak_memory
    monkeypatch.setattr(bp.subprocess, "Popen", lambda *a, **kw: _FakeProc())
    for res_obj in (types.SimpleNamespace(RLIMIT_DATA=2), types.SimpleNamespace(prlimit=lambda *a: None)):
        killed.clear()
        monkeypatch.setattr(bp, "resource", res_obj)
        r_unsup = bp.run_bounded(
            [sys.executable, "-c", "pass"], str(tmp_path), 10.0,
            is_windows=False, memory_limit_bytes=64 * 1024 * 1024, prlimit_fn=None,
        )
        assert r_unsup.returncode is None and r_unsup.launch_error == "MemoryLimitError:UnsupportedPlatform", format_child_output(r_unsup)
        assert r_unsup.timed_out is False and len(killed) == 1


def test_td213_nb1_two_threads_partial_open_thread_failure_both_orders():
    """TD-213 NB1 (P05): 2 target threads with 1 OpenThread returning 0 fails closed in both orders."""
    for fail_tid in (778, 777):
        k32, _, ev, err = _make_fake_job_kernel32(threads=((100, 777), (100, 778), (200, 888)))

        def _open_partial(access, inherit, tid, _fail=fail_tid, _ev=ev):
            _ev.append(("OpenThread", access, inherit, tid))
            return 0 if tid == _fail else 3000 + tid

        k32.OpenThread = _JobMockFn(_open_partial)
        assert bp._win32_resume_process_threads(100, kernel32=k32, get_last_error=err) is False
        opened = [e[3] for e in ev if e[0] == "OpenThread"]
        resumed = [e[1] for e in ev if e[0] == "ResumeThread"]
        closed = [e[1] for e in ev if e[0] == "CloseHandle"]
        if fail_tid == 778:
            assert opened == [777, 778]
            assert resumed == [3777]
            assert closed == [2002, 3777]
        else:
            assert opened == [777]
            assert resumed == []
            assert closed == [2002]


def test_td213_nb2_sweep_four_states_direct_and_run_bounded(tmp_path, monkeypatch):
    """TD-213 NB2 + N3: distinct None / SWEEP / UNVERIFIED / QUERY_FAILED outcomes."""
    assert bp.KILL_METHOD_WIN32_JOB_SWEEP_UNVERIFIED == "win32_job_sweep_unverified"
    assert bp.KILL_METHOD_WIN32_JOB_SWEEP_QUERY_FAILED == "win32_job_sweep_query_failed"

    k_ok0, _, _, _ = _make_fake_job_kernel32(active_seq=(0,))
    assert bp._win32_sweep_job_if_active(1001, kernel32=k_ok0) is None

    k_qfail, _, ev_qf, _ = _make_fake_job_kernel32(query_ok=0)
    assert bp._win32_sweep_job_if_active(1001, kernel32=k_qfail) == bp.KILL_METHOD_WIN32_JOB_SWEEP_QUERY_FAILED
    assert not any(e[0] == "TerminateJobObject" for e in ev_qf)

    k_sw, _, _, _ = _make_fake_job_kernel32(active_seq=(2, 0))
    clk_sw, slp_sw, _ = _make_fake_clock_and_sleep()
    assert bp._win32_sweep_job_if_active(1001, kernel32=k_sw, clock=clk_sw, sleep_fn=slp_sw) == bp.KILL_METHOD_WIN32_JOB_SWEEP

    k_unv, _, ev_unv, _ = _make_fake_job_kernel32(active_seq=(2, 1))
    clk_u, slp_u, _ = _make_fake_clock_and_sleep()
    assert bp._win32_sweep_job_if_active(1001, grace=0.05, kernel32=k_unv, clock=clk_u, sleep_fn=slp_u) == bp.KILL_METHOD_WIN32_JOB_SWEEP_UNVERIFIED
    assert any(e[0] == "TerminateJobObject" for e in ev_unv)

    # Also test terminate_ok=0 (TerminateJobObject fails -> ok=False -> UNVERIFIED)
    k_tf, _, _, _ = _make_fake_job_kernel32(active_seq=(1,), terminate_ok=0)
    assert bp._win32_sweep_job_if_active(1001, grace=0.05, kernel32=k_tf) == bp.KILL_METHOD_WIN32_JOB_SWEEP_UNVERIFIED

    # run_bounded forwards every non-empty string directly to kill_method (no bool branch)
    class _SimProc:
        pid = 4321
        _handle = 9009

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(bp.subprocess, "Popen", lambda *a, **kw: _SimProc())
    for ret_val, exp_method in (
        (None, None),
        (bp.KILL_METHOD_WIN32_JOB_SWEEP, bp.KILL_METHOD_WIN32_JOB_SWEEP),
        (bp.KILL_METHOD_WIN32_JOB_SWEEP_UNVERIFIED, bp.KILL_METHOD_WIN32_JOB_SWEEP_UNVERIFIED),
        (bp.KILL_METHOD_WIN32_JOB_SWEEP_QUERY_FAILED, bp.KILL_METHOD_WIN32_JOB_SWEEP_QUERY_FAILED),
    ):
        ops = {
            "create": lambda **kw: 900,
            "assign": lambda jh, ph: True,
            "resume": lambda pid: True,
            "terminate_and_verify": lambda jh, gr: (True, 0, True),
            "terminate_quick": lambda jh: None,
            "sweep_if_active": lambda jh, gr, _r=ret_val: _r,
            "close": lambda jh: None,
        }
        res = bp.run_bounded(
            [sys.executable, "-c", "pass"], str(tmp_path), 10.0,
            is_windows=True, job_ops=ops,
        )
        assert res.returncode == 0 and res.kill_method == exp_method, format_child_output(res)


def test_c4_run_bounded_kills_tree_on_parent_base_exception(tmp_path, monkeypatch):
    """C4: KeyboardInterrupt/BaseException during proc.wait terminates child+grandchild tree and re-raises."""
    # Branch 1: Win32 Job Object path calls terminate_and_verify, reaps proc, closes job, re-raises
    events = []

    class _InterruptProc:
        pid = 5150
        _handle = 8888

        def wait(self, timeout=None):
            raise KeyboardInterrupt("parent interrupted")

        def kill(self):
            events.append("kill")

    with monkeypatch.context() as mp:
        mp.setattr(bp.subprocess, "Popen", lambda *a, **kw: _InterruptProc())
        job_ops = {
            "create": lambda **kw: (events.append("create") or 901),
            "assign": lambda jh, ph: (events.append("assign") or True),
            "resume": lambda pid: (events.append("resume") or True),
            "terminate_and_verify": lambda jh, gr: (events.append(("term_job", jh, gr)) or (True, 0, True)),
            "terminate_quick": lambda jh: events.append("term_quick"),
            "sweep_if_active": lambda jh, gr: events.append("sweep"),
            "close": lambda jh: events.append(("close", jh)),
        }
        with pytest.raises(KeyboardInterrupt, match="parent interrupted"):
            bp.run_bounded(
                [PY, "-c", "pass"], str(tmp_path), 10.0, grace=11, is_windows=True, job_ops=job_ops
            )
    assert events == ["create", "assign", "resume", ("term_job", 901, 11), "kill", ("close", 901)]

    # Branch 2: custom killer path calls killer(proc, grace), reaps proc, closes out+err tempfiles, re-raises
    custom_events = []
    created_files = []
    real_tmp = bp.tempfile.TemporaryFile

    def _track_tmp(*a, **kw):
        f = real_tmp(*a, **kw)
        created_files.append(f)
        return f

    class _InterruptProc2:
        pid = 5151

        def wait(self, timeout=None):
            raise KeyboardInterrupt("custom ki")

        def kill(self):
            custom_events.append("kill")

    with monkeypatch.context() as mp:
        mp.setattr(bp.tempfile, "TemporaryFile", _track_tmp)
        mp.setattr(bp.subprocess, "Popen", lambda *a, **kw: _InterruptProc2())
        with pytest.raises(KeyboardInterrupt, match="custom ki"):
            bp.run_bounded(
                [PY, "-c", "pass"], str(tmp_path), 10.0, grace=12, is_windows=False,
                killer=lambda p, g: (custom_events.append(("killer", p.pid, g)) or True),
            )
    assert custom_events == [("killer", 5151, 12), "kill"]
    assert len(created_files) == 2 and all(f.closed for f in created_files)

    # Branch 3: non-job default killer calls kill_tree_detail(proc, grace), reaps proc, re-raises
    kt_events = []
    with monkeypatch.context() as mp:
        mp.setattr(bp.subprocess, "Popen", lambda *a, **kw: _InterruptProc2())
        mp.setattr(bp, "kill_tree_detail", lambda p, g=30: (kt_events.append(("kt", p.pid, g)) or (True, 0)))
        with pytest.raises(KeyboardInterrupt, match="custom ki"):
            bp.run_bounded([PY, "-c", "pass"], str(tmp_path), 10.0, grace=13, is_windows=False)
    assert kt_events == [("kt", 5151, 13)]

    # Branch 4: real child + grandchild tree is dead after KeyboardInterrupt during wait
    pid_file = tmp_path / "grandchild.pid"
    real_wait = bp.subprocess.Popen.wait
    interrupted = {"done": False}
    seen_child = {}

    def _interrupt_after_grandchild(self, timeout=None):
        if pid_file.is_file() and pid_file.read_text(encoding="utf-8").strip().isdigit() and not interrupted["done"]:
            seen_child["pid"] = self.pid
            seen_child["gpid"] = int(pid_file.read_text(encoding="utf-8").strip())
            interrupted["done"] = True
            raise KeyboardInterrupt("stop tree")
        return real_wait(self, timeout=timeout)

    with monkeypatch.context() as mp:
        mp.setattr(bp.subprocess.Popen, "wait", _interrupt_after_grandchild)
        with pytest.raises(KeyboardInterrupt, match="stop tree"):
            bp.run_bounded(
                [PY, "-c", TREE_CHILD, str(pid_file)], str(tmp_path), 30.0, flush_interval=0.1,
            )
    assert interrupted["done"] is True
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if not alive(seen_child["pid"]) and not alive(seen_child["gpid"]):
            break
        time.sleep(0.1)
    assert not alive(seen_child["pid"])
    assert not alive(seen_child["gpid"])

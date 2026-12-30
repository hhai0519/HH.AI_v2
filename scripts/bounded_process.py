#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/bounded_process.py

Bounded child-process execution for gates and test referees (B-107 canonical tooling, slice 2;
G6 Windows Job Object extension).

  run_bounded(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None) -> BoundedResult
  process_alive(pid) -> bool

Contract:
1. The child starts in its own process group (POSIX: new session; Windows:
   CREATE_NEW_PROCESS_GROUP) with stdin connected to DEVNULL.
2. stdout and stderr are written to anonymous temporary files, never to pipes, so a
   descendant that keeps an inherited output handle open cannot make the caller wait
   for end-of-file. The operating system removes the files when they are closed.
3. On Windows (when using the default `kill_tree` killer and unpatched `subprocess.Popen`),
   `run_bounded` creates an unnamed Job Object configured with
   `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (without breakaway flags), spawns the child with
   `CREATE_NEW_PROCESS_GROUP | CREATE_SUSPENDED`, attaches it via `AssignProcessToJobObject`,
   and resumes its threads via `TH32CS_SNAPTHREAD` + `OpenThread` + `ResumeThread`.
   - On timeout: calls `TerminateJobObject` and polls `ActiveProcesses == 0` within the
     bounded verification window (`kill_method="win32_job"`). If `TerminateJobObject` fails
     to signal, falls back to `kill_tree_detail` (`kill_method="win32_taskkill"`).
   - On normal exit: synchronously checks `ActiveProcesses`; if > 0 (leaked orphan
     descendants), terminates and polls until `ActiveProcesses == 0`
     (`kill_method="win32_job_sweep"`), then closes the job handle exactly once.
   - If Job creation/configuration fails, spawns without `CREATE_SUSPENDED` and falls back
     to `kill_tree_detail` (`taskkill /T /F` + Toolhelp32 fixed-point verification).
   - Any exception (including `BaseException`) between `Popen` success and thread resume
     kills and reaps the suspended child and closes the job handle exactly once before
     re-raising.
4. On POSIX, on timeout the descendants of the child are found through /proc and stopped with
   SIGSTOP until no new descendant appears, then the child's process group and every found
   process receive SIGKILL (`kill_method="posix_proc"`). Discovery and freezing stop at a
   deadline of `grace` seconds. A found process is signalled only while its /proc start time
   is unchanged, through a pidfd where the platform offers one, so a reused PID is not signalled.
5. Waiting is bounded: after the timeout the call spends at most about `grace` seconds
   in the tree kill and at most `grace` seconds trying to reap the direct child; if the
   child is not reaped in that time, returncode stays None.
6. kill_status is TREE_SIGNALLED only when the platform tree kill succeeded and verified
   (or POSIX discovery completed before the deadline); otherwise TREE_KILL_FAILED.
   kill_method records which termination path ran (`win32_job`, `win32_job_sweep`,
   `win32_taskkill`, `posix_proc`, `custom`, or None).
7. Launch errors (OSError, or Win32ResumeThreadError if a suspended child cannot be resumed)
   are reported in launch_error and never raised.
8. process_alive treats zombies as dead and raises RuntimeError when the platform query
   itself fails, so a failed query is never reported as "not alive".

Limitation: on POSIX (or on Windows when Job Object creation/assignment fails or a custom
killer is supplied), descendants left behind by a child that exits normally before the
timeout are not swept. On Windows with Job Object attached, normal-exit orphan descendants
are synchronously swept and recorded with `kill_method="win32_job_sweep"`.
"""

import csv
import ctypes
from ctypes import wintypes
import io
import os
import re
try:
    import resource
except ImportError:
    resource = None
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from typing import Optional

KILL_GRACE_SECONDS = 30
KILL_NOT_NEEDED = "NOT_NEEDED"
KILL_TREE_SIGNALLED = "TREE_SIGNALLED"
KILL_TREE_FAILED = "TREE_KILL_FAILED"
PROBE_TIMEOUT_SECONDS = 60
WIN_POST_KILL_VERIFY_SEC = 10.0
WIN_POST_KILL_POLL_SEC = 0.05
TH32CS_SNAPPROCESS = 0x00000002
TH32CS_SNAPTHREAD = 0x00000004
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_SUSPENDED = 0x00000004
THREAD_SUSPEND_RESUME = 0x0002
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
_OOM_OUTPUT_RE = re.compile(r"(?:memoryerror|out of memory)", re.IGNORECASE)
JobObjectBasicAccountingInformation = 1
JobObjectExtendedLimitInformation = 9
WIN_JOB_TERMINATE_EXIT_CODE = 1
RESUME_THREAD_FAILED = 0xFFFFFFFF
WIN_MAX_THREAD_ENUM = 65536
KILL_METHOD_WIN32_JOB = "win32_job"
KILL_METHOD_WIN32_JOB_SWEEP = "win32_job_sweep"
KILL_METHOD_WIN32_JOB_SWEEP_UNVERIFIED = "win32_job_sweep_unverified"
# N3: win32_job_sweep_query_failed indicates only that the post-exit job query failed; it does NOT imply termination.
KILL_METHOD_WIN32_JOB_SWEEP_QUERY_FAILED = "win32_job_sweep_query_failed"
KILL_METHOD_WIN32_TASKKILL = "win32_taskkill"
KILL_METHOD_POSIX_PROC = "posix_proc"
KILL_METHOD_CUSTOM = "custom"
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
ERROR_NO_MORE_FILES = 18

_ORIG_POPEN = subprocess.Popen


@dataclass
class BoundedResult:
    returncode: Optional[int]
    timed_out: bool
    launch_error: Optional[str]
    stdout: bytes
    stderr: bytes
    kill_status: str
    kill_returncode: Optional[int] = None
    kill_method: Optional[str] = None
    peak_memory_bytes: Optional[int] = None
    memory_limit_exceeded: Optional[bool] = None


def classify_memory_limit_exceeded(returncode: Optional[int], timed_out: bool, output: bytes) -> Optional[bool]:
    """B4: True only on nonzero non-timeout exit with MemoryError/OOM text; False on rc==0; else None."""
    if returncode == 0:
        return False
    if returncode is not None and not timed_out and _OOM_OUTPUT_RE.search(output.decode("utf-8", errors="replace")):
        return True
    return None


def _group_kwargs(extra_flags: int = 0, *, is_windows: Optional[bool] = None):
    win = (os.name == "nt") if is_windows is None else bool(is_windows)
    if win:
        return {"creationflags": CREATE_NEW_PROCESS_GROUP | extra_flags}
    return {"start_new_session": True}


# ---------------------------------------------------------------------------
# POSIX process table through /proc
# ---------------------------------------------------------------------------

def _stat_fields(pid):
    """Fields after the command name of /proc/<pid>/stat; raises OSError when unreadable or gone."""
    with open("/proc/" + str(pid) + "/stat", "rb") as handle:
        return handle.read().rsplit(b")", 1)[1].split()


def proc_describes_own_namespace():
    try:
        return os.readlink("/proc/self") == str(os.getpid())
    except OSError:
        return False


def posix_descendants(root_pid, deadline=None):
    """Return ({pid: start_time}, complete) for the descendants of root_pid found through /proc.

    complete is False when /proc is unavailable or describes another PID namespace, when a
    process entry could not be read for a reason other than the process having exited, or
    when the deadline (time.monotonic value) passed during the scan.
    """
    if not proc_describes_own_namespace():
        return {}, False
    try:
        names = os.listdir("/proc")
    except OSError:
        return {}, False
    complete = True
    parent_of, start_of = {}, {}
    for name in names:
        if deadline is not None and time.monotonic() > deadline:
            return {}, False
        if not name.isdigit():
            continue
        try:
            fields = _stat_fields(name)
            parent_of[int(name)] = int(fields[1])
            start_of[int(name)] = int(fields[19])
        except (FileNotFoundError, ProcessLookupError):
            continue
        except (OSError, IndexError, ValueError):
            complete = False
    children = {}
    for pid, ppid in parent_of.items():
        children.setdefault(ppid, []).append(pid)
    found, stack = {}, [root_pid]
    while stack:
        for pid in children.get(stack.pop(), []):
            if pid not in found:
                found[pid] = start_of[pid]
                stack.append(pid)
    return found, complete


def _start_time(pid):
    try:
        return int(_stat_fields(pid)[19])
    except (OSError, IndexError, ValueError):
        return None


def _signal_identified(pid, start, sig):
    """Signal pid only while it is still the process first seen (same start time).

    Returns True when the signal was delivered or the process is already gone or replaced.
    """
    fd = None
    if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
        try:
            fd = os.pidfd_open(pid)
        except ProcessLookupError:
            return True
        except OSError:
            fd = None
    try:
        if _start_time(pid) != start:
            return True
        if fd is not None:
            signal.pidfd_send_signal(fd, sig)
        else:
            os.kill(pid, sig)
        return True
    except ProcessLookupError:
        return True
    except OSError:
        return False
    finally:
        if fd is not None:
            os.close(fd)


def _signal_child(pid, sig):
    # The direct child is not reaped yet, so its PID cannot be reused.
    try:
        os.kill(pid, sig)
        return True
    except ProcessLookupError:
        return True
    except OSError:
        return False


def _kill_posix_tree(root_pid, grace):
    deadline = time.monotonic() + grace
    ok = _signal_child(root_pid, signal.SIGSTOP)
    stopped = {}
    while True:
        found, complete = posix_descendants(root_pid, deadline)
        fresh = {pid: start for pid, start in found.items() if pid not in stopped}
        for pid, start in fresh.items():
            ok = _signal_identified(pid, start, signal.SIGSTOP) and ok
            stopped[pid] = start
        if not complete or time.monotonic() > deadline:
            ok = False
            break
        if not fresh:
            break
    try:
        os.killpg(root_pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:
        ok = False
    for pid in sorted(stopped):
        ok = _signal_identified(pid, stopped[pid], signal.SIGKILL) and ok
    return _signal_child(root_pid, signal.SIGKILL) and ok


# ---------------------------------------------------------------------------
# Win32 Toolhelp32 process table (legacy/fallback tree verification)
# ---------------------------------------------------------------------------

class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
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


def _configure_kernel32_toolhelp(kernel32):
    kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W))
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W))
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL


def win32_process_table(*, kernel32=None, get_last_error=None, dll_factory=None) -> dict[int, int]:
    """Return {pid: ppid} using Win32 Toolhelp32Snapshot; raises RuntimeError on non-Windows or probe failure."""
    if kernel32 is None:
        factory = getattr(ctypes, "WinDLL", None) if dll_factory is None else dll_factory
        if factory is None:
            raise RuntimeError("win32_process_table requires Windows")
        kernel32 = factory("kernel32", use_last_error=True)
    _configure_kernel32_toolhelp(kernel32)
    err_fn = ctypes.get_last_error if get_last_error is None else get_last_error
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE:
        raise RuntimeError(f"CreateToolhelp32Snapshot failed: {err_fn()}")
    table: dict[int, int] = {}
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        if not kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            raise RuntimeError(f"Process32FirstW failed: {err_fn()}")
        while True:
            table[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                err = err_fn()
                if err == ERROR_NO_MORE_FILES:
                    break
                raise RuntimeError(f"Process32NextW failed: {err}")
    finally:
        kernel32.CloseHandle(snap)
    return table


def descendants_from_table(root_pid: int, table: dict[int, int]) -> set[int]:
    """Return all descendant PIDs of root_pid (excluding root_pid), safe against cycles."""
    children: dict[int, list[int]] = {}
    for pid, ppid in table.items():
        children.setdefault(ppid, []).append(pid)
    found: set[int] = set()
    stack = [root_pid]
    while stack:
        parent = stack.pop()
        for child in children.get(parent, ()):
            if child != root_pid:
                found.add(child)
                stack.append(child)
    return found


def _tracked_descendants_fixed_point(root_pid: int, pre_desc: set[int], post_table: dict[int, int]) -> set[int]:
    """Compute known descendants as fixed point over {root_pid} | pre_desc across post_table."""
    known = {root_pid} | set(pre_desc)
    for _ in range(len(post_table) + 1):
        added = {pid for pid, ppid in post_table.items() if ppid in known and pid not in known}
        if not added:
            break
        known |= added
    else:
        raise RuntimeError("descendant fixed point did not converge")
    known.discard(root_pid)
    return known


# ---------------------------------------------------------------------------
# Win32 Job Object helpers (fixed-width ctypes ABI per M-261221-0928-SO-1 N1)
# ---------------------------------------------------------------------------

class _THREADENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("cntUsage", ctypes.c_uint32),
        ("th32ThreadID", ctypes.c_uint32),
        ("th32OwnerProcessID", ctypes.c_uint32),
        ("tpBasePri", ctypes.c_int32),
        ("tpDeltaPri", ctypes.c_int32),
        ("dwFlags", ctypes.c_uint32),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_int64),
        ("TotalKernelTime", ctypes.c_int64),
        ("ThisPeriodTotalUserTime", ctypes.c_int64),
        ("ThisPeriodTotalKernelTime", ctypes.c_int64),
        ("TotalPageFaultCount", ctypes.c_uint32),
        ("TotalProcesses", ctypes.c_uint32),
        ("ActiveProcesses", ctypes.c_uint32),
        ("TotalTerminatedProcesses", ctypes.c_uint32),
    ]


def _configure_kernel32_job(kernel32):
    kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p)
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.SetInformationJobObject.argtypes = (
        ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32
    )
    kernel32.SetInformationJobObject.restype = ctypes.c_int
    kernel32.AssignProcessToJobObject.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    kernel32.AssignProcessToJobObject.restype = ctypes.c_int
    kernel32.TerminateJobObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    kernel32.TerminateJobObject.restype = ctypes.c_int
    kernel32.QueryInformationJobObject.argtypes = (
        ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)
    )
    kernel32.QueryInformationJobObject.restype = ctypes.c_int
    kernel32.CreateToolhelp32Snapshot.argtypes = (ctypes.c_uint32, ctypes.c_uint32)
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.Thread32First.argtypes = (ctypes.c_void_p, ctypes.POINTER(_THREADENTRY32))
    kernel32.Thread32First.restype = ctypes.c_int
    kernel32.Thread32Next.argtypes = (ctypes.c_void_p, ctypes.POINTER(_THREADENTRY32))
    kernel32.Thread32Next.restype = ctypes.c_int
    kernel32.OpenThread.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
    kernel32.OpenThread.restype = ctypes.c_void_p
    kernel32.ResumeThread.argtypes = (ctypes.c_void_p,)
    kernel32.ResumeThread.restype = ctypes.c_uint32
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel32.CloseHandle.restype = ctypes.c_int


def _win32_get_kernel32_job(kernel32=None, dll_factory=None):
    if kernel32 is None:
        factory = getattr(ctypes, "WinDLL", None) if dll_factory is None else dll_factory
        if factory is None:
            return None
        kernel32 = factory("kernel32", use_last_error=True)
        if kernel32 is None:
            return None
    _configure_kernel32_job(kernel32)
    return kernel32


def _win32_close_handle(handle, *, kernel32=None, dll_factory=None) -> None:
    if not handle:
        return
    k32 = _win32_get_kernel32_job(kernel32, dll_factory)
    if k32 is None:
        return
    k32.CloseHandle(handle)


def _win32_create_kill_on_close_job(*, kernel32=None, dll_factory=None, memory_limit_bytes: Optional[int] = None) -> Optional[int]:
    k32 = _win32_get_kernel32_job(kernel32, dll_factory)
    if k32 is None:
        return None
    job = k32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if memory_limit_bytes is not None:
        flags |= JOB_OBJECT_LIMIT_JOB_MEMORY
        info.JobMemoryLimit = memory_limit_bytes
    info.BasicLimitInformation.LimitFlags = flags
    ok = k32.SetInformationJobObject(
        job,
        JobObjectExtendedLimitInformation,
        ctypes.byref(info),
        ctypes.sizeof(info),
    )
    if not ok:
        k32.CloseHandle(job)
        return None
    return job


def _win32_assign_process_to_job(job_handle, proc_handle, *, kernel32=None, dll_factory=None) -> bool:
    k32 = _win32_get_kernel32_job(kernel32, dll_factory)
    if k32 is None:
        return False
    return bool(k32.AssignProcessToJobObject(job_handle, proc_handle))


def _win32_resume_process_threads(
    pid: int,
    *,
    kernel32=None,
    get_last_error=None,
    dll_factory=None,
    max_threads: int = WIN_MAX_THREAD_ENUM,
) -> bool:
    k32 = _win32_get_kernel32_job(kernel32, dll_factory)
    if k32 is None:
        return False
    err_fn = ctypes.get_last_error if get_last_error is None else get_last_error
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return False
    tids: list[int] = []
    try:
        entry = _THREADENTRY32()
        entry.dwSize = ctypes.sizeof(entry)
        if not k32.Thread32First(snap, ctypes.byref(entry)):
            return False
        for _ in range(max_threads):
            if int(entry.th32OwnerProcessID) == int(pid):
                tids.append(int(entry.th32ThreadID))
            if not k32.Thread32Next(snap, ctypes.byref(entry)):
                if err_fn() == ERROR_NO_MORE_FILES:
                    break
                return False
        else:
            return False
    finally:
        k32.CloseHandle(snap)
    resumed_any = False
    for tid in tids:
        hthread = k32.OpenThread(THREAD_SUSPEND_RESUME, 0, tid)
        if not hthread:
            return False
        try:
            prev_count = int(k32.ResumeThread(hthread))
            if prev_count == RESUME_THREAD_FAILED:
                return False
            if prev_count >= 1:
                resumed_any = True
        finally:
            k32.CloseHandle(hthread)
    return resumed_any


def _win32_query_job_active_processes(job_handle, *, kernel32=None, dll_factory=None) -> Optional[int]:
    k32 = _win32_get_kernel32_job(kernel32, dll_factory)
    if k32 is None:
        return None
    info = _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
    ret_len = ctypes.c_uint32()
    ok = k32.QueryInformationJobObject(
        job_handle,
        JobObjectBasicAccountingInformation,
        ctypes.byref(info),
        ctypes.sizeof(info),
        ctypes.byref(ret_len),
    )
    if not ok:
        return None
    return int(info.ActiveProcesses)


def _win32_terminate_job_and_verify(
    job_handle,
    grace=KILL_GRACE_SECONDS,
    *,
    kernel32=None,
    dll_factory=None,
    clock=time.monotonic,
    sleep_fn=time.sleep,
) -> tuple[bool, Optional[int], bool]:
    """Terminate job and poll ActiveProcesses == 0; returns (ok, kill_rc, used_job)."""
    k32 = _win32_get_kernel32_job(kernel32, dll_factory)
    if k32 is None:
        return False, None, False
    if not k32.TerminateJobObject(job_handle, WIN_JOB_TERMINATE_EXIT_CODE):
        return False, None, False
    verify_window = max(0.0, min(float(grace), WIN_POST_KILL_VERIFY_SEC))
    deadline = clock() + verify_window
    max_polls = int(verify_window / WIN_POST_KILL_POLL_SEC) + 2
    for _ in range(max_polls):
        active = _win32_query_job_active_processes(job_handle, kernel32=k32)
        if active is None:
            return False, None, True
        if active == 0:
            return True, 0, True
        remaining = deadline - clock()
        if remaining <= 0.0:
            break
        sleep_fn(min(WIN_POST_KILL_POLL_SEC, remaining))
    return False, None, True


def _win32_sweep_job_if_active(
    job_handle,
    grace=KILL_GRACE_SECONDS,
    *,
    kernel32=None,
    dll_factory=None,
    clock=time.monotonic,
    sleep_fn=time.sleep,
) -> Optional[str]:
    """Synchronously sweep orphaned descendants after normal child exit (N5 / TD-213 NB2)."""
    k32 = _win32_get_kernel32_job(kernel32, dll_factory)
    if k32 is None:
        return KILL_METHOD_WIN32_JOB_SWEEP_QUERY_FAILED
    active = _win32_query_job_active_processes(job_handle, kernel32=k32)
    if active is None:
        return KILL_METHOD_WIN32_JOB_SWEEP_QUERY_FAILED
    if active == 0:
        return None
    ok, _, _ = _win32_terminate_job_and_verify(
        job_handle, grace, kernel32=k32, clock=clock, sleep_fn=sleep_fn
    )
    return KILL_METHOD_WIN32_JOB_SWEEP if ok else KILL_METHOD_WIN32_JOB_SWEEP_UNVERIFIED


def _win32_query_job_peak_memory(job_handle, *, kernel32=None, dll_factory=None) -> Optional[int]:
    k32 = _win32_get_kernel32_job(kernel32, dll_factory)
    if k32 is None:
        return None
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    ok = k32.QueryInformationJobObject(
        job_handle, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info), None
    )
    return int(info.PeakJobMemoryUsed) if ok else None


def _default_win32_job_ops():
    def _term_quick(job_handle):
        k32 = _win32_get_kernel32_job()
        if k32 is not None:
            k32.TerminateJobObject(job_handle, WIN_JOB_TERMINATE_EXIT_CODE)

    return {
        "create": _win32_create_kill_on_close_job,
        "assign": _win32_assign_process_to_job,
        "resume": _win32_resume_process_threads,
        "terminate_and_verify": _win32_terminate_job_and_verify,
        "terminate_quick": _term_quick,
        "sweep_if_active": _win32_sweep_job_if_active,
        "query_peak_memory": _win32_query_job_peak_memory,
        "close": _win32_close_handle,
    }


def _kill_reap_proc(proc, grace):
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        pass


def kill_tree_detail(
    proc,
    grace=KILL_GRACE_SECONDS,
    *,
    run_fn=subprocess.run,
    table_fn=None,
    sleep_fn=time.sleep,
    clock=time.monotonic,
    is_windows: Optional[bool] = None,
) -> tuple[bool, Optional[int]]:
    """Terminate proc and descendants; returns (ok, kill_returncode) with Win32 post-kill verification."""
    win = (os.name == "nt") if is_windows is None else bool(is_windows)
    if not win:
        return bool(_kill_posix_tree(proc.pid, grace)), None
    t_fn = win32_process_table if table_fn is None else table_fn
    try:
        pre_table = t_fn()
        if not isinstance(pre_table, dict):
            raise RuntimeError("win32_process_table returned non-dict")
        pre_desc = descendants_from_table(proc.pid, pre_table)
        pre_ok = True
    except Exception:
        pre_ok = False
        pre_desc = set()
    try:
        done = run_fn(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=grace,
        )
    except OSError:
        return False, None
    except subprocess.TimeoutExpired:
        rc: Optional[int] = None
    else:
        if done.returncode == 0:
            return True, 0
        rc = done.returncode
    if not pre_ok:
        return False, rc
    verify_window = max(0.0, min(float(grace), WIN_POST_KILL_VERIFY_SEC))
    deadline = clock() + verify_window
    max_polls = int(verify_window / WIN_POST_KILL_POLL_SEC) + 2
    for _ in range(max_polls):
        try:
            post_table = t_fn()
            if not isinstance(post_table, dict):
                raise RuntimeError("win32_process_table returned non-dict")
            tracked_desc = _tracked_descendants_fixed_point(proc.pid, pre_desc, post_table)
        except Exception:
            return False, rc
        root_dead = (proc.poll() is not None) and (proc.pid not in post_table)
        desc_dead = not (tracked_desc & set(post_table.keys()))
        if root_dead and desc_dead:
            return True, rc
        remaining = deadline - clock()
        if remaining <= 0.0:
            break
        sleep_fn(min(WIN_POST_KILL_POLL_SEC, remaining))
    return False, rc


def kill_tree(proc, grace=KILL_GRACE_SECONDS):
    """Terminate proc and its descendants. Returns True only when the tree kill is known complete."""
    return kill_tree_detail(proc, grace)[0]


# ---------------------------------------------------------------------------
# Bounded execution
# ---------------------------------------------------------------------------

def _read_all(handle):
    handle.flush()
    handle.seek(0)
    return handle.read()


def run_bounded(
    cmd,
    cwd,
    timeout,
    env=None,
    merge_stderr=False,
    grace=KILL_GRACE_SECONDS,
    killer=kill_tree,
    capture_path=None,
    flush_interval=0.5,
    *,
    is_windows: Optional[bool] = None,
    job_ops=None,
    memory_limit_bytes: Optional[int] = None,
    prlimit_fn=None,
):
    if memory_limit_bytes is not None and (isinstance(memory_limit_bytes, bool) or not isinstance(memory_limit_bytes, int) or memory_limit_bytes <= 0):
        raise ValueError("memory_limit_bytes must be a positive int")
    # G11 / B-100 R-M: caller-owned, task-local durable raw output. An interrupted
    # invocation retains partial evidence, but NEVER a gate completion marker.
    # The OS descriptor is opened exclusively before launch; no pipe is used.
    win = (os.name == "nt") if is_windows is None else bool(is_windows)
    use_job = win and (killer is kill_tree) and (job_ops is not None or subprocess.Popen is _ORIG_POPEN)
    ops = (_default_win32_job_ops() if job_ops is None else job_ops) if use_job else None
    if win and memory_limit_bytes is not None and ops is None:
        return BoundedResult(None, False, "Win32JobMemoryLimitError", b"", b"", KILL_NOT_NEEDED)
    job_handle = None
    peak_mem: Optional[int] = None
    wait_done = True
    out = open(capture_path, "x+b", buffering=0) if capture_path is not None else tempfile.TemporaryFile()
    err = out if merge_stderr else tempfile.TemporaryFile()
    try:
        if ops is not None:
            job_handle = ops["create"](memory_limit_bytes=memory_limit_bytes) if memory_limit_bytes is not None else ops["create"]()
            if memory_limit_bytes is not None and job_handle is None:
                return BoundedResult(None, False, "Win32JobMemoryLimitError", b"", b"", KILL_NOT_NEEDED)
        extra_flags = CREATE_SUSPENDED if job_handle is not None else 0
        try:
            proc = subprocess.Popen(
                list(cmd), cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                **_group_kwargs(extra_flags, is_windows=win),
            )
        except OSError as exc:
            return BoundedResult(None, False, type(exc).__name__, b"", b"", KILL_NOT_NEEDED)
        if job_handle is not None:
            try:
                if not ops["assign"](job_handle, int(proc._handle)):
                    ops["close"](job_handle)
                    job_handle = None
                    if memory_limit_bytes is not None:
                        _kill_reap_proc(proc, grace)
                        return BoundedResult(None, False, "Win32JobMemoryLimitError", b"", b"", KILL_NOT_NEEDED)
                resumed = ops["resume"](proc.pid)
            except BaseException:
                if job_handle is not None:
                    ops["terminate_quick"](job_handle)
                _kill_reap_proc(proc, grace)
                raise
            if not resumed:
                if job_handle is not None:
                    ops["terminate_quick"](job_handle)
                _kill_reap_proc(proc, grace)
                return BoundedResult(None, False, "Win32ResumeThreadError", b"", b"", KILL_NOT_NEEDED)
        elif memory_limit_bytes is not None:
            # B1: apply RLIMIT_DATA per-process via prlimit after Popen (never preexec_fn in multi-threaded callers).
            prl = prlimit_fn if prlimit_fn is not None else getattr(resource, "prlimit", None)
            rlim_data = getattr(resource, "RLIMIT_DATA", None)
            if prl is None or rlim_data is None:
                _kill_reap_proc(proc, grace)
                return BoundedResult(None, False, "MemoryLimitError:UnsupportedPlatform", b"", b"", KILL_NOT_NEEDED)
            try:
                prl(proc.pid, rlim_data, (memory_limit_bytes, memory_limit_bytes))
            except ProcessLookupError:
                pass
            except (OSError, ValueError) as exc:
                _kill_reap_proc(proc, grace)
                return BoundedResult(None, False, f"MemoryLimitError:{type(exc).__name__}", b"", b"", KILL_NOT_NEEDED)
        # Wait in bounded increments and fsync the child's raw output while it
        # is running. No seek/read occurs while the child holds the write handle.
        deadline = time.monotonic() + timeout
        timed_out = False
        kill_status = KILL_NOT_NEEDED
        kill_rc: Optional[int] = None
        kill_method: Optional[str] = None
        wait_done = False
        while True:
            remaining = deadline - time.monotonic()
            try:
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(cmd, timeout)
                code = proc.wait(timeout=min(flush_interval, remaining))
                break
            except subprocess.TimeoutExpired:
                if capture_path is not None:
                    os.fsync(out.fileno())
                if time.monotonic() < deadline:
                    continue
                timed_out = True
                if job_handle is not None:
                    ok, kill_rc, used_job = ops["terminate_and_verify"](job_handle, grace)
                    if used_job:
                        kill_method = KILL_METHOD_WIN32_JOB
                    else:
                        ok, kill_rc = kill_tree_detail(proc, grace)
                        kill_method = KILL_METHOD_WIN32_TASKKILL
                elif killer is kill_tree:
                    ok, kill_rc = kill_tree_detail(proc, grace)
                    kill_method = KILL_METHOD_WIN32_TASKKILL if win else KILL_METHOD_POSIX_PROC
                else:
                    kres = killer(proc, grace)
                    if isinstance(kres, tuple) and len(kres) == 2:
                        ok, kill_rc = bool(kres[0]), kres[1]
                    else:
                        ok, kill_rc = bool(kres), None
                    kill_method = KILL_METHOD_CUSTOM
                kill_status = KILL_TREE_SIGNALLED if ok else KILL_TREE_FAILED
                _kill_reap_proc(proc, grace)
                code = None
                break
        wait_done = True
        if not timed_out and job_handle is not None:
            sweep_method = ops["sweep_if_active"](job_handle, grace)
            if sweep_method:
                kill_method = sweep_method
        if job_handle is not None and "query_peak_memory" in ops:
            peak_mem = ops["query_peak_memory"](job_handle)
        if capture_path is not None:
            os.fsync(out.fileno())
        stdout = _read_all(out)
        stderr = b"" if merge_stderr else _read_all(err)
        mem_exceeded = classify_memory_limit_exceeded(code, timed_out, stdout + stderr) if memory_limit_bytes is not None else None
        return BoundedResult(
            code, timed_out, None, stdout, stderr, kill_status,
            kill_returncode=kill_rc, kill_method=kill_method,
            peak_memory_bytes=peak_mem, memory_limit_exceeded=mem_exceeded,
        )
    finally:
        try:
            if not wait_done:
                if job_handle is not None:
                    ops["terminate_and_verify"](job_handle, grace)
                else:
                    killer(proc, grace)
                _kill_reap_proc(proc, grace)
        finally:
            if job_handle is not None:
                ops["close"](job_handle)
            out.close()
            if err is not out:
                err.close()


# ---------------------------------------------------------------------------
# Liveness probe for tests and evidence
# ---------------------------------------------------------------------------

def tasklist_alive(pid, runner=run_bounded):
    """Windows liveness through tasklist CSV output; raises RuntimeError when the query fails."""
    res = runner(["tasklist", "/FO", "CSV", "/NH", "/FI", "PID eq " + str(pid)], cwd=None, timeout=PROBE_TIMEOUT_SECONDS)
    if res.launch_error is not None or res.timed_out or res.returncode != 0:
        raise RuntimeError("tasklist query failed for PID " + str(pid))
    text = res.stdout.decode("utf-8", errors="replace")
    for row in csv.reader(io.StringIO(text)):
        if len(row) >= 2 and row[1].strip() == str(pid):
            return True
    return False


def process_alive(pid):
    """True while pid exists and is not a zombie; raises RuntimeError when the state cannot be determined."""
    if os.name == "nt":
        return tasklist_alive(pid)
    if os.path.isdir("/proc") and proc_describes_own_namespace():
        try:
            return _stat_fields(pid)[0] != b"Z"
        except (FileNotFoundError, ProcessLookupError):
            return False
        except (OSError, IndexError) as exc:
            raise RuntimeError("process state unreadable for PID " + str(pid)) from exc
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/bounded_process.py

Bounded child-process execution for gates and test referees (B-107 canonical tooling, slice 2).

  run_bounded(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None) -> BoundedResult
  process_alive(pid) -> bool

Contract:
1. The child starts in its own process group (POSIX: new session; Windows:
   CREATE_NEW_PROCESS_GROUP) with stdin connected to DEVNULL.
2. stdout and stderr are written to anonymous temporary files, never to pipes, so a
   descendant that keeps an inherited output handle open cannot make the caller wait
   for end-of-file. The operating system removes the files when they are closed.
3. On timeout the process tree is terminated by parent-child relationship, which also
   reaches descendants that run in their own process group or session (for example a
   nested run_bounded call):
   - Windows: taskkill /T /F on the child, limited to `grace` seconds.
   - POSIX: the descendants of the child are found through /proc and stopped with
     SIGSTOP until no new descendant appears, then the child's process group and every
     found process receive SIGKILL. Discovery and freezing stop at a deadline of `grace`
     seconds. A found process is signalled only while its /proc start time is unchanged,
     through a pidfd where the platform offers one, so a reused PID is not signalled.
     Discovery is skipped (group kill only, reported as failed) when /proc does not
     describe the caller's own PID namespace or is unavailable.
   The direct child is then killed as a fallback and the call tries to reap it.
4. Waiting is bounded: after the timeout the call spends at most about `grace` seconds
   in the tree kill and at most `grace` seconds trying to reap the direct child; if the
   child is not reaped in that time, returncode stays None. Reading the captured output
   afterwards is a local file read and is not time-limited.
5. kill_status is TREE_SIGNALLED only when the platform tree kill succeeded and, on
   POSIX, discovery was complete before the deadline; otherwise TREE_KILL_FAILED. It is
   not proof that every descendant has exited: a descendant whose parent chain to the
   child was already broken (for example one re-parented after its parent exited) is
   not reachable.
6. Launch errors (OSError) are reported in launch_error and never raised.
7. process_alive treats zombies as dead and raises RuntimeError when the platform query
   itself fails, so a failed query is never reported as "not alive".

Limitation (registered under B-107): descendants left behind by a child that exits
normally before the timeout are not swept.
"""

import csv
import ctypes
from ctypes import wintypes
import io
import os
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
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
ERROR_NO_MORE_FILES = 18


@dataclass
class BoundedResult:
    returncode: Optional[int]
    timed_out: bool
    launch_error: Optional[str]
    stdout: bytes
    stderr: bytes
    kill_status: str
    kill_returncode: Optional[int] = None


def _group_kwargs():
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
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


def run_bounded(cmd, cwd, timeout, env=None, merge_stderr=False, grace=KILL_GRACE_SECONDS, killer=kill_tree,
                capture_path=None, flush_interval=0.5):
    # G11 / B-100 R-M: caller-owned, task-local durable raw output. An interrupted
    # invocation retains partial evidence, but NEVER a gate completion marker.
    # The OS descriptor is opened exclusively before launch; no pipe is used.
    out = open(capture_path, "x+b", buffering=0) if capture_path is not None else tempfile.TemporaryFile()
    err = out if merge_stderr else tempfile.TemporaryFile()
    try:
        try:
            proc = subprocess.Popen(
                list(cmd), cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err, **_group_kwargs()
            )
        except OSError as exc:
            return BoundedResult(None, False, type(exc).__name__, b"", b"", KILL_NOT_NEEDED)
        # Wait in bounded increments and fsync the child's raw output while it
        # is running. No seek/read occurs while the child holds the write handle.
        # This preserves Windows file-offset semantics and the original tree kill.
        deadline = time.monotonic() + timeout
        timed_out = False
        kill_status = KILL_NOT_NEEDED
        kill_rc: Optional[int] = None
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
                if killer is kill_tree:
                    ok, kill_rc = kill_tree_detail(proc, grace)
                else:
                    kres = killer(proc, grace)
                    if isinstance(kres, tuple) and len(kres) == 2:
                        ok, kill_rc = bool(kres[0]), kres[1]
                    else:
                        ok, kill_rc = bool(kres), None
                kill_status = KILL_TREE_SIGNALLED if ok else KILL_TREE_FAILED
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=grace)
                except subprocess.TimeoutExpired:
                    pass
                code = None
                break
        if capture_path is not None:
            os.fsync(out.fileno())
        stdout = _read_all(out)
        stderr = b"" if merge_stderr else _read_all(err)
        return BoundedResult(code, timed_out, None, stdout, stderr, kill_status, kill_returncode=kill_rc)
    finally:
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

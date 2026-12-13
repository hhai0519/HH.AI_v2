# -*- coding: utf-8 -*-
"""TD-188 (S1C-028 root-cause guard): 0-skip cross-platform tests for C1-C4 & Secondary 1-2."""

from __future__ import annotations

import ast
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
for p in (str(REPO_ROOT), str(SCRIPTS_DIR), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import batch_runner as br  # noqa: E402
from scripts import batch_runner as s_br  # noqa: E402
import delivery_pack as dp  # noqa: E402
import governance_preflight as gp  # noqa: E402
import prompt_intake as pi  # noqa: E402
import reply_check as rc  # noqa: E402
from test_child_pytest_helper import assert_child_returncode  # noqa: E402

BASE40 = "a" * 40
DL_DIR = r"C:\Users\U\Downloads"
WS_DIR = r"C:\Users\U\Desktop\HH.AI_v2_W2"
VALID_PROMPT_SHA = "b" * 64


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    cp = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    assert_child_returncode(cp, 0)
    return cp


def _init_clean_git_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.name", "Test")
    _git(root, "config", "user.email", "test@example.invalid")
    (root / "tracked.txt").write_bytes(b"hello\n")
    _git(root, "add", "tracked.txt")
    _git(root, "commit", "-q", "-m", "init")
    return root


def test_prestart_ready_block_sync_client_and_desktop_ini_contract() -> None:
    """A1 & A2 kill target: PRESTART checks GoogleDriveFS*, desktop.ini, and -ErrorVariable without SilentlyContinue."""
    blk = dp.prestart_ready_block(DL_DIR, "T-1-prompt.txt", "Z.zip", "A" * 64, BASE40, WS_DIR)
    assert "GoogleDriveFS*" in blk
    assert "Where-Object { $_.ProcessName -like 'GoogleDriveFS*' }" in blk
    assert "SYNC_CLIENT_RUNNING" in blk
    assert "desktop.ini" in blk
    assert "-ErrorVariable iniErr" in blk
    assert "-ErrorAction Continue" in blk
    assert "SilentlyContinue" not in blk
    assert "W2_DESKTOP_INI_SCAN_FAILED" in blk
    assert "W2_DESKTOP_INI_FOUND" in blk
    lines_txt = "\n".join(dp.prestart_lines(DL_DIR, "T-1-prompt.txt", "Z.zip", "A" * 64, BASE40, WS_DIR))
    assert "SYNC_CLIENT_RUNNING" in lines_txt and "W2_DESKTOP_INI_FOUND" in lines_txt


def test_c1_process_probe_self_pid_and_win32_ctypes_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C1 + A3 kill target: real self-PID positive control, Win32 ctypes error contract, empty/missing self fail-closed."""
    # 1. Real OS probe on this host/container MUST see current os.getpid() and not confuse it with GoogleDriveFS
    my_pid = os.getpid()
    real_entries = br.list_running_process_entries()
    assert any(pid == my_pid for pid, _ in real_entries)
    assert br._PROCESS_PROBE is None
    br.check_sync_client_stopped()
    br.check_sync_client_stopped(probe=br.list_running_process_entries)
    assert br._WIN_MAX_PATH == 260

    # Dispatch check: os.name == 'nt' vs 'posix' works across both platforms
    with monkeypatch.context() as mc:
        mc.setattr(br.os, "name", "nt")
        mc.setattr(br, "_list_windows_process_entries", lambda: ((my_pid, "win.exe"),))
        mc.setattr(br, "_list_posix_process_entries", lambda: (_ for _ in ()).throw(AssertionError("wrong branch")))
        assert br.list_running_process_entries() == ((my_pid, "win.exe"),)
        mc.setattr(br.os, "name", "posix")
        mc.setattr(br, "_list_posix_process_entries", lambda: ((my_pid, "posix.exe"),))
        mc.setattr(br, "_list_windows_process_entries", lambda: (_ for _ in ()).throw(AssertionError("wrong branch")))
        assert br.list_running_process_entries() == ((my_pid, "posix.exe"),)

    # 2. Positive & negative cases for check_sync_client_stopped
    br.check_sync_client_stopped(probe=lambda: [(0, "[System Process]"), (my_pid, "python.exe"), (99999, "conhost.exe")])

    for bad_probe in (
        lambda: None,
        lambda: "not_a_list",
        lambda: {(my_pid, "python.exe")},
        lambda: [],
        lambda: [123],
        lambda: [(my_pid, "python.exe", "extra")],
        lambda: [(99999, "python.exe")],
        lambda: [(my_pid, "")],
        lambda: [(my_pid, "   ")],
        lambda: [(my_pid, 123)],
        lambda: [(-1, "python.exe"), (my_pid, "python.exe")],
        lambda: [("bad", "python.exe")],
        lambda: (_ for _ in ()).throw(OSError("boom")),
    ):
        with pytest.raises(br.Halt) as exc:
            br.check_sync_client_stopped(probe=bad_probe)
        assert str(exc.value) == "SYNC_CLIENT_PROBE_FAILED"

    for gd_name in ("GoogleDriveFS.exe", "googledrivefs", "GOOGLEDRIVEFS_HELPER.EXE"):
        with pytest.raises(br.Halt) as exc_gd:
            br.check_sync_client_stopped(probe=lambda n=gd_name: [(my_pid, "python.exe"), (4242, n)])
        assert str(exc_gd.value) == "SYNC_CLIENT_RUNNING"

    # Even if GoogleDriveFS is listed, missing self_pid still fails closed as PROBE_FAILED
    with pytest.raises(br.Halt) as exc_ms:
        br.check_sync_client_stopped(probe=lambda: [(4242, "GoogleDriveFS.exe")])
    assert str(exc_ms.value) == "SYNC_CLIENT_PROBE_FAILED"

    # 3. Win32 CreateToolhelp32Snapshot ctypes contract test (cross-platform via FakeKernel32 + ctypes structure)
    last_err = {"v": 0}

    class FakeK32:
        def __init__(self, *, snap=123, first_ok=1, rows=(), next_end_err=18):
            self.snap = snap
            self.first_ok = first_ok
            self.rows = list(rows)
            self.idx = 0
            self.next_end_err = next_end_err
            self.closed = []

        def CreateToolhelp32Snapshot(self, flags, pid):
            assert flags == 0x00000002 and pid == 0
            return self.snap

        def Process32FirstW(self, snap, ptr):
            assert snap == self.snap
            assert ptr._obj.dwSize == ctypes.sizeof(ptr._obj)
            assert last_err["v"] == 0  # cleared via set_last_error(0)
            if not self.first_ok or not self.rows:
                last_err["v"] = 18  # ensure if-not-ok catches even when last_err happens to be 18
                return 0
            ptr._obj.th32ProcessID, ptr._obj.szExeFile = self.rows[0]
            last_err["v"] = 999  # stale nonzero before Next must be cleared by err_set(0)
            self.idx = 1
            return 1

        def Process32NextW(self, snap, ptr):
            assert last_err["v"] == 0  # cleared via set_last_error(0) before each Next call
            if self.idx < len(self.rows):
                ptr._obj.th32ProcessID, ptr._obj.szExeFile = self.rows[self.idx]
                last_err["v"] = 999
                self.idx += 1
                return 1
            last_err["v"] = self.next_end_err
            return 0

        def CloseHandle(self, snap):
            self.closed.append(snap)
            return 1

    last_err["v"] = 999
    fk_ok = FakeK32(rows=[(my_pid, "python.exe"), (77, "GoogleDriveFS.exe")])
    res = br._list_windows_process_entries(
        kernel32=fk_ok, get_last_error=lambda: last_err["v"], set_last_error=lambda v: last_err.__setitem__("v", v)
    )
    assert res == ((my_pid, "python.exe"), (77, "GoogleDriveFS.exe")) and fk_ok.closed == [123]

    # INVALID_HANDLE_VALUE and NULL fail closed
    for bad_snap in (0, ctypes.c_void_p(-1).value):
        fk_bad = FakeK32(snap=bad_snap)
        with pytest.raises(br.Halt, match="^SYNC_CLIENT_PROBE_FAILED$"):
            br._list_windows_process_entries(kernel32=fk_bad)

    # Process32FirstW failure closes handle and fails closed
    last_err["v"] = 999
    fk_f0 = FakeK32(first_ok=0, rows=[(my_pid, "python.exe")])
    with pytest.raises(br.Halt, match="^SYNC_CLIENT_PROBE_FAILED$"):
        br._list_windows_process_entries(
            kernel32=fk_f0, get_last_error=lambda: last_err["v"], set_last_error=lambda v: last_err.__setitem__("v", v)
        )
    assert fk_f0.closed == [123]

    # Process32NextW ending with err != 18 (ERROR_NO_MORE_FILES) closes handle and fails closed
    last_err["v"] = 999
    fk_baderr = FakeK32(rows=[(my_pid, "python.exe")], next_end_err=5)
    with pytest.raises(br.Halt, match="^SYNC_CLIENT_PROBE_FAILED$"):
        br._list_windows_process_entries(
            kernel32=fk_baderr, get_last_error=lambda: last_err["v"], set_last_error=lambda v: last_err.__setitem__("v", v)
        )
    assert fk_baderr.closed == [123]

    # 3b. Win32 default WinDLL('kernel32', use_last_error=True) contract (runs on BOTH Windows and Linux)
    class _ApiFn:
        def __init__(self, fn):
            self._fn = fn
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            return self._fn(*args)

    class SpyK32(FakeK32):
        def __init__(self):
            super().__init__(rows=[(0, "[System Process]"), (my_pid, "python.exe")])
            self.CreateToolhelp32Snapshot = _ApiFn(super().CreateToolhelp32Snapshot)
            self.Process32FirstW = _ApiFn(super().Process32FirstW)
            self.Process32NextW = _ApiFn(super().Process32NextW)
            self.CloseHandle = _ApiFn(super().CloseHandle)

    spy_k32 = SpyK32()
    windll_calls = []

    def fake_windll(name, **kw):
        windll_calls.append((name, kw))
        return spy_k32

    with monkeypatch.context() as mc:
        mc.setattr(br.ctypes, "WinDLL", fake_windll, raising=False)
        mc.setattr(br.ctypes, "get_last_error", lambda: last_err["v"], raising=False)
        mc.setattr(br.ctypes, "set_last_error", lambda v: last_err.__setitem__("v", v), raising=False)
        last_err["v"] = 999
        res_default = br._list_windows_process_entries()
    assert res_default == ((0, "[System Process]"), (my_pid, "python.exe"))
    assert windll_calls == [("kernel32", {"use_last_error": True})]
    assert spy_k32.CreateToolhelp32Snapshot.restype is wintypes.HANDLE
    assert spy_k32.Process32FirstW.restype is wintypes.BOOL
    assert spy_k32.Process32NextW.restype is wintypes.BOOL
    assert spy_k32.CloseHandle.restype is wintypes.BOOL
    assert spy_k32.closed == [123]

    # 4. POSIX /proc probe positive & negative (incl. non-transient OSError)
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir()
    (fake_proc / str(my_pid)).mkdir()
    (fake_proc / str(my_pid) / "comm").write_bytes(b"python3\n")
    other_missing = str(my_pid + 100001)
    other_ioerr = str(my_pid + 100002)
    (fake_proc / other_missing).mkdir()  # missing comm -> skipped cleanly as exited PID
    (fake_proc / "not_a_pid").mkdir()
    (fake_proc / "not_a_pid" / "comm").write_bytes(b"ignored\n")
    assert br._list_posix_process_entries(str(fake_proc)) == ((my_pid, "python3"),)
    (fake_proc / other_ioerr / "comm").mkdir(parents=True)
    real_open = open

    def _fail_io_open(p, *a, **k):
        if os.fspath(p).endswith(f"{other_ioerr}{os.sep}comm") or os.fspath(p).endswith(f"{other_ioerr}/comm"):
            raise OSError("proc io failure")
        return real_open(p, *a, **k)

    with monkeypatch.context() as mc:
        mc.setattr("builtins.open", _fail_io_open)
        with pytest.raises(br.Halt, match="^SYNC_CLIENT_PROBE_FAILED$"):
            br._list_posix_process_entries(str(fake_proc))
    with pytest.raises(br.Halt, match="^SYNC_CLIENT_PROBE_FAILED$"):
        br._list_posix_process_entries(str(tmp_path / "no_proc"))


def test_c2_hygiene_blocks_desktop_ini_hardlink_reparse_and_onerror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C2 + A5 + A6 kill target: per-path os.lstat, real os.link (Windows & Linux), junction/reparse no-descend, onerror."""
    assert br._REPARSE_ATTR == 0x400
    assert br.GIT_FSCK_TIMEOUT_SECONDS == 60
    assert br._is_reparse_or_link(type("PosixReg", (), {"st_mode": stat.S_IFREG | 0o644})()) is False
    assert br._is_reparse_or_link(type("WinReg", (), {"st_mode": stat.S_IFREG | 0o644, "st_reparse_tag": 0, "st_file_attributes": 0})()) is False
    assert br._is_reparse_or_link(type("WinAttr", (), {"st_mode": stat.S_IFREG | 0o644, "st_reparse_tag": 0, "st_file_attributes": 0x400})()) is True
    assert br._is_reparse_or_link(type("Tag1", (), {"st_mode": stat.S_IFREG | 0o644, "st_reparse_tag": 1, "st_file_attributes": 0})()) is True
    assert br._is_reparse_or_link(type("Sym", (), {"st_mode": stat.S_IFLNK | 0o777, "st_reparse_tag": 0, "st_file_attributes": 0})()) is True
    repo = _init_clean_git_repo(tmp_path / "repo")
    # Clean tree including .venv and .git/objects/ + .git/objects/<sub/> internal hardlinks passes
    (repo / ".venv" / "Scripts").mkdir(parents=True)
    (repo / ".venv" / "desktop.ini").write_bytes(b"ignored inside venv\n")
    obj_top = repo / ".git" / "objects" / "pack_base"
    obj_top.write_bytes(b"pack\n")
    os.link(obj_top, repo / ".git" / "objects" / "pack_hl")  # rel == '.git/objects' exact match
    obj_dir = repo / ".git" / "objects" / "aa"
    obj_dir.mkdir(parents=True, exist_ok=True)
    obj1 = obj_dir / "obj1_td188"
    obj1.write_bytes(b"obj\n")
    os.link(obj1, obj_dir / "obj1_td188_hl")
    res = br.check_worktree_sync_hygiene(str(repo))
    assert res["files_checked"] >= 1 and res["budget_exceeded"] is False

    # Backslash normalization on relpath (.git\objects\aa -> .git/objects/aa) + followlinks=False check
    real_walk = br.os.walk
    seen_fl = []

    def spy_walk(top, topdown=True, onerror=None, followlinks=False):
        seen_fl.append(followlinks)
        return real_walk(top, topdown=topdown, onerror=onerror, followlinks=followlinks)

    real_relpath = br.os.path.relpath

    def win_relpath(p, start):
        r = real_relpath(p, start)
        return r.replace("/", "\\") if "objects" in r else r

    with monkeypatch.context() as mc:
        mc.setattr(br.os, "walk", spy_walk)
        mc.setattr(br.os.path, "relpath", win_relpath)
        one_dir = tmp_path / "one_file_dir"
        (one_dir / ".git" / "objects" / "aa").mkdir(parents=True)
        (one_dir / "only.txt").write_bytes(b"1\n")
        # Direct hardlink only inside objects/aa, plus 1 regular file only.txt -> exact files_checked == 2
        o2 = one_dir / ".git" / "objects" / "aa" / "x"
        o2.write_bytes(b"x")
        os.link(o2, one_dir / ".git" / "objects" / "aa" / "y")
        mc.setattr(br.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, b"", b""))
        r_one = br.check_worktree_sync_hygiene(str(one_dir))
        assert r_one["files_checked"] == 3  # only.txt + x + y (kills files_checked=0->1)
        assert seen_fl == [False]

    # Exact 3-decimal elapsed rounding and strict > budget_sec boundary
    ticks = iter([10.0, 11.12349, 20.0, 20.0])
    with monkeypatch.context() as mc:
        mc.setattr(br.time, "monotonic", lambda: next(ticks))
        mc.setattr(br.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, b"", b""))
        r_rnd = br.check_worktree_sync_hygiene(str(one_dir), budget_sec=30.0)
        assert r_rnd["elapsed_sec"] == 1.123
        r_eq = br.check_worktree_sync_hygiene(str(one_dir), budget_sec=0.0)
        assert r_eq["elapsed_sec"] == 0.0 and r_eq["budget_exceeded"] is False

    # Non-regular file (S_IFIFO with st_nlink=2, no reparse flags) is NOT falsely flagged as W2_HARDLINK_FOUND
    (repo / "fifo_sim").write_bytes(b"f\n")
    real_lstat_0 = br.os.lstat

    def fake_fifo_lstat(p, *a, **k):
        st = real_lstat_0(p, *a, **k)
        if os.fspath(p).endswith("fifo_sim"):
            return type("F", (), {"st_mode": stat.S_IFIFO | 0o644, "st_nlink": 2, "st_reparse_tag": 0, "st_file_attributes": 0})()
        return st

    with monkeypatch.context() as mc:
        mc.setattr(br.os, "lstat", fake_fifo_lstat)
        br.check_worktree_sync_hygiene(str(repo))
    (repo / "fifo_sim").unlink()

    # 1. Real os.link hardlink in worktree & non-ASCII dir triggers W2_HARDLINK_FOUND (runs on real Windows & Linux)
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"ext\n")
    hl_path = repo / "中文子目錄" / "hl.txt"
    hl_path.parent.mkdir()
    os.link(outside, hl_path)
    with pytest.raises(br.Halt, match="^W2_HARDLINK_FOUND$"):
        br.check_worktree_sync_hygiene(str(repo))
    hl_path.unlink()

    # Hardlink inside .git/refs also fails
    git_hl = repo / ".git" / "refs" / "hl_ref"
    os.link(outside, git_hl)
    with pytest.raises(br.Halt, match="^W2_HARDLINK_FOUND$"):
        br.check_worktree_sync_hygiene(str(repo))
    git_hl.unlink()

    # 2. desktop.ini in worktree and .git/refs fails
    ini1 = repo / ".git" / "refs" / "desktop.ini"
    ini1.write_bytes(b"x\n")
    with pytest.raises(br.Halt, match="^W2_DESKTOP_INI_FOUND$"):
        br.check_worktree_sync_hygiene(str(repo))
    ini1.unlink()

    # 3. Reparse / junction directory MUST trigger W2_REPARSE_FOUND AND NEVER descend into target
    ext_target = tmp_path / "ext_target"
    ext_target.mkdir()
    secret_inside = ext_target / "desktop.ini"
    secret_inside.write_bytes(b"trap inside junction\n")
    junc = repo / "junc_sub"
    if os.name == "nt":
        cp = subprocess.run(["cmd", "/c", "mklink", "/J", str(junc), str(ext_target)], capture_output=True)
        assert_child_returncode(cp, 0)
    else:
        os.symlink(ext_target, junc, target_is_directory=True)
    with pytest.raises(br.Halt, match="^W2_REPARSE_FOUND$"):
        br.check_worktree_sync_hygiene(str(repo))
    if os.name == "nt":
        junc.rmdir()
    else:
        junc.unlink()

    # Independent reparse checks: (i) st_reparse_tag alone, (ii) FILE_ATTRIBUTE_REPARSE_POINT (0x400) alone, (iii) S_IFLNK file
    (repo / "fake_junc").mkdir()
    (repo / "fake_junc" / "desktop.ini").write_bytes(b"must never walk here\n")
    (repo / "plain_file.txt").write_bytes(b"hello\n")
    real_lstat = br.os.lstat

    for tag, attr in ((0xA0000003, 0), (1, 0), (0, 0x410)):
        def fake_lstat_reparse(p, *a, _tag=tag, _attr=attr, **k):
            st = real_lstat(p, *a, **k)
            if os.fspath(p).endswith("fake_junc"):
                class FakeStat:
                    st_mode = stat.S_IFDIR | 0o755
                    st_nlink = 1
                    st_reparse_tag = _tag
                    st_file_attributes = _attr
                return FakeStat()
            return st

        with monkeypatch.context() as mc:
            mc.setattr(br.os, "lstat", fake_lstat_reparse)
            with pytest.raises(br.Halt, match="^W2_REPARSE_FOUND$"):
                br.check_worktree_sync_hygiene(str(repo))
    (repo / "fake_junc" / "desktop.ini").unlink()
    (repo / "fake_junc").rmdir()

    def fake_lstat_symfile(p, *a, **k):
        st = real_lstat(p, *a, **k)
        if os.fspath(p).endswith("plain_file.txt"):
            class SymFileStat:
                st_mode = stat.S_IFLNK | 0o644
                st_nlink = 1
                st_reparse_tag = 0
                st_file_attributes = 0
            return SymFileStat()
        return st

    with monkeypatch.context() as mc:
        mc.setattr(br.os, "lstat", fake_lstat_symfile)
        with pytest.raises(br.Halt, match="^W2_REPARSE_FOUND$"):
            br.check_worktree_sync_hygiene(str(repo))

    # 3b. Root non-directory & root reparse isolated from loop children, plus lstat OSError on subdir and file
    with pytest.raises(br.Halt, match="^W2_HYGIENE_READ_FAILED$"):
        br.check_worktree_sync_hygiene(str(repo / "plain_file.txt"))

    def fake_root_only_file(p, *a, **k):
        if os.fspath(p) == str(repo):
            return type("RF", (), {"st_mode": stat.S_IFREG | 0o644, "st_nlink": 1, "st_reparse_tag": 0, "st_file_attributes": 0})()
        return real_lstat(p, *a, **k)

    def fake_root_only_reparse(p, *a, **k):
        if os.fspath(p) == str(repo):
            return type("RR", (), {"st_mode": stat.S_IFDIR | 0o755, "st_nlink": 1, "st_reparse_tag": 0xA0000003, "st_file_attributes": 0x410})()
        return real_lstat(p, *a, **k)

    with monkeypatch.context() as mc:
        mc.setattr(br.os, "lstat", fake_root_only_file)
        with pytest.raises(br.Halt, match="^W2_HYGIENE_READ_FAILED$"):
            br.check_worktree_sync_hygiene(str(repo))
        mc.setattr(br.os, "lstat", fake_root_only_reparse)
        with pytest.raises(br.Halt, match="^W2_REPARSE_FOUND$"):
            br.check_worktree_sync_hygiene(str(repo))

    (repo / "err_sub").mkdir()
    for fail_name in ("err_sub", "plain_file.txt"):
        def fake_lstat_err(p, *a, _fn=fail_name, **k):
            if os.fspath(p).endswith(_fn):
                raise PermissionError("denied")
            return real_lstat(p, *a, **k)

        with monkeypatch.context() as mc:
            mc.setattr(br.os, "lstat", fake_lstat_err)
            with pytest.raises(br.Halt, match="^W2_HYGIENE_READ_FAILED$"):
                br.check_worktree_sync_hygiene(str(repo))
    (repo / "err_sub").rmdir()
    (repo / "plain_file.txt").unlink()

    # 4. os.walk onerror fails closed with W2_HYGIENE_READ_FAILED BEFORE child desktop.ini AND after yield
    def fake_walk_early(top, topdown=True, onerror=None, followlinks=False):
        onerror(PermissionError("unreadable dir"))
        yield (str(repo), [], ["desktop.ini"])

    def fake_walk_late(top, topdown=True, onerror=None, followlinks=False):
        yield (str(repo), [], ["tracked.txt"])
        onerror(PermissionError("late unreadable subdir"))

    for walk_fn in (fake_walk_early, fake_walk_late):
        with monkeypatch.context() as mc:
            mc.setattr(br.os, "walk", walk_fn)
            with pytest.raises(br.Halt, match="^W2_HYGIENE_READ_FAILED$"):
                br.check_worktree_sync_hygiene(str(repo))

    with pytest.raises(br.Halt, match="^W2_HYGIENE_READ_FAILED$"):
        br.check_worktree_sync_hygiene(str(tmp_path / "nonexistent_ws"))


def test_c2_hygiene_git_fsck_failure_timeout_and_budget_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Secondary #1/#2 + A7 kill target: corrupt ref -> W2_GIT_FSCK_FAILED; timeout -> W2_GIT_FSCK_TIMEOUT; timing report."""
    repo = _init_clean_git_repo(tmp_path / "repo_fsck")
    ok = br.check_worktree_sync_hygiene(str(repo), budget_sec=30.0)
    assert ok["files_checked"] >= 1 and ok["budget_sec"] == 30.0 and ok["budget_exceeded"] is False

    slow = br.check_worktree_sync_hygiene(str(repo), budget_sec=-1.0)
    assert slow["budget_exceeded"] is True

    # Timeout raises independent W2_GIT_FSCK_TIMEOUT (not W2_GIT_FSCK_FAILED); OSError raises W2_GIT_FSCK_FAILED
    def raise_to(*a, **k):
        raise subprocess.TimeoutExpired(cmd="git fsck", timeout=1)

    with monkeypatch.context() as mc:
        mc.setattr(br.subprocess, "run", raise_to)
        with pytest.raises(br.Halt, match="^W2_GIT_FSCK_TIMEOUT$"):
            br.check_worktree_sync_hygiene(str(repo))

    def raise_oserr(*a, **k):
        raise OSError("git executable missing")

    with monkeypatch.context() as mc:
        mc.setattr(br.subprocess, "run", raise_oserr)
        with pytest.raises(br.Halt, match="^W2_GIT_FSCK_FAILED$"):
            br.check_worktree_sync_hygiene(str(repo))

    # Corrupt git ref causes real git fsck failure -> W2_GIT_FSCK_FAILED
    (repo / ".git" / "refs" / "heads" / "badref").write_bytes(b"0" * 40 + b"\n")
    with pytest.raises(br.Halt, match="^W2_GIT_FSCK_FAILED$"):
        br.check_worktree_sync_hygiene(str(repo))


def test_c3_pre_artifact_clean_refusal_and_same_task_retry_no_target_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """C3 + A10 kill target: prompt_intake, run_all, and preflight refuse cleanly with 0 artifacts; same TASK_ID retry succeeds."""
    task_id = "B117-TD188-RETRY-261213"
    repo = _init_clean_git_repo(tmp_path / "repo")
    dl = tmp_path / "dl"
    dl.mkdir()
    prompt_bytes = json.dumps({"schema_version": 1, "task_id": task_id, "kind": "promotion",
                               "base_oid": BASE40, "candidate_oid": "c" * 40,
                               "candidate_branch": "batch/b117-td188-retry-261213"}).encode("utf-8")
    src_prompt = dl / f"{task_id}-prompt.txt"
    src_prompt.write_bytes(prompt_bytes)
    src_sha = hashlib.sha256(prompt_bytes).hexdigest()

    # 1. prompt_intake refuses with PRECONDITION_REFUSED CODE=... (exit 9) and creates ZERO .git/<task>*
    assert str(pi.PreconditionRefused("X_CODE")) == "X_CODE"
    gd_running = lambda: [(os.getpid(), "python.exe"), (101, "GoogleDriveFS.exe")]
    clean_proc = lambda: [(os.getpid(), "python.exe")]
    with monkeypatch.context() as mc:
        mc.setattr(br, "_PROCESS_PROBE", gd_running)
        mc.setattr(s_br, "_PROCESS_PROBE", gd_running)
        rc_intake = pi.main(["--task-id", task_id, "--source", str(src_prompt), "--sha256", src_sha, "--repo-root", str(repo)])
        assert rc_intake == pi.EXIT_PRECONDITION_REFUSED == 9
        assert capsys.readouterr().out.strip() == "PRECONDITION_REFUSED CODE=SYNC_CLIENT_RUNNING"
        assert list((repo / ".git").glob(f"{task_id}-*")) == []

        mc.setattr(br, "_PROCESS_PROBE", clean_proc)
        mc.setattr(s_br, "_PROCESS_PROBE", clean_proc)
        (repo / "desktop.ini").write_bytes(b"ini\n")
        rc_hyg = pi.main(["--task-id", task_id, "--source", str(src_prompt), "--sha256", src_sha, "--repo-root", str(repo)])
        assert rc_hyg == pi.EXIT_PRECONDITION_REFUSED == 9
        assert capsys.readouterr().out.strip() == "PRECONDITION_REFUSED CODE=W2_DESKTOP_INI_FOUND"
        assert list((repo / ".git").glob(f"{task_id}-*")) == []
        (repo / "desktop.ini").unlink()

    # Stopping GoogleDriveFS & cleaning desktop.ini lets EXACT SAME TASK_ID rerun succeed without TARGET_EXISTS!
    with monkeypatch.context() as mc:
        mc.setattr(br, "_PROCESS_PROBE", clean_proc)
        mc.setattr(s_br, "_PROCESS_PROBE", clean_proc)
        rc_retry = pi.main(["--task-id", task_id, "--source", str(src_prompt), "--sha256", src_sha, "--repo-root", str(repo)])
        assert rc_retry == 0
        assert "PROMPT_INTAKE PASS" in capsys.readouterr().out
        assert (repo / ".git" / f"{task_id}-prompt.txt").read_bytes() == prompt_bytes

    # 2. run_all refuses before opening run.lock when GoogleDriveFS or W2 hygiene fails -> exit 2, 0 artifacts
    class StubBatch:
        def __init__(self, root_arg, tid):
            self.root, self.task_id = root_arg, tid
            self.spec = {"kind": "promotion", "base_oid": BASE40, "candidate_oid": "c" * 40,
                         "candidate_branch": "batch/b117-td188-retry-261213"}
            self.prompt_bytes = prompt_bytes
            self.prompt_rel = f".git/{tid}-prompt.txt"
            self.control_rel = f".git/{tid}-control.json"
            self.lines = []

        def artifact(self, suffix):
            return f".git/{self.task_id}-{suffix}"

    with monkeypatch.context() as mc:
        mc.setattr(br, "Batch", StubBatch)
        mc.setattr(br, "_PROCESS_PROBE", gd_running)
        assert br.run_all(str(repo), task_id) == br.RUN_REFUSED_EXIT
        assert capsys.readouterr().out.strip() == "RUN_REFUSED CODE=SYNC_CLIENT_RUNNING"
        assert not (repo / ".git" / f"{task_id}-{br.RUN_LOCK}").exists()
        assert not (repo / ".git" / f"{task_id}-control.json").exists()

        # Clean process + desktop.ini when control is None -> RUN_REFUSED CODE=W2_DESKTOP_INI_FOUND
        mc.setattr(br, "_PROCESS_PROBE", clean_proc)
        (repo / "desktop.ini").write_bytes(b"ini\n")
        assert br.run_all(str(repo), task_id) == br.RUN_REFUSED_EXIT
        assert capsys.readouterr().out.strip() == "RUN_REFUSED CODE=W2_DESKTOP_INI_FOUND"

        # When control ALREADY exists (resuming), run_all MUST skip initial worktree hygiene scan even if desktop.ini exists
        mc.setattr(br, "load_control", lambda b: {"task_id": task_id, "done": ["preflight"], "halted": None})
        mc.setattr(br, "_run_loop", lambda *a: 0)
        assert br.run_all(str(repo), task_id) == 0
        (repo / "desktop.ini").unlink()

    # 3. Direct Batch.step_preflight() + stepwise main(['--task-id', ..., 'preflight']) refuse cleanly
    (repo / "scripts").mkdir()
    (repo / "scripts" / "batch_runner.py").write_bytes((SCRIPTS_DIR / "batch_runner.py").read_bytes())
    with monkeypatch.context() as mc:
        mc.setattr(br, "_PROCESS_PROBE", gd_running)
        with pytest.raises(br.Halt, match="^SYNC_CLIENT_RUNNING$"):
            br.Batch.step_preflight(StubBatch(str(repo), task_id))
        mc.setattr(br.Path, "cwd", lambda: repo)
        mc.setattr(br, "__file__", str(repo / "scripts" / "batch_runner.py"))
        mc.setattr(br, "Batch", StubBatch)
        assert br.main(["--task-id", task_id, "preflight"]) == br.RUN_REFUSED_EXIT
        out_line = capsys.readouterr().out.strip()
        assert out_line == "PRECONDITION_REFUSED CODE=SYNC_CLIENT_RUNNING | step preflight"
        assert "S1 " not in out_line
        assert list((repo / ".git").glob(f"{task_id}-control*")) == []
        assert list((repo / ".git").glob(f"{task_id}-step-*")) == []

        # Even if GoogleDriveFS is stopped, desktop.ini in W2 triggers clean refusal on promotion too
        mc.setattr(br, "_PROCESS_PROBE", clean_proc)
        (repo / "desktop.ini").write_bytes(b"ini\n")
        assert br.main(["--task-id", task_id, "preflight"]) == br.RUN_REFUSED_EXIT
        assert capsys.readouterr().out.strip() == "PRECONDITION_REFUSED CODE=W2_DESKTOP_INI_FOUND | step preflight"
        (repo / "desktop.ini").unlink()

        # After removing desktop.ini, precontrol_start_guard prints SYNC_HYGIENE_OK
        b_promo = StubBatch(str(repo), task_id)
        br.precontrol_start_guard(b_promo)
        assert capsys.readouterr().out.strip().startswith("SYNC_HYGIENE_OK files=")


def test_c3_mid_execution_save_control_emits_s1_and_reply_check_accepts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """C3 + A4 kill target: mid-execution save_control stops with standard Halt/S1 and reply_check accepts new codes."""
    (tmp_path / ".git").mkdir()

    class ControlBatch:
        root = str(tmp_path)
        task_id = "UNIT-SAVE-SYNC-261213"
        control_rel = ".git/UNIT-SAVE-SYNC-261213-control.json"

        def artifact(self, suffix):
            return f".git/{self.task_id}-{suffix}"

    with monkeypatch.context() as mc:
        mc.setattr(br, "_PROCESS_PROBE", lambda: [(os.getpid(), "python.exe"), (88, "GoogleDriveFS.exe")])
        assert br.save_control_or_s1(ControlBatch(), {"done": ["preflight"]}, "setup") is False
        assert capsys.readouterr().out.strip() == "S1 SYNC_CLIENT_RUNNING | step setup"

    # reply_check accepts secondary save_control S1 codes SYNC_CLIENT_RUNNING / PROBE_FAILED / POSTWRITE_TAMPERED and rejects bogus codes
    import test_reply_check as trc
    for sec_code in ("SYNC_CLIENT_RUNNING", "SYNC_CLIENT_PROBE_FAILED", "ARTIFACT_POSTWRITE_TAMPERED"):
        rep = trc.REAL_S1_PRECONTROL.replace(
            "S1 START_STATE_MISMATCH | step preflight",
            f"S1 {sec_code} | step preflight\nS1_PRIMARY PRECOMMIT_GATE_TIMEOUT | step preflight",
        )
        assert rc.check_spec(trc.FIX_TASK, trc.FIX_SPEC, rep)[2:] == (
            "S1 preflight:PRECOMMIT_GATE_TIMEOUT", "NOT_VERIFIED", "SECONDARY_CONTROL_SAVE_FAILURE"
        )
    bad_rep = trc.REAL_S1_PRECONTROL.replace(
        "S1 START_STATE_MISMATCH | step preflight",
        "S1 BOGUS_SECONDARY_CODE | step preflight\nS1_PRIMARY PRECOMMIT_GATE_TIMEOUT | step preflight",
    )
    with pytest.raises(rc.CheckError, match="^REPLY_S1_SECONDARY_INVALID$"):
        rc.check_spec(trc.FIX_TASK, trc.FIX_SPEC, bad_rep)


def test_c4_failure_classes_bound_to_governance_preflight_source(tmp_path: Path) -> None:
    """C4 + A8 kill target: extract 5 exact messages directly from governance_preflight.py AST at runtime (never hardcoded)."""
    gp_src = (SCRIPTS_DIR / "governance_preflight.py").read_text(encoding="utf-8")
    tree = ast.parse(gp_src)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "verify_task_artifact_path")
    literals = {
        node.value for node in ast.walk(fn)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("S1 TASK_ARTIFACT_SCOPE:")
    }
    target_substrings = ("hard-link", "reparse point", "symlink", "not a regular file", "Git directory")
    extracted = sorted(s for s in literals if any(k in s for k in target_substrings))
    assert len(extracted) == 5, extracted

    seen_classes = set()
    for msg in extracted:
        cls_out = br.classify_failure(1, msg.encode("utf-8"), b"")
        assert cls_out.startswith("exit=1 class=") and cls_out != "exit=1 class=DETAIL_UNAVAILABLE", (msg, cls_out)
        seen_classes.add(cls_out.split("class=", 1)[1])
    assert len(seen_classes) == 5

    # Mutated prefix/wording must NOT falsely match
    for msg in extracted:
        mutated = msg.replace("Existing", "Changed").replace("Git directory", "Repo directory")
        assert br.classify_failure(1, mutated.encode("utf-8"), b"") == "exit=1 class=DETAIL_UNAVAILABLE"

    # Real invocation of governance_preflight.verify_task_artifact_path -> classify_failure
    repo_gp = tmp_path / "gp_repo"
    (repo_gp / ".git").mkdir(parents=True)
    art = repo_gp / ".git" / "UNIT-GP-001-control.json"
    art.write_bytes(b"{}\n")
    other = tmp_path / "other.json"
    other.write_bytes(b"{}\n")
    art.unlink()
    os.link(other, art)
    ok_hl, msg_hl = gp.verify_task_artifact_path(str(repo_gp), "UNIT-GP-001", ".git/UNIT-GP-001-control.json")
    assert not ok_hl and br.classify_failure(1, msg_hl.encode("utf-8"), b"") == "exit=1 class=ARTIFACT_HARDLINK_UNSAFE"

    assert br.classify_failure(1, b"unknown error detail\n", b"") == "exit=1 class=DETAIL_UNAVAILABLE"


def test_postwrite_verify_catches_hardlink_tamper_on_write_and_save_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A9 kill target: write_new_artifact & save_control verify st_nlink == 1 and non-reparse after write without swallowing Halt."""
    (tmp_path / ".git").mkdir()
    other = tmp_path / "outside_copy.txt"
    other.write_bytes(b"copy\n")
    plain = tmp_path / "plain.txt"
    plain.write_bytes(b"plain\n")
    br._verify_regular_unlinked_file(plain)

    linked = tmp_path / "linked.txt"
    os.link(other, linked)
    with pytest.raises(br.Halt, match="^ARTIFACT_POSTWRITE_TAMPERED$"):
        br._verify_regular_unlinked_file(linked)

    with pytest.raises(br.Halt, match="^ARTIFACT_POSTWRITE_TAMPERED$"):
        br._verify_regular_unlinked_file(tmp_path / "absent.txt")

    sub_dir = tmp_path / "sub_dir"
    sub_dir.mkdir()
    with pytest.raises(br.Halt, match="^ARTIFACT_POSTWRITE_TAMPERED$"):
        br._verify_regular_unlinked_file(sub_dir)

    with monkeypatch.context() as mc:
        # Case A: regular file mode + st_nlink=1, ONLY reparse tag triggers Halt
        mc.setattr(br.os, "lstat", lambda p, *a, **k: type("L1", (), {"st_mode": stat.S_IFREG | 0o644, "st_nlink": 1, "st_reparse_tag": 0xA0000003, "st_file_attributes": 0})())
        with pytest.raises(br.Halt, match="^ARTIFACT_POSTWRITE_TAMPERED$"):
            br._verify_regular_unlinked_file(plain)
        # Case B: directory mode + st_nlink=1 + no reparse flags, ONLY not-S_ISREG triggers Halt
        mc.setattr(br.os, "lstat", lambda p, *a, **k: type("L2", (), {"st_mode": stat.S_IFDIR | 0o755, "st_nlink": 1, "st_reparse_tag": 0, "st_file_attributes": 0})())
        with pytest.raises(br.Halt, match="^ARTIFACT_POSTWRITE_TAMPERED$"):
            br._verify_regular_unlinked_file(plain)

    class BatchStub:
        root = str(tmp_path)
        task_id = "UNIT-PW-261213"

        def artifact(self, suffix):
            return f".git/{self.task_id}-{suffix}"

    b = BatchStub()
    # Batch.write_new_artifact detects post-write hardlink tamper right after closing file
    real_lstat_pw = br.os.lstat

    def tamper_after_write_lstat(p, *a, **k):
        st = real_lstat_pw(p, *a, **k)
        if os.fspath(p).endswith("step-setup.out"):
            return type("TW", (), {"st_mode": stat.S_IFREG | 0o644, "st_nlink": 2, "st_reparse_tag": 0, "st_file_attributes": 0})()
        return st

    with monkeypatch.context() as mc:
        mc.setattr(br.os, "lstat", tamper_after_write_lstat)
        with pytest.raises(br.Halt, match="^ARTIFACT_POSTWRITE_TAMPERED$"):
            br.Batch.write_new_artifact(b, "step-setup.out", "ok\n")
    ctl = tmp_path / b.artifact("control.json")
    ctl.write_bytes(b"{}\n")
    real_replace = br.os.replace

    def race_hardlink_after_replace(src, dst):
        real_replace(src, dst)
        # Simulate external sync tool hard-linking newly written file right after os.replace
        race_copy = tmp_path / "race_link.json"
        race_copy.unlink(missing_ok=True)
        os.link(dst, race_copy)

    with monkeypatch.context() as mc:
        mc.setattr(br, "_PROCESS_PROBE", lambda: [(os.getpid(), "python.exe")])
        mc.setattr(br.os, "replace", race_hardlink_after_replace)
        with pytest.raises(br.Halt) as exc:
            br.save_control(b, {"done": ["preflight"], "halted": None})
        assert str(exc.value) == "ARTIFACT_POSTWRITE_TAMPERED"

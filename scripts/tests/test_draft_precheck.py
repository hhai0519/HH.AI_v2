# -*- coding: utf-8 -*-
"""Q2 deterministic checks, cache integrity and mutation canaries."""
import builtins
import hashlib
import itertools
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import draft_precheck as q2
import os as _td161_os
import sys as _td161_sys
if _td161_os.path.dirname(_td161_os.path.abspath(__file__)) not in _td161_sys.path:
    _td161_sys.path.insert(0, _td161_os.path.dirname(_td161_os.path.abspath(__file__)))
from test_child_pytest_helper import assert_child_returncode  # noqa: E402


# --- TD-162 fast unit tests (must stay above L932 slow/integration tests) ---

def _make_td162_git_source(tmp_path):
    case_dir = tmp_path / 'inputs'
    case_dir.mkdir(parents=True, exist_ok=True)
    return _build_simulated_source(case_dir)



def test_fast_unit_validate_patch_modes_all_guards_and_nb1():
    # Safe regular & executable modes pass
    safe_patch = (
        b"diff --git a/a.py b/a.py\n"
        b"new file mode 100644\n"
        b"index 0000000..1111111\n"
        b"@@ -0,0 +1 @@\n+new file mode 120000\n"
        b"diff --git a/b.sh b/b.sh\n"
        b"new file mode 100755\n"
        b"index 0000000..2222222 100755\n"
        b"@@ -0,0 +1 @@\n+#!/bin/sh\n"
    )
    q2.validate_patch_modes(safe_patch)
    # Pre-header decoy, hunk body decoy, and binary patch body decoy are ignored
    q2.validate_patch_modes(b"new file mode 120000\ndiff --git a/bin b/bin\nGIT binary patch\nnew file mode 120000\n")
    q2.validate_patch_modes(b"diff --git a/h b/h\n@@ -0,0 +1 @@\nnew file mode 120000\n")
    # Unsafe modes rejected: symlink, gitlink, mode change, index tail, extra index token, empty keyword
    bad_cases = [
        b"diff --git a/l b/l\nnew file mode 120000\n",
        b"diff --git a/s b/s\nnew file mode 160000\n",
        b"diff --git a/l b/l\nold mode 100644\nnew mode 120000\n",
        b"diff --git a/l b/l\nindex 1111111..2222222 120000\n",
        b"diff --git a/l b/l\nindex 1111111..2222222 100644 extra\n",
        b"diff --git a/l b/l\nnew file mode\n",
        b"diff --git a/l b/l\nnew file mode   \n",
        b"diff --git a/l b/l\nnew mode\t120000\n",
        b"diff --git a/l b/l\nindex\t1111111..2222222\t120000\n",
        # NB1 (1): two spaces after keyword
        b"diff --git a/l b/l\nnew file mode  120000\n",
        # NB1 (2): leading zero
        b"diff --git a/l b/l\nnew file mode 0120000\n",
        b"diff --git a/l b/l\nnew file mode 0100644\n",
        # NB1 (3): CRLF line endings
        b"diff --git a/l b/l\r\nnew file mode 120000\r\n",
    ]
    for raw in bad_cases:
        with pytest.raises(q2.DraftError, match='PATCH_UNSAFE_FILE_MODE'):
            q2.validate_patch_modes(raw)
    # NB1 positive: two spaces & CRLF with allowed mode, non-delimited header-like prefix, and CRLF GIT binary patch payload decoy
    q2.validate_patch_modes(b"diff --git a/a b/a\r\nnew file mode  100644\r\n")
    q2.validate_patch_modes(b"diff --git a/a b/a\nnew modeX 100644\nnew file modeX 100644\n")
    q2.validate_patch_modes(b"diff --git a/b b/b\r\nGIT binary patch\r\nnew file mode 120000\r\n")
    # Multi-file patch: file 1 safe with hunk, file 2 unsafe symlink
    multi_bad = (
        b"diff --git a/a.txt b/a.txt\nnew file mode 100644\n@@ -0,0 +1 @@\n+ok\n"
        b"diff --git a/l.txt b/l.txt\nnew file mode 120000\n"
    )
    with pytest.raises(q2.DraftError, match='PATCH_UNSAFE_FILE_MODE'):
        q2.validate_patch_modes(multi_bad)


def test_fast_unit_c3_validate_author_targets_defense_in_depth(tmp_path, monkeypatch):
    def _unsafe_target(_root, _path):
        raise q2.batch_runner.Halt('AUTHOR_PATH_UNSAFE_TARGET')

    monkeypatch.setattr(q2.batch_runner, 'author_target', _unsafe_target)
    with pytest.raises(q2.DraftError, match='AUTHOR_TARGET_AUTHOR_PATH_UNSAFE_TARGET'):
        q2.validate_author_targets(tmp_path, _c3_plan('docs/linked.md'), synthetic=True)


def test_fast_unit_td162_validate_source_and_work_all_guards(tmp_path, monkeypatch):
    missing = tmp_path / 'missing'
    work = tmp_path / 'work'
    with pytest.raises(q2.DraftError, match='INPUT_MISSING'):
        q2._validate_source_and_work(missing, work)
    no_git = tmp_path / 'no_git'
    no_git.mkdir()
    with pytest.raises(q2.DraftError, match='INPUT_MISSING'):
        q2._validate_source_and_work(no_git, work)
    reg_file = tmp_path / 'reg_file'
    reg_file.write_bytes(b'x')
    with pytest.raises(q2.DraftError, match='INPUT_MISSING'):
        q2._validate_source_and_work(reg_file, work)
    src = tmp_path / 'src'
    (src / '.git').mkdir(parents=True)
    for bad_work in (src, src.parent, src / 'nested_work'):
        with pytest.raises(q2.DraftError, match='WORKDIR_OVERLAP'):
            q2._validate_source_and_work(src, bad_work)

    oid = 'a' * 40
    monkeypatch.setattr(q2, 'git', lambda r, *a: 'not_an_oid' if a == ('rev-parse', 'HEAD') else 'false')
    with pytest.raises(q2.DraftError, match='BASE_OID_INVALID'):
        q2._validate_source_and_work(src, work)
    monkeypatch.setattr(q2, 'git', lambda r, *a: oid if a == ('rev-parse', 'HEAD') else ('true' if a[0] == 'rev-parse' else ''))
    with pytest.raises(q2.DraftError, match='SHALLOW_BASE'):
        q2._validate_source_and_work(src, work)
    monkeypatch.setattr(q2, 'git', lambda r, *a: oid if a == ('rev-parse', 'HEAD') else ('false' if a[0] == 'rev-parse' else ' M dirty.py'))
    with pytest.raises(q2.DraftError, match='BASE_DIRTY'):
        q2._validate_source_and_work(src, work)
    monkeypatch.setattr(q2, 'git', lambda r, *a: oid if a == ('rev-parse', 'HEAD') else ('false' if a[0] == 'rev-parse' else ''))
    assert q2._validate_source_and_work(src, work) == oid


def test_fast_unit_td162_diagnose_miss_and_lock_edge_cases(tmp_path, monkeypatch, capsys):
    assert q2._diagnose_base_cache_miss(tmp_path / 'no_dir', 'a' * 40, {'tool_shas': '1'}) == 'CACHE_EMPTY'
    cdir = tmp_path / 'miss_diag_cache'
    cdir.mkdir()
    (cdir / 'not_a_key.json').write_bytes(b'{}')
    real_target = tmp_path / 'real_entry.json'
    real_target.write_bytes(json.dumps({'payload': {'base_tree_oid': 'a' * 40, 'key_component_shas': {'tool_shas': 'old'}}}).encode('utf-8'))
    sym_entry = cdir / f'{"c" * 64}.json'
    orig_is_file = Path.is_file
    monkeypatch.setattr(Path, 'is_file', lambda self, follow_symlinks=True: False if (self == sym_entry and follow_symlinks is False) else orig_is_file(self))
    sym_entry.write_bytes(b'{}')
    assert q2._diagnose_base_cache_miss(cdir, 'a' * 40, {'tool_shas': '1'}) == 'CACHE_EMPTY'
    monkeypatch.undo()
    assert q2._diagnose_base_cache_miss(cdir, 'a' * 40, {'tool_shas': '1'}) == 'CORRUPT_OR_MODE_MISMATCH'
    sym_entry.unlink()

    # Order by mtime descending and test exact MAX_BASE_CACHE_BYTES boundary
    older = cdir / f'{"1" * 64}.json'
    newer = cdir / f'{"2" * 64}.json'
    older.write_bytes(json.dumps({'payload': {'base_tree_oid': 'a' * 40, 'key_component_shas': {'old_only': 'x'}}}).encode('utf-8'))
    newer.write_bytes(json.dumps({'payload': {'base_tree_oid': 'a' * 40, 'key_component_shas': {'new_only': 'y'}}}).encode('utf-8'))
    os.utime(older, (1000, 1000))
    os.utime(newer, (2000, 2000))
    assert q2._diagnose_base_cache_miss(cdir, 'a' * 40, {'new_only': 'z'}) == 'DIFF_COMPONENTS:new_only'
    assert q2._diagnose_base_cache_miss(cdir, 'a' * 40, {'new_only': 'y'}) == 'CORRUPT_OR_MODE_MISMATCH'
    assert q2._diagnose_base_cache_miss(cdir, 'b' * 40, {'new_only': 'z'}) == 'NO_MATCHING_BASE_TREE'

    # Non-dict key_component_shas skips entry instead of crashing -> NO_MATCHING_BASE_TREE
    newer.write_bytes(json.dumps({'payload': {'base_tree_oid': 'a' * 40, 'key_component_shas': 'bad'}}).encode('utf-8'))
    older.unlink()
    assert q2._diagnose_base_cache_miss(cdir, 'a' * 40, {'x': '1'}) == 'NO_MATCHING_BASE_TREE'

    # Exact size boundary (<= MAX_BASE_CACHE_BYTES allowed; +1 fails)
    valid_bytes = json.dumps({'payload': {'base_tree_oid': 'a' * 40, 'key_component_shas': {'x': '2'}}}).encode('utf-8')
    newer.write_bytes(valid_bytes)
    with monkeypatch.context() as mp:
        mp.setattr(q2, 'MAX_BASE_CACHE_BYTES', len(valid_bytes))
        assert q2._diagnose_base_cache_miss(cdir, 'a' * 40, {'x': '1'}) == 'DIFF_COMPONENTS:x'
        mp.setattr(q2, 'MAX_BASE_CACHE_BYTES', len(valid_bytes) - 1)
        assert q2._diagnose_base_cache_miss(cdir, 'a' * 40, {'x': '1'}) == 'CORRUPT_OR_MODE_MISMATCH'

    # acquire_base_cache_lock waited_sec precision + os.close on LOCK_BUSY & error
    times = iter([10.0, 10.12349, 10.12349, 10.12349])
    monkeypatch.setattr(q2.time, 'monotonic', lambda: next(times, 10.12349))
    monkeypatch.setattr(q2, '_try_lock_fd', lambda fd: None)
    r_ok = q2.acquire_base_cache_lock(cdir, 'd' * 64, wait_sec=0)
    assert r_ok['waited_sec'] == 0.123
    q2.release_base_cache_lock(r_ok['lock_fd'])

    closed_fds = []
    real_close = os.close
    monkeypatch.setattr(q2.os, 'close', lambda fd: (closed_fds.append(fd), real_close(fd)))
    monkeypatch.setattr(q2, '_try_lock_fd', lambda fd: (_ for _ in ()).throw(OSError('busy')))
    r_busy = q2.acquire_base_cache_lock(cdir, 'd' * 64, wait_sec=0)
    assert r_busy['outcome'] == 'LOCK_BUSY' and len(closed_fds) == 1
    monkeypatch.setattr(q2, '_try_lock_fd', lambda fd: (_ for _ in ()).throw(RuntimeError('boom')))
    with pytest.raises(RuntimeError, match='boom'):
        q2.acquire_base_cache_lock(cdir, 'd' * 64, wait_sec=0)
    assert len(closed_fds) == 2

    # CLI parser error when not --warm-base-cache and --patch or --plan missing
    for bad_argv in (
        ['--source', str(tmp_path), '--workdir', str(tmp_path / 'wd'), '--patch', 'p'],
        ['--source', str(tmp_path), '--workdir', str(tmp_path / 'wd'), '--plan', 'pl'],
        ['--source', str(tmp_path), '--workdir', str(tmp_path / 'wd')],
    ):
        with pytest.raises(SystemExit) as se:
            q2.main(bad_argv)
        assert se.value.code == 2
    # Blank --base-cache-dir on --warm-base-cache fails closed
    rc_blank = q2.main(['--source', str(tmp_path), '--workdir', str(tmp_path / 'wd2'), '--warm-base-cache', '--base-cache-dir', '   '])
    assert rc_blank == 1 and 'BASE_WARM FAIL WARM_CACHE_DIR_REQUIRED' in capsys.readouterr().out


def test_fast_unit_td162_warm_and_helper_edge_guards(tmp_path, monkeypatch, capsys):
    # Minimal SimpleNamespace omitting fast/resume/no_cache/patch/plan/definition/prompt must succeed
    src = tmp_path / 's_min'
    (src / '.git').mkdir(parents=True)
    oid = 'a' * 40
    toid = 'b' * 40
    cdir = tmp_path / 'c_min'
    w_min = tmp_path / 'w_min'
    git_seq = [oid, '']
    monkeypatch.setattr(q2, '_validate_source_and_work', lambda s, w: oid)
    monkeypatch.setattr(q2, '_clone_isolated_clones', lambda s, w, b, names: (w / 'baseclone').mkdir(parents=True, exist_ok=True))
    monkeypatch.setattr(q2, 'assert_baseclone', lambda *a, **kw: toid)
    monkeypatch.setattr(q2, '_build_verify_all_env', lambda env, **kw: {})
    seen_fast_flag = []
    monkeypatch.setattr(q2, 'resolve_effective_timeout', lambda raw, **kw: (seen_fast_flag.append(kw.get('fast')), (1800, 'AUTO'))[1])
    monkeypatch.setattr(q2, '_run_or_load_base_verify', lambda *a, **kw: (0, {'PASS': True}, {'hit': False, 'stored': True, 'cache_key': 'c' * 64, 'lock_outcome': 'ACQUIRED', 'miss_reason': 'CACHE_EMPTY', 'waited_sec': 0.0}))
    monkeypatch.setattr(q2, 'git', lambda r, *a: git_seq.pop(0) if a == ('rev-parse', 'HEAD') else '')
    m_times = iter([100.0, 100.12349])
    monkeypatch.setattr(q2.time, 'monotonic', lambda: next(m_times, 100.12349))
    min_ns = SimpleNamespace(source=str(src), workdir=str(w_min), base_cache_dir=str(cdir))
    assert q2.execute_warm_base_cache(min_ns) == 0
    assert seen_fast_flag == [False]
    warm_doc = json.loads((w_min / 'base-warm-result.json').read_bytes())
    assert warm_doc['elapsed_sec'] == 0.123
    assert 'BASE_WARM_MISS_REASON=CACHE_EMPTY' in capsys.readouterr().out

    # Post-run SOURCE_MODIFIED when HEAD changed OR status dirty
    monkeypatch.setattr(q2, 'git', lambda r, *a: 'f' * 40 if a == ('rev-parse', 'HEAD') else '')
    with pytest.raises(q2.DraftError, match='SOURCE_MODIFIED'):
        q2.execute_warm_base_cache(SimpleNamespace(source=str(src), workdir=str(tmp_path / 'w_m1'), base_cache_dir=str(cdir)))
    monkeypatch.setattr(q2, 'git', lambda r, *a: oid if a == ('rev-parse', 'HEAD') else ' M modified.py')
    with pytest.raises(q2.DraftError, match='SOURCE_MODIFIED'):
        q2.execute_warm_base_cache(SimpleNamespace(source=str(src), workdir=str(tmp_path / 'w_m2'), base_cache_dir=str(cdir)))

    # _run_or_load_base_verify: base_rc != 0 fails even when gate says pass; store_base_cache (None, None) -> BASE_WARM_STORE_FAILED
    monkeypatch.undo()
    w_rv = tmp_path / 'w_rv'
    (w_rv / 'baseclone').mkdir(parents=True)
    log_p = w_rv / 'base_diff_verify_all-baseclone.log'
    log_p.write_bytes(b'ALL 5 GATES PASSED\n')
    g_pass = {'FAIL_IDS': [], 'FAILED_GATES': [], 'LOG_SHA256': '0' * 64, 'EXIT_REASON': 'ALL_5_PASS', 'GROUPED_MARKER': True}
    monkeypatch.setattr(q2, '_base_cache_key_parts', lambda **kw: {
        'schema_version': 1, 'base_oid': oid, 'tool_shas': {}, 'lockfiles_sha256': {},
        'installed_packages_sha256': '0' * 64, 'runtime_env': {}, 'kind_specific': {},
    })
    monkeypatch.setattr(q2, 'try_load_base_cache', lambda *a, **kw: None)
    monkeypatch.setattr(q2, '_diagnose_base_cache_miss', lambda *a, **kw: 'CACHE_EMPTY')
    monkeypatch.setattr(q2, 'acquire_base_cache_lock', lambda *a, **kw: {'acquired': True, 'lock_fd': 1, 'lock_path': tmp_path / 'x.lock', 'outcome': 'ACQUIRED', 'cached': None, 'waited_sec': 0.0})
    monkeypatch.setattr(q2, 'release_base_cache_lock', lambda fd: True)
    monkeypatch.setattr(q2, '_run_verify_clone', lambda *a, **kw: (1, g_pass, log_p))
    with pytest.raises(q2.DraftError, match='BASE_WARM_VERIFY_FAILED'):
        q2._run_or_load_base_verify(w_rv, oid, toid, {}, gate4_mode='grouped', groups_n=1, eff_timeout=120, cache_dir=tmp_path, lock_wait_sec=0, caller='warm')

    monkeypatch.setattr(q2, '_run_verify_clone', lambda *a, **kw: (0, g_pass, log_p))
    monkeypatch.setattr(q2, 'store_base_cache', lambda *a, **kw: (None, None))
    with pytest.raises(q2.DraftError, match='BASE_WARM_STORE_FAILED'):
        q2._run_or_load_base_verify(w_rv, oid, toid, {}, gate4_mode='grouped', groups_n=1, eff_timeout=120, cache_dir=tmp_path, lock_wait_sec=0, caller='warm')

    # _run_base_diff_verify_all lock_wait_sec=None defaults to min(eff_timeout, DEFAULT_PRECHECK_LOCK_WAIT_SEC) vs explicit
    waits = []
    monkeypatch.setattr(q2, 'assert_baseclone', lambda *a, **kw: toid)
    monkeypatch.setattr(q2, '_build_verify_all_env', lambda *a, **kw: {})
    monkeypatch.setattr(q2, '_run_or_load_base_verify', lambda *a, **kw: (waits.append(kw['lock_wait_sec']), (0, g_pass, {'hit': False, 'stored': False}))[1])
    monkeypatch.setattr(q2, '_run_verify_clone', lambda *a, **kw: (0, g_pass, log_p))
    q2._run_base_diff_verify_all(w_rv, oid, {'BASECLONE_TREE_OID': toid}, gate4_mode='sequential', groups_n=1, eff_timeout=120, cache_dir=tmp_path)
    q2._run_base_diff_verify_all(w_rv, oid, {'BASECLONE_TREE_OID': toid}, gate4_mode='sequential', groups_n=1, eff_timeout=120, cache_dir=tmp_path, lock_wait_sec=7)
    assert waits == [120, 7]




def test_fast_unit_td162_os_lock_dual_platform_branches(monkeypatch):
    calls = []
    fake_msvcrt = SimpleNamespace(
        LK_NBLCK=10,
        LK_UNLCK=20,
        locking=lambda fd, mode, nbytes: calls.append(('nt_lock', fd, mode, nbytes)),
    )
    fake_fcntl = SimpleNamespace(
        LOCK_EX=2,
        LOCK_NB=4,
        LOCK_UN=8,
        flock=lambda fd, op: calls.append(('posix_lock', fd, op)),
    )
    monkeypatch.setattr(q2.os, 'lseek', lambda fd, pos, how: calls.append(('lseek', fd, pos, how)))
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, 'msvcrt', fake_msvcrt)
        mp.setattr(q2.os, 'name', 'nt')
        q2._try_lock_fd(77)
        q2._unlock_fd(77)
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, 'fcntl', fake_fcntl)
        mp.setattr(q2.os, 'name', 'posix')
        q2._try_lock_fd(88)
        q2._unlock_fd(88)
    assert calls == [
        ('lseek', 77, 0, os.SEEK_SET), ('nt_lock', 77, 10, 1),
        ('lseek', 77, 0, os.SEEK_SET), ('nt_lock', 77, 20, 1),
        ('posix_lock', 88, 6),
        ('posix_lock', 88, 8),
    ]


def test_fast_unit_td162_lock_rejects_symlink_and_invalid_key(tmp_path, monkeypatch):
    assert q2._NO_EXTRA_OPEN_FLAGS == 0
    assert q2._LOCK_OPEN_FLAGS == (os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0))
    for bad in ('short', 'g' * 64, '../escape', ''):
        with pytest.raises(q2.DraftError, match='BASE_CACHE_KEY_INVALID'):
            q2.acquire_base_cache_lock(tmp_path, bad)
    key = 'a' * 64
    cdir = tmp_path / 'sym_cache'
    cdir.mkdir()
    orig_is_sym = Path.is_symlink
    monkeypatch.setattr(Path, 'is_symlink', lambda self: True if self.name == f'{key}.lock' else orig_is_sym(self))
    with pytest.raises(q2.DraftError, match='BASE_CACHE_UNSAFE_PATH'):
        q2.acquire_base_cache_lock(cdir, key)


def test_fast_unit_td162_release_lock_allows_reacquire(tmp_path, monkeypatch):
    assert q2.release_base_cache_lock(None) is False
    assert q2.DEFAULT_PRECHECK_LOCK_WAIT_SEC == 1800
    assert q2.DEFAULT_WARM_LOCK_WAIT_SEC == 0
    assert q2.BASE_CACHE_LOCK_POLL_SEC == 0.25
    assert q2._validate_lock_wait(None, default=42) == 42
    assert q2._validate_lock_wait(0, default=42) == 0
    assert q2._validate_lock_wait(14400, default=42) == 14400
    for bad in (-1, 14401, True, '5'):
        with pytest.raises(q2.DraftError, match='INVALID_LOCK_WAIT'):
            q2._validate_lock_wait(bad, default=0)

    cdir = tmp_path / 'rel_cache'
    key = 'b' * 64
    open_modes = []
    real_open = os.open
    with monkeypatch.context() as mp:
        mp.setattr(q2.os, 'open', lambda path, flags, mode=0o777: (open_modes.append(mode), real_open(path, flags, mode))[1])
        res = q2.acquire_base_cache_lock(cdir, key, wait_sec=0)
    assert open_modes == [0o644]
    if os.name != 'nt':
        cur_umask = os.umask(0o022)
        os.umask(cur_umask)
        assert stat.S_IMODE(res['lock_path'].stat().st_mode) == (0o644 & ~cur_umask)
    assert res['acquired'] is True and res['outcome'] == 'ACQUIRED'
    fd = res['lock_fd']
    assert q2.acquire_base_cache_lock(cdir, key, wait_sec=0)['outcome'] == 'LOCK_BUSY'
    unlock_calls = []
    real_unlock = q2._unlock_fd
    monkeypatch.setattr(q2, '_unlock_fd', lambda x: (unlock_calls.append(x), real_unlock(x)))
    assert q2.release_base_cache_lock(fd) is True
    assert unlock_calls == [fd]
    monkeypatch.undo()
    with pytest.raises(OSError):
        os.fstat(fd)
    res2 = q2.acquire_base_cache_lock(cdir, key, wait_sec=0)
    assert res2['acquired'] is True
    assert q2.release_base_cache_lock(res2['lock_fd']) is True
    # Error resilience in release_base_cache_lock
    closed = []
    monkeypatch.setattr(q2, '_unlock_fd', lambda x: (_ for _ in ()).throw(OSError('unlock_err')))
    monkeypatch.setattr(q2.os, 'close', lambda x: closed.append(x))
    assert q2.release_base_cache_lock(99) is True and closed == [99]
    monkeypatch.setattr(q2.os, 'close', lambda x: (_ for _ in ()).throw(OSError('close_err')))
    assert q2.release_base_cache_lock(99) is True


def test_fast_unit_td162_concurrent_store_same_key_never_yields_invalid_hit(tmp_path, monkeypatch):
    import base64
    cdir = tmp_path / 'race_cache'
    key = 'c' * 64
    raw1 = b'GATE4_GROUPS_RESULT status=PASS run=1\nALL 5 GATES PASSED\n'
    raw2 = b'GATE4_GROUPS_RESULT status=PASS run=2\nALL 5 GATES PASSED\n'

    def _pl(raw):
        g = q2._parse_gate_bytes(raw)
        return {'base_oid': 'a' * 40, 'base_tree_oid': 'b' * 40, 'gate4_mode': 'grouped', 'gate4_groups_n': 2,
                'base_rc': 0, 'base_gate': g, 'base_log_sha256': g['LOG_SHA256'],
                'base_log_b64': base64.b64encode(raw).decode('ascii')}

    p1, p2 = _pl(raw1), _pl(raw2)
    entered = threading.Event()
    proceed = threading.Event()
    orig_replace = q2._replace_with_retry
    observed = []

    def interleaved_replace(src, dst, **kw):
        observed.append(q2.try_load_base_cache(cdir, key, gate4_mode='grouped'))
        if threading.current_thread().name == 'writer1':
            entered.set()
            assert proceed.wait(timeout=5)
        return orig_replace(src, dst, **kw)

    monkeypatch.setattr(q2, '_replace_with_retry', interleaved_replace)
    errors = []

    def run_w(pl):
        try:
            res = q2.store_base_cache(cdir, key, payload=pl)
            observed.append(res)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    t1 = threading.Thread(target=run_w, args=(p1,), name='writer1')
    t2 = threading.Thread(target=run_w, args=(p2,), name='writer2')
    t1.start()
    assert entered.wait(timeout=5)
    t2.start()
    t2.join(timeout=5)
    hit_mid = q2.try_load_base_cache(cdir, key, gate4_mode='grouped')
    assert hit_mid is None or hit_mid['log_bytes'] in (raw1, raw2)
    proceed.set()
    t1.join(timeout=5)
    assert not errors
    hit_end = q2.try_load_base_cache(cdir, key, gate4_mode='grouped')
    assert hit_end is not None and hit_end['log_bytes'] in (raw1, raw2)
    for item in observed:
        if isinstance(item, dict):
            assert item['log_bytes'] in (raw1, raw2)


def test_fast_unit_td162_store_replace_retries_permission_error(tmp_path, monkeypatch):
    import base64
    assert q2.REPLACE_RETRY_ATTEMPTS == 5 and q2.REPLACE_RETRY_DELAY_SEC == 0.05
    cdir = tmp_path / 'perm_cache'
    key = 'd' * 64
    raw = b'ALL 5 GATES PASSED\n'
    g = q2._parse_gate_bytes(raw)
    pl = {'base_oid': 'a' * 40, 'base_tree_oid': 'b' * 40, 'gate4_mode': 'sequential', 'gate4_groups_n': 1,
          'base_rc': 0, 'base_gate': g, 'base_log_sha256': g['LOG_SHA256'],
          'base_log_b64': base64.b64encode(raw).decode('ascii')}
    sleeps = []
    monkeypatch.setattr(q2.time, 'sleep', lambda s: sleeps.append(s))
    orig_os_replace = os.replace
    attempts_seen = [0]

    def flaky_replace(src, dst):
        attempts_seen[0] += 1
        if attempts_seen[0] < 5:
            raise PermissionError('win32 sharing violation')
        return orig_os_replace(src, dst)

    monkeypatch.setattr(q2.os, 'replace', flaky_replace)
    sha_ok, warn = q2.store_base_cache(cdir, key, payload=pl)
    assert sha_ok and warn is None and attempts_seen[0] == 5 and sleeps == [0.05] * 4
    assert q2.try_load_base_cache(cdir, key, gate4_mode='sequential') is not None

    # Exhausting 5 attempts cleans temp file and emits warning; non-Permission OSError does NOT sleep/retry
    attempts_seen[0] = 0
    sleeps.clear()
    monkeypatch.setattr(q2.os, 'replace', lambda s, d: (attempts_seen.__setitem__(0, attempts_seen[0] + 1), (_ for _ in ()).throw(PermissionError('busy')))[1])
    assert q2.store_base_cache(cdir, key, payload=pl) == (None, 'BASE_CACHE_WRITE_WARN:PermissionError')
    assert attempts_seen[0] == 5 and len(sleeps) == 4 and not list(cdir.glob('tmp-*.tmp'))

    attempts_seen[0] = 0
    sleeps.clear()
    monkeypatch.setattr(q2.os, 'replace', lambda s, d: (attempts_seen.__setitem__(0, attempts_seen[0] + 1), (_ for _ in ()).throw(OSError('disk full')))[1])
    assert q2.store_base_cache(cdir, key, payload=pl) == (None, 'BASE_CACHE_WRITE_WARN:OSError')
    assert attempts_seen[0] == 1 and sleeps == []


def test_fast_unit_td162_warm_rejects_conflicting_flags(tmp_path, capsys):
    src = tmp_path / 's'
    w = tmp_path / 'w'
    cdir = tmp_path / 'c'
    for extra in (['--fast'], ['--resume'], ['--no-cache'], ['--patch', 'p'], ['--plan', 'pl'],
                  ['--definition', 'd'], ['--prompt', 'pr']):
        rc = q2.main(['--source', str(src), '--workdir', str(w), '--warm-base-cache', '--base-cache-dir', str(cdir), *extra])
        assert rc == 1 and 'BASE_WARM FAIL WARM_MODE_CONFLICT' in capsys.readouterr().out
    rc_nocache = q2.main(['--source', str(src), '--workdir', str(w), '--warm-base-cache'])
    assert rc_nocache == 1 and 'BASE_WARM FAIL WARM_CACHE_DIR_REQUIRED' in capsys.readouterr().out
    rc_blank = q2.main(['--source', str(src), '--workdir', str(w), '--warm-base-cache', '--base-cache-dir', '   '])
    assert rc_blank == 1 and 'BASE_WARM FAIL WARM_CACHE_DIR_REQUIRED' in capsys.readouterr().out
    with pytest.raises(SystemExit) as sysexc:
        q2.main(['--source', str(src), '--workdir', str(w)])
    assert sysexc.value.code == 2


def test_fast_unit_td162_state_transitions_exhaustive_td133(tmp_path, monkeypatch):
    import base64
    pass_raw = b'ALL 5 GATES PASSED\n'
    fail_raw = b'FAILED gates (1): unit_tests\n'
    nomk_raw = b'DONE\n'
    g_pass = q2._parse_gate_bytes(pass_raw)
    g_fail = q2._parse_gate_bytes(fail_raw)
    g_nomk = q2._parse_gate_bytes(nomk_raw)

    base_oid = 'a' * 40
    tree_oid = 'b' * 40
    monkeypatch.setattr(q2, '_base_cache_key_parts', lambda **kw: {
        'schema_version': 1, 'cache_kind': 'base_verify_all', 'base_oid': base_oid,
        'tool_shas': {}, 'lockfiles_sha256': {}, 'installed_packages_sha256': '0' * 64,
        'runtime_env': {}, 'kind_specific': {'base_tree_oid': tree_oid},
    })
    count = 0
    for caller, initial_cache, lock_state, base_verify, store_result in itertools.product(
        ('precheck', 'warm'),
        ('miss', 'hit', 'tampered'),
        ('free', 'active_completes_hit', 'active_timeout_busy', 'stale_terminated_holder'),
        ('pass', 'nonzero', 'missing_marker'),
        ('ok', 'write_warn'),
    ):
        count += 1
        cdir = tmp_path / f'c_{count}'
        wdir = tmp_path / f'w_{count}'
        cdir.mkdir()
        (wdir / 'baseclone').mkdir(parents=True)
        cache_entry = {'log_bytes': pass_raw, 'base_gate': g_pass, 'source_payload_sha256': '1' * 64}
        stores, acquires, releases, verifies = [], [], [], []
        lock_wait = 10

        monkeypatch.setattr(
            q2, 'try_load_base_cache',
            lambda *a, ic=initial_cache, ce=cache_entry, **kw: ce if ic == 'hit' else None,
        )

        def fake_acq(cd, ck, *, gate4_mode=None, wait_sec=0, ls=lock_state, ce=cache_entry):
            acquires.append(ls)
            if ls == 'active_completes_hit':
                return {'acquired': False, 'lock_fd': None, 'lock_path': cd / 'k.lock',
                        'outcome': 'WAITED_CACHE_HIT', 'cached': ce, 'waited_sec': min(wait_sec, 1.0)}
            if ls == 'active_timeout_busy':
                return {'acquired': False, 'lock_fd': None, 'lock_path': cd / 'k.lock',
                        'outcome': 'LOCK_BUSY', 'cached': None, 'waited_sec': float(wait_sec)}
            # free or stale_terminated_holder: zero wait!
            return {'acquired': True, 'lock_fd': 555, 'lock_path': cd / 'k.lock',
                    'outcome': 'ACQUIRED', 'cached': None, 'waited_sec': 0.0}

        def fake_rel(fd):
            if fd is not None:
                releases.append(fd)
            return fd is not None

        def fake_run_v(work, name, **kw):
            verifies.append(base_verify)
            blog = work / f'base_diff_verify_all-{name}.log'
            if base_verify == 'pass':
                blog.write_bytes(pass_raw)
                return 0, g_pass, blog
            if base_verify == 'nonzero':
                blog.write_bytes(fail_raw)
                return 1, g_fail, blog
            blog.write_bytes(nomk_raw)
            return 0, g_nomk, blog

        def fake_store(cd, ck, *, payload, sr=store_result):
            stores.append(sr)
            return ('2' * 64, None) if sr == 'ok' else (None, 'BASE_CACHE_WRITE_WARN:OSError')

        monkeypatch.setattr(q2, 'acquire_base_cache_lock', fake_acq)
        monkeypatch.setattr(q2, 'release_base_cache_lock', fake_rel)
        monkeypatch.setattr(q2, '_run_verify_clone', fake_run_v)
        monkeypatch.setattr(q2, 'store_base_cache', fake_store)

        expect_warm_fail = (
            caller == 'warm'
            and initial_cache != 'hit'
            and lock_state != 'active_completes_hit'
            and (lock_state == 'active_timeout_busy' or base_verify != 'pass' or store_result == 'write_warn')
        )
        if expect_warm_fail:
            with pytest.raises(q2.DraftError):
                q2._run_or_load_base_verify(
                    wdir, base_oid, tree_oid, {}, gate4_mode='sequential', groups_n=1,
                    eff_timeout=120, cache_dir=cdir, lock_wait_sec=lock_wait, caller=caller,
                )
        else:
            rc, _, info = q2._run_or_load_base_verify(
                wdir, base_oid, tree_oid, {}, gate4_mode='sequential', groups_n=1,
                eff_timeout=120, cache_dir=cdir, lock_wait_sec=lock_wait, caller=caller,
            )
            # Invariant 4: hit=True only when genuinely cached
            assert info['hit'] is (initial_cache == 'hit' or lock_state == 'active_completes_hit')
            # Invariant 5 (M2): actual wait <= lock_wait and stale holder never waits
            assert info['waited_sec'] <= lock_wait
            if lock_state == 'stale_terminated_holder':
                assert info['waited_sec'] == 0.0
            if caller == 'warm':
                assert rc == 0 and (info['hit'] or info['stored'])
        # Invariant 1: store_base_cache only called when acquired lock + pass verify
        if stores:
            assert base_verify == 'pass' and lock_state in ('free', 'stale_terminated_holder') and initial_cache != 'hit'
        # Invariant 3: acquired lock always released even on exception
        assert len(releases) == (1 if (initial_cache != 'hit' and lock_state in ('free', 'stale_terminated_holder')) else 0)
    assert count == 144


def test_fast_unit_td162_warm_isolated_outputs_and_no_precheck_markers(tmp_path, capsys):
    src, _, _ = _make_td162_git_source(tmp_path)
    cdir = tmp_path / 'iso_cache'
    w = tmp_path / 'iso_w'
    rc = q2.main(['--source', str(src), '--workdir', str(w), '--warm-base-cache',
                  '--base-cache-dir', str(cdir), '--gate4-mode', 'sequential', '--timeout', '120'])
    out = capsys.readouterr().out
    assert rc == 0
    assert 'BASE_WARM RESULT PASS' in out
    for forbidden in ('SIX_STEPS_PASS', 'DRAFT_PRECHECK RESULT', 'FAST_PRECHECK PASS'):
        assert forbidden not in out
    for fname in ('draft-state.json', 'draft-result.json', 'fast-result.json'):
        assert not (w / fname).exists()
    assert not (w / 'candclone').exists()
    res = json.loads((w / 'base-warm-result.json').read_bytes())
    assert res['schema_version'] == 1
    assert res['mode'] == 'BASE_WARM_ONLY_NOT_PRECHECK'
    assert res['replaces_full_precheck'] is False
    assert res['overall'] == 'BASE_WARM_PASS'
    assert res['BASE_RC'] == 0
    assert res['BASE_CACHE']['stored'] is True and res['BASE_CACHE']['lock_outcome'] == 'ACQUIRED'
    assert f'BASE_WARM_RESULT_JSON_SHA256={q2.sha_file(w / "base-warm-result.json")}' in out


def test_fast_unit_td162_waiter_reuses_newly_stored_cache_hit(tmp_path, monkeypatch):
    import base64
    cdir = tmp_path / 'wait_cache'
    src, _, _ = _make_td162_git_source(tmp_path)
    base_oid = subprocess.check_output(['git', '-C', str(src), 'rev-parse', 'HEAD'], text=True).strip()
    tree_oid = subprocess.check_output(['git', '-C', str(src), 'rev-parse', 'HEAD^{tree}'], text=True).strip()
    work = tmp_path / 'w_wait'
    (work / 'baseclone').mkdir(parents=True)
    for k in ('user.name', 'user.email'):
        subprocess.run(['git', '-C', str(src), 'config', k, 'Q2'], check=True)
    subprocess.run(['git', 'clone', '-q', '--no-local', str(src), str(work / 'baseclone')], check=True)
    env = q2._build_verify_all_env({}, work=work, clone_name='baseclone', gate4_mode='sequential')
    key = q2.compute_base_cache_key(base_oid=base_oid, base_tree_oid=tree_oid, baseclone=work / 'baseclone',
                                    gate4_mode='sequential', groups_n=1, effective_timeout=120, verify_env=env)
    holder = q2.acquire_base_cache_lock(cdir, key, wait_sec=0)
    assert holder['acquired'] is True
    raw = b'ALL 5 GATES PASSED\n'
    g = q2._parse_gate_bytes(raw)
    pl = {'base_oid': base_oid, 'base_tree_oid': tree_oid, 'gate4_mode': 'sequential', 'gate4_groups_n': 1,
          'base_rc': 0, 'base_gate': g, 'base_log_sha256': g['LOG_SHA256'],
          'base_log_b64': base64.b64encode(raw).decode('ascii')}

    entered_acquire = threading.Event()
    stored_done = threading.Event()
    orig_acq = q2.acquire_base_cache_lock

    def spy_acq(*a, **kw):
        entered_acquire.set()
        return orig_acq(*a, **kw)

    def _finish_soon():
        assert entered_acquire.wait(timeout=5)
        time.sleep(0.1)
        q2.store_base_cache(cdir, key, payload=pl)
        stored_done.set()
        time.sleep(0.5)
        q2.release_base_cache_lock(holder['lock_fd'])

    t = threading.Thread(target=_finish_soon)
    t.start()
    try:
        verify_calls = []
        with monkeypatch.context() as mp:
            mp.setattr(q2, 'acquire_base_cache_lock', spy_acq)
            mp.setattr(q2, '_run_verify_clone', lambda *a, **kw: (verify_calls.append(1), (0, g, None))[1])
            rc, gate, info = q2._run_or_load_base_verify(
                work, base_oid, tree_oid, env, gate4_mode='sequential', groups_n=1,
                eff_timeout=120, cache_dir=cdir, lock_wait_sec=10, caller='precheck',
            )
        assert stored_done.is_set()
        assert rc == 0 and info['hit'] is True and info['lock_outcome'] == 'WAITED_CACHE_HIT'
        assert verify_calls == []
        assert (work / 'base_diff_verify_all-baseclone.log').read_bytes() == raw
    finally:
        t.join(timeout=5)

    # Also test double-check cache hit under newly acquired lock (ACQUIRED_CACHE_HIT)
    w_dc = tmp_path / 'w_dc'
    (w_dc / 'baseclone').mkdir(parents=True)
    subprocess.run(['git', 'clone', '-q', '--no-local', str(src), str(w_dc / 'baseclone')], check=True)
    load_count = [0]
    orig_load = q2.try_load_base_cache
    monkeypatch.setattr(q2, 'try_load_base_cache', lambda *a, **kw: (
        load_count.__setitem__(0, load_count[0] + 1),
        None if load_count[0] == 1 else orig_load(*a, **kw),
    )[1])
    dc_calls = []
    monkeypatch.setattr(q2, '_run_verify_clone', lambda *a, **kw: (dc_calls.append(1), (0, g, None))[1])
    rc2, _, info2 = q2._run_or_load_base_verify(
        w_dc, base_oid, tree_oid, env, gate4_mode='sequential', groups_n=1,
        eff_timeout=120, cache_dir=cdir, lock_wait_sec=5, caller='precheck',
    )
    assert rc2 == 0 and info2['hit'] is True and info2['lock_outcome'] == 'ACQUIRED_CACHE_HIT' and dc_calls == []


def test_fast_unit_td162_warm_lock_busy_fails_closed(tmp_path, monkeypatch, capsys):
    src, _, _ = _make_td162_git_source(tmp_path)
    cdir = tmp_path / 'warm_busy_cache'
    w1 = tmp_path / 'w_probe'
    # Compute key via first warm, remove .json, hold OS lock for key A while checking key A fails & key B succeeds
    assert q2.main(['--source', str(src), '--workdir', str(w1), '--warm-base-cache',
                    '--base-cache-dir', str(cdir), '--gate4-mode', 'sequential', '--timeout', '120']) == 0
    key_a = json.loads((w1 / 'base-warm-result.json').read_bytes())['BASE_CACHE']['cache_key']
    (cdir / f'{key_a}.json').unlink()
    capsys.readouterr()

    lock_a = q2.acquire_base_cache_lock(cdir, key_a, wait_sec=0)
    assert lock_a['acquired'] is True
    try:
        w_dup = tmp_path / 'w_dup'
        rc = q2.main(['--source', str(src), '--workdir', str(w_dup), '--warm-base-cache',
                      '--base-cache-dir', str(cdir), '--gate4-mode', 'sequential', '--timeout', '120', '--lock-wait', '0'])
        assert rc == 1 and 'BASE_WARM FAIL BASE_CACHE_LOCKED' in capsys.readouterr().out
        # Different config key (timeout=121 -> key_b) is completely unblocked
        w_other = tmp_path / 'w_other'
        rc_b = q2.main(['--source', str(src), '--workdir', str(w_other), '--warm-base-cache',
                        '--base-cache-dir', str(cdir), '--gate4-mode', 'sequential', '--timeout', '121'])
        assert rc_b == 0
    finally:
        q2.release_base_cache_lock(lock_a['lock_fd'])


def test_fast_unit_td162_warm_fails_closed_on_nonzero_base(tmp_path, monkeypatch, capsys):
    src, _, _ = _make_td162_git_source(tmp_path)
    (src / 'scripts' / 'verify_all.py').write_bytes(
        b'import sys\nprint("FAILED scripts/tests/test_x.py::test_a - err")\n'
        b'print("FAILED gates (1): unit_tests")\nsys.exit(1)\n'
    )
    subprocess.run(['git', '-C', str(src), 'add', 'scripts/verify_all.py'], check=True)
    subprocess.run(['git', '-C', str(src), 'commit', '-qm', 'nz_warm'], check=True)
    cdir = tmp_path / 'nz_warm_cache'
    w = tmp_path / 'w_nz_warm'
    rc = q2.main(['--source', str(src), '--workdir', str(w), '--warm-base-cache', '--base-cache-dir', str(cdir)])
    out = capsys.readouterr().out
    assert rc == 1 and 'BASE_WARM FAIL BASE_WARM_VERIFY_FAILED' in out
    assert not list(cdir.glob('*.json')) and not (w / 'base-warm-result.json').exists()

    # Store failure during warm also fails closed
    src2, _, _ = _make_td162_git_source(tmp_path / 'ok_src')
    monkeypatch.setattr(q2, 'store_base_cache', lambda *a, **kw: (None, 'BASE_CACHE_WRITE_WARN:OSError'))
    w2 = tmp_path / 'w_store_fail'
    rc2 = q2.main(['--source', str(src2), '--workdir', str(w2), '--warm-base-cache', '--base-cache-dir', str(tmp_path / 'c2')])
    assert rc2 == 1 and 'BASE_WARM FAIL BASE_CACHE_WRITE_WARN:OSError' in capsys.readouterr().out


def test_fast_unit_td162_precheck_lock_busy_never_writes_cache(tmp_path, monkeypatch, capsys):
    src, patch, plan = _make_td162_git_source(tmp_path)
    cdir = tmp_path / 'busy_pre_cache'
    w = tmp_path / 'busy_pre_w'
    stores = []
    monkeypatch.setattr(q2, 'store_base_cache', lambda *a, **kw: (stores.append(a), ('s' * 64, None))[1])
    monkeypatch.setattr(q2, 'acquire_base_cache_lock', lambda *a, **kw: {
        'acquired': False, 'lock_fd': None, 'lock_path': cdir / 'x.lock',
        'outcome': 'LOCK_BUSY', 'cached': None, 'waited_sec': 2.5,
    })
    rc = q2.main(['--source', str(src), '--patch', str(patch), '--plan', str(plan), '--workdir', str(w),
                  '--base-cache-dir', str(cdir), '--gate4-mode', 'sequential', '--timeout', '120'])
    out = capsys.readouterr().out
    assert rc == 0 and stores == []
    assert 'BASE_CACHE_WARNING=BASE_CACHE_LOCK_BUSY waited_sec=2.5' in out
    doc = json.loads((w / 'draft-result.json').read_bytes())
    assert doc['overall'] == 'SIX_STEPS_PASS'
    assert doc['BASE_CACHE']['hit'] is False and doc['BASE_CACHE']['stored'] is False
    assert doc['BASE_CACHE']['lock_outcome'] == 'LOCK_BUSY'


def test_fast_unit_td162_warm_cache_key_matches_formal_precheck(tmp_path, monkeypatch, capsys):
    for _k in ('CI', 'GITHUB_ACTIONS'):
        monkeypatch.delenv(_k, raising=False)
    src, patch, plan = _make_td162_git_source(tmp_path)
    cdir = tmp_path / 'shared_cache'
    w_warm = tmp_path / 'w_warm'
    assert q2.main(['--source', str(src), '--workdir', str(w_warm), '--warm-base-cache',
                    '--base-cache-dir', str(cdir), '--gate4-mode', 'grouped', '--timeout', '120']) == 0
    warm_doc = json.loads((w_warm / 'base-warm-result.json').read_bytes())
    capsys.readouterr()

    # Warm second time with identical args hits without running verify_all
    verify_calls = []
    orig_rv = q2._run_verify_clone
    monkeypatch.setattr(q2, '_run_verify_clone', lambda *a, **kw: (verify_calls.append(a[1]), orig_rv(*a, **kw))[1])
    w_warm2 = tmp_path / 'w_warm2'
    assert q2.main(['--source', str(src), '--workdir', str(w_warm2), '--warm-base-cache',
                    '--base-cache-dir', str(cdir), '--gate4-mode', 'grouped', '--timeout', '120']) == 0
    assert verify_calls == []
    assert json.loads((w_warm2 / 'base-warm-result.json').read_bytes())['BASE_CACHE']['lock_outcome'] == 'CACHE_HIT_NO_LOCK'
    capsys.readouterr()

    # Formal 6-step precheck computes the exact same cache_key and skips baseclone
    w_pre = tmp_path / 'w_pre'
    assert q2.main(['--source', str(src), '--patch', str(patch), '--plan', str(plan), '--workdir', str(w_pre),
                    '--base-cache-dir', str(cdir), '--gate4-mode', 'grouped', '--timeout', '120']) == 0
    pre_doc = json.loads((w_pre / 'draft-result.json').read_bytes())
    assert pre_doc['overall'] == 'SIX_STEPS_PASS'
    assert verify_calls == ['candclone']
    assert pre_doc['BASE_CACHE']['hit'] is True
    assert pre_doc['BASE_CACHE']['cache_key'] == warm_doc['BASE_CACHE']['cache_key']

    # Unsafe --base-cache-dir inside --source is still rejected by validate_base_cache_dir
    rc_bad = q2.main(['--source', str(src), '--workdir', str(tmp_path / 'w_bad'), '--warm-base-cache',
                      '--base-cache-dir', str(src / 'bad_cache')])
    assert rc_bad == 1 and 'BASE_WARM FAIL BASE_CACHE_UNSAFE_PATH' in capsys.readouterr().out


def test_fast_unit_td162_stale_lock_never_blocks_precheck(tmp_path, capsys):
    src, patch, plan = _make_td162_git_source(tmp_path)
    cache_dir = tmp_path / 'stale_cache'
    lock_helper = (
        "import os, sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, %r)\n"
        "import draft_precheck as q2\n"
        "res = q2.acquire_base_cache_lock(%r, %r, wait_sec=0)\n"
        "assert res['acquired']\n"
        "print('LOCKED', flush=True)\n"
        "sys.stdin.read()\n"
    )
    # Determine exact cache_key via a clean warm run first, then delete the .json while leaving .lock
    warm_w = tmp_path / 'warm_once'
    assert q2.main(['--source', str(src), '--workdir', str(warm_w), '--warm-base-cache',
                    '--base-cache-dir', str(cache_dir), '--gate4-mode', 'sequential', '--timeout', '120']) == 0
    warm_doc = json.loads((warm_w / 'base-warm-result.json').read_bytes())
    cache_key = warm_doc['BASE_CACHE']['cache_key']
    (cache_dir / f'{cache_key}.json').unlink()
    capsys.readouterr()

    child = subprocess.Popen(
        [sys.executable, '-c', lock_helper % (str(Path(q2.__file__).parent), str(cache_dir), cache_key)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert child.stdout.readline().strip() == 'LOCKED'
        # While child holds OS lock, zero-wait probe MUST report LOCK_BUSY
        busy = q2.acquire_base_cache_lock(cache_dir, cache_key, wait_sec=0)
        assert busy['outcome'] == 'LOCK_BUSY'
        child.kill()
        child.wait(timeout=10)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)
        if child.stdin:
            child.stdin.close()

    # After holder crashes, .lock file still exists on disk, yet formal precheck does NOT wait at all
    assert (cache_dir / f'{cache_key}.lock').is_file()
    w_pre = tmp_path / 'pre_after_crash'
    t0 = time.monotonic()
    assert q2.main(['--source', str(src), '--patch', str(patch), '--plan', str(plan), '--workdir', str(w_pre),
                    '--base-cache-dir', str(cache_dir), '--gate4-mode', 'sequential', '--timeout', '120',
                    '--lock-wait', '120']) == 0
    elapsed = time.monotonic() - t0
    assert elapsed < 30.0
    doc = json.loads((w_pre / 'draft-result.json').read_bytes())
    assert doc['overall'] == 'SIX_STEPS_PASS'
    assert 0.0 <= doc['BASE_CACHE']['waited_sec'] < q2.BASE_CACHE_LOCK_POLL_SEC
    assert doc['BASE_CACHE']['stored'] is True
    assert q2.try_load_base_cache(cache_dir, cache_key, gate4_mode='sequential') is not None


def test_fast_unit_td162_miss_reason_and_lock_busy_waited_sec(tmp_path, monkeypatch, capsys):
    src, patch, plan = _make_td162_git_source(tmp_path)
    cache_dir = tmp_path / 'diag_cache'
    w1 = tmp_path / 'w_warm_diag'
    assert q2.main(['--source', str(src), '--workdir', str(w1), '--warm-base-cache',
                    '--base-cache-dir', str(cache_dir), '--gate4-mode', 'sequential', '--timeout', '120']) == 0
    out_w = capsys.readouterr().out
    assert 'BASE_WARM_MISS_REASON=CACHE_EMPTY' in out_w

    # Re-run precheck with different timeout -> same base_tree_oid, DIFF_COMPONENTS:kind_specific
    w2 = tmp_path / 'w_pre_diff'
    assert q2.main(['--source', str(src), '--patch', str(patch), '--plan', str(plan), '--workdir', str(w2),
                    '--base-cache-dir', str(cache_dir), '--gate4-mode', 'sequential', '--timeout', '121']) == 0
    out_p = capsys.readouterr().out
    assert 'BASE_CACHE_MISS_REASON=DIFF_COMPONENTS:kind_specific' in out_p

    # Tampered latest entry reports CORRUPT_OR_MODE_MISMATCH
    latest_json = sorted(cache_dir.glob('*.json'), key=lambda p: p.stat().st_mtime_ns)[-1]
    latest_json.write_bytes(b'{bad json')
    assert q2._diagnose_base_cache_miss(cache_dir, 'x' * 40, {}) == 'CORRUPT_OR_MODE_MISMATCH'
    # Removed directory -> CACHE_EMPTY
    assert q2._diagnose_base_cache_miss(tmp_path / 'missing_dir', 'x' * 40, {}) == 'CACHE_EMPTY'

    # Lock busy warning includes waited_sec=<X.X> (ensure cache MISS first)
    for jf in cache_dir.glob('*.json'):
        jf.unlink()
    monkeypatch.setattr(q2, 'acquire_base_cache_lock', lambda *a, **kw: {
        'acquired': False, 'lock_fd': None, 'lock_path': cache_dir / 'x.lock',
        'outcome': 'LOCK_BUSY', 'cached': None, 'waited_sec': 1.2,
    })
    w3 = tmp_path / 'w_pre_busy'
    assert q2.main(['--source', str(src), '--patch', str(patch), '--plan', str(plan), '--workdir', str(w3),
                    '--base-cache-dir', str(cache_dir), '--gate4-mode', 'sequential', '--timeout', '120']) == 0
    out_busy = capsys.readouterr().out
    assert 'BASE_CACHE_WARNING=BASE_CACHE_LOCK_BUSY waited_sec=1.2' in out_busy


def test_fast_unit_td162_neg1_to_neg5_base_tool_env_tamper_interrupted_must_miss(tmp_path, monkeypatch, capsys):
    for _k in ('CI', 'GITHUB_ACTIONS'):
        monkeypatch.delenv(_k, raising=False)
    src, patch, plan = _make_td162_git_source(tmp_path)
    cdir = tmp_path / 'neg_cache'
    w0 = tmp_path / 'w_neg_warm'
    assert q2.main(['--source', str(src), '--workdir', str(w0), '--warm-base-cache',
                    '--base-cache-dir', str(cdir), '--gate4-mode', 'sequential', '--timeout', '120']) == 0
    k0 = json.loads((w0 / 'base-warm-result.json').read_bytes())['BASE_CACHE']['cache_key']
    capsys.readouterr()

    verify_calls = []
    orig_rv = q2._run_verify_clone
    monkeypatch.setattr(q2, '_run_verify_clone', lambda *a, **kw: (verify_calls.append(a[1]), orig_rv(*a, **kw))[1])

    # Neg 2: Tool hash different -> MUST MISS
    orig_lf = q2._lf_sha_file
    with monkeypatch.context() as mp:
        mp.setattr(q2, '_lf_sha_file', lambda p: ('f' * 64) if Path(p).name == 'draft_precheck.py' else orig_lf(p))
        verify_calls.clear()
        w_n2 = tmp_path / 'w_n2'
        assert q2.main(['--source', str(src), '--patch', str(patch), '--plan', str(plan), '--workdir', str(w_n2),
                        '--base-cache-dir', str(cdir), '--gate4-mode', 'sequential', '--timeout', '120']) == 0
        assert verify_calls == ['baseclone', 'candclone']
        assert json.loads((w_n2 / 'draft-result.json').read_bytes())['BASE_CACHE']['hit'] is False
    capsys.readouterr()

    # Neg 3: Env different (grouped vs sequential) -> MUST MISS
    verify_calls.clear()
    w_n3 = tmp_path / 'w_n3'
    assert q2.main(['--source', str(src), '--patch', str(patch), '--plan', str(plan), '--workdir', str(w_n3),
                    '--base-cache-dir', str(cdir), '--gate4-mode', 'grouped', '--timeout', '120']) == 0
    assert verify_calls == ['baseclone', 'candclone']
    assert json.loads((w_n3 / 'draft-result.json').read_bytes())['BASE_CACHE']['hit'] is False
    capsys.readouterr()

    # Neg 4: Cache file tampered -> MUST MISS & atomically overwrite valid entry
    entry = cdir / f'{k0}.json'
    entry.write_bytes(b'{"tampered": true}')
    verify_calls.clear()
    w_n4 = tmp_path / 'w_n4'
    assert q2.main(['--source', str(src), '--patch', str(patch), '--plan', str(plan), '--workdir', str(w_n4),
                    '--base-cache-dir', str(cdir), '--gate4-mode', 'sequential', '--timeout', '120']) == 0
    assert verify_calls == ['baseclone', 'candclone']
    assert json.loads((w_n4 / 'draft-result.json').read_bytes())['BASE_CACHE']['hit'] is False
    assert q2.try_load_base_cache(cdir, k0, gate4_mode='sequential') is not None
    capsys.readouterr()

    # Neg 5: Interrupted warm-up orphan tmp-*.tmp + missing .json with .lock present -> MUST MISS
    entry.unlink()
    (cdir / 'tmp-aborted.tmp').write_bytes(b'partial')
    verify_calls.clear()
    w_n5 = tmp_path / 'w_n5'
    assert q2.main(['--source', str(src), '--patch', str(patch), '--plan', str(plan), '--workdir', str(w_n5),
                    '--base-cache-dir', str(cdir), '--gate4-mode', 'sequential', '--timeout', '120']) == 0
    assert verify_calls == ['baseclone', 'candclone']
    assert json.loads((w_n5 / 'draft-result.json').read_bytes())['BASE_CACHE']['hit'] is False
    capsys.readouterr()

    # Neg 1: Base different (new commit) -> MUST MISS
    (src / 'notes_base2.txt').write_bytes(b'base2\n')
    subprocess.run(['git', '-C', str(src), 'add', 'notes_base2.txt'], check=True)
    subprocess.run(['git', '-C', str(src), 'commit', '-qm', 'base2'], check=True)
    base2 = subprocess.check_output(['git', '-C', str(src), 'rev-parse', 'HEAD'], text=True).strip()
    pj2 = json.loads(plan.read_bytes())
    pj2['base_oid'] = base2
    plan2 = tmp_path / 'plan2.json'
    plan2.write_text(json.dumps(pj2, sort_keys=True) + '\n', encoding='utf-8', newline='\n')
    verify_calls.clear()
    w_n1 = tmp_path / 'w_n1'
    assert q2.main(['--source', str(src), '--patch', str(patch), '--plan', str(plan2), '--workdir', str(w_n1),
                    '--base-cache-dir', str(cdir), '--gate4-mode', 'sequential', '--timeout', '120']) == 0
    assert verify_calls == ['baseclone', 'candclone']
    d_n1 = json.loads((w_n1 / 'draft-result.json').read_bytes())
    assert d_n1['BASE_CACHE']['hit'] is False and d_n1['BASE_CACHE']['miss_reason'] == 'NO_MATCHING_BASE_TREE'


def test_bad_sha256_62_hex_detected_on_added_state_line():
    bad=('f'*62)
    diff=('+++ b/docs/TASKBOARD.md\n+USER_PROVIDED backup SHA256='+bad+'\n').encode()
    issue=q2.lint_added_sha_labels(diff)
    assert len(issue)==1 and issue[0]['actual_length']==62
    assert not q2.lint_added_sha_labels(('+++ b/docs/TASKBOARD.md\n+backup SHA256='+('b'*64)+'\n').encode())


def test_bad_oid_and_historical_rows_ignore():
    diff=('+++ b/docs/AUDIT-LOG.md\n+main='+('a'*39)+'\n'+
          '--- a/docs/TASKBOARD.md\n-old SHA256='+('f'*62)+'\n').encode()
    assert len(q2.lint_added_sha_labels(diff))==1


def test_sha256_and_oid_not_confused():
    data=('+++ b/docs/EXEC-LOG.md\n+bundle_SHA256='+('a'*64)+
          ' main='+('b'*40)+'\n').encode()
    assert q2.lint_added_sha_labels(data)==[]


def test_extract_failed_ids_deterministically():
    log=b'FAILED scripts/tests/test_x.py::test_one - AssertionError\nFAILED scripts/tests/test_x.py::test_one - AssertionError\n'
    assert q2.fail_ids(log)==['scripts/tests/test_x.py::test_one']


def test_validate_plan_scope_and_head():
    base='a'*40
    p={'task_id':'B115-Q2-R1','base_oid':base,'allowed_paths':['docs/TASKBOARD.md',*q2.GENERATED],
       'required_paths':['docs/TASKBOARD.md',*q2.GENERATED]}
    assert q2.validate_plan(p,base)==set(p['allowed_paths'])
    p['allowed_paths'].append('../README.md')
    with pytest.raises(q2.DraftError,match='PLAN_PATHS_UNSAFE'):
        q2.validate_plan(p,base)


def test_stage_order_integrity_rejects_gap(tmp_path):
    # Stage ordinal comparison must not accept a replayed or skipped stage.
    done=[{'stage':'generate'},{'stage':'base_diff_verify_all'}]
    assert [e['stage'] for e in done]!=list(q2.STAGES[:len(done)])


def test_atomic_json_exact_sha_and_no_stale_temp(tmp_path):
    target=tmp_path/'r.json'
    q2.atomic_json(target,{'x':1})
    assert target.read_bytes()==b'{\n  "x": 1\n}\n'
    assert len(q2.sha_file(target))==64
    (tmp_path/'r.writing').write_bytes(b'stale')
    with pytest.raises(q2.DraftError,match='STATE_TEMP_EXISTS'):
        q2.atomic_json(target,{'x':2})


def test_resume_fingerprint_changes_with_tool_and_env(tmp_path,monkeypatch):
    source=tmp_path/'repo';source.mkdir();subprocess.run(['git','init','-q',str(source)],check=True)
    subprocess.run(['git','-C',str(source),'config','user.name','Q2'],check=True)
    subprocess.run(['git','-C',str(source),'config','user.email','q2@example.test'],check=True)
    (source/'x').write_bytes(b'\n')
    subprocess.run(['git','-C',str(source),'add','.'],check=True)
    subprocess.run(['git','-C',str(source),'commit','-qm','base'],check=True)
    patch=tmp_path/'x.patch';patch.write_bytes(b'patch')
    plan=tmp_path/'plan.json';plan.write_bytes(b'{}')
    before=q2.fingerprint(source,patch,plan,Path(q2.__file__).parent,tmp_path/'one')
    after=q2.fingerprint(source,patch,plan,Path(q2.__file__).parent,tmp_path/'longer-dir')
    assert before['CACHE_KEY_SHA256']!=after['CACHE_KEY_SHA256']
    assert before['ENV_SHA256']!=after['ENV_SHA256']
    patch.write_bytes(b'other-patch')
    changed=q2.fingerprint(source,patch,plan,Path(q2.__file__).parent,tmp_path/'one')
    assert before['AUTHOR_SHA256']!=changed['AUTHOR_SHA256']


def _build_simulated_source(tmp_path):
    source=tmp_path/'source';source.mkdir()
    subprocess.run(['git','init','-q',str(source)],check=True)
    for k,v in (('user.name','Q2'),('user.email','q2@example.test')):
        subprocess.run(['git','-C',str(source),'config',k,v],check=True)
    for rel,body in {
        'docs/TASKBOARD.md':'# task\nprevious\n',
        'docs/fingerprints/exec-latest.json':'{}\n',
        'docs/governance/execution-record.json':'{}\n',
        'scripts/fingerprint.py':'import pathlib,sys\npathlib.Path("docs/fingerprints/exec-latest.json").write_bytes(b"{\\\"ok\\\":1}\\n")\n',
        'scripts/execution_record.py':'import pathlib,sys\n'
            'pathlib.Path("docs/governance/execution-record.json").write_bytes(b"{\\\"ok\\\":1}\\n") if sys.argv[1]=="write" else None\n',
        'scripts/check_consistency.py':'import sys\n'
            'def _c20_column_failures(root): return [],["CHECK20_COLUMN_SCAN NON_PINNED=0 PINNED=1"]\n',
        'scripts/verify_all.py':'import os\n'
            'if os.environ.get("HHAI_GATE_DURATIONS_PREFIX"):\n'
            '    print("GATE4_GROUPS mode=SEQUENTIAL reason=SYNTHETIC_FIXTURE")\n'
            'print("ALL 5 GATES PASSED")\n',
        'scripts/generate_rule_traceability.py':'print("TRACEABILITY PASS")\n',
    }.items():
        f=source/rel;f.parent.mkdir(parents=True,exist_ok=True);f.write_bytes(body.encode('utf8'))
    subprocess.run(['git','-C',str(source),'add','.'],check=True)
    subprocess.run(['git','-C',str(source),'commit','-qm','base'],check=True)
    (source/'docs/TASKBOARD.md').write_bytes(b'# task\nprevious\nnew line\n')
    patch=tmp_path/'author.patch'
    patch.write_bytes(subprocess.check_output(['git','-C',str(source),'diff','--binary','--','docs/TASKBOARD.md']))
    subprocess.run(['git','-C',str(source),'checkout','--','docs/TASKBOARD.md'],check=True)
    base=subprocess.check_output(['git','-C',str(source),'rev-parse','HEAD'],text=True).strip()
    allowed=['docs/TASKBOARD.md',*q2.GENERATED]
    plan=tmp_path/'plan.json'
    plan.write_text(json.dumps({'task_id':'B115-Q2-SIM','base_oid':base,
                                'allowed_paths':allowed,'required_paths':allowed},sort_keys=True)+'\n')
    return source,patch,plan


# --- TD-151: Base verify_all cache (T-1..T-7), grouped Gate 4, and dynamic timeout ---

def test_td151_validate_base_cache_dir_safety_and_boundaries(tmp_path, monkeypatch):
    source = tmp_path / 'src'
    work = tmp_path / 'wrk'
    pack = tmp_path / 'pack'
    (source / '.git').mkdir(parents=True)
    work.mkdir()
    pack.mkdir()
    (pack / 'authors.json').write_bytes(b'{}')
    reg_file = tmp_path / 'not_a_dir.txt'
    reg_file.write_bytes(b'x')

    for bad in (None, 123, '', '   ', reg_file, tmp_path / 'outside' / '.git' / 'c',
                source, source / 'sub', source.parent, work, work / 'sub', pack, pack / 'c'):
        with pytest.raises(q2.DraftError, match='BASE_CACHE_UNSAFE_PATH'):
            q2.validate_base_cache_dir(bad, source=source, work=work, extra_forbidden=(pack,))
    if os.name == 'nt':
        for bad_case in (Path(str(source).upper()), Path(str(work).lower())):
            with pytest.raises(q2.DraftError, match='BASE_CACHE_UNSAFE_PATH'):
                q2.validate_base_cache_dir(bad_case, source=source, work=work, extra_forbidden=(pack,))

    good = tmp_path / 'safe_cache'
    assert q2.validate_base_cache_dir(good, source=source, work=work, extra_forbidden=(pack,)) == good.resolve()
    good.mkdir()
    assert q2.validate_base_cache_dir(good, source=source, work=work, extra_forbidden=(pack,)) == good.resolve()

    monkeypatch.setattr(Path, 'is_symlink', lambda self: self.name == 'sym_cache')
    with pytest.raises(q2.DraftError, match='BASE_CACHE_UNSAFE_PATH'):
        q2.validate_base_cache_dir(tmp_path / 'sym_cache', source=source, work=work)

    monkeypatch.setattr(os.path, 'commonpath', lambda paths: (_ for _ in ()).throw(ValueError('diff drives')))
    assert q2.validate_base_cache_dir(tmp_path / 'other_drive', source=source, work=work) == (tmp_path / 'other_drive').resolve()


def test_td151_resolve_gate4_mode_ci_and_cpu_boundaries(monkeypatch):
    monkeypatch.delenv('CI', raising=False)
    monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    monkeypatch.setattr(os, 'cpu_count', lambda: 4)
    assert q2.resolve_gate4_mode(None) == ('grouped', 2)
    assert q2.resolve_gate4_mode(None, env={}, cpu_count=2) == ('sequential', 1)
    assert q2.resolve_gate4_mode('grouped', env={}, cpu_count=2) == ('grouped', 1)
    assert q2.resolve_gate4_mode('sequential', env={}, cpu_count=8) == ('sequential', 1)
    assert q2.resolve_gate4_mode(None, env={}, cpu_count=8) == ('grouped', 4)

    monkeypatch.setenv('CI', 'true')
    assert q2.resolve_gate4_mode(None) == ('sequential', 1)
    with pytest.raises(q2.DraftError, match='GATE4_MODE_FORBIDDEN_IN_CI'):
        q2.resolve_gate4_mode('grouped')
    assert q2.resolve_gate4_mode('sequential', env={'GITHUB_ACTIONS': 'true'}) == ('sequential', 1)
    with pytest.raises(q2.DraftError, match='GATE4_MODE_FORBIDDEN_IN_CI'):
        q2.resolve_gate4_mode('grouped', env={'GITHUB_ACTIONS': 'true'})


def test_td151_resolve_effective_timeout_t2_t4_and_boundaries(tmp_path):
    src = tmp_path / 'repo'
    (src / 'scripts').mkdir(parents=True)
    for bad in (True, False, '60', 0, -1, 14401):
        with pytest.raises(q2.DraftError, match='INVALID_TIMEOUT'):
            q2.resolve_effective_timeout(bad, source=src, gate4_mode='grouped', groups_n=2)
    assert q2.resolve_effective_timeout(1, source=src, gate4_mode='sequential', groups_n=1) == (1, 'CLI_EXPLICIT')
    assert q2.resolve_effective_timeout(14400, source=src, gate4_mode='grouped', groups_n=2) == (14400, 'CLI_EXPLICIT')
    assert q2.resolve_effective_timeout(None, source=src, gate4_mode='grouped', groups_n=2, fast=True) == (1800, 'AUTO_FALLBACK')
    assert q2.resolve_effective_timeout(None, source=src, gate4_mode='grouped', groups_n=2) == (3600, 'AUTO_FALLBACK')

    tpath = src / 'scripts' / 'gate4_timings.json'
    tpath.write_bytes(json.dumps({
        'schema_version': 1,
        'files': {'scripts/tests/test_a.py': 10.0, 'scripts/tests/test_b.py': 10.0},
    }).encode('utf-8'))
    assert q2.resolve_effective_timeout(None, source=src, gate4_mode='grouped', groups_n=2) == (3600, 'AUTO_TIMINGS')
    assert q2.resolve_effective_timeout(None, source=src, gate4_mode='sequential', groups_n=1) == (1800, 'AUTO_TIMINGS')

    tpath.write_bytes(json.dumps({
        'schema_version': 1,
        'files': {
            'scripts/tests/test_batch_sim.py': 1500.0,
            'scripts/tests/test_a.py': 200.0,
            'scripts/tests/test_b.py': 200.0,
        },
    }).encode('utf-8'))
    assert q2.resolve_effective_timeout(None, source=src, gate4_mode='grouped', groups_n=2) == (5000, 'AUTO_TIMINGS')
    assert q2.resolve_effective_timeout(None, source=src, gate4_mode='sequential', groups_n=1) == (5500, 'AUTO_TIMINGS')

    tpath.write_bytes(json.dumps({
        'schema_version': 1,
        'files': {'scripts/tests/test_a.py': 5000.0},
    }).encode('utf-8'))
    assert q2.resolve_effective_timeout(None, source=src, gate4_mode='grouped', groups_n=2) == (7200, 'AUTO_TIMINGS')


def test_td151_build_verify_all_env_scrubs_w2_and_isolates_prefix(tmp_path):
    work = tmp_path / 'w'
    base_env = {
        'PATH': 'x',
        'HHAI_BATCH_SIM_ROOT': 'w2_sim',
        'HHAI_GATE_DURATIONS_PREFIX': 'w2_dur',
        'PYTEST_ADDOPTS': '-v -p scripts.gate_durations -pscripts.gate_durations -p=scripts.gate_durations --tb=short -p scripts.gate_durations_other',
    }
    g_env = q2._build_verify_all_env(base_env, work=work, clone_name='candclone', gate4_mode='grouped')
    assert 'HHAI_BATCH_SIM_ROOT' not in g_env
    assert g_env['HHAI_GATE_DURATIONS_PREFIX'] == str(work / 'base_diff_verify_all-candclone.gate4')
    assert g_env['PYTEST_ADDOPTS'] == '-v --tb=short -p scripts.gate_durations_other'

    s_env = q2._build_verify_all_env({'PYTEST_ADDOPTS': '-p scripts.gate_durations', 'HHAI_GATE_DURATIONS_PREFIX': 'x'},
                                     work=work, clone_name='baseclone', gate4_mode='sequential')
    assert 'PYTEST_ADDOPTS' not in s_env
    assert 'HHAI_GATE_DURATIONS_PREFIX' not in s_env


def _run_cmd_with_node(node_result):
    def _fake_cmd(args, cwd, *, timeout=240, log=None, env=None):
        if list(args) == ['node', '--version']:
            return node_result
        proc = subprocess.run(args, cwd=cwd, capture_output=True, env=env, timeout=timeout)
        return proc.returncode, proc.stdout
    return _fake_cmd


def test_td151_compute_base_cache_key_t1_and_t6_sensitivity(tmp_path, monkeypatch):
    src, _, _ = _build_simulated_source(tmp_path)
    (src / 'uv.lock').write_bytes(b'version = 1\n')
    (src / '.nvmrc').write_bytes(b'24.21.0\n')
    subprocess.run(['git', '-C', str(src), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(src), 'commit', '-qm', 'lockfiles'], check=True)
    base_oid = subprocess.check_output(['git', '-C', str(src), 'rev-parse', 'HEAD'], text=True).strip()
    tree_oid = subprocess.check_output(['git', '-C', str(src), 'rev-parse', 'HEAD^{tree}'], text=True).strip()

    fake_cmd = _run_cmd_with_node((0, b'v24.21.0\n'))

    monkeypatch.setattr(q2, 'cmd', fake_cmd)
    env1 = q2._build_verify_all_env({'TEMP': 'C:/t'}, work=tmp_path / 'w1', clone_name='baseclone', gate4_mode='grouped')
    env2 = q2._build_verify_all_env({'TEMP': 'C:/t'}, work=tmp_path / 'w2', clone_name='baseclone', gate4_mode='grouped')
    k1 = q2.compute_base_cache_key(base_oid=base_oid, base_tree_oid=tree_oid, baseclone=src,
                                   gate4_mode='grouped', groups_n=2, effective_timeout=3600, verify_env=env1)
    assert len(k1) == 64
    assert q2.compute_base_cache_key(base_oid=base_oid, base_tree_oid=tree_oid, baseclone=src,
                                     gate4_mode='grouped', groups_n=2, effective_timeout=3600, verify_env=env2) == k1

    # T-1: changing an unrelated script on disk without changing tree_oid does not change key;
    # changing running draft_precheck.py / bounded_process.py LF bytes DOES change key.
    (src / 'scripts' / 'other.py').write_bytes(b'x = 1\n')
    assert q2.compute_base_cache_key(base_oid=base_oid, base_tree_oid=tree_oid, baseclone=src,
                                     gate4_mode='grouped', groups_n=2, effective_timeout=3600, verify_env=env1) == k1
    (src / 'scripts' / 'other.py').unlink()

    orig_lf = q2._lf_sha_file
    monkeypatch.setattr(q2, '_lf_sha_file', lambda p: '0' * 64 if Path(p).name == 'bounded_process.py' else orig_lf(p))
    assert q2.compute_base_cache_key(base_oid=base_oid, base_tree_oid=tree_oid, baseclone=src,
                                     gate4_mode='grouped', groups_n=2, effective_timeout=3600, verify_env=env1) != k1
    monkeypatch.setattr(q2, '_lf_sha_file', orig_lf)

    # T-6: sensitivity across node presence, env vars, git config, and dimensions.
    assert q2.compute_base_cache_key(base_oid=base_oid, base_tree_oid=tree_oid, baseclone=src,
                                     gate4_mode='sequential', groups_n=1, effective_timeout=3600, verify_env=env1) != k1
    assert q2.compute_base_cache_key(base_oid=base_oid, base_tree_oid=tree_oid, baseclone=src,
                                     gate4_mode='grouped', groups_n=2, effective_timeout=3601, verify_env=env1) != k1
    env_ci = dict(env1, CI='true')
    assert q2.compute_base_cache_key(base_oid=base_oid, base_tree_oid=tree_oid, baseclone=src,
                                     gate4_mode='grouped', groups_n=2, effective_timeout=3600, verify_env=env_ci) != k1
    env_notemp = {k: v for k, v in env1.items() if k != 'TEMP'}
    assert q2.compute_base_cache_key(base_oid=base_oid, base_tree_oid=tree_oid, baseclone=src,
                                     gate4_mode='grouped', groups_n=2, effective_timeout=3600, verify_env=env_notemp) != k1

    monkeypatch.setattr(q2, 'cmd', _run_cmd_with_node((1, b'')))
    assert q2.compute_base_cache_key(base_oid=base_oid, base_tree_oid=tree_oid, baseclone=src,
                                     gate4_mode='grouped', groups_n=2, effective_timeout=3600, verify_env=env1) != k1
    monkeypatch.setattr(q2, 'cmd', fake_cmd)

    subprocess.run(['git', '-C', str(src), 'config', 'core.autocrlf', 'false'], check=True)
    k_false = q2.compute_base_cache_key(base_oid=base_oid, base_tree_oid=tree_oid, baseclone=src,
                                        gate4_mode='grouped', groups_n=2, effective_timeout=3600, verify_env=env1)
    subprocess.run(['git', '-C', str(src), 'config', 'core.autocrlf', 'true'], check=True)
    k_true = q2.compute_base_cache_key(base_oid=base_oid, base_tree_oid=tree_oid, baseclone=src,
                                       gate4_mode='grouped', groups_n=2, effective_timeout=3600, verify_env=env1)
    assert k_false != k_true


def test_td151_try_load_and_store_base_cache_integrity_and_t7_eviction(tmp_path, monkeypatch):
    import base64
    cdir = tmp_path / 'nested' / 'cache'
    key = 'a' * 64
    log_raw = b'GATE4_GROUPS_RESULT status=PASS collected=1 counted=1\nALL 5 GATES PASSED\n'
    gate = q2._parse_gate_bytes(log_raw)
    payload = {
        'base_oid': 'b' * 40, 'base_tree_oid': 'c' * 40,
        'gate4_mode': 'grouped', 'gate4_groups_n': 2,
        'base_rc': 0, 'base_gate': gate,
        'base_log_sha256': gate['LOG_SHA256'],
        'base_log_b64': base64.b64encode(log_raw).decode('ascii'),
    }

    writes, flushes, fsyncs, replaces = [], [], [], []
    orig_fdopen = os.fdopen
    orig_fsync = os.fsync
    orig_replace = os.replace

    class _SpyFile:
        def __init__(self, f):
            self._f = f
        def write(self, b):
            writes.append(len(b))
            return self._f.write(b)
        def flush(self):
            flushes.append(1)
            return self._f.flush()
        def fileno(self):
            return self._f.fileno()
        def __enter__(self):
            self._f.__enter__()
            return self
        def __exit__(self, *a):
            return self._f.__exit__(*a)

    monkeypatch.setattr(os, 'fdopen', lambda fd, mode, *a, **kw: _SpyFile(orig_fdopen(fd, mode, *a, **kw)))
    monkeypatch.setattr(os, 'fsync', lambda fd: (fsyncs.append(fd), orig_fsync(fd))[1])
    monkeypatch.setattr(os, 'replace', lambda s, d: (replaces.append((s, d)), orig_replace(s, d))[1])

    src_sha, warn = q2.store_base_cache(cdir, key, payload=payload)
    assert src_sha and warn is None and writes and flushes and fsyncs and replaces
    loaded = q2.try_load_base_cache(cdir, key, gate4_mode='grouped')
    assert loaded is not None and loaded['log_bytes'] == log_raw and loaded['source_payload_sha256'] == src_sha

    # Corruption and mismatch matrix
    assert q2.try_load_base_cache(cdir, 'f' * 64, gate4_mode='grouped') is None
    assert q2.try_load_base_cache(cdir, key, gate4_mode='sequential') is None
    entry = cdir / f'{key}.json'
    orig_bytes = entry.read_bytes()

    entry.write_bytes(b'{bad json')
    assert q2.try_load_base_cache(cdir, key, gate4_mode='grouped') is None

    doc = json.loads(orig_bytes.decode('utf-8'))
    for mut in (
        lambda d: d.__setitem__('schema_version', 2),
        lambda d: d.__setitem__('cache_kind', 'other'),
        lambda d: d.__setitem__('cache_key', 'd' * 64),
        lambda d: d.__setitem__('source_payload_sha256', '0' * 64),
        lambda d: d['payload'].__setitem__('base_rc', 1),
        lambda d: d['payload'].__setitem__('base_log_sha256', '0' * 64),
        lambda d: d['payload']['base_gate'].__setitem__('EXIT_REASON', 'NONZERO'),
        lambda d: d['payload'].__setitem__('base_log_b64', '!!!not-b64!!!'),
    ):
        copy_doc = json.loads(orig_bytes.decode('utf-8'))
        mut(copy_doc)
        if copy_doc.get('source_payload_sha256') == doc['source_payload_sha256'] and mut is not None:
            pass
        entry.write_bytes(json.dumps(copy_doc).encode('utf-8'))
        assert q2.try_load_base_cache(cdir, key, gate4_mode='grouped') is None

    # Re-signed tampered payload where base_log_b64 lacks GROUPED_MARKER or PASS marker
    bad_log = b'ALL 5 GATES PASSED\n'
    bad_gate = q2._parse_gate_bytes(bad_log)
    bad_payload = dict(payload, base_gate=bad_gate, base_log_sha256=bad_gate['LOG_SHA256'],
                       base_log_b64=base64.b64encode(bad_log).decode('ascii'))
    q2.store_base_cache(cdir, key, payload=bad_payload)
    assert q2.try_load_base_cache(cdir, key, gate4_mode='grouped') is None
    assert q2.try_load_base_cache(cdir, key, gate4_mode='sequential') is None

    # Exact size boundaries (32 MiB envelope & 16 MiB log)
    exact_log = b'ALL 5 GATES PASSED\n' + b'x' * (q2.MAX_BASE_CACHE_LOG_BYTES - 19)
    eg = q2._parse_gate_bytes(exact_log)
    ep = dict(payload, gate4_mode='sequential', base_gate=eg, base_log_sha256=eg['LOG_SHA256'],
              base_log_b64=base64.b64encode(exact_log).decode('ascii'))
    assert q2.store_base_cache(cdir, key, payload=ep)[1] is None
    assert q2.try_load_base_cache(cdir, key, gate4_mode='sequential')['log_bytes'] == exact_log

    over_log = exact_log + b'x'
    og = q2._parse_gate_bytes(over_log)
    op = dict(ep, base_gate=og, base_log_sha256=og['LOG_SHA256'],
              base_log_b64=base64.b64encode(over_log).decode('ascii'))
    q2.store_base_cache(cdir, key, payload=op)
    assert q2.try_load_base_cache(cdir, key, gate4_mode='sequential') is None

    # Exact 33554432-byte store succeeds; 33554433-byte store returns BASE_CACHE_OVERSIZED
    probe_raw = (json.dumps({'schema_version': 1, 'cache_kind': 'base_verify_all', 'cache_key': key,
                             'source_payload_sha256': '0' * 64, 'created_at_utc': '2026-11-29T00:00:00Z',
                             'payload': {'pad': ''}}, sort_keys=True, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    pad_len = q2.MAX_BASE_CACHE_BYTES - len(probe_raw)
    assert q2.store_base_cache(cdir, key, payload={'pad': 'a' * pad_len})[1] is None
    assert q2.store_base_cache(cdir, key, payload={'pad': 'a' * (pad_len + 1)}) == (None, 'BASE_CACHE_OVERSIZED')

    oversized_key = 'e' * 64
    (cdir / f'{oversized_key}.json').write_bytes(b'{' + b' ' * (q2.MAX_BASE_CACHE_BYTES - 1) + b'}')
    assert q2.try_load_base_cache(cdir, oversized_key, gate4_mode='sequential') is None
    (cdir / f'{oversized_key}.json').unlink()

    # Eviction (> 32 entries) and non-cache file preservation
    ev_dir = tmp_path / 'evict'
    ev_dir.mkdir()
    (ev_dir / 'notes.txt').write_bytes(b'keep me\n')
    for idx in range(q2.MAX_BASE_CACHE_ENTRIES):
        ek = f'{idx:064x}'
        fp = ev_dir / f'{ek}.json'
        fp.write_bytes(b'{}')
        os.utime(fp, ns=((1000 + idx) * 10**9, (1000 + idx) * 10**9))
    s_new, w_new = q2.store_base_cache(ev_dir, key, payload=payload)
    assert s_new and w_new is None
    hex_files = sorted(p.name for p in ev_dir.iterdir() if q2.BASE_CACHE_ENTRY_RX.fullmatch(p.name))
    assert len(hex_files) == q2.MAX_BASE_CACHE_ENTRIES
    assert f'{0:064x}.json' not in hex_files and f'{key}.json' in hex_files
    assert (ev_dir / 'notes.txt').is_file()

    # T-7: write/evict failures never raise and emit warnings
    monkeypatch.setattr(os, 'replace', lambda s, d: (_ for _ in ()).throw(OSError('disk full')))
    assert q2.store_base_cache(ev_dir, key, payload=payload) == (None, 'BASE_CACHE_WRITE_WARN:OSError')
    assert not list(ev_dir.glob('tmp-*.tmp'))
    monkeypatch.setattr(os, 'replace', orig_replace)

    monkeypatch.setattr(Path, 'unlink', lambda self, missing_ok=False: (_ for _ in ()).throw(OSError('perm')))
    s_ev, w_ev = q2.store_base_cache(ev_dir, 'b' * 64, payload=payload)
    assert s_ev and w_ev == 'BASE_CACHE_EVICT_WARN:OSError'


def test_td151_boundary_literals_and_mutant_killers(tmp_path, monkeypatch):
    import base64
    import locale
    # Kill L50/L52 constant deltas, L231 _lf_sha_file, L315 node rc==0, L321 locale(False),
    # L374 size<=33554432 + symlink + STMT_CALL_DELETE, L378 validate=True, L433 follow_symlinks=False,
    # L268/L1045 fast=True ignoring gate4_timings.json.
    src, patch, plan = _build_simulated_source(tmp_path)
    (src / 'scripts' / 'gate4_timings.json').write_bytes(
        json.dumps({'schema_version': 1, 'files': {'scripts/tests/test_a.py': 100.0}}).encode('utf-8')
    )
    subprocess.run(['git', '-C', str(src), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(src), 'commit', '-qm', 'timings'], check=True)
    base = subprocess.check_output(['git', '-C', str(src), 'rev-parse', 'HEAD'], text=True).strip()
    pj = json.loads(plan.read_bytes())
    pj['base_oid'] = base
    plan.write_bytes((json.dumps(pj, sort_keys=True) + '\n').encode('utf-8'))

    lf_f = tmp_path / 'crlf.txt'
    lf_f.write_bytes(b'a\r\nb\r\n')
    assert q2._lf_sha_file(lf_f) == hashlib.sha256(b'a\nb\n').hexdigest()

    assert q2.MAX_BASE_CACHE_BYTES == 33554432
    assert q2.MAX_BASE_CACHE_ENTRIES == 32

    # execute_fast must stay at 1800 despite gate4_timings.json existing
    fw = tmp_path / 'fast_w'
    assert q2.main(['--source', str(src), '--patch', str(patch), '--plan', str(plan), '--workdir', str(fw), '--fast']) == 0
    assert json.loads((fw / 'fast-result.json').read_bytes())['EFFECTIVE_TIMEOUT_SEC'] == 1800

    # node --version differing at rc==0 + locale.getpreferredencoding(False)
    seen_locale_args = []
    orig_pref = locale.getpreferredencoding
    with monkeypatch.context() as mp:
        mp.setattr(locale, 'getpreferredencoding', lambda do_setlocale=True: (seen_locale_args.append(do_setlocale), orig_pref(do_setlocale))[1])
        mp.setattr(q2, 'cmd', _run_cmd_with_node((0, b'v24.21.0\n')))
        tree = subprocess.check_output(['git', '-C', str(src), 'rev-parse', 'HEAD^{tree}'], text=True).strip()
        k24 = q2.compute_base_cache_key(base_oid=base, base_tree_oid=tree, baseclone=src, gate4_mode='sequential', groups_n=1, effective_timeout=1800, verify_env={})
        assert seen_locale_args and all(a is False for a in seen_locale_args)
        mp.setattr(q2, 'cmd', _run_cmd_with_node((0, b'v26.13.0\n')))
        k26 = q2.compute_base_cache_key(base_oid=base, base_tree_oid=tree, baseclone=src, gate4_mode='sequential', groups_n=1, effective_timeout=1800, verify_env={})
        assert k24 != k26

    # try_load_base_cache: exact 33554432-byte JSON loads, 33554433-byte fails, symlink fails, b64 validate=True fails
    cdir = tmp_path / 'c_lim'
    log_raw = b'ALL 5 GATES PASSED\n'
    eg = q2._parse_gate_bytes(log_raw)
    pl = {'base_oid': base, 'base_tree_oid': tree, 'gate4_mode': 'sequential', 'gate4_groups_n': 1,
          'base_rc': 0, 'base_gate': eg, 'base_log_sha256': eg['LOG_SHA256'],
          'base_log_b64': base64.b64encode(log_raw).decode('ascii')}
    q2.store_base_cache(cdir, 'a' * 64, payload=pl)
    cfile = cdir / ('a' * 64 + '.json')
    raw_c = cfile.read_bytes()
    cfile.write_bytes(raw_c + b' ' * (33554432 - len(raw_c)))
    assert q2.try_load_base_cache(cdir, 'a' * 64, gate4_mode='sequential') is not None
    cfile.write_bytes(raw_c + b' ' * (33554433 - len(raw_c)))
    assert q2.try_load_base_cache(cdir, 'a' * 64, gate4_mode='sequential') is None
    cfile.write_bytes(raw_c)

    b64_dirty = dict(pl, base_log_b64=pl['base_log_b64'][:4] + '!' + pl['base_log_b64'][4:])
    q2.store_base_cache(cdir, 'b' * 64, payload=b64_dirty)
    assert q2.try_load_base_cache(cdir, 'b' * 64, gate4_mode='sequential') is None

    orig_is_file = Path.is_file
    monkeypatch.setattr(Path, 'is_file', lambda self, follow_symlinks=True: False if (self.parent == cdir and not follow_symlinks) else orig_is_file(self))
    assert q2.try_load_base_cache(cdir, 'a' * 64, gate4_mode='sequential') is None
    # Also kill follow_symlinks=False on store_base_cache eviction
    ev2 = tmp_path / 'ev_sym'
    ev2.mkdir()
    for idx in range(32):
        (ev2 / f'{idx:064x}.json').write_bytes(b'{}')
    sym_name = f'{999:064x}.json'
    (ev2 / sym_name).write_bytes(b'{}')
    os.utime(ev2 / sym_name, ns=(1_000_000_000, 1_000_000_000))
    monkeypatch.setattr(Path, 'is_file', lambda self, follow_symlinks=True: False if (self.name == sym_name and not follow_symlinks) else orig_is_file(self))
    q2.store_base_cache(ev2, 'c' * 64, payload=pl)
    assert (ev2 / sym_name).exists()
    monkeypatch.setattr(Path, 'is_file', orig_is_file)


def test_td151_classify_base_candidate_grouped_marker_t5():
    g_pass = {'FAILED_GATES': [], 'FAIL_IDS': [], 'EXIT_REASON': 'ALL_5_PASS', 'GROUPED_MARKER': True}
    g_nomk = {'FAILED_GATES': [], 'FAIL_IDS': [], 'EXIT_REASON': 'ALL_5_PASS', 'GROUPED_MARKER': False}
    assert q2.classify_base_candidate(0, 0, g_pass, g_pass, gate4_mode='grouped') == 'VERIFY_ALL_PASS'
    assert q2.classify_base_candidate(0, 0, g_nomk, g_nomk, gate4_mode='sequential') == 'VERIFY_ALL_PASS'
    for bg, cg in ((g_nomk, g_pass), (g_pass, g_nomk)):
        with pytest.raises(q2.DraftError, match='VERIFY_GATE4_GROUPED_MARKER_MISSING'):
            q2.classify_base_candidate(0, 0, bg, cg, gate4_mode='grouped')


def test_td151_execute_cache_hit_miss_no_cache_and_resume(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv('CI', raising=False)
    monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    case_dir = tmp_path / 'inputs'
    case_dir.mkdir()
    source, patch, plan = _build_simulated_source(case_dir)
    cache_dir = tmp_path / 'base_cache'
    work1 = tmp_path / 'work1'
    args1 = ['--source', str(source), '--patch', str(patch), '--plan', str(plan), '--workdir', str(work1),
             '--base-cache-dir', str(cache_dir), '--gate4-mode', 'grouped', '--timeout', '120']
    assert q2.main(args1) == 0
    out1 = capsys.readouterr().out
    assert 'EFFECTIVE_TIMEOUT_SEC=120' in out1
    assert 'TIMEOUT_SOURCE=CLI_EXPLICIT' in out1
    assert 'GATE4_MODE=grouped' in out1
    assert 'BASE_CACHE=enabled:true hit:false stored:true' in out1
    res1 = json.loads((work1 / 'draft-result.json').read_bytes())
    assert res1['BASE_CACHE']['stored'] is True and res1['BASE_CACHE']['hit'] is False
    base_log_bytes = (work1 / 'base_diff_verify_all-baseclone.log').read_bytes()

    # Second run in different workdir with different patch hits cache and skips verify_all on baseclone
    (source / 'docs/TASKBOARD.md').write_bytes(b'# task\nprevious\nsecond candidate line\n')
    patch2 = case_dir / 'author2.patch'
    patch2.write_bytes(subprocess.check_output(['git', '-C', str(source), 'diff', '--binary', '--', 'docs/TASKBOARD.md']))
    subprocess.run(['git', '-C', str(source), 'checkout', '--', 'docs/TASKBOARD.md'], check=True)
    work2 = tmp_path / 'work2'
    verify_calls = []
    orig_run_verify = q2._run_verify_clone

    def spy_run_verify(work, name, *, eff_timeout, env, gate4_mode):
        verify_calls.append(name)
        return orig_run_verify(work, name, eff_timeout=eff_timeout, env=env, gate4_mode=gate4_mode)

    monkeypatch.setattr(q2, '_run_verify_clone', spy_run_verify)
    args2 = ['--source', str(source), '--patch', str(patch2), '--plan', str(plan), '--workdir', str(work2),
             '--base-cache-dir', str(cache_dir), '--gate4-mode', 'grouped', '--timeout', '120']
    assert q2.main(args2) == 0
    out2 = capsys.readouterr().out
    assert verify_calls == ['candclone']
    assert 'BASE_CACHE=enabled:true hit:true stored:false' in out2
    assert (work2 / 'base_diff_verify_all-baseclone.log').read_bytes() == base_log_bytes

    # --resume succeeds on cached work2, and rejects drifted --gate4-mode
    assert q2.main([*args2, '--resume']) == 0
    capsys.readouterr()
    assert q2.main(['--source', str(source), '--patch', str(patch2), '--plan', str(plan), '--workdir', str(work2),
                    '--base-cache-dir', str(cache_dir), '--gate4-mode', 'sequential', '--timeout', '120', '--resume']) == 1
    assert 'RESUME_GATE4_MODE_DRIFT' in capsys.readouterr().out

    # --no-cache disables cache dir creation & lookup
    no_cache_dir = tmp_path / 'unused_cache'
    work3 = tmp_path / 'work3'
    assert q2.main(['--source', str(source), '--patch', str(patch2), '--plan', str(plan), '--workdir', str(work3),
                    '--base-cache-dir', str(no_cache_dir), '--no-cache', '--gate4-mode', 'sequential']) == 0
    out3 = capsys.readouterr().out
    assert 'BASE_CACHE=enabled:false hit:false stored:false' in out3
    assert not no_cache_dir.exists()

    # T-7 warning non-fatal in execute stdout
    monkeypatch.setattr(q2, 'store_base_cache', lambda *a, **kw: (None, 'BASE_CACHE_WRITE_WARN:OSError'))
    work4 = tmp_path / 'work4'
    assert q2.main(['--source', str(source), '--patch', str(patch2), '--plan', str(plan), '--workdir', str(work4),
                    '--base-cache-dir', str(tmp_path / 'empty_cache'), '--gate4-mode', 'sequential']) == 0
    assert 'BASE_CACHE_WARNING=BASE_CACHE_WRITE_WARN:OSError' in capsys.readouterr().out

    # --fast forwards explicit timeout
    work_fast = tmp_path / 'work_fast'
    assert q2.main(['--fast', '--source', str(source), '--patch', str(patch2), '--plan', str(plan),
                    '--workdir', str(work_fast), '--timeout', '95']) == 0
    fdoc = json.loads((work_fast / 'fast-result.json').read_bytes())
    assert fdoc['EFFECTIVE_TIMEOUT_SEC'] == 95 and fdoc['TIMEOUT_SOURCE'] == 'CLI_EXPLICIT'


def test_td151_nonzero_base_never_cached_and_grouped_record_checked(tmp_path, monkeypatch, capsys):
    case_dir = tmp_path / 'nz'
    case_dir.mkdir()
    source, patch, plan = _build_simulated_source(case_dir)
    (source / 'scripts' / 'verify_all.py').write_bytes(
        b'import sys\nprint("FAILED scripts/tests/test_x.py::test_a - err")\n'
        b'print("FAILED gates (1): unit_tests")\nsys.exit(1)\n'
    )
    subprocess.run(['git', '-C', str(source), 'add', 'scripts/verify_all.py'], check=True)
    subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'nz'], check=True)
    p = json.loads(plan.read_bytes())
    p['base_oid'] = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    plan.write_bytes(json.dumps(p, sort_keys=True).encode('utf-8'))

    nz_cache = tmp_path / 'nz_cache'
    work_nz = tmp_path / 'work_nz'
    assert q2.main(['--source', str(source), '--patch', str(patch), '--plan', str(plan),
                    '--workdir', str(work_nz), '--base-cache-dir', str(nz_cache)]) == 0
    assert not list(nz_cache.glob('*.json'))
    assert json.loads((work_nz / 'draft-result.json').read_bytes())['overall'] == 'BASE_EQUIVALENT_NONZERO'

    # Grouped .gate4-groups.json record check (valid PASS vs FAIL/corrupt)
    w_rec = tmp_path / 'w_rec'
    (w_rec / 'baseclone').mkdir(parents=True)
    monkeypatch.setattr(q2, 'cmd', lambda args, cwd, **kw: (0, b'ALL 5 GATES PASSED\n'))
    (w_rec / 'base_diff_verify_all-baseclone.log').write_bytes(b'GATE4_GROUPS_RESULT status=PASS\nALL 5 GATES PASSED\n')
    rec = w_rec / 'base_diff_verify_all-baseclone.gate4.gate4-groups.json'
    rec.write_bytes(json.dumps({'schema_version': 1, 'status': 'PASS'}).encode('utf-8'))
    assert q2._run_verify_clone(w_rec, 'baseclone', eff_timeout=60, env={}, gate4_mode='grouped')[0] == 0
    rec.write_bytes(json.dumps({'schema_version': 1, 'status': 'FAIL'}).encode('utf-8'))
    with pytest.raises(q2.DraftError, match='VERIFY_GATE4_GROUPED_MARKER_MISSING'):
        q2._run_verify_clone(w_rec, 'baseclone', eff_timeout=60, env={}, gate4_mode='grouped')
    rec.write_bytes(b'{bad')
    with pytest.raises(q2.DraftError, match='VERIFY_GATE4_GROUPED_MARKER_MISSING'):
        q2._run_verify_clone(w_rec, 'baseclone', eff_timeout=60, env={}, gate4_mode='grouped')


def test_td151_atomic_json_flushes_and_fsyncs(tmp_path, monkeypatch):
    real_open = builtins.open
    events = []

    class _SpyFile:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, *a):
            return self._inner.__exit__(*a)

        def write(self, data):
            return self._inner.write(data)

        def flush(self):
            events.append('flush')
            return self._inner.flush()

        def fileno(self):
            return self._inner.fileno()

    def spy_open(file, mode='r', *a, **kw):
        f = real_open(file, mode, *a, **kw)
        return _SpyFile(f) if mode == 'xb' else f

    real_fsync = os.fsync

    def spy_fsync(fd):
        events.append('fsync')
        return real_fsync(fd)

    monkeypatch.setattr(q2, 'open', spy_open, raising=False)
    monkeypatch.setattr(q2.os, 'fsync', spy_fsync)
    target = tmp_path / 'a.json'
    q2.atomic_json(target, {'k': 1})
    assert events == ['flush', 'fsync']
    assert json.loads(target.read_bytes()) == {'k': 1}


def test_td151_classify_base_candidate_guards():
    g_pass = {'FAILED_GATES': [], 'FAIL_IDS': [], 'EXIT_REASON': 'ALL_5_PASS'}
    g_no_reason = {'FAILED_GATES': [], 'FAIL_IDS': []}
    same_nz = {'FAILED_GATES': ['unit_tests'], 'FAIL_IDS': ['scripts/tests/test_a.py::test_x']}

    with pytest.raises(q2.DraftError, match='VERIFY_EXIT_DIFFERENT'):
        q2.classify_base_candidate(0, 1, g_pass, g_pass)
    for code in (124, 125, 127):
        with pytest.raises(q2.DraftError, match='VERIFY_TIMEOUT_OR_LAUNCH_FAILED'):
            q2.classify_base_candidate(code, code, same_nz, same_nz)
    for code in (126, 128):
        assert q2.classify_base_candidate(code, code, same_nz, same_nz) == 'BASE_EQUIVALENT_NONZERO'

    with pytest.raises(q2.DraftError, match='VERIFY_FAILED_GATES_DIFFERENT'):
        q2.classify_base_candidate(
            1, 1,
            {'FAILED_GATES': ['unit_tests'], 'FAIL_IDS': []},
            {'FAILED_GATES': ['webapp_tests'], 'FAIL_IDS': []},
        )
    for bg, cg in ((g_no_reason, g_pass), (g_pass, g_no_reason)):
        with pytest.raises(q2.DraftError, match='VERIFY_PASS_MARKER_MISSING'):
            q2.classify_base_candidate(0, 0, bg, cg)

    g_fg = {'FAILED_GATES': ['unit_tests'], 'FAIL_IDS': [], 'EXIT_REASON': 'ALL_5_PASS'}
    g_fid = {'FAILED_GATES': [], 'FAIL_IDS': ['a.py::t'], 'EXIT_REASON': 'ALL_5_PASS'}
    for bg, cg in ((g_fg, g_fg), (g_pass, g_fid), (g_fid, g_pass)):
        with pytest.raises(q2.DraftError, match='VERIFY_ZERO_WITH_FAILURE_DATA'):
            q2.classify_base_candidate(0, 0, bg, cg)


def test_td151_prepare_clones_workdir_guard(tmp_path, monkeypatch):
    class _StopAfterGuard(RuntimeError):
        pass

    dummy = tmp_path / 'dummy'
    nonempty = tmp_path / 'nonempty'
    nonempty.mkdir()
    (nonempty / 'old.txt').write_bytes(b'x')
    with pytest.raises(q2.DraftError, match='WORKDIR_NOT_EMPTY'):
        q2._prepare_clones(
            dummy, dummy, dummy, nonempty, None, None,
            base='a' * 40, pj={}, allowed=set(), synthetic=False, clone_names=('candclone',),
        )

    regfile = tmp_path / 'regfile'
    regfile.write_bytes(b'x')
    with pytest.raises(q2.DraftError, match='WORKDIR_NOT_EMPTY'):
        q2._prepare_clones(
            dummy, dummy, dummy, regfile, None, None,
            base='a' * 40, pj={}, allowed=set(), synthetic=False, clone_names=('candclone',),
        )

    empty_dir = tmp_path / 'empty_dir'
    empty_dir.mkdir()
    monkeypatch.setattr(q2, 'cmd', lambda *a, **kw: (_ for _ in ()).throw(_StopAfterGuard()))
    with pytest.raises(_StopAfterGuard):
        q2._prepare_clones(
            dummy, dummy, dummy, empty_dir, None, None,
            base='a' * 40, pj={}, allowed=set(), synthetic=False, clone_names=('candclone',),
        )


def test_td151_execute_fast_guards_and_outputs(tmp_path, monkeypatch, capsys):
    with pytest.raises(q2.DraftError, match='FAST_RESUME_NOT_ALLOWED'):
        q2.execute_fast(SimpleNamespace(resume=True))

    base = 'b' * 40
    hashes = {
        'BASE_OID': base,
        'AUTHOR_SHA256': 'a' * 64,
        'PLAN_SHA256': 'p' * 64,
        'TOOL_SHA256': 't' * 64,
        'ENV_SHA256': 'e' * 64,
        'CACHE_KEY_SHA256': 'k' * 64,
    }
    monkeypatch.setattr(q2, 'resolve_gate4_mode', lambda raw: ('sequential', 1))
    monkeypatch.setattr(q2, 'resolve_effective_timeout', lambda raw, **kw: (120, 'CLI_EXPLICIT'))
    monkeypatch.setattr(q2, '_prepare_clones', lambda *a, **kw: kw['clone_names'])
    monkeypatch.setattr(q2, 'verify_stage', lambda cand, stage, work, timeout=None: (
        {'STATUS': 'PASS', 'GENERATED_SHA256': {'docs/GEN.md': 'c' * 64}}
        if stage == 'generate' else {'STATUS': 'PASS'}
    ))
    monkeypatch.setattr(q2, 'git', lambda repo, *args: base if args == ('rev-parse', 'HEAD') else '')
    monkeypatch.setattr(q2, 'candidate_digest', lambda work: 'd' * 64)
    monkeypatch.setattr(q2, '_collect_s1_registry_summary', lambda cand: None)
    monkeypatch.setattr(q2, '_collect_cap_count_summary', lambda cand: None)
    monkeypatch.setattr(q2, '_collect_todo_ledger_review', lambda cand: ({'open_total': 1}, ['TODO_LEDGER_FAST_LINE=OK']))

    for idx, (syn, fstat, expected_fv) in enumerate((
        (True, 'SYNTHETIC_MINI_REPO_ONLY', 'SYNTHETIC'),
        (False, 'NOT_APPLICABLE_NO_FOCUSED', 'NOT_APPLICABLE'),
        (False, 'PASS', 'REAL'),
    )):
        wdir = tmp_path / f'fast_{idx}'
        wdir.mkdir()
        monkeypatch.setattr(q2, '_validate_inputs', lambda ns, wd=wdir, s=syn: (
            tmp_path / 'src', tmp_path / 'p.patch', tmp_path / 'plan.json', wd,
            None, None, s, base, {'required_paths': [], 'allowed_paths': []}, set(), hashes,
        ))
        monkeypatch.setattr(q2, 'fast_validate_stage', lambda *a, st=fstat, **kw: {'STATUS': st})
        rc = q2.execute_fast(SimpleNamespace(resume=False, gate4_mode=None, timeout=120))
        out = capsys.readouterr().out
        assert rc == 0
        assert 'TODO_LEDGER_FAST_LINE=OK' in out
        doc = json.loads((wdir / 'fast-result.json').read_bytes())
        assert doc['GENERATED_SHA256'] == {'docs/GEN.md': 'c' * 64}
        assert doc['FAST_VALIDATE'] == expected_fv


def test_td151_execute_resume_journal_and_outputs(tmp_path, monkeypatch, capsys):
    base = 'e' * 40
    hashes = {
        'BASE_OID': base,
        'AUTHOR_SHA256': 'a' * 64,
        'PLAN_SHA256': 'p' * 64,
        'TOOL_SHA256': 't' * 64,
        'ENV_SHA256': 'e' * 64,
        'CACHE_KEY_SHA256': 'k' * 64,
    }
    monkeypatch.setattr(q2, 'resolve_gate4_mode', lambda raw: ('sequential', 1))
    monkeypatch.setattr(q2, 'resolve_effective_timeout', lambda raw, **kw: (120, 'CLI_EXPLICIT'))

    # 1) Missing .fast must not dispatch execute_fast; missing journal fails RESUME_STATE_MISSING
    monkeypatch.setattr(q2, 'execute_fast', lambda ns: (_ for _ in ()).throw(AssertionError('must not call execute_fast')))
    w_miss = tmp_path / 'w_miss'
    w_miss.mkdir()
    monkeypatch.setattr(q2, '_validate_inputs', lambda ns: (
        tmp_path / 'src', tmp_path / 'p.patch', tmp_path / 'plan.json', w_miss,
        None, None, False, base, {'required_paths': [], 'allowed_paths': []}, set(), hashes,
    ))
    with pytest.raises(q2.DraftError, match='RESUME_STATE_MISSING'):
        q2.execute(SimpleNamespace(resume=True, gate4_mode=None, timeout=None, no_cache=True, base_cache_dir=None))

    # 2) Present journal but missing candclone/.git fails RESUME_CLONE_MISSING
    w_clone = tmp_path / 'w_clone'
    w_clone.mkdir()
    (w_clone / 'draft-state.json').write_bytes(json.dumps({
        'schema_version': 1,
        'HASHES': hashes,
        'GATE4_MODE': 'sequential',
        'completed': [],
    }).encode('utf-8'))
    monkeypatch.setattr(q2, '_validate_inputs', lambda ns: (
        tmp_path / 'src', tmp_path / 'p.patch', tmp_path / 'plan.json', w_clone,
        None, None, False, base, {'required_paths': [], 'allowed_paths': []}, set(), hashes,
    ))
    with pytest.raises(q2.DraftError, match='RESUME_CLONE_MISSING'):
        q2.execute(SimpleNamespace(resume=True, gate4_mode=None, timeout=None, no_cache=True, base_cache_dir=None))

    # 3) Initial atomic_json(journal, state) persists schema_version=1 before STAGES loop
    class _AbortStage1(RuntimeError):
        pass

    w_init = tmp_path / 'w_init'
    w_init.mkdir()
    monkeypatch.setattr(q2, '_validate_inputs', lambda ns: (
        tmp_path / 'src', tmp_path / 'p.patch', tmp_path / 'plan.json', w_init,
        None, None, True, base, {'required_paths': [], 'allowed_paths': []}, set(), hashes,
    ))
    monkeypatch.setattr(q2, '_prepare_clones', lambda *a, **kw: kw['clone_names'])
    monkeypatch.setattr(q2, 'candidate_digest', lambda work: 'd' * 64)
    monkeypatch.setattr(q2, 'git', lambda repo, *args: (
        '1' * 40 if args == ('rev-parse', 'HEAD^{tree}') else (base if args == ('rev-parse', 'HEAD') else '')
    ))
    monkeypatch.setattr(q2, 'verify_stage', lambda *a, **kw: (_ for _ in ()).throw(_AbortStage1()))
    with pytest.raises(_AbortStage1):
        q2.execute(SimpleNamespace(fast=False, resume=False, gate4_mode=None, timeout=120, no_cache=True, base_cache_dir=None))
    jdoc = json.loads((w_init / 'draft-state.json').read_bytes())
    assert jdoc['schema_version'] == 1 and jdoc['completed'] == []

    # 4) Full execute updates GENERATED_SHA256 and prints TODO_LEDGER_REVIEW lines
    w_full = tmp_path / 'w_full'
    w_full.mkdir()
    monkeypatch.setattr(q2, '_validate_inputs', lambda ns: (
        tmp_path / 'src', tmp_path / 'p.patch', tmp_path / 'plan.json', w_full,
        None, None, True, base, {'required_paths': [], 'allowed_paths': []}, set(), hashes,
    ))
    monkeypatch.setattr(q2, 'verify_stage', lambda cand, stage, work, timeout=None: (
        {'STATUS': 'PASS', 'GENERATED_SHA256': {'docs/GEN2.md': 'f' * 64}}
        if stage == 'generate' else {'STATUS': 'PASS'}
    ))
    monkeypatch.setattr(q2, '_run_base_diff_verify_all', lambda *a, **kw: (
        {'STATUS': 'VERIFY_ALL_PASS'}, {'enabled': False, 'hit': False, 'stored': False}
    ))
    monkeypatch.setattr(q2, '_collect_s1_registry_summary', lambda cand: None)
    monkeypatch.setattr(q2, '_collect_cap_count_summary', lambda cand: None)
    monkeypatch.setattr(q2, '_collect_todo_ledger_review', lambda cand: ({'open_total': 2}, ['TODO_LEDGER_EXEC_LINE=OK']))
    rc = q2.execute(SimpleNamespace(fast=False, resume=False, gate4_mode=None, timeout=120, no_cache=True, base_cache_dir=None))
    out = capsys.readouterr().out
    assert rc == 0
    assert 'TODO_LEDGER_EXEC_LINE=OK' in out
    rdoc = json.loads((w_full / 'draft-result.json').read_bytes())
    assert rdoc['schema_version'] == 1
    assert rdoc['GENERATED_SHA256'] == {'docs/GEN2.md': 'f' * 64}


def test_td151_r2_grouped_record_strict_b2(tmp_path, monkeypatch):
    def _setup(sub, stdout):
        w = tmp_path / sub
        (w / 'baseclone').mkdir(parents=True)
        monkeypatch.setattr(q2, 'cmd', lambda args, cwd, **kw: (0, b''))
        (w / 'base_diff_verify_all-baseclone.log').write_bytes(stdout)
        return w

    w_miss = _setup('w_miss', b'GATE4_GROUPS_RESULT status=PASS collected=1\nALL 5 GATES PASSED\n')
    with pytest.raises(q2.DraftError, match='VERIFY_GATE4_GROUPED_MARKER_MISSING'):
        q2._run_verify_clone(w_miss, 'baseclone', eff_timeout=60, env={}, gate4_mode='grouped')

    w_seq_fb = _setup('w_seq_fb', b'GATE4_GROUPS mode=SEQUENTIAL reason=GROUP_COUNT_BELOW_2 groups=1\nALL 5 GATES PASSED\n')
    rc, gate, _ = q2._run_verify_clone(w_seq_fb, 'baseclone', eff_timeout=60, env={}, gate4_mode='grouped')
    assert rc == 0 and gate['GROUPED_MARKER'] is True

    w_nz = tmp_path / 'w_nz'
    (w_nz / 'baseclone').mkdir(parents=True)
    monkeypatch.setattr(q2, 'cmd', lambda args, cwd, **kw: (1, b''))
    (w_nz / 'base_diff_verify_all-baseclone.log').write_bytes(b'FAILED gates (1): unit_tests\n')
    rc_nz, _, _ = q2._run_verify_clone(w_nz, 'baseclone', eff_timeout=60, env={}, gate4_mode='grouped')
    assert rc_nz == 1

    w_seq = _setup('w_seq', b'ALL 5 GATES PASSED\n')
    rc_s, _, _ = q2._run_verify_clone(w_seq, 'baseclone', eff_timeout=60, env={}, gate4_mode='sequential')
    assert rc_s == 0


def test_td151_r2_fast_ignores_existing_gate4_timings_b1(tmp_path):
    src = tmp_path / 'repo'
    (src / 'scripts').mkdir(parents=True)
    (src / 'scripts' / 'gate4_timings.json').write_bytes(json.dumps({
        'schema_version': 1, 'files': {'scripts/tests/test_a.py': 5000.0},
    }).encode('utf-8'))
    assert q2.resolve_effective_timeout(None, source=src, gate4_mode='grouped', groups_n=2, fast=True) == (1800, 'AUTO_FALLBACK')
    assert q2.resolve_effective_timeout(None, source=src, gate4_mode='sequential', groups_n=1, fast=True) == (1800, 'AUTO_FALLBACK')


def test_td151_r2_execute_fast_requests_fast_timeout_b1(tmp_path, monkeypatch):
    seen = {}

    class _Stop(Exception):
        pass

    def spy(raw, **kw):
        seen.update(kw)
        raise _Stop()

    monkeypatch.setattr(q2, '_validate_inputs', lambda ns: (
        tmp_path, None, None, tmp_path / 'w', None, None, True, 'b' * 40, {}, set(), {},
    ))
    monkeypatch.setattr(q2, 'resolve_gate4_mode', lambda raw: ('sequential', 1))
    monkeypatch.setattr(q2, 'resolve_effective_timeout', spy)
    with pytest.raises(_Stop):
        q2.execute_fast(SimpleNamespace(resume=False, gate4_mode=None, timeout=None))
    assert seen.get('fast') is True


def test_full_five_steps_end_to_end_and_cached_resume(tmp_path):
    source,patch,plan=_build_simulated_source(tmp_path)
    work=tmp_path/'work'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==0
    result=json.loads((work/'draft-result.json').read_bytes())
    assert [x['stage'] for x in result['completed']]==list(q2.STAGES)
    assert result['overall']=='SIX_STEPS_PASS'
    assert result['STAGE6']=='SYNTHETIC'
    assert len(result['HASHES']['AUTHOR_SHA256'])==64
    assert q2.main([*args,'--resume'])==0
    # A cached log is a signed input to a resumed run. Tampering can never be reused.
    (work/'check20-check20.log').write_bytes(b'injected\n')
    assert q2.main([*args,'--resume'])==1


def test_resumed_run_rejects_changed_patch_or_environment(tmp_path, capsys):
    source,patch,plan=_build_simulated_source(tmp_path)
    work=tmp_path/'work'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==0
    patch.write_bytes(patch.read_bytes()+b'\n')
    assert q2.main([*args,'--resume'])==1
    assert 'RESUME_FINGERPRINT_CHANGED_NEW_WORKDIR_REQUIRED' in capsys.readouterr().out


def test_unsafe_patch_sha_lint_fails_before_any_generation(tmp_path,capsys):
    source,patch,plan=_build_simulated_source(tmp_path)
    (source/'docs/TASKBOARD.md').write_bytes(b'# task\nprevious\nbackup_SHA256='+b'a'*62+b'\n')
    patch.write_bytes(subprocess.check_output(['git','-C',str(source),'diff','--binary','--','docs/TASKBOARD.md']))
    subprocess.run(['git','-C',str(source),'checkout','--','docs/TASKBOARD.md'],check=True)
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(tmp_path/'w')]
    assert q2.main(args)==1
    assert 'SHA_FORMAT_LINT_FAILED' in capsys.readouterr().out
    assert not (tmp_path/'w'/'draft-state.json').exists()


def test_base_equivalence_is_not_verify_pass_and_new_failure_is_blocking():
    base={'FAILED_GATES':['unit_tests'],'FAIL_IDS':['tests/test_a.py::test_bad']}
    same={'FAILED_GATES':['unit_tests'],'FAIL_IDS':['tests/test_a.py::test_bad']}
    assert q2.classify_base_candidate(1,1,base,same)=='BASE_EQUIVALENT_NONZERO'
    assert q2.classify_base_candidate(0,0,{'FAILED_GATES':[],'FAIL_IDS':[], 'EXIT_REASON':'ALL_5_PASS'},
                                      {'FAILED_GATES':[],'FAIL_IDS':[], 'EXIT_REASON':'ALL_5_PASS'})=='VERIFY_ALL_PASS'
    with pytest.raises(q2.DraftError,match='VERIFY_NEW_FAILURE_IDS'):
        q2.classify_base_candidate(1,1,base,{'FAILED_GATES':['unit_tests'],'FAIL_IDS':same['FAIL_IDS']+['tests/test_extra.py::test_regression']})
    with pytest.raises(q2.DraftError,match='VERIFY_FAILED_GATES_DIFFERENT'):
        q2.classify_base_candidate(1,1,base,{'FAILED_GATES':['check_consistency'],'FAIL_IDS':base['FAIL_IDS']})
    with pytest.raises(q2.DraftError,match='VERIFY_EXIT_DIFFERENT'):
        q2.classify_base_candidate(1,0,base,base)
    with pytest.raises(q2.DraftError,match='VERIFY_NONZERO_WITHOUT_FAIL_IDS'):
        q2.classify_base_candidate(1,1,{'FAILED_GATES':['unit_tests'],'FAIL_IDS':[]}, {'FAILED_GATES':['unit_tests'],'FAIL_IDS':[]})


def test_resume_rejects_skipped_stage_even_if_journal_has_key(tmp_path,capsys):
    source,patch,plan=_build_simulated_source(tmp_path)
    work=tmp_path/'work'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==0
    journal=work/'draft-state.json'
    state=json.loads(journal.read_bytes())
    state['completed'][1]['stage']='traceability'
    journal.write_bytes((json.dumps(state)+'\n').encode())
    assert q2.main([*args,'--resume'])==1
    assert 'RESUME_STATE_ORDER' in capsys.readouterr().out


def test_base_and_candidate_names_have_equal_length_for_long_paths():
    text=Path(q2.__file__).read_text(encoding='utf8')
    assert "('baseclone','candclone')" in text
    assert len('baseclone')==len('candclone')


# 2026-10-17 E27 B1-B4 / N1 focused negative controls.
def test_b1_gate_summary_is_not_pytest_failure_id(tmp_path):
    log=tmp_path/'g.log'
    log.write_text('FAILED gates (1): unit_tests\n')
    parsed=q2.parse_gate(log)
    assert parsed['FAIL_IDS']==[]
    with pytest.raises(q2.DraftError,match='VERIFY_NONZERO_WITHOUT_FAIL_IDS'):
        q2.classify_base_candidate(1,1,parsed,parsed)


def test_b1_identical_non_pytest_gate_failures_are_blocking(tmp_path):
    log=tmp_path/'g.log'
    log.write_text('FAILED gates (1): validate_skills\n')
    parsed=q2.parse_gate(log)
    with pytest.raises(q2.DraftError,match='VERIFY_NON_PYTEST_GATE_FAILED'):
        q2.classify_base_candidate(1,1,parsed,parsed)


def test_b1_pytest_node_parses_without_gate_summary(tmp_path):
    log=tmp_path/'g.log'
    log.write_text('FAILED scripts/tests/test_x.py::test_one - AssertionError\nFAILED gates (1): unit_tests\n')
    parsed=q2.parse_gate(log)
    assert parsed['FAIL_IDS']==['scripts/tests/test_x.py::test_one']
    assert q2.classify_base_candidate(1,1,parsed,parsed)=='BASE_EQUIVALENT_NONZERO'


@pytest.mark.parametrize('code', [124,125,127])
def test_b2_equal_timeout_or_launch_failure_is_blocking(code):
    same={'FAILED_GATES':['unit_tests'],'FAIL_IDS':['tests/test_a.py::test_x']}
    with pytest.raises(q2.DraftError,match='VERIFY_TIMEOUT_OR_LAUNCH_FAILED'):
        q2.classify_base_candidate(code,code,same,same)


def test_b2_only_candidate_timed_out_is_exit_mismatch():
    same={'FAILED_GATES':['unit_tests'],'FAIL_IDS':['tests/test_a.py::test_x']}
    with pytest.raises(q2.DraftError,match='VERIFY_EXIT_DIFFERENT'):
        q2.classify_base_candidate(1,124,same,same)


@pytest.mark.parametrize('text,length', [
    ('SHA-256 `'+('a'*62)+'`',62),
    ('SHA-256：`'+('b'*62)+'`',62),
    ('sha256 '+('c'*62),62),
    ('main：'+('d'*39),39),
    ('SHA256=0b2d7e03…',9),
])
def test_b3_new_state_sha_labels_reject_bad_lengths(text,length):
    diff=('+++ b/docs/AUDIT-LOG.md\n+'+text+'\n').encode('utf-8')
    issues=q2.lint_added_sha_labels(diff)
    assert len(issues)==1 and issues[0]['actual_length']==length


def test_b3_positive_and_non_hash_words_do_not_false_positive():
    good=('+++ b/docs/TASKBOARD.md\n+SHA-256：`'+('a'*64)+'` main：'+('b'*40)+
          ' SHA-256 PASS\n').encode()
    assert q2.lint_added_sha_labels(good)==[]


def test_b3_fullwidth_punctuation_after_valid_hash_is_not_part_of_value():
    h='a'*64; o='b'*40
    good=('+++ b/docs/AUDIT-LOG.md\n+before SHA256='+h+'、after SHA256='+h+'；S3 SHA256='+h+
          '（64 hex）。Jules SHA256='+h+'。main：'+o+'，parent '+o+'）\n').encode('utf-8')
    assert q2.lint_added_sha_labels(good)==[]
    bad=('+++ b/docs/AUDIT-LOG.md\n+SHA256='+h[:62]+'、SHA256='+h+'g、SHA-256 `'+h[:8]+'…`\n').encode('utf-8')
    assert [i['actual_length'] for i in q2.lint_added_sha_labels(bad)]==[62,65,9]


def test_b4_resumed_baseclone_dirty_fails_closed(tmp_path,capsys):
    source,patch,plan=_build_simulated_source(tmp_path)
    work=tmp_path/'work'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==0
    baseclone=work/'baseclone'
    (baseclone/'scripts/verify_all.py').write_text('raise RuntimeError("tampered baseline")\n')
    assert q2.main([*args,'--resume'])==1
    assert 'RESUME_BASECLONE_DRIFT' in capsys.readouterr().out


def test_b4_resumed_baseclone_untracked_file_fails_closed(tmp_path,capsys):
    source,patch,plan=_build_simulated_source(tmp_path)
    work=tmp_path/'work'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==0
    # An untracked test file in the Base clone is collected by pytest and can mask candidate failures.
    (work/'baseclone'/'scripts'/'test_injected.py').write_bytes(b'def test_x():\n    assert False\n')
    assert q2.main([*args,'--resume'])==1
    assert 'RESUME_BASECLONE_DRIFT' in capsys.readouterr().out


def _build_source_with_new_author_file(tmp_path):
    source,_,_=_build_simulated_source(tmp_path)
    (source/'docs/new-author.md').write_bytes(b'# new author file\n')
    subprocess.run(['git','-C',str(source),'add','-N','docs/new-author.md'],check=True)
    patch=tmp_path/'author-new.patch'
    patch.write_bytes(subprocess.check_output(['git','-C',str(source),'diff','--binary','--','docs/new-author.md']))
    subprocess.run(['git','-C',str(source),'rm','-q','--cached','docs/new-author.md'],check=True)
    (source/'docs/new-author.md').unlink()
    base=subprocess.check_output(['git','-C',str(source),'rev-parse','HEAD'],text=True).strip()
    allowed=['docs/new-author.md',*q2.GENERATED]
    plan=tmp_path/'plan-new.json'
    plan.write_text(json.dumps({'task_id':'B115-Q2-SIM','base_oid':base,
                                'allowed_paths':allowed,'required_paths':allowed},sort_keys=True)+'\n')
    return source,patch,plan


def test_b4_resumed_untracked_candidate_author_file_drift_fails_closed(tmp_path,capsys):
    source,patch,plan=_build_source_with_new_author_file(tmp_path)
    work=tmp_path/'work'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==0
    assert q2.main([*args,'--resume'])==0
    with open(work/'candclone'/'docs'/'new-author.md','ab') as f:
        f.write(b'tampered after the journal was written\n')
    assert q2.main([*args,'--resume'])==1
    assert 'RESUME_CANDIDATE_DRIFT' in capsys.readouterr().out


def test_candidate_digest_binds_untracked_file_bytes(tmp_path):
    source,patch,plan=_build_source_with_new_author_file(tmp_path)
    work=tmp_path/'work'
    assert q2.main(['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)])==0
    before=q2.candidate_digest(work)
    (work/'candclone'/'docs'/'new-author.md').write_bytes(b'# other bytes\n')
    assert q2.candidate_digest(work)!=before


def test_b4_baseclone_changed_head_is_rejected_before_stage(tmp_path):
    source,patch,plan=_build_simulated_source(tmp_path)
    work=tmp_path/'work'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==0
    clone=work/'baseclone'
    subprocess.run(['git','-C',str(clone),'config','user.name','Q2'],check=True)
    subprocess.run(['git','-C',str(clone),'config','user.email','q2@example.test'],check=True)
    (clone/'new.txt').write_text('new commit\n')
    subprocess.run(['git','-C',str(clone),'add','new.txt'],check=True)
    subprocess.run(['git','-C',str(clone),'commit','-qm','tamper'],check=True)
    with pytest.raises(q2.DraftError,match='RESUME_BASECLONE_DRIFT'):
        q2.assert_baseclone(clone,subprocess.check_output(['git','-C',str(source),'rev-parse','HEAD'],text=True).strip())


def test_n1_exit_zero_without_pass_marker_fails(tmp_path):
    log=tmp_path/'g.log';log.write_text('all steps done, no canonical marker\nERROR missing ALL 5 GATES PASSED\n')
    parsed=q2.parse_gate(log)
    with pytest.raises(q2.DraftError,match='VERIFY_PASS_MARKER_MISSING'):
        q2.classify_base_candidate(0,0,parsed,parsed)


def test_b4_assert_baseclone_dirty_rejected_before_base_gate(tmp_path):
    source, patch, plan = _build_simulated_source(tmp_path)
    baseline = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    tracked = source/'scripts/verify_all.py'
    tracked.write_text('raise RuntimeError("tamper")\n')
    with pytest.raises(q2.DraftError, match='RESUME_BASECLONE_DRIFT'):
        q2.assert_baseclone(source, baseline)


def test_b4_baseclone_tree_pin_rejects_wrong_tree(tmp_path):
    source, patch, plan = _build_simulated_source(tmp_path)
    baseline = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    with pytest.raises(q2.DraftError, match='RESUME_BASECLONE_DRIFT'):
        q2.assert_baseclone(source, baseline, expected_tree='a'*40)


def test_b1_multiple_pytest_gates_without_partition_refused():
    # Ambiguous combined log: node ID cannot be attributed to each failed gate.
    same={'FAILED_GATES':['unit_tests','webapp_tests'], 'FAIL_IDS':['tests/test_a.py::test_bad']}
    with pytest.raises(q2.DraftError, match='VERIFY_NONZERO_WITHOUT_FAIL_IDS'):
        q2.classify_base_candidate(1,1,same,same)


# B-123b-lite sixth-stage / changed-line regression contract, including C-1/C-2.
def _junit_fixture(path, names, *, fails=(), skips=()):
    import xml.etree.ElementTree as ET
    root = ET.Element('testsuite', tests=str(len(names)), failures=str(len(fails)),
                      errors='0', skipped=str(len(skips)))
    for n in names:
        case = ET.SubElement(root, 'testcase', classname='scripts.tests.test_draft_precheck', name=n)
        if n in fails:
            ET.SubElement(case, 'failure', message='fixture assertion')
        if n in skips:
            ET.SubElement(case, 'skipped', message='fixture')
    path.write_bytes(ET.tostring(root, encoding='utf-8'))


def test_b123b_w6_both_green_rc0_and_structured_ids(tmp_path):
    xml=tmp_path/'r.xml';_junit_fixture(xml,['test_green'])
    x=q2.parse_junit_xml(xml,0,['scripts/tests/test_draft_precheck.py'])
    assert x['tests']==1 and x['fail_ids']==[] and x['rc']==0
    with pytest.raises(q2.DraftError):
        q2.parse_junit_xml(xml,1,['scripts/tests/test_draft_precheck.py'])


def test_b123b_w7_new_only_empty_base_and_extra_is_rejected(tmp_path):
    xml=tmp_path/'r.xml';_junit_fixture(xml,['test_new'])
    passed=q2.parse_junit_xml(xml,0,['scripts/tests/test_draft_precheck.py'])
    assert set(passed['fail_ids'])-set()==set()
    _junit_fixture(xml,['test_new'],fails=['test_new'])
    failed=q2.parse_junit_xml(xml,1,['scripts/tests/test_draft_precheck.py'])
    assert failed['fail_ids']==['scripts/tests/test_draft_precheck.py::test_new']
    assert set(failed['fail_ids'])-set()


def test_b123b_w9_same_fail_count_different_ids_fails(tmp_path):
    xml=tmp_path/'r.xml'
    _junit_fixture(xml,['test_a','test_b'],fails=['test_a'])
    before=q2.parse_junit_xml(xml,1,['scripts/tests/test_draft_precheck.py'])
    _junit_fixture(xml,['test_a','test_b'],fails=['test_b'])
    after=q2.parse_junit_xml(xml,1,['scripts/tests/test_draft_precheck.py'])
    assert len(before['fail_ids'])==len(after['fail_ids'])==1
    assert set(after['fail_ids'])-set(before['fail_ids'])
    _junit_fixture(xml,['test_a'],skips=['test_a'])
    with pytest.raises(q2.DraftError,match='WINEMU_ALL_SKIPPED'):
        q2.parse_junit_xml(xml,0,['scripts/tests/test_draft_precheck.py'])


@pytest.mark.parametrize('source,reason',[
    ("from pathlib import Path\nPath('x').write_text('a')\n",'WRITE_TEXT_NEWLINE'),
    ("open('x','w').write('a')\n",'TEXT_OPEN_NEWLINE'),
    ("from pathlib import Path\np=Path('x');p.open('a').write('a')\n",'TEXT_OPEN_NEWLINE'),
    ("mode='w'\nopen('x',mode).write('a')\n",'DYNAMIC_TEXT_MODE'),
    ("from pathlib import Path\np=Path('x');p.write_text(\n    'a', encoding='utf-8'\n)\n",'WRITE_TEXT_NEWLINE')])
def test_b123b_l1_l2_l6_bad_added_calls(tmp_path,source,reason):
    base=tmp_path/'b';cand=tmp_path/'c';(base/'scripts').mkdir(parents=True);(cand/'scripts').mkdir(parents=True)
    import subprocess
    subprocess.run(['git','init','-q',str(base)],check=True)
    (cand/'scripts'/'new.py').write_bytes(source.encode())
    issues=q2.lint_python_newlines(base,cand,['scripts/new.py'])
    assert any(x['kind']==reason for x in issues)


@pytest.mark.parametrize('source',[
    "from pathlib import Path\nPath('x').write_bytes(b'a')\n",
    "from pathlib import Path\nPath('x').write_text('a',newline='')\n",
    "open('x','w',newline='\\n').write('a')\n",
    "open('x','wb').write(b'a')\n",
    'v="open(\'x\',\'w\')"\n# Path.write_text("foo")\n',
])
def test_b123b_l3_l4_positive(tmp_path,source):
    base=tmp_path/'b';cand=tmp_path/'c';(base/'scripts').mkdir(parents=True);(cand/'scripts').mkdir(parents=True)
    import subprocess
    subprocess.run(['git','init','-q',str(base)],check=True)
    (cand/'scripts'/'new.py').write_bytes(source.encode())
    assert q2.lint_python_newlines(base,cand,['scripts/new.py'])==[]


def test_b123b_l5_unchanged_history_not_linted(tmp_path):
    base=tmp_path/'b';cand=tmp_path/'c';(base/'scripts').mkdir(parents=True);(cand/'scripts').mkdir(parents=True)
    import subprocess
    subprocess.run(['git','init','-q',str(base)],check=True)
    text="from pathlib import Path\nPath('x').write_text('old')\nx=1\n"
    (base/'scripts'/'x.py').write_bytes(text.encode())
    subprocess.run(['git','-C',str(base),'add','.'],check=True)
    subprocess.run(['git','-C',str(base),'-c','user.name=Unit','-c','user.email=unit@example.test','commit','-qm','base'],check=True)
    (cand/'scripts'/'x.py').write_bytes(text.replace('x=1','x=2').encode())
    assert q2.lint_python_newlines(base,cand,['scripts/x.py'])==[]


# --- SO E27 reference tests: sixth-stage decision logic must be regression-tested in-repo. ---
_W_BASE = 'e2a9ac4c7705bc25fd444ef3ef24c33623953ffa'


def _w_stage(tmp_path, monkeypatch, *, code_tests=(), new_tests=(), base_has=(), focused_old=None,
             results=None, new_in_plan=True, spec_focused=None):
    w = tmp_path / 'w'
    for side in ('baseclone', 'candclone'):
        (w / side / 'scripts' / 'tests').mkdir(parents=True)
    for rel in base_has:
        (w / 'baseclone' / rel).write_bytes(b'x')
    for rel in [*code_tests, *new_tests, *[a for a in (focused_old or []) if a.startswith('scripts/')]]:
        (w / 'candclone' / rel).write_bytes(b'x')
    d = {'task_id': 'T', 'base_oid': _W_BASE, 'kind': 'production',
         'code_files': {p: 'a' for p in code_tests},
         'new_files': {p: {'file': 'f', 'block': 'B'} for p in new_tests},
         'focused': ({'pytest_args': ['-q', *focused_old], 'limit_sec': 1800} if focused_old else None)}
    allowed = sorted([*code_tests, *(new_tests if new_in_plan else [])])
    (w / 'def.json').write_bytes(json.dumps(d).encode())
    (w / 'plan.json').write_bytes(json.dumps({'task_id': 'T', 'allowed_paths': allowed,
                                              'required_paths': allowed}).encode())
    (w / 'prompt.txt').write_bytes(b'x')
    import production_template
    spec = {'kind': 'production', 'base_oid': _W_BASE, 'task_id': 'T',
            'focused': spec_focused if spec_focused is not None else production_template.canonical_focused(d),
            'authors': {**{p: {'source': {'kind': 'base'}} for p in code_tests},
                        **{p: {'source': {'kind': 'block'}} for p in new_tests}}}
    monkeypatch.setattr(q2.batch_runner, 'prompt_lines', lambda b: [])
    monkeypatch.setattr(q2.batch_runner, 'load_spec', lambda lines, task: spec)
    calls = []

    def fake(repo, args, junit_path, timeout):
        side = 'BASE' if repo.endswith('baseclone') else 'CANDIDATE'
        if not calls or calls[-1] != side:
            calls.append(side)
        rc, cases = results[side]
        targets = [a.split('::', 1)[0] for a in args if not a.startswith('-')]
        g_cases = [c for c in cases if not targets or any(c[0] == t[:-3].replace('/', '.') or c[0].startswith(t[:-3].replace('/', '.') + '.') for t in targets)]
        _junit_cases(Path(junit_path), g_cases)
        return rc, b'log'
    monkeypatch.setattr(q2.batch_sim, 'winemu_collect', fake)
    monkeypatch.setattr(q2.affected_tests, 'compute_author_tree_oid', lambda *a, **kw: 'f' * 40)
    return (lambda: q2.winemu_stage(w, w / 'def.json', w / 'prompt.txt', w / 'plan.json', _W_BASE, timeout=60)), calls


def _junit_cases(path, cases):
    import xml.etree.ElementTree as ET
    root = ET.Element('testsuite', tests=str(len(cases)), errors='0',
                      failures=str(sum(s == 'failure' for _, _, s in cases)),
                      skipped=str(sum(s == 'skipped' for _, _, s in cases)))
    for cls, name, status in cases:
        tc = ET.SubElement(root, 'testcase', classname=cls, name=name)
        if status != 'passed':
            ET.SubElement(tc, status)
    path.write_bytes(ET.tostring(root, encoding='utf-8'))


_OLD = 'scripts/tests/test_old.py'
_NEW = 'scripts/tests/test_new.py'


def test_so_w4_extra_is_id_set_difference_not_count(tmp_path, monkeypatch):
    run, _ = _w_stage(tmp_path, monkeypatch, code_tests=[_OLD], base_has=[_OLD], results={
        'BASE': (1, [('scripts.tests.test_old', 'test_a', 'failure'), ('scripts.tests.test_old', 'test_b', 'passed')]),
        'CANDIDATE': (1, [('scripts.tests.test_old', 'test_a', 'passed'), ('scripts.tests.test_old', 'test_b', 'failure')])})
    with pytest.raises(q2.DraftError, match='WINEMU_EXTRA_FAILURE_IDS'):
        run()


def test_so_w3_same_preexisting_failure_is_excluded(tmp_path, monkeypatch):
    same = [('scripts.tests.test_old', 'test_a', 'failure'), ('scripts.tests.test_old', 'test_b', 'passed')]
    run, _ = _w_stage(tmp_path, monkeypatch, code_tests=[_OLD], base_has=[_OLD],
                      results={'BASE': (1, same), 'CANDIDATE': (1, same)})
    r = run()
    assert r['STATUS'] == 'PASS' and r['EXTRA_FAIL_IDS'] == []
    assert not (tmp_path / 'w' / 'winemu-candidate-receipt.json').exists()
    assert 'WINEMU_CANDIDATE_RECEIPT' not in r


def test_q2_winemu_stage_real_git_emits_receipt_on_pass(tmp_path, monkeypatch):
    w = tmp_path / 'w'
    for side in ('baseclone', 'candclone'):
        (w / side / 'scripts' / 'tests').mkdir(parents=True)
        (w / side / _OLD).write_bytes(b'def test_a(): assert True\n')
    env = {'PATH': os.environ.get('PATH', ''), 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}
    def _g(cwd, *a):
        return subprocess.check_output(['git', '-C', str(cwd), *a], env=env, text=True).strip()
    _g(w / 'baseclone', 'init', '-q', '-b', 'main')
    _g(w / 'baseclone', 'config', 'user.name', 'T')
    _g(w / 'baseclone', 'config', 'user.email', 't@example.invalid')
    _g(w / 'baseclone', 'add', '-A')
    _g(w / 'baseclone', 'commit', '-q', '-m', 'base')
    base_oid = _g(w / 'baseclone', 'rev-parse', 'HEAD')
    (w / 'candclone' / _OLD).write_bytes(b'def test_a(): assert True  # changed\n')
    d = {'task_id': 'T-REC', 'base_oid': base_oid, 'kind': 'production', 'code_files': {_OLD: 'a'}, 'new_files': {}, 'focused': None}
    (w / 'def.json').write_bytes(json.dumps(d).encode())
    (w / 'plan.json').write_bytes(json.dumps({'task_id': 'T-REC', 'allowed_paths': [_OLD], 'required_paths': [_OLD]}).encode())
    (w / 'prompt.txt').write_bytes(b'x')
    import production_template
    spec = {'kind': 'production', 'base_oid': base_oid, 'task_id': 'T-REC', 'focused': production_template.canonical_focused(d), 'authors': {_OLD: {'source': {'kind': 'base'}}}}
    monkeypatch.setattr(q2.batch_runner, 'prompt_lines', lambda b: [])
    monkeypatch.setattr(q2.batch_runner, 'load_spec', lambda lines, task: spec)
    monkeypatch.setattr(q2.batch_sim, 'winemu_collect', lambda repo, args, junit_path, timeout: (_junit_cases(Path(junit_path), [('scripts.tests.test_old', 'test_a', 'passed')]), (0, b'ok'))[1])
    res = q2.winemu_stage(w, w / 'def.json', w / 'prompt.txt', w / 'plan.json', base_oid, timeout=60)
    rp = w / 'winemu-candidate-receipt.json'
    assert res['STATUS'] == 'PASS' and rp.is_file() and res['WINEMU_CANDIDATE_RECEIPT']['path'] == rp.name
    ver = q2.affected_tests.verify_winemu_receipt(
        rp, expected_base_oid=base_oid,
        expected_author_tree_oid=res['WINEMU_CANDIDATE_RECEIPT']['author_tree_oid'],
        expected_author_paths=[_OLD], expected_pytest_args=res['PYTEST_ARGS'],
    )
    assert ver['kind'] == 'winemu' and ver['tests_count'] == 1


@pytest.mark.parametrize('rc', [2, 3, 4, 5, 124])
def test_so_w5_non_test_exit_codes_fail_closed(tmp_path, monkeypatch, rc):
    run, _ = _w_stage(tmp_path, monkeypatch, code_tests=[_OLD], base_has=[_OLD], results={
        'BASE': (rc, [('scripts.tests.test_old', 'test_a', 'passed')]),
        'CANDIDATE': (0, [('scripts.tests.test_old', 'test_a', 'passed')])})
    with pytest.raises(q2.DraftError, match='WINEMU_PYTEST_NONTEST_EXIT'):
        run()


def test_so_w7a_new_only_uses_authorized_empty_base(tmp_path, monkeypatch):
    run, calls = _w_stage(tmp_path, monkeypatch, new_tests=[_NEW], results={
        'CANDIDATE': (0, [('scripts.tests.test_new', 'test_a', 'passed')])})
    r = run()
    assert calls == ['CANDIDATE'] and r['BASE_SELECTION'] == 'AUTHORIZED_EMPTY_NEW_FILES_ONLY'
    assert r['BASE_EXCLUDED_NEW_FILES'] == [_NEW]


def test_so_w7b_new_file_failure_is_extra(tmp_path, monkeypatch):
    run, _ = _w_stage(tmp_path, monkeypatch, new_tests=[_NEW], results={
        'CANDIDATE': (1, [('scripts.tests.test_new', 'test_a', 'failure')])})
    with pytest.raises(q2.DraftError, match='WINEMU_EXTRA_FAILURE_IDS'):
        run()


def test_so_c2_mixed_base_runs_only_existing_targets(tmp_path, monkeypatch):
    run, calls = _w_stage(tmp_path, monkeypatch, code_tests=[_OLD], new_tests=[_NEW], base_has=[_OLD], results={
        'BASE': (0, [('scripts.tests.test_old', 'test_a', 'passed')]),
        'CANDIDATE': (0, [('scripts.tests.test_old', 'test_a', 'passed'), ('scripts.tests.test_new', 'test_a', 'passed')])})
    r = run()
    assert calls == ['BASE', 'CANDIDATE'] and r['BASE_EXCLUDED_NEW_FILES'] == [_NEW]
    assert _NEW not in r['BASE_ARGS'] and _OLD in r['BASE_ARGS']


@pytest.mark.parametrize('case', ['absent_explicit_target', 'new_file_not_in_plan'])
def test_so_c2_unverified_base_absence_fails_closed(tmp_path, monkeypatch, case):
    if case == 'absent_explicit_target':
        run, calls = _w_stage(tmp_path, monkeypatch, code_tests=[_OLD], base_has=[_OLD],
                              focused_old=['scripts/tests/test_manual.py'], results={})
    else:
        run, calls = _w_stage(tmp_path, monkeypatch, new_tests=[_NEW], new_in_plan=False, results={})
    with pytest.raises(q2.DraftError, match='WINEMU_UNAUTHORIZED_NEW_PATH'):
        run()
    assert calls == []


def test_so_n3_prompt_focused_must_equal_canonical_definition(tmp_path, monkeypatch):
    run, calls = _w_stage(tmp_path, monkeypatch, code_tests=[_OLD], base_has=[_OLD], results={},
                          spec_focused={'pytest_args': ['-q', '-rs', _OLD, 'scripts/tests/test_extra.py'],
                                        'limit_sec': 1800})
    with pytest.raises(q2.DraftError, match='WINEMU_FOCUSED_DRIFT'):
        run()
    assert calls == []


def test_so_execute_lints_added_python_before_stages(tmp_path, capsys):
    source, patch, plan = _build_simulated_source(tmp_path)
    (source / 'scripts' / 'added.py').write_bytes(b"open('x', 'w').write('a')\n")
    subprocess.run(['git', '-C', str(source), 'add', '-N', 'scripts/added.py'], check=True)
    patch.write_bytes(subprocess.check_output(['git', '-C', str(source), 'diff', '--binary']) +
                      patch.read_bytes())
    subprocess.run(['git', '-C', str(source), 'reset', '-q', '--', 'scripts/added.py'], check=True)
    (source / 'scripts' / 'added.py').unlink()
    p = json.loads(plan.read_bytes())
    p['allowed_paths'] = sorted([*p['allowed_paths'], 'scripts/added.py'])
    plan.write_bytes(json.dumps(p, sort_keys=True).encode() + b'\n')
    work = tmp_path / 'work'
    assert q2.main(['--source', str(source), '--patch', str(patch), '--plan', str(plan), '--workdir', str(work)]) == 1
    assert 'NEWLINE_DIFF_LINT_FAILED' in capsys.readouterr().out
    assert not (work / 'draft-result.json').exists()


@pytest.mark.parametrize('body', [b'# task\nprevious\nnew line  \n', b'# task\nprevious\nnew line\n\n'])
def test_so_execute_rejects_whitespace_errors_before_apply(tmp_path, capsys, body):
    source, patch, plan = _build_simulated_source(tmp_path)
    (source / 'docs/TASKBOARD.md').write_bytes(body)
    patch.write_bytes(subprocess.check_output(['git', '-C', str(source), 'diff', '--binary', '--', 'docs/TASKBOARD.md']))
    subprocess.run(['git', '-C', str(source), 'checkout', '--', 'docs/TASKBOARD.md'], check=True)
    work = tmp_path / 'work'
    assert q2.main(['--source', str(source), '--patch', str(patch), '--plan', str(plan), '--workdir', str(work)]) == 1
    assert 'DRAFT_PRECHECK FAIL PATCH_WHITESPACE' in capsys.readouterr().out
    assert not (work / 'draft-result.json').exists()


def test_so_execute_whitespace_check_sees_new_files(tmp_path, capsys):
    source, patch, plan = _build_simulated_source(tmp_path)
    (source / 'docs' / 'extra.md').write_bytes(b'trailing  \n')
    subprocess.run(['git', '-C', str(source), 'add', '-N', 'docs/extra.md'], check=True)
    patch.write_bytes(subprocess.check_output(['git', '-C', str(source), 'diff', '--binary']) + patch.read_bytes())
    subprocess.run(['git', '-C', str(source), 'reset', '-q', '--', 'docs/extra.md'], check=True)
    (source / 'docs' / 'extra.md').unlink()
    p = json.loads(plan.read_bytes())
    p['allowed_paths'] = sorted([*p['allowed_paths'], 'docs/extra.md'])
    plan.write_bytes(json.dumps(p, sort_keys=True).encode() + b'\n')
    work = tmp_path / 'work'
    assert q2.main(['--source', str(source), '--patch', str(patch), '--plan', str(plan), '--workdir', str(work)]) == 1
    assert 'DRAFT_PRECHECK FAIL PATCH_WHITESPACE' in capsys.readouterr().out


def test_so_execute_whitespace_check_ignores_the_users_git_config(tmp_path, capsys, monkeypatch):
    source, patch, plan = _build_simulated_source(tmp_path)
    (source / 'docs/TASKBOARD.md').write_bytes(b'# task\nprevious\nnew line  \n')
    patch.write_bytes(subprocess.check_output(['git', '-C', str(source), 'diff', '--binary', '--', 'docs/TASKBOARD.md']))
    subprocess.run(['git', '-C', str(source), 'checkout', '--', 'docs/TASKBOARD.md'], check=True)
    relaxed = tmp_path / 'relaxed-gitconfig'
    relaxed.write_bytes(b'[core]\n\twhitespace = -trailing-space,-blank-at-eof\n')
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', str(relaxed))
    work = tmp_path / 'work'
    assert q2.main(['--source', str(source), '--patch', str(patch), '--plan', str(plan), '--workdir', str(work)]) == 1
    assert 'DRAFT_PRECHECK FAIL PATCH_WHITESPACE' in capsys.readouterr().out


def test_so_real_repo_source_requires_definition_and_prompt(tmp_path, capsys):
    source, patch, plan = _build_simulated_source(tmp_path)
    (source / 'scripts' / 'batch_sim.py').write_bytes(b'# marks a production source\n')
    subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'real-source marker'], check=True)
    p = json.loads(plan.read_bytes())
    p['base_oid'] = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    plan.write_bytes(json.dumps(p, sort_keys=True).encode() + b'\n')
    work = tmp_path / 'work'
    assert q2.main(['--source', str(source), '--patch', str(patch), '--plan', str(plan), '--workdir', str(work)]) == 1
    assert 'WINEMU_BINDING_REQUIRED' in capsys.readouterr().out


@pytest.mark.parametrize('source,expected', [
    ("import os\npath = 'x'\nfd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)\n", []),
    ("import io\npath = 'x'\nf = io.open(path, 'rb')\n", []),
    ("import io\npath = 'x'\nf = io.open(path, encoding='utf-8')\n", []),
    ("import io\npath = 'x'\nf = io.open(path, 'w', encoding='utf-8', newline='')\n", []),
    ("import io\npath = 'x'\nf = io.open(path, 'w', encoding='utf-8')\n", ['TEXT_OPEN_NEWLINE']),
    ("from pathlib import Path\nPath('x').write_text('a', newline=None)\n", ['WRITE_TEXT_NEWLINE']),
])
def test_so_lint_fd_and_io_open_semantics(tmp_path, source, expected):
    base = tmp_path / 'b'; cand = tmp_path / 'c'
    (base / 'scripts').mkdir(parents=True); (cand / 'scripts').mkdir(parents=True)
    subprocess.run(['git', 'init', '-q', str(base)], check=True)
    (cand / 'scripts' / 'new.py').write_bytes(source.encode())
    assert [x['kind'] for x in q2.lint_python_newlines(base, cand, ['scripts/new.py'])] == expected


def test_r2_w9_each_changed_test_file_must_really_execute(tmp_path, monkeypatch):
    other = 'scripts/tests/test_other.py'
    run, calls = _w_stage(tmp_path, monkeypatch, code_tests=[_OLD, other],
        base_has=[_OLD, other], results={
        'BASE': (0, [('scripts.tests.test_old', 'test_a', 'passed'),
                     ('scripts.tests.test_other', 'test_b', 'passed')]),
        'CANDIDATE': (0, [('scripts.tests.test_old', 'test_a', 'passed'),
                          ('scripts.tests.test_other', 'test_b', 'skipped')])})
    with pytest.raises(q2.DraftError, match='WINEMU_CHANGED_FILE_NOT_EXECUTED'):
        run()
    assert calls == ['BASE', 'CANDIDATE']

# B-115/G3 C3: runner-equivalent author target guards before git apply or generate.

def _c3_plan(*authors):
    return {'task_id':'B115-G3-C3-TEST','base_oid':'a'*40,
            'allowed_paths':[*authors,*q2.GENERATED],
            'required_paths':[*authors,*q2.GENERATED]}


def test_c3_plain_existing_and_missing_leaf_paths_accepted(tmp_path):
    (tmp_path/'docs').mkdir()
    (tmp_path/'docs'/'existing.md').write_bytes(b'ok\n')
    plan=_c3_plan('docs/existing.md','docs/new.md')
    assert q2.validate_author_targets(tmp_path,plan,synthetic=True)==['docs/existing.md','docs/new.md']


@pytest.mark.parametrize('target,error',[
    ('missing/added.md','AUTHOR_TARGET_PARENT_DIRECTORY_MISSING'),
    ('docs/a.md/child.txt','AUTHOR_TARGET_PARENT_DIRECTORY_MISSING'),
    ('docs/directory.md','AUTHOR_TARGET_AUTHOR_PATH_UNSAFE_TARGET'),
    ('docs/symlink.md','AUTHOR_TARGET_AUTHOR_PATH_UNSAFE_TARGET'),
    ('link/added.md','AUTHOR_TARGET_AUTHOR_PATH_UNSAFE_TARGET'),
])
def test_c3_matches_runner_on_parent_and_leaf_failures(tmp_path,target,error):
    (tmp_path/'docs').mkdir()
    (tmp_path/'docs'/'a.md').write_bytes(b'file')
    (tmp_path/'docs'/'directory.md').mkdir()
    outside=tmp_path/'outside';outside.mkdir()
    try:
        (tmp_path/'docs'/'symlink.md').symlink_to(tmp_path/'docs'/'a.md')
        (tmp_path/'link').symlink_to(outside, target_is_directory=True)
    except (NotImplementedError,OSError) as exc:
        pytest.skip('symlinks unavailable: '+type(exc).__name__)
    plan=_c3_plan(target)
    with pytest.raises(q2.DraftError,match=error):
        q2.validate_author_targets(tmp_path,plan,synthetic=True)


def test_c3_hardlink_target_fails_runner_equivalence(tmp_path):
    (tmp_path/'docs').mkdir()
    primary=tmp_path/'docs'/'a.md';primary.write_bytes(b'alpha')
    os.link(primary,tmp_path/'docs'/'hard.md')
    with pytest.raises(q2.DraftError,match='AUTHOR_TARGET_AUTHOR_PATH_UNSAFE_TARGET'):
        q2.validate_author_targets(tmp_path,_c3_plan('docs/hard.md'),synthetic=True)
    assert primary.read_bytes()==b'alpha'


@pytest.mark.parametrize('bad',('.git/evil','docs/../evil','docs/CON.txt','docs/a\\b.txt',
                               'docs/a.','docs/a ','docs/','docs/a:ads'))
def test_c3_unsafe_author_paths_never_pass(tmp_path,bad):
    (tmp_path/'docs').mkdir()
    with pytest.raises(q2.DraftError,match='AUTHOR_TARGET_UNSAFE_PATH'):
        q2.validate_author_targets(tmp_path,_c3_plan(bad),synthetic=True)


def test_c3_case_mismatched_parent_matches_runner_on_case_sensitive_fs(tmp_path):
    (tmp_path/'Docs').mkdir()
    wrong='docs/a.md'
    # On Windows a casefolded lookup may refer to the same parent: the runner is the authority.
    try:
        import batch_runner as runner
        runner.author_target(str(tmp_path),wrong)
    except runner.Halt as exc:
        with pytest.raises(q2.DraftError,match='AUTHOR_TARGET_'+str(exc)):
            q2.validate_author_targets(tmp_path,_c3_plan(wrong),synthetic=True)
    else:
        assert q2.validate_author_targets(tmp_path,_c3_plan(wrong),synthetic=True)==[wrong]


def test_c3_prompt_author_binding_including_keep(tmp_path,monkeypatch):
    (tmp_path/'docs').mkdir()
    prompt=tmp_path/'prompt.txt';prompt.write_bytes(b'synthetic test prompt\n')
    authors={'docs/target.md': {'source':{'kind':'block'}},
             'docs/kept.md': {'source':{'kind':'keep'}}}
    spec={'kind':'production','base_oid':'a'*40,'authors':authors}
    monkeypatch.setattr(q2.batch_runner,'load_spec',lambda lines,task_id:spec)
    plan=_c3_plan(*authors)
    assert q2.validate_author_targets(tmp_path,plan,prompt=prompt)==['docs/kept.md','docs/target.md']
    spec['authors']={'docs/other.md':{'source':{'kind':'block'}}}
    with pytest.raises(q2.DraftError,match='AUTHOR_TARGET_SCOPE_MISMATCH'):
        q2.validate_author_targets(tmp_path,plan,prompt=prompt)


def test_c3_draft_rejects_git_apply_acceptable_missing_parent_before_mutation(tmp_path,capsys):
    source,patch,plan=_build_simulated_source(tmp_path)
    # A new file in a new folder can be accepted by git apply, while the production
    # runner's author_target rejects the missing parent before its first write.
    leaf=source/'new-parent'/'x.md';leaf.parent.mkdir();leaf.write_bytes(b'added\n')
    subprocess.run(['git','-C',str(source),'add','-N','new-parent/x.md'],check=True)
    patch.write_bytes(subprocess.check_output(['git','-C',str(source),'diff','--binary','--','new-parent/x.md']))
    subprocess.run(['git','-C',str(source),'reset','-q'],check=True)
    leaf.unlink();leaf.parent.rmdir()
    p=json.loads(plan.read_bytes());p['allowed_paths']=['new-parent/x.md',*q2.GENERATED]
    p['required_paths']=p['allowed_paths']
    plan.write_bytes((json.dumps(p,sort_keys=True)+'\n').encode('utf-8'))
    check=subprocess.run(['git','-C',str(source),'apply','--check',str(patch)],capture_output=True)
    assert_child_returncode(check, 0)
    work=tmp_path/'w'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==1
    assert 'AUTHOR_TARGET_PARENT_DIRECTORY_MISSING' in capsys.readouterr().out
    assert not (work/'candclone'/'new-parent').exists()
    assert not (work/'draft-state.json').exists()
    assert not (work/'generate-generate.log').exists()
    assert not subprocess.check_output(['git','-C',str(source),'status','--porcelain']).strip()


def test_c3_git_apply_introduced_symlink_rejected_before_generate(tmp_path,capsys,monkeypatch):
    # Pre-apply patch mode allowlist rejects mode 120000 cross-platform even with core.symlinks=false.
    for key in [k for k in os.environ if k.upper().startswith('GIT_')]:
        monkeypatch.delenv(key)
    monkeypatch.setenv('GIT_CONFIG_NOSYSTEM','1')
    monkeypatch.setenv('GIT_CONFIG_GLOBAL',os.devnull)
    source,patch,plan=_build_simulated_source(tmp_path)
    subprocess.run(['git','-C',str(source),'config','core.symlinks','false'],check=True)
    patch.write_bytes(
        b'diff --git a/docs/linked.md b/docs/linked.md\n'
        b'new file mode 120000\n'
        b'index 0000000..f8a7c22\n'
        b'--- /dev/null\n'
        b'+++ b/docs/linked.md\n'
        b'@@ -0,0 +1 @@\n'
        b'+TASKBOARD.md\n'
        b'\\ No newline at end of file\n'
    )
    p=json.loads(plan.read_bytes())
    p['allowed_paths']=['docs/linked.md',*q2.GENERATED]
    p['required_paths']=p['allowed_paths']
    plan.write_bytes((json.dumps(p,sort_keys=True)+'\n').encode('utf-8'))
    assert_child_returncode(subprocess.run(['git','-C',str(source),'apply','--check',str(patch)],capture_output=True), 0)
    work=tmp_path/'w'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==1
    assert 'PATCH_UNSAFE_FILE_MODE' in capsys.readouterr().out
    assert not (work/'candclone'/'docs'/'linked.md').exists()
    assert not (work/'draft-state.json').exists()
    assert not (work/'generate-generate.log').exists()


def test_c3_keep_target_symlink_rejected_same_as_runner(tmp_path,monkeypatch):
    (tmp_path/'docs').mkdir()
    (tmp_path/'docs'/'real.md').write_bytes(b'original')
    try:
        (tmp_path/'docs'/'keep.md').symlink_to('real.md')
    except (OSError, NotImplementedError) as exc:
        pytest.skip('symlinks unavailable: '+type(exc).__name__)
    spec={'kind':'production','base_oid':'a'*40,
          'authors':{'docs/keep.md':{'source':{'kind':'keep'}},
                     'docs/real.md':{'source':{'kind':'block'}}}}
    prompt=tmp_path/'prompt.txt';prompt.write_bytes(b'synthetic prompt\n')
    monkeypatch.setattr(q2.batch_runner,'load_spec',lambda lines,task_id:spec)
    with pytest.raises(q2.DraftError,match='AUTHOR_TARGET_AUTHOR_PATH_UNSAFE_TARGET'):
        q2.validate_author_targets(tmp_path,_c3_plan(*spec['authors']),prompt=prompt)
    assert (tmp_path/'docs'/'real.md').read_bytes()==b'original'
# --- TD-055 & TD-028 regression tests (alpha 2) ---

def test_td055_fingerprint_includes_taskboard_archive(tmp_path):
    assert 'taskboard_archive.py' in q2.FINGERPRINT_TOOLS
    source = tmp_path / 'repo'
    source.mkdir()
    subprocess.run(['git', 'init', '-q', str(source)], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.name', 'Q2'], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.email', 'q2@example.test'], check=True)
    (source / 'x').write_bytes(b'\n')
    subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'base'], check=True)
    scripts_dir = tmp_path / 'scripts'
    scripts_dir.mkdir()
    for name in q2.FINGERPRINT_TOOLS:
        (scripts_dir / name).write_bytes(b'# ' + name.encode('utf-8') + b'\n')
    patch = tmp_path / 'x.patch'
    patch.write_bytes(b'patch')
    plan = tmp_path / 'plan.json'
    plan.write_bytes(b'{}')
    before = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w')
    (scripts_dir / 'taskboard_archive.py').write_bytes(b'# mutated taskboard_archive\n')
    after = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w')
    assert before['TOOL_SHA256'] != after['TOOL_SHA256']
    assert before['CACHE_KEY_SHA256'] != after['CACHE_KEY_SHA256']


def _pure_state_stage6_setup(tmp_path, monkeypatch, *, allowed_paths=None, spec_focused=None):
    w = tmp_path / 'w'
    for side in ('baseclone', 'candclone'):
        (w / side / 'docs').mkdir(parents=True)
    paths = list(allowed_paths) if allowed_paths is not None else ['docs/TASKBOARD.md', *q2.GENERATED]
    d = {
        'task_id': 'T-PURE',
        'base_oid': _W_BASE,
        'kind': 'production',
        'code_files': {},
        'new_files': {},
        'focused': None,
    }
    (w / 'def.json').write_bytes(json.dumps(d).encode('utf-8'))
    (w / 'plan.json').write_bytes(json.dumps({
        'task_id': 'T-PURE',
        'allowed_paths': paths,
        'required_paths': paths,
    }).encode('utf-8'))
    (w / 'prompt.txt').write_bytes(b'pure state prompt\n')
    spec = {
        'kind': 'production',
        'base_oid': _W_BASE,
        'task_id': 'T-PURE',
        'focused': spec_focused,
        'authors': {'docs/TASKBOARD.md': {'source': {'kind': 'ops'}}},
    }
    monkeypatch.setattr(q2.batch_runner, 'prompt_lines', lambda b: [])
    monkeypatch.setattr(q2.batch_runner, 'load_spec', lambda lines, task: spec)
    calls = []

    def fake(repo, args, junit_path, timeout):
        calls.append(repo)
        raise AssertionError('winemu_collect must not be called for pure-state focused=None')

    monkeypatch.setattr(q2.batch_sim, 'winemu_collect', fake)
    return w, calls


def test_td028_pure_state_focused_none_returns_not_applicable(tmp_path, monkeypatch):
    w, calls = _pure_state_stage6_setup(
        tmp_path, monkeypatch,
        allowed_paths=['docs/TASKBOARD.md', 'docs/notes.txt', *q2.GENERATED],
    )
    r = q2.winemu_stage(w, w / 'def.json', w / 'prompt.txt', w / 'plan.json', _W_BASE, timeout=60)
    assert r['STATUS'] == 'NOT_APPLICABLE_NO_FOCUSED'
    assert r['REASON'] == 'PURE_STATE_OR_DOCS_NO_CODE_TESTS'
    assert r['EXTRA_FAIL_IDS'] == []
    assert r['PYTEST_ARGS'] == []
    assert calls == []


@pytest.mark.parametrize('bad_path', [
    'scripts/tool.py',
    'scripts/data.json',
    'runtime/channel-gateway/a.js',
    '.github/workflows/verify.yml',
    'docs/helper.py',
    'shared/atomicFs.js',
    '.githooks/pre-commit',
    '.gitattributes',
    'pyproject.toml',
    'uv.lock',
    'requirements.txt',
    '.nvmrc',
    'skills/execution/playwright-automation/run.js',
    'docs/ops/tool.ps1',
    'README.md',
])
def test_td028_code_or_runtime_path_with_focused_none_fails_closed(tmp_path, monkeypatch, bad_path):
    w, calls = _pure_state_stage6_setup(tmp_path, monkeypatch, allowed_paths=[bad_path, *q2.GENERATED])
    with pytest.raises(q2.DraftError, match='WINEMU_FOCUSED_REQUIRED_FOR_CODE'):
        q2.winemu_stage(w, w / 'def.json', w / 'prompt.txt', w / 'plan.json', _W_BASE, timeout=60)
    assert calls == []


def test_td028_pure_state_spec_focused_non_none_fails_drift(tmp_path, monkeypatch):
    w, calls = _pure_state_stage6_setup(
        tmp_path, monkeypatch,
        spec_focused={'pytest_args': ['-q', '-rs', _OLD], 'limit_sec': 1800},
    )
    with pytest.raises(q2.DraftError, match='WINEMU_FOCUSED_DRIFT'):
        q2.winemu_stage(w, w / 'def.json', w / 'prompt.txt', w / 'plan.json', _W_BASE, timeout=60)
    assert calls == []


def test_td028_execute_records_stage6_not_applicable(tmp_path, monkeypatch, capsys):
    source, patch, plan = _build_simulated_source(tmp_path)
    (source / 'scripts' / 'batch_sim.py').write_bytes(b'# production marker\n')
    subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'real marker'], check=True)
    base = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    (source / 'docs' / 'TASKBOARD.md').write_bytes(b'# task\nprevious\nupdated\n')
    patch.write_bytes(subprocess.check_output(['git', '-C', str(source), 'diff', '--binary', '--', 'docs/TASKBOARD.md']))
    subprocess.run(['git', '-C', str(source), 'checkout', '--', 'docs/TASKBOARD.md'], check=True)
    pj = {'task_id': 'B117-PURE-TEST-261123', 'base_oid': base,
          'allowed_paths': ['docs/TASKBOARD.md', *q2.GENERATED],
          'required_paths': ['docs/TASKBOARD.md', *q2.GENERATED]}
    plan.write_bytes((json.dumps(pj, sort_keys=True) + '\n').encode('utf-8'))
    d = {'task_id': 'B117-PURE-TEST-261123', 'base_oid': base, 'kind': 'production',
         'code_files': {}, 'new_files': {}, 'focused': None}
    def_path = tmp_path / 'definition.json'
    def_path.write_bytes(json.dumps(d).encode('utf-8'))
    prompt_path = tmp_path / 'prompt.txt'
    prompt_path.write_bytes(b'pure state prompt\n')
    spec = {'kind': 'production', 'base_oid': base, 'task_id': 'B117-PURE-TEST-261123',
            'focused': None, 'authors': {'docs/TASKBOARD.md': {'source': {'kind': 'ops'}}}}
    monkeypatch.setattr(q2.batch_runner, 'prompt_lines', lambda b: [])
    monkeypatch.setattr(q2.batch_runner, 'load_spec', lambda lines, task: spec)
    work = tmp_path / 'work'
    rc = q2.main(['--source', str(source), '--patch', str(patch), '--plan', str(plan),
                  '--definition', str(def_path), '--prompt', str(prompt_path), '--workdir', str(work)])
    assert rc == 0
    out = capsys.readouterr().out
    assert 'DRAFT_PRECHECK STEP winemu_base_diff NOT_APPLICABLE_NO_FOCUSED' in out
    assert 'DRAFT_PRECHECK RESULT SIX_STEPS_PASS' in out
    result = json.loads((work / 'draft-result.json').read_bytes())
    assert result['STAGE6'] == 'NOT_APPLICABLE'
    assert result['completed'][-1]['details']['STATUS'] == 'NOT_APPLICABLE_NO_FOCUSED'


def test_td028_validate_focused_binding_rejects_incomplete_changed_tests(tmp_path, monkeypatch):
    w = tmp_path / 'w_incomplete'
    cand_tests = w / 'candclone' / 'scripts' / 'tests'
    cand_tests.mkdir(parents=True)
    for rel_name in ('test_a.py', 'test_x.py'):
        (cand_tests / rel_name).write_bytes(b'def test_one():\n    assert True\n')
    d = {
        'task_id': 'T-INCOMPLETE',
        'base_oid': _W_BASE,
        'kind': 'production',
        'code_files': {'scripts/tests/test_a.py': 'a'},
        'new_files': {},
        'focused': None,
    }
    (w / 'def.json').write_bytes(json.dumps(d).encode('utf-8'))
    allowed = ['scripts/tests/test_a.py', 'scripts/tests/test_x.py', *q2.GENERATED]
    (w / 'plan.json').write_bytes(json.dumps({
        'task_id': 'T-INCOMPLETE',
        'allowed_paths': allowed,
        'required_paths': allowed,
    }).encode('utf-8'))
    (w / 'prompt.txt').write_bytes(b'incomplete focused prompt\n')
    import production_template
    spec = {
        'kind': 'production',
        'base_oid': _W_BASE,
        'task_id': 'T-INCOMPLETE',
        'focused': production_template.canonical_focused(d),
        'authors': {'scripts/tests/test_a.py': {'source': {'kind': 'ops'}}},
    }
    monkeypatch.setattr(q2.batch_runner, 'prompt_lines', lambda b: [])
    monkeypatch.setattr(q2.batch_runner, 'load_spec', lambda lines, task: spec)
    calls = []
    monkeypatch.setattr(q2.batch_sim, 'winemu_collect', lambda *a, **kw: calls.append(a))

    with pytest.raises(q2.DraftError, match='WINEMU_FOCUSED_INCOMPLETE'):
        q2.validate_focused_binding(w, w / 'def.json', w / 'prompt.txt', w / 'plan.json', _W_BASE)
    with pytest.raises(q2.DraftError, match='WINEMU_FOCUSED_INCOMPLETE'):
        q2.winemu_stage(w, w / 'def.json', w / 'prompt.txt', w / 'plan.json', _W_BASE, timeout=60)
    assert calls == []

# --- Beta 1 (D8 / TD-101): FINGERPRINT_TOOLS s1_registry & S1_REGISTRY_SUMMARY ---

def test_beta1_fingerprint_includes_s1_registry(tmp_path):
    assert 's1_registry.py' in q2.FINGERPRINT_TOOLS
    source = tmp_path / 'repo'
    source.mkdir()
    subprocess.run(['git', 'init', '-q', str(source)], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.name', 'Q2'], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.email', 'q2@example.test'], check=True)
    (source / 'x').write_bytes(b'\n')
    subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'base'], check=True)
    scripts_dir = tmp_path / 'scripts'
    scripts_dir.mkdir()
    for name in q2.FINGERPRINT_TOOLS:
        (scripts_dir / name).write_bytes(b'# ' + name.encode('utf-8') + b'\n')
    patch = tmp_path / 'x.patch'
    patch.write_bytes(b'patch')
    plan = tmp_path / 'plan.json'
    plan.write_bytes(b'{}')
    before = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w')
    (scripts_dir / 's1_registry.py').write_bytes(b'# mutated s1_registry\n')
    after = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w')
    assert before['TOOL_SHA256'] != after['TOOL_SHA256']
    assert before['CACHE_KEY_SHA256'] != after['CACHE_KEY_SHA256']


def test_beta1_s1_registry_summary_printed_when_present_and_omitted_when_absent(tmp_path):
    empty_repo = tmp_path / 'no_reg'
    empty_repo.mkdir()
    assert q2._collect_s1_registry_summary(empty_repo) is None

    cand_reg = Path(__file__).resolve().parents[2] / 'docs' / 'governance' / 's1-registry.json'
    if cand_reg.is_file():
        expected_total = len(json.loads(cand_reg.read_bytes().decode('utf-8'))['causes'])
        assert expected_total >= 26
        res = q2._collect_s1_registry_summary(Path(__file__).resolve().parents[2])
        assert res is not None
        data, lines = res
        assert data['total'] == expected_total
        assert any(l.startswith(f'S1_REGISTRY_SUMMARY total={expected_total}') for l in lines)


# --- Beta 2 (TD-008 / TD-101): FINGERPRINT_TOOLS & CAP_COUNT_SUMMARY ---

def test_beta2_fingerprint_and_cap_count_summary(tmp_path):
    for tool in ('s1_draft.py', 'cap_count.py'):
        assert tool in q2.FINGERPRINT_TOOLS
    source = tmp_path / 'repo'
    source.mkdir()
    subprocess.run(['git', 'init', '-q', str(source)], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.name', 'Q2'], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.email', 'q2@example.test'], check=True)
    (source / 'x').write_bytes(b'\n')
    subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'base'], check=True)
    scripts_dir = tmp_path / 'scripts'
    scripts_dir.mkdir()
    for name in q2.FINGERPRINT_TOOLS:
        (scripts_dir / name).write_bytes(b'# ' + name.encode('utf-8') + b'\n')
    patch = tmp_path / 'x.patch'
    patch.write_bytes(b'patch')
    plan = tmp_path / 'plan.json'
    plan.write_bytes(b'{}')
    base_fp = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w')
    for target in ('s1_draft.py', 'cap_count.py'):
        (scripts_dir / target).write_bytes(b'# mutated ' + target.encode('utf-8') + b'\n')
        mut_fp = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w2')
        assert mut_fp['TOOL_SHA256'] != base_fp['TOOL_SHA256']
        assert mut_fp['CACHE_KEY_SHA256'] != base_fp['CACHE_KEY_SHA256']
        (scripts_dir / target).write_bytes(b'# ' + target.encode('utf-8') + b'\n')

    assert q2._collect_cap_count_summary(tmp_path / 'missing') is None
    real_repo = Path(__file__).resolve().parents[2]
    if (real_repo / '.git').exists() and (real_repo / 'docs' / 'TASKBOARD.md').is_file():
        res = q2._collect_cap_count_summary(real_repo)
        assert res is not None
        data, lines = res
        assert data['d6']['source'] == 'repo'
        assert any(line.startswith('CAP_COUNT_D6 source=repo ') for line in lines)
        assert any(line.startswith('CAP_COUNT_CAP2 source=repo ') for line in lines)


# --- G7-b3b3-2 (TD-107): Non-blocking TODO_LEDGER_REVIEW summary ---

def test_b3b3_2_todo_ledger_review_summary_and_nonblocking(tmp_path, monkeypatch):
    missing_repo = tmp_path / 'no_ledger'
    missing_repo.mkdir()
    assert q2._collect_todo_ledger_review(missing_repo) is None

    cand = tmp_path / 'cand'
    (cand / 'docs').mkdir(parents=True)
    (cand / 'scripts').mkdir(parents=True)
    scripts_src = Path(__file__).resolve().parents[1]
    for name in ('taskboard_archive.py', 'history_guard.py'):
        (cand / 'scripts' / name).write_bytes((scripts_src / name).read_bytes())

    ledger_text = '\n'.join([
        '# 待辦清冊',
        '| 編號 | 來源批次紀錄 | 原標籤 | 事項 | 處置 | 依據或去處 |',
        '|---|---|---|---|---|---|',
        '| TD-001 | TASK-A | tag | rescheduled | 開放 | owner：G3；複查日 2020-01-01；複查日 2099-12-31 |',
        '| TD-002 | TASK-A | tag | overdue | 開放 | owner：G3；複查日 2020-02-01 |',
        '| TD-003 | TASK-A | tag | missing | 開放 | owner：G3；無日期 |',
        '',
    ])
    (cand / 'docs' / 'TODO-LEDGER.md').write_bytes(ledger_text.encode('utf-8'))

    res = q2._collect_todo_ledger_review(cand)
    assert res is not None
    data, lines = res
    assert data['open_total'] == 3
    assert [x['id'] for x in data['overdue']] == ['TD-002']
    assert [x['id'] for x in data['missing_review_date']] == ['TD-003']
    assert lines[0].startswith('TODO_LEDGER_REVIEW ')
    assert 'open=3 overdue=1 due_soon=0 missing=1' in lines[0]
    assert any(ln.startswith('TODO_LEDGER_OVERDUE id=TD-002 review_date=2020-02-01 ') for ln in lines)
    assert any(ln == 'TODO_LEDGER_MISSING_DATE id=TD-003' for ln in lines)

    monkeypatch.setattr(q2, 'cmd', lambda *a, **kw: (1, b'FAIL'))
    fail_data, fail_lines = q2._collect_todo_ledger_review(cand)
    assert fail_data['status'] == 'UNAVAILABLE'
    assert fail_lines == ['TODO_LEDGER_REVIEW status=UNAVAILABLE']

    monkeypatch.setattr(q2, 'cmd', lambda *a, **kw: (0, b'{bad json'))
    bad_data, bad_lines = q2._collect_todo_ledger_review(cand)
    assert bad_data == {'status': 'UNAVAILABLE', 'reason': 'PARSE_ERROR'}
    assert bad_lines == ['TODO_LEDGER_REVIEW status=UNAVAILABLE']


# --- TD-134: FINGERPRINT_TOOLS diff_ast_mutate.py ---

def test_td134_fingerprint_includes_diff_ast_mutate(tmp_path):
    assert 'diff_ast_mutate.py' in q2.FINGERPRINT_TOOLS
    source = tmp_path / 'repo'
    source.mkdir()
    subprocess.run(['git', 'init', '-q', str(source)], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.name', 'Q2'], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.email', 'q2@example.test'], check=True)
    (source / 'x').write_bytes(b'\n')
    subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'base'], check=True)
    scripts_dir = tmp_path / 'scripts'
    scripts_dir.mkdir()
    for name in q2.FINGERPRINT_TOOLS:
        (scripts_dir / name).write_bytes(b'# ' + name.encode('utf-8') + b'\n')
    patch = tmp_path / 'x.patch'
    patch.write_bytes(b'patch')
    plan = tmp_path / 'plan.json'
    plan.write_bytes(b'{}')
    base_fp = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w')
    (scripts_dir / 'diff_ast_mutate.py').write_bytes(b'# mutated diff_ast_mutate.py\n')
    mut_fp = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w2')
    assert mut_fp['TOOL_SHA256'] != base_fp['TOOL_SHA256']
    assert mut_fp['CACHE_KEY_SHA256'] != base_fp['CACHE_KEY_SHA256']

# --- TD-136b: FINGERPRINT_TOOLS dso_verify.py ---

def test_td136b_fingerprint_includes_dso_verify(tmp_path):
    assert 'dso_verify.py' in q2.FINGERPRINT_TOOLS
    source = tmp_path / 'repo'
    source.mkdir()
    subprocess.run(['git', 'init', '-q', str(source)], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.name', 'Q2'], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.email', 'q2@example.test'], check=True)
    (source / 'x').write_bytes(b'\n')
    subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'base'], check=True)
    scripts_dir = tmp_path / 'scripts'
    scripts_dir.mkdir()
    for name in q2.FINGERPRINT_TOOLS:
        (scripts_dir / name).write_bytes(b'# ' + name.encode('utf-8') + b'\n')
    patch = tmp_path / 'x.patch'
    patch.write_bytes(b'patch')
    plan = tmp_path / 'plan.json'
    plan.write_bytes(b'{}')
    base_fp = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w')
    (scripts_dir / 'dso_verify.py').write_bytes(b'# mutated dso_verify.py\n')
    mut_fp = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w2')
    assert mut_fp['TOOL_SHA256'] != base_fp['TOOL_SHA256']
    assert mut_fp['CACHE_KEY_SHA256'] != base_fp['CACHE_KEY_SHA256']


def test_nb13_merge_winemu_junit_and_receipt_roundtrip_no_mocks(tmp_path):
    """NB13: real _merge_winemu_junit_strict and winemu receipt roundtrip without monkeypatch."""
    g1 = tmp_path / 'g1.xml'
    g2 = tmp_path / 'g2.xml'
    g1.write_text(
        '<?xml version="1.0" encoding="utf-8"?><testsuite name="pytest" tests="1" failures="0" errors="0" skipped="0">'
        '<testcase classname="scripts.tests.test_a" name="test_1"/></testsuite>',
        encoding='utf-8', newline='\n',
    )
    g2.write_text(
        '<?xml version="1.0" encoding="utf-8"?><testsuite name="pytest" tests="1" failures="0" errors="0" skipped="0">'
        '<testcase classname="scripts.tests.test_b" name="test_2"/></testsuite>',
        encoding='utf-8', newline='\n',
    )
    merged = tmp_path / 'merged.xml'
    q2._merge_winemu_junit_strict(
        [('g1', g1, ['scripts/tests/test_a.py'], 0), ('g2', g2, ['scripts/tests/test_b.py'], 0)],
        merged,
        ['scripts/tests/test_a.py', 'scripts/tests/test_b.py'],
    )
    assert merged.read_bytes().startswith(b'<?xml')
    parsed = q2.parse_junit_xml(merged, 0, ['scripts/tests/test_a.py', 'scripts/tests/test_b.py'])
    assert parsed['tests'] == 2 and parsed['failures'] == 0 and parsed['errors'] == 0

    with pytest.raises(q2.DraftError, match='WINEMU_PYTEST_NONTEST_EXIT'):
        q2._merge_winemu_junit_strict([('g1', g1, ['scripts/tests/test_a.py'], 2)], merged, ['scripts/tests/test_a.py'])
    with pytest.raises(q2.DraftError, match='WINEMU_NODE_ID_COLLISION'):
        q2._merge_winemu_junit_strict(
            [('g1', g1, ['scripts/tests/test_a.py'], 0), ('g2', g1, ['scripts/tests/test_a.py'], 0)],
            merged,
            ['scripts/tests/test_a.py'],
        )

    wrec = q2.affected_tests.build_winemu_receipt(
        base_oid='1' * 40, author_tree_oid='2' * 40,
        author_paths=['scripts/draft_precheck.py'],
        pytest_args=['-q', '-rs', 'scripts/tests/test_a.py'],
        parsed_candidate={'tests': 2, 'failures': 0, 'errors': 0, 'junit_sha256': parsed['junit_sha256'], 'elapsed_sec': 0.5},
    )
    rp = q2.affected_tests.write_winemu_receipt(tmp_path / 'winemu-candidate-receipt.json', wrec)
    ver = q2.affected_tests.verify_winemu_receipt(
        rp, expected_base_oid='1' * 40, expected_author_tree_oid='2' * 40,
        expected_author_paths=['scripts/draft_precheck.py'],
        expected_pytest_args=['-q', '-rs', 'scripts/tests/test_a.py'],
    )
    assert ver['kind'] == 'winemu' and ver['tests_count'] == 2 and ver['junit_sha256'] == parsed['junit_sha256']


def test_r56_nb25_draft_precheck_passes_cand_repo_root(tmp_path, monkeypatch):
    work = tmp_path / 'w_nb25_dp'
    cand = work / 'candclone'
    (cand / 'scripts' / 'tests').mkdir(parents=True)
    (work / 'plan.json').write_text('{"allowed_paths": ["scripts/affected_tests.py"]}', encoding='utf-8', newline='\n')
    ar = tmp_path / 'ar.json'
    ar.write_text('{}', encoding='utf-8', newline='\n')
    mg = tmp_path / 'mg.json'
    mg.write_text('{}', encoding='utf-8', newline='\n')
    seen_rr = []
    monkeypatch.setattr(q2.affected_tests, 'compute_author_tree_oid', lambda *a, **kw: 't' * 40)
    def _spy(path, **kw):
        seen_rr.append(kw.get('repo_root'))
        return {'status': 'PASS', 'scope': 'AFFECTED', 'selected_files': ['scripts/tests/test_a.py']}
    monkeypatch.setattr(q2.affected_tests, 'verify_affected_receipt', _spy)
    import aud_pipeline as ap
    monkeypatch.setattr(ap, 'verify_mutate_gate_receipt', lambda *a, **kw: {'status': 'PASS'})
    monkeypatch.setattr(q2, 'assert_baseclone', lambda *a, **kw: 'b' * 40)
    monkeypatch.setattr(q2, '_build_verify_all_env', lambda *a, **kw: {})
    monkeypatch.setattr(q2, '_run_or_load_base_verify', lambda *a, **kw: (0, {'FAIL_IDS': [], 'FAILED_GATES': [], 'LOG_SHA256': 'a'}, {'status': 'HIT'}))
    monkeypatch.setattr(q2, '_run_verify_clone', lambda *a, **kw: (0, {'FAIL_IDS': [], 'FAILED_GATES': [], 'LOG_SHA256': 'b'}, None))
    monkeypatch.setattr(q2, 'classify_base_candidate', lambda *a, **kw: 'VERIFY_ALL_PASS')
    det, _ = q2._run_base_diff_verify_all(work, 'b' * 40, {}, gate4_mode='grouped', groups_n=4, eff_timeout=120, cache_dir=tmp_path, affected_receipt=ar, mutate_gate_receipt=mg)
    assert seen_rr == [cand] and det['AFFECTED_FAST']['reason_code'] == 'REUSED_RECEIPT'


def test_c3_draft_precheck_requires_mutate_gate_receipt_when_not_synthetic(tmp_path, monkeypatch):
    work = tmp_path / 'w_c3_dp'
    (work / 'candclone' / 'scripts' / 'tests').mkdir(parents=True)
    (work / 'plan.json').write_text('{"allowed_paths": ["scripts/affected_tests.py"]}', encoding='utf-8', newline='\n')
    monkeypatch.setattr(q2.affected_tests, 'compute_author_tree_oid', lambda *a, **kw: 't' * 40)
    monkeypatch.setattr(q2, 'assert_baseclone', lambda *a, **kw: 'b' * 40)
    with pytest.raises(q2.DraftError, match='MUTATE_GATE_RECEIPT_MISSING'):
        q2._run_base_diff_verify_all(work, 'b' * 40, {}, gate4_mode='grouped', groups_n=4, eff_timeout=120, cache_dir=tmp_path)
    # Invalid receipt raises its exact reason code
    bad_mg = tmp_path / 'bad_mg.json'
    bad_mg.write_text('{"schema_version": 99}', encoding='utf-8', newline='\n')
    with pytest.raises(q2.DraftError, match='MUTATE_GATE_BINDING_MISMATCH'):
        q2._run_base_diff_verify_all(work, 'b' * 40, {}, gate4_mode='grouped', groups_n=4, eff_timeout=120, cache_dir=tmp_path, mutate_gate_receipt=bad_mg)
    # synthetic=True bypasses mutate gate requirement
    monkeypatch.setattr(q2, '_build_verify_all_env', lambda *a, **kw: {})
    monkeypatch.setattr(q2, '_run_or_load_base_verify', lambda *a, **kw: (0, {'FAIL_IDS': [], 'FAILED_GATES': [], 'LOG_SHA256': 'a'}, {'status': 'HIT'}))
    monkeypatch.setattr(q2, '_run_verify_clone', lambda *a, **kw: (0, {'FAIL_IDS': [], 'FAILED_GATES': [], 'LOG_SHA256': 'b'}, None))
    monkeypatch.setattr(q2, 'classify_base_candidate', lambda *a, **kw: 'VERIFY_ALL_PASS')
    det_syn, _ = q2._run_base_diff_verify_all(work, 'b' * 40, {}, gate4_mode='grouped', groups_n=4, eff_timeout=120, cache_dir=tmp_path, synthetic=True)
    assert det_syn['AFFECTED_FAST']['reason_code'] == 'COVERED_BY_FULL_VERIFY_ALL'

    # Auto-discovery from work/mutate_gate_receipt.json & affected_receipt.parent/mutate_gate_receipt.json, plus author.patch detection
    import aud_pipeline as ap
    seen_mg_kw = []
    monkeypatch.setattr(ap, 'verify_mutate_gate_receipt', lambda p, **kw: (seen_mg_kw.append((Path(p), kw.get('patch_path'))), {'status': 'PASS'})[1])
    mg_work = work / ap.MUTATE_GATE_RECEIPT_FILENAME
    mg_work.write_text('{}', encoding='utf-8', newline='\n')
    q2._run_base_diff_verify_all(work, 'b' * 40, {}, gate4_mode='grouped', groups_n=4, eff_timeout=120, cache_dir=tmp_path)
    assert seen_mg_kw[-1] == (mg_work, None)
    mg_work.unlink()

    ar_dir = tmp_path / 'ar_dir'
    ar_dir.mkdir()
    ar_f = ar_dir / 'ar.json'
    ar_f.write_text('{}', encoding='utf-8', newline='\n')
    mg_ar_dir = ar_dir / ap.MUTATE_GATE_RECEIPT_FILENAME
    mg_ar_dir.write_text('{}', encoding='utf-8', newline='\n')
    monkeypatch.setattr(q2.affected_tests, 'verify_affected_receipt', lambda *a, **kw: {'status': 'PASS', 'scope': 'AFFECTED', 'selected_files': []})
    q2._run_base_diff_verify_all(work, 'b' * 40, {}, gate4_mode='grouped', groups_n=4, eff_timeout=120, cache_dir=tmp_path, affected_receipt=ar_f)
    assert seen_mg_kw[-1] == (mg_ar_dir, None)

    # author.patch overrides docs-only plan.json & passes patch_path
    (work / 'plan.json').write_text('{"allowed_paths": ["docs/a.md"]}', encoding='utf-8', newline='\n')
    patch_f = work / 'author.patch'
    patch_f.write_text('diff --git a/scripts/m.py b/scripts/m.py\n+++ b/scripts/m.py\n', encoding='utf-8', newline='\n')
    seen_mg_kw.clear()
    q2._run_base_diff_verify_all(work, 'b' * 40, {}, gate4_mode='grouped', groups_n=4, eff_timeout=120, cache_dir=tmp_path, affected_receipt=ar_f)
    assert seen_mg_kw[-1] == (mg_ar_dir, patch_f)
    patch_f.unlink()

    # docs-only affected_receipt without mutate_gate_receipt still succeeds (need_mg=False), even when work/mutate_gate_receipt.json exists
    mg_ar_dir.unlink()
    mg_work.write_text('{}', encoding='utf-8', newline='\n')
    seen_mg_kw.clear()
    tree_calls = []
    monkeypatch.setattr(q2.affected_tests, 'compute_author_tree_oid', lambda *a, **kw: (tree_calls.append(1) or 't' * 40))
    q2._run_base_diff_verify_all(work, 'b' * 40, {}, gate4_mode='grouped', groups_n=4, eff_timeout=120, cache_dir=tmp_path, affected_receipt=ar_f)
    assert tree_calls == [1] and seen_mg_kw == []

    # Explicit mutate_gate_receipt takes precedence over decoy work/mutate_gate_receipt.json; affected_receipt=None + need_mg=True still computes author_tree_oid
    (work / 'plan.json').write_text('{"allowed_paths": ["scripts/affected_tests.py"]}', encoding='utf-8', newline='\n')
    explicit_mg = tmp_path / 'explicit_mg.json'
    explicit_mg.write_text('{}', encoding='utf-8', newline='\n')
    seen_mg_tree = []
    monkeypatch.setattr(ap, 'verify_mutate_gate_receipt', lambda p, **kw: (seen_mg_tree.append((Path(p), kw.get('author_tree_oid'))), {'status': 'PASS'})[1])
    tree_calls.clear()
    q2._run_base_diff_verify_all(work, 'b' * 40, {}, gate4_mode='grouped', groups_n=4, eff_timeout=120, cache_dir=tmp_path, mutate_gate_receipt=explicit_mg)
    assert tree_calls == [1] and seen_mg_tree == [(explicit_mg, 't' * 40)]
    monkeypatch.setattr(ap, 'verify_mutate_gate_receipt', lambda p, **kw: (seen_mg_kw.append((Path(p), kw.get('patch_path'))), {'status': 'PASS'})[1])

    # Explicit nonexistent mutate_gate_receipt fails even when synthetic=True; synthetic=True with mutatable plan ignores work/mutate_gate_receipt.json
    (work / 'plan.json').write_text('{"allowed_paths": ["scripts/affected_tests.py"]}', encoding='utf-8', newline='\n')
    mg_work.write_text('{}', encoding='utf-8', newline='\n')
    seen_mg_kw.clear()
    q2._run_base_diff_verify_all(work, 'b' * 40, {}, gate4_mode='grouped', groups_n=4, eff_timeout=120, cache_dir=tmp_path, synthetic=True)
    assert seen_mg_kw == []
    with pytest.raises(q2.DraftError, match='MUTATE_GATE_RECEIPT_MISSING'):
        q2._run_base_diff_verify_all(work, 'b' * 40, {}, gate4_mode='grouped', groups_n=4, eff_timeout=120, cache_dir=tmp_path, synthetic=True, mutate_gate_receipt=tmp_path / 'nope.json')
    q2._run_base_diff_verify_all(work, 'b' * 40, {}, gate4_mode='grouped', groups_n=4, eff_timeout=120, cache_dir=tmp_path, synthetic=True, mutate_gate_receipt=mg_work)
    assert len(seen_mg_kw) == 1

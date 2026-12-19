"""D9 batch 1: grouped concurrent execution of the unit-test gate (scripts/gate4_groups.py).

Commitment -> test table (E27):
  C1 only the local runner gate enables grouping, CI and collect-only never      test_requested_*
  C2 group count N = min(4, cpu // 2), below 2 the sequential command runs        test_group_count_*, test_run_grouped_returns_none_*
  C3 deterministic LPT plan, crowd-sensitive files alone, default weights          test_plan_*
  C4 own basetemp / no cache / own JUnit per process                               test_command_*
  C5 any failing, timed-out or unlaunchable process fails the gate                 test_fault_*
  C6 counted tests must equal collected tests (missing or extra test fails)        test_fault_count_*, test_collect_*
  C7 internal deadline below the runner limit, nothing runs after it               test_fault_deadline_*
  C8 output order and progress lines                                              test_output_*
  C9 verify_all hook: grouped result used, None falls back, CI table unchanged     test_verify_all_*
  C10 real processes end to end (pass, failing group, missing JUnit)               test_real_*
  C11 calibration of the timing table                                              test_calibrate_*
"""
import ast
import json
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import pytest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(TESTS_DIR, '..', '..'))
for _p in (TESTS_DIR, os.path.join(REPO_ROOT, 'scripts')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import gate4_groups as g  # noqa: E402
import verify_all  # noqa: E402
from test_child_pytest_helper import normalize_path  # noqa: E402

FILES = ['scripts/tests/test_%s.py' % n for n in ('a', 'b', 'c', 'd', 'e', 'f', 'g', 'h')]
SEQ = ('scripts/tests/test_a.py',)
CMD = [sys.executable, '-m', 'pytest', 'scripts/tests', '-q', '--durations=25']


def nodeids(per_file=2):
    return ['%s::test_%d' % (f, i) for f in FILES for i in range(per_file)]


def collect_text(ids, declared=None):
    n = len(ids) if declared is None else declared
    return '\n'.join(ids) + '\n\n%d tests collected in 0.10s\n' % n


def write_junit(path, tests, failures=0, errors=0, skipped=0, cases=()):
    """JUnit file: suite counts as given, one test case per entry of `cases` (a module path such as scripts/tests/x.py)."""
    root = ET.Element('testsuites')
    suite = ET.SubElement(root, 'testsuite', name='pytest', tests=str(tests), failures=str(failures), errors=str(errors),
                          skipped=str(skipped))
    for i, case in enumerate(cases):
        ET.SubElement(suite, 'testcase', classname=case[:-3].replace('/', '.'), name='test_%d' % i)
    ET.ElementTree(root).write(path)


class FakeRunner:
    """Stands in for run_bounded: `per_name` maps a process name (seq, g1, ...) to overrides."""

    def __init__(self, ids, per_name=None, collect_override=None, clock=None):
        self.ids = ids
        self.per_name = per_name or {}
        self.collect_override = collect_override
        self.calls = []
        self.clock = clock
        self.cmds = {}

    def __call__(self, cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None, **kw):
        self.calls.append((list(cmd), timeout))
        if '--collect-only' in cmd:
            res = self.collect_override if self.collect_override is not None else SimpleNamespace(
                returncode=0, timed_out=False, launch_error=None,
                stdout=collect_text(self.ids).encode(), stderr=b'', kill_status='NOT_NEEDED')
            if capture_path:
                with open(capture_path, 'wb') as ch:
                    ch.write(res.stdout)
            return res
        name = os.path.basename(cmd[cmd.index('--basetemp') + 1])[len('bt-'):]
        self.cmds[name] = list(cmd)
        files = [a for a in cmd if a.endswith('.py')]
        n_tests = sum(1 for i in self.ids if i.split('::')[0] in files)
        own_cases = [i.split('::')[0] for i in self.ids if i.split('::')[0] in files]
        spec = dict(rc=0, tests=n_tests, failures=0, errors=0, skipped=0, timed_out=False, launch_error=None,
                    junit=True, out=name + ' output\n', advance=0.0, cases=own_cases)
        spec.update(self.per_name.get(name, {}))
        if self.clock is not None:
            self.clock.now += spec['advance']
        if spec['junit']:
            write_junit(cmd[cmd.index('--junitxml') + 1], spec['tests'], spec['failures'], spec['errors'], spec['skipped'],
                        spec['cases'])
        if capture_path:
            with open(capture_path, 'wb') as ch:
                ch.write(spec['out'].encode())
        return SimpleNamespace(returncode=spec['rc'], timed_out=spec['timed_out'], launch_error=spec['launch_error'],
                               stdout=spec['out'].encode(), stderr=b'', kill_status='NOT_NEEDED')


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def run(runner, tmp_path, cpu=8, **kw):
    lines = []
    kw.setdefault('timings_path', str(tmp_path / 'none.json'))
    kw.setdefault('sequential', SEQ)
    kw.setdefault('heartbeat_sec', 0)
    rc = g.run_grouped(CMD, {}, str(tmp_path), cpu_count=cpu, runner=runner, out=lines.append,
                       tmp_parent=str(tmp_path), **kw)
    return rc, '\n'.join(lines)


# ---- Fast unit tests (MUST precede any test with 'full'/'slow'/'e2e' per TD-153 (1)) ----
def test_fast_unit_is_path_inside_handles_equal_child_sibling_and_cross_drive(tmp_path, monkeypatch):
    p = normalize_path(tmp_path / 'parent')
    p.mkdir()
    assert g._is_path_inside(p, p)
    assert g._is_path_inside(p / 'sub', p)
    assert not g._is_path_inside(normalize_path(tmp_path / 'parent2'), p)
    assert g._is_path_inside('C:\\a', 'D:\\b') is False
    monkeypatch.setattr(os.path, 'commonpath', lambda _paths: (_ for _ in ()).throw(ValueError('cross')))
    assert g._is_path_inside(p, p) is False


def test_fast_unit_resolve_preserve_dir_precedence_and_rejections(tmp_path, monkeypatch):
    tp = normalize_path(tmp_path / 'work_tmp')
    tp.mkdir()
    ext = normalize_path(tmp_path / 'ext_failed')
    ext.mkdir()
    env = {'TEMP': str(normalize_path(tmp_path / 'host_tmp')), g.FAILED_PRESERVE_ENV: str(ext)}
    # Explicit preserve_dir wins over env
    p1 = normalize_path(tmp_path / 'explicit')
    assert g._resolve_preserve_dir(env, str(p1), str(tp)) == (os.path.abspath(str(p1)), None)
    # Env var wins over TEMP
    assert g._resolve_preserve_dir(env, None, str(tp)) == (os.path.abspath(str(ext)), None)
    # tmp_parent=None allowed
    assert g._resolve_preserve_dir({}, str(ext), None) == (os.path.abspath(str(ext)), None)
    # 4-tier fallback chain: TEMP > TMP > TMPDIR > tempfile.gettempdir()
    t1 = str(normalize_path(tmp_path / 't1'))
    t2 = str(normalize_path(tmp_path / 't2'))
    t3 = str(normalize_path(tmp_path / 't3'))
    t4 = str(normalize_path(tmp_path / 't4'))
    assert g._resolve_preserve_dir({'TEMP': t1, 'TMP': t2, 'TMPDIR': t3}, None, str(tp)) == (os.path.abspath(os.path.join(t1, g.FAILED_PRESERVE_SUBDIR)), None)
    assert g._resolve_preserve_dir({'TMP': t2, 'TMPDIR': t3}, None, str(tp)) == (os.path.abspath(os.path.join(t2, g.FAILED_PRESERVE_SUBDIR)), None)
    assert g._resolve_preserve_dir({'TMPDIR': t3}, None, str(tp)) == (os.path.abspath(os.path.join(t3, g.FAILED_PRESERVE_SUBDIR)), None)
    monkeypatch.setattr(tempfile, 'gettempdir', lambda: t4)
    assert g._resolve_preserve_dir({}, None, str(tp)) == (os.path.abspath(os.path.join(t4, g.FAILED_PRESERVE_SUBDIR)), None)
    monkeypatch.undo()
    # Non-str, empty, whitespace-only rejected as UNWRITABLE
    assert g._resolve_preserve_dir({}, 123, str(tp)) == (None, 'UNWRITABLE')
    assert g._resolve_preserve_dir({}, '', str(tp)) == (None, 'UNWRITABLE')
    assert g._resolve_preserve_dir({}, '   ', str(tp)) == (None, 'UNWRITABLE')
    # Overlap with tmp_parent rejected as TMP_OVERLAP
    assert g._resolve_preserve_dir({}, str(tp), str(tp)) == (None, 'TMP_OVERLAP')
    assert g._resolve_preserve_dir({}, str(tp / 'sub'), str(tp)) == (None, 'TMP_OVERLAP')
    # Existing regular file or symlinked dir rejected as UNWRITABLE
    reg = normalize_path(tmp_path / 'reg_file')
    reg.write_bytes(b'x')
    assert g._resolve_preserve_dir({}, str(reg), str(tp)) == (None, 'UNWRITABLE')
    monkeypatch.setattr(os.path, 'islink', lambda p: str(p) == str(ext))
    assert g._resolve_preserve_dir({}, str(ext), str(tp)) == (None, 'UNWRITABLE')


def test_fast_unit_evict_failed_preserve_dir_caps(tmp_path, monkeypatch):
    base = normalize_path(tmp_path / 'evict_base')
    base.mkdir()
    # Boundary on incoming_bytes > max_total_bytes (== succeeds, +1 fails)
    assert g._evict_failed_preserve_dir(str(base), 50, max_runs=2, max_total_bytes=50) is True
    assert g._evict_failed_preserve_dir(str(base), 51, max_runs=2, max_total_bytes=50) is False
    # Unrelated directory and non-dir matching prefix must be ignored and survive
    keep_dir = base / 'keep_other_dir'
    keep_dir.mkdir()
    (keep_dir / 'note.txt').write_bytes(b'Z' * 100)
    prefix_file = base / (g.FAILED_RUN_PREFIX + 'notadir')
    prefix_file.write_bytes(b'Z' * 100)
    # Exact boundary total + incoming == max_total_bytes triggers 0 evictions (kills size=0->1 & > -> >=)
    d0 = base / (g.FAILED_RUN_PREFIX + '20260101T000001Z-1-0001')
    d1 = base / (g.FAILED_RUN_PREFIX + '20260101T000002Z-1-0002')
    for idx, d in enumerate((d0, d1)):
        d.mkdir()
        (d / 'sub').mkdir()
        (d / 'sub' / 'a.out').write_bytes(b'X' * 15)
        os.utime(d, (1000 + idx * 10, 1000 + idx * 10))
    assert g._evict_failed_preserve_dir(str(base), 20, max_runs=5, max_total_bytes=50) is True
    assert d0.exists() and d1.exists()
    # Multi-dir partial eviction by mtime even when oldest name sorts LAST lexicographically
    d_old = base / (g.FAILED_RUN_PREFIX + 'z_oldest')
    d_old.mkdir()
    (d_old / 'f.out').write_bytes(b'Y' * 20)
    os.utime(d_old, (500, 500))
    # Total is 15 + 15 + 20 = 50; incoming = 20, max_total = 60 -> evicts ONLY d_old
    orig_scandir = os.scandir
    orig_walk = os.walk
    scandir_flags = []
    class CheckedEntry:
        def __init__(self, inner):
            self._inner = inner
            self.name = inner.name
            self.path = inner.path
        def is_dir(self, *a, **kw):
            assert kw.get('follow_symlinks') is False
            scandir_flags.append(('is_dir', kw.get('follow_symlinks')))
            return self._inner.is_dir(*a, **kw)
        def stat(self, *a, **kw):
            assert kw.get('follow_symlinks') is False
            scandir_flags.append(('stat', kw.get('follow_symlinks')))
            return self._inner.stat(*a, **kw)
    class CheckedScandir:
        def __init__(self, ctx):
            self._ctx = ctx
        def __enter__(self):
            entries = sorted(list(self._ctx.__enter__()), key=lambda e: e.stat(follow_symlinks=False).st_mtime_ns, reverse=True)
            return [CheckedEntry(e) for e in entries]
        def __exit__(self, *exc):
            return self._ctx.__exit__(*exc)
    monkeypatch.setattr(os, 'scandir', lambda p: CheckedScandir(orig_scandir(p)) if os.path.normcase(str(p)) == os.path.normcase(str(base)) else orig_scandir(p))
    def checked_walk(top, **kw):
        if 'onerror' not in kw:
            assert kw.get('followlinks') is False
            scandir_flags.append(('walk', kw.get('followlinks')))
        return orig_walk(top, **kw)
    monkeypatch.setattr(os, 'walk', checked_walk)
    assert g._evict_failed_preserve_dir(str(base), 20, max_runs=10, max_total_bytes=60) is True
    monkeypatch.undo()
    assert not d_old.exists() and d0.exists() and d1.exists()
    assert keep_dir.exists() and prefix_file.is_file()
    assert ('is_dir', False) in scandir_flags and ('stat', False) in scandir_flags and ('walk', False) in scandir_flags


def test_fast_unit_preserve_failed_artifacts_and_run_branches(tmp_path, monkeypatch):
    import threading
    work = normalize_path(tmp_path / 'work')
    work.mkdir()
    # Direct _preserve_failed_artifacts checks: return value, manifest fields, exact boundary, reparse skip, size_cap with manifest
    src_root = normalize_path(tmp_path / 'src_root')
    src_root.mkdir()
    (src_root / 'g1.xml').write_bytes(b'<testsuite tests="1" failures="1"/>')
    (src_root / 'g1.out').write_bytes(b'12345')
    (src_root / 'g2.out').write_bytes(b'123456')  # exceeds max_file_bytes=5
    (src_root / 'dir.out').mkdir()
    pdir = normalize_path(tmp_path / 'direct_pdir')
    lines = []
    before_seq = g._PRESERVE_SEQ
    rd1 = g._preserve_failed_artifacts(str(src_root), {}, str(pdir), str(work), ['g1'], ['g1:EXIT_1'], lines.append,
                                       max_file_bytes=100, max_total_bytes=4096)
    assert isinstance(rd1, str) and os.path.isdir(rd1) and g._PRESERVE_SEQ == before_seq + 1
    assert lines == ['GATE4_FAILED_ARTIFACTS_SAVED dir=' + rd1]
    m1 = json.loads((normalize_path(rd1) / 'manifest.json').read_text(encoding='utf-8'))
    assert m1['schema_version'] == 1 and m1['truncated'] is False
    assert {f['name']: (f['bytes'], f['sha256']) for f in m1['files']} == {
        'g1.xml': (len(b'<testsuite tests="1" failures="1"/>'), g.hashlib.sha256(b'<testsuite tests="1" failures="1"/>').hexdigest()),
        'g1.out': (5, g.hashlib.sha256(b'12345').hexdigest()),
    }
    # Second call into existing base_dir succeeds (exist_ok=True), increments seq strictly, and enforces > (not >=)
    rd2 = g._preserve_failed_artifacts(str(src_root), {}, str(pdir), str(work), ['g1', 'g2'], ['g1:EXIT_1'], lines.append,
                                       max_file_bytes=5, max_total_bytes=4096)
    assert isinstance(rd2, str) and rd2 != rd1 and g._PRESERVE_SEQ == before_seq + 2
    seq1 = int(os.path.basename(rd1).rsplit('-', 1)[1])
    seq2 = int(os.path.basename(rd2).rsplit('-', 1)[1])
    assert seq2 == seq1 + 1
    m2 = json.loads((normalize_path(rd2) / 'manifest.json').read_text(encoding='utf-8'))
    assert m2['truncated'] is True and any(x['name'] == 'g2.out' for x in m2['skipped_large'])
    assert [f['name'] for f in m2['files']] == ['g1.out']
    # Non-regular directory & reparse-attribute XML skipped, while st_file_attributes=None is still saved
    (src_root / 'g3.xml').mkdir()
    orig_lstat = os.lstat
    class ReparseStat:
        def __init__(self, st, attr):
            self.st_mode = st.st_mode
            self.st_size = st.st_size
            self.st_file_attributes = attr
    monkeypatch.setattr(os, 'lstat', lambda p: ReparseStat(orig_lstat(p), (getattr(orig_lstat(p), 'st_file_attributes', 0) or 0) | g.WIN_REPARSE_ATTR) if os.path.basename(str(p)) == 'g1.xml' else orig_lstat(p))
    rd3 = g._preserve_failed_artifacts(str(src_root), {}, str(pdir), str(work), ['g1', 'g3'], ['g1:EXIT_1'], lambda _x: None,
                                       max_file_bytes=65536, max_total_bytes=131072)
    monkeypatch.undo()
    m3 = json.loads((normalize_path(rd3) / 'manifest.json').read_text(encoding='utf-8'))
    assert m3['truncated'] is False and m3['skipped_large'] == [] and [f['name'] for f in m3['files']] == ['g1.out']
    for good_attr in (None, 0x20):
        monkeypatch.setattr(os, 'lstat', lambda p, _a=good_attr: ReparseStat(orig_lstat(p), _a) if os.path.basename(str(p)) == 'g1.xml' else orig_lstat(p))
        rd3_ok = g._preserve_failed_artifacts(str(src_root), {}, str(pdir), str(work), ['g1'], ['g1:EXIT_1'], lambda _x: None,
                                              max_file_bytes=100, max_total_bytes=4096)
        monkeypatch.undo()
        m3_ok = json.loads((normalize_path(rd3_ok) / 'manifest.json').read_text(encoding='utf-8'))
        assert {f['name'] for f in m3_ok['files']} == {'g1.xml', 'g1.out'}
    # Manifest bytes push incoming_bytes over cap (payload=5 <= cap=50 < payload + manifest)
    lines_cap = []
    rd_cap = g._preserve_failed_artifacts(str(src_root), {}, str(pdir), str(work), ['g1'], ['g1:EXIT_1'], lines_cap.append,
                                          max_file_bytes=5, max_total_bytes=50)
    assert rd_cap is None and lines_cap == ['GATE4_FAILED_ARTIFACTS_UNAVAILABLE reason=SIZE_CAP']

    # Fast FakeRunner branches in _run
    p_pass = normalize_path(tmp_path / 'run_pass')
    lines_pass = []
    rc_pass = g.run_grouped(CMD, {}, str(work), cpu_count=8, runner=FakeRunner(nodeids()), out=lines_pass.append,
                            tmp_parent=str(work), timings_path=str(work / 'none.json'), sequential=SEQ, heartbeat_sec=0,
                            preserve_dir=str(p_pass))
    assert rc_pass == 0 and not p_pass.exists() and 'GATE4_FAILED_ARTIFACTS_' not in '\n'.join(lines_pass)

    # Single-group isolated failure modes on g2 (seq, g1, g3, g4 pass)
    failure_specs = [
        ('rc_and_fail', dict(rc=1, failures=1)),
        ('nonzero_rc_only', dict(rc=3, failures=0, errors=0, junit=True)),
        ('failures_with_rc0', dict(rc=0, failures=1, errors=0, junit=True)),
        ('junit_missing_only', dict(rc=0, failures=0, junit=False)),
        ('timed_out_only', dict(rc=0, timed_out=True, launch_error=None, junit=True)),
        ('launch_err_only', dict(rc=None, launch_error='OSError', timed_out=False, junit=True)),
    ]
    for label, over in failure_specs:
        pd = normalize_path(tmp_path / ('pd_' + label))
        ls = []
        rc = g.run_grouped(CMD, {}, str(work), cpu_count=8, runner=FakeRunner(nodeids(), {'g2': over}), out=ls.append,
                           tmp_parent=str(work), timings_path=str(work / 'none.json'), sequential=SEQ, heartbeat_sec=0,
                           preserve_dir=str(pd))
        assert rc == 1, label
        sd = next(pd.iterdir())
        mf = json.loads((sd / 'manifest.json').read_text(encoding='utf-8'))
        assert mf['failed_groups'] == ['g2'], (label, mf)
        assert not (sd / 'collect.out').exists() and not (sd / 'g1.out').exists(), label

    # COLLECT_COUNT_MISMATCH preserves collect.out with include_collect=True
    pd_ccm = normalize_path(tmp_path / 'pd_ccm')
    ccm_override = SimpleNamespace(returncode=0, timed_out=False, launch_error=None,
                                   stdout=collect_text(nodeids(), declared=len(nodeids()) + 1).encode(),
                                   stderr=b'', kill_status='NOT_NEEDED')
    ls_ccm = []
    rc_ccm = g.run_grouped(CMD, {}, str(work), cpu_count=8, runner=FakeRunner(nodeids(), collect_override=ccm_override),
                           out=ls_ccm.append, tmp_parent=str(work), timings_path=str(work / 'none.json'),
                           sequential=SEQ, heartbeat_sec=0, preserve_dir=str(pd_ccm))
    assert rc_ccm == 1 and 'COLLECT_COUNT_MISMATCH' in '\n'.join(ls_ccm)
    assert (next(pd_ccm.iterdir()) / 'collect.out').is_file()

    # COUNT_MISMATCH (no single group failed) preserves collect.out and all groups
    pd_cm = normalize_path(tmp_path / 'pd_cm')
    rc_cm = g.run_grouped(CMD, {}, str(work), cpu_count=8, runner=FakeRunner(nodeids(), {'g2': dict(tests=99)}), out=lambda _x: None,
                          tmp_parent=str(work), timings_path=str(work / 'none.json'), sequential=SEQ, heartbeat_sec=0,
                          preserve_dir=str(pd_cm))
    assert rc_cm == 1
    sd_cm = next(pd_cm.iterdir())
    assert (sd_cm / 'collect.out').is_file() and (sd_cm / 'g1.xml').is_file() and (sd_cm / 'g2.xml').is_file()

    # NO_RESULT when g2 worker raises before storing result
    base_fr = FakeRunner(nodeids())
    def crashing_runner(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None, **kw):
        if '--basetemp' in cmd and os.path.basename(cmd[cmd.index('--basetemp') + 1]) == 'bt-g2':
            raise RuntimeError('synthetic worker crash')
        return base_fr(cmd, cwd, timeout, env=env, merge_stderr=merge_stderr, capture_path=capture_path)
    monkeypatch.setattr(threading, 'excepthook', lambda _args: None)
    pd_nr = normalize_path(tmp_path / 'pd_no_result')
    ls_nr = []
    rc_nr = g.run_grouped(CMD, {}, str(work), cpu_count=8, runner=crashing_runner, out=ls_nr.append,
                          tmp_parent=str(work), timings_path=str(work / 'none.json'), sequential=SEQ, heartbeat_sec=0,
                          preserve_dir=str(pd_nr))
    assert rc_nr == 1 and 'g2:NO_RESULT' in '\n'.join(ls_nr)
    sd_nr = next(pd_nr.iterdir())
    assert json.loads((sd_nr / 'manifest.json').read_text(encoding='utf-8'))['failed_groups'] == ['g2']
    assert not (sd_nr / 'collect.out').exists()


def test_fast_unit_gate_report_compat_with_failed_artifacts_lines(tmp_path):
    import gate_report as gr
    raw_base = (
        'GATE4_GROUPS mode=GROUPED groups=2 cpu_groups=4 collected=2 files=2 sequential_files=0 timings=0(UNAVAILABLE)\n'
        'GATE4_GROUP name=g1 rc=0 sec=0.1 files=1 tests=1\n'
        'GATE4_GROUP name=g2 rc=1 sec=0.2 files=1 tests=1\n'
        '=========================== short test summary info ===========================\n'
        'FAILED scripts/tests/test_sample.py::test_boom - assert False\n'
    )
    tail = (
        'GATE4_GROUPS_RESULT status=FAIL collected=2 counted=2 passed=1 skipped=0 failures=1 errors=0 '
        'phase1_sec=0.0 groups_sec=0.3 total_sec=0.4 reasons=g2:EXIT_1,g2:FAILED_TESTS\n'
    )
    saved_line = 'GATE4_FAILED_ARTIFACTS_SAVED dir=C:\\Temp\\hhai-gate4-failed\\hhai-g4fail-1\n'
    unavail_line = 'GATE4_FAILED_ARTIFACTS_UNAVAILABLE reason=UNWRITABLE\n'
    assert gr.parse_failed_rows(raw_base + saved_line + tail) == gr.parse_failed_rows(raw_base + tail)
    assert gr.parse_failed_rows(raw_base + unavail_line + tail) == gr.parse_failed_rows(raw_base + tail)
    git_dir = tmp_path / '.git'
    git_dir.mkdir()
    raw_path = git_dir / 'T-local-gates.txt.precommit-run1-gate4.raw'
    rec_path = str(raw_path) + g.RECORD_SUFFIX
    doc = {
        'schema_version': 1, 'status': 'FAIL', 'collected': 2, 'counted': 2, 'passed': 1,
        'skipped': 0, 'failures': 1, 'errors': 0, 'phase1_sec': 0.0, 'groups_sec': 0.3,
        'total_sec': 0.4, 'reasons': ['g2:EXIT_1'],
        'groups': [{'name': 'g1', 'rc': 0, 'sec': 0.1, 'files': 1, 'tests': 1},
                   {'name': 'g2', 'rc': 1, 'sec': 0.2, 'files': 1, 'tests': 1}],
    }
    with open(rec_path, 'wb') as rec_f:
        rec_f.write((json.dumps(doc) + '\n').encode('utf-8'))
    raw_path.write_bytes((raw_base + tail).encode('utf-8'))
    lines_without = gr.failed_list_lines(str(tmp_path), 'T', 'precommit', 'PRECOMMIT_NONZERO')
    groups_without = gr.groups_lines(str(tmp_path), 'T', 'precommit')
    raw_path.write_bytes((raw_base + saved_line + tail).encode('utf-8'))
    lines_with = gr.failed_list_lines(str(tmp_path), 'T', 'precommit', 'PRECOMMIT_NONZERO')
    groups_with = gr.groups_lines(str(tmp_path), 'T', 'precommit')
    assert lines_with == lines_without and groups_with == groups_without


# ---- C1 -----------------------------------------------------------------------------------------------------------
def test_requested_only_for_local_gate_and_full_command():
    assert g.requested({g.LOCAL_GATE_ENV: 'x.raw'}, CMD)
    assert not g.requested({}, CMD)
    assert not g.requested({g.LOCAL_GATE_ENV: ''}, CMD)
    assert not g.requested({'CI': 'true'}, CMD)
    assert not g.requested({g.LOCAL_GATE_ENV: 'x.raw'}, CMD + ['--collect-only', '-qq'])
    assert not g.requested({g.LOCAL_GATE_ENV: 'x.raw'}, [sys.executable, 'script.py', 'a', 'b'])
    assert not g.requested(None, CMD)


# ---- C2 -----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize('cpu,expected', [(None, 1), (0, 1), (1, 1), (2, 1), (3, 1), (4, 2), (6, 3), (8, 4), (12, 4), (64, 4)])
def test_group_count(cpu, expected):
    assert g.group_count(cpu) == expected


def test_run_grouped_returns_none_below_two_groups_and_runs_nothing(tmp_path):
    runner = FakeRunner(nodeids())
    rc, text = run(runner, tmp_path, cpu=3)
    assert rc is None and 'mode=SEQUENTIAL' in text and runner.calls == []


# ---- C3 -----------------------------------------------------------------------------------------------------------
def test_plan_is_deterministic_lpt_with_crowd_sensitive_files_alone():
    timings = {FILES[0]: 50.0, FILES[1]: 40.0, FILES[2]: 30.0, FILES[3]: 20.0, FILES[4]: 10.0, FILES[5]: 10.0,
               FILES[6]: 5.0, FILES[7]: 5.0}
    first = g.plan_groups(FILES, timings, 2, SEQ)
    assert first == g.plan_groups(list(FILES), dict(timings), 2, SEQ)
    phase1, groups, loads = first
    assert phase1 == [FILES[0]]
    assert sorted(sum(groups, [])) == sorted(FILES[1:])
    assert not set(phase1) & set(sum(groups, []))
    assert loads == [60.0, 60.0] and abs(loads[0] - loads[1]) <= 40.0
    # heaviest rest-file goes to group 1, the next to group 2 (ties to the lowest index)
    assert FILES[1] in groups[0] and FILES[2] in groups[1]


def test_plan_default_weight_is_the_median_and_missing_table_gives_one():
    files = ['x%d.py' % i for i in range(5)]
    _, groups, loads = g.plan_groups(files, {'x0.py': 10.0, 'x1.py': 30.0}, 2, ())
    assert sorted(sum(groups, [])) == sorted(files) and sum(loads) == pytest.approx(10 + 30 + 3 * 20.0)
    _, groups, loads = g.plan_groups(files, {}, 2, ())
    assert sum(loads) == pytest.approx(5.0)


def test_plan_never_makes_more_groups_than_files_and_covers_every_file_once():
    phase1, groups, _ = g.plan_groups(FILES[:3], {}, 4, SEQ)
    assert phase1 == [FILES[0]] and len(groups) == 2 and sorted(sum(groups, [])) == FILES[1:3]
    assert g.plan_groups(SEQ and list(SEQ), {}, 4, SEQ) == ([FILES[0]], [], [])


@pytest.mark.parametrize('payload', ['{', '[]', '{"schema_version": 2, "files": {}}', '{"schema_version": 1, "files": []}',
                                     '{"schema_version": 1, "files": {"a.py": -1}}',
                                     '{"schema_version": 1, "files": {"a.py": "x"}}',
                                     '{"schema_version": 1, "files": {"a.py": true}}',
                                     '{"schema_version": 1, "files": {"a.py": NaN}}'])
def test_unusable_timing_table_gives_defaults_not_a_failure(tmp_path, payload):
    path = tmp_path / 't.json'
    path.write_text(payload, encoding='utf-8', newline='\n')
    table, note = g.load_timings(str(path))
    assert table == {} and note.startswith('UNAVAILABLE')
    assert g.load_timings(str(tmp_path / 'missing.json'))[0] == {}


def test_repository_timing_table_and_crowd_list_are_consistent():
    table, note = g.load_timings()
    assert note == 'OK' and table
    tests = {'scripts/tests/' + n for n in os.listdir(os.path.join(REPO_ROOT, 'scripts', 'tests')) if n.startswith('test_')}
    assert set(g.SEQUENTIAL_FILES) <= tests          # a renamed or removed crowd-sensitive file must be noticed
    assert set(table) <= tests


REAL_TREE_KILL = re.compile(r"process_alive\(|time\.sleep\(120\)")


def test_files_with_real_tree_kill_tests_run_in_phase_one():
    tests_dir = os.path.join(REPO_ROOT, 'scripts', 'tests')
    hits = sorted('scripts/tests/' + name for name in os.listdir(tests_dir)
                  if name.startswith('test_') and name.endswith('.py') and name != 'test_gate4_groups.py'
                  and REAL_TREE_KILL.search(open(os.path.join(tests_dir, name), encoding='utf-8').read()))
    assert [h for h in hits if h not in g.SEQUENTIAL_FILES] == []


# ---- C4 -----------------------------------------------------------------------------------------------------------
def test_command_has_own_basetemp_junit_no_cache_and_the_gate_options(tmp_path):
    runner = FakeRunner(nodeids())
    rc, _ = run(runner, tmp_path)
    assert rc == 0
    names = sorted(runner.cmds)
    assert names == ['g1', 'g2', 'g3', 'g4', 'seq']
    basetemps = [c[c.index('--basetemp') + 1] for c in runner.cmds.values()]
    junits = [c[c.index('--junitxml') + 1] for c in runner.cmds.values()]
    assert len(set(basetemps)) == len(set(junits)) == 5
    for cmd in runner.cmds.values():
        assert cmd[:3] == CMD[:3] and '-p' in cmd and 'no:cacheprovider' in cmd and '--durations=25' in cmd
        assert 'junit_family=xunit2' in cmd and 'scripts/tests' not in cmd
    flat = [f for n, c in runner.cmds.items() for f in c if f.endswith('.py') and f.startswith('scripts/tests/')]
    assert sorted(flat) == sorted(FILES)             # every collected file runs exactly once


# ---- C5 / C6 / C7 ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize('name,over,reason', [
    ('g2', dict(rc=1, failures=1), 'g2:EXIT_1'),
    ('g2', dict(rc=1, failures=1), 'g2:FAILED_TESTS'),
    ('seq', dict(rc=1, errors=1), 'seq:FAILED_TESTS'),
    ('g3', dict(rc=0, failures=1), 'g3:FAILED_TESTS'),
    ('g1', dict(rc=None, timed_out=True), 'g1:TIMEOUT'),
    ('g4', dict(rc=0, timed_out=True), 'g4:TIMEOUT'),
    ('g1', dict(rc=None, launch_error='OSError', junit=False), 'g1:LAUNCH_ERROR'),
    ('g2', dict(rc=0, junit=False), 'g2:JUNIT_UNREADABLE'),
    ('seq', dict(rc=3), 'seq:EXIT_3'),
])
def test_fault_one_process_fails_the_whole_gate(tmp_path, name, over, reason):
    runner = FakeRunner(nodeids(), {name: over})
    rc, text = run(runner, tmp_path)
    assert rc == 1 and 'status=FAIL' in text and reason in text
    assert 'ALL' not in text.split('GATE4_GROUPS_RESULT')[-1] and 'status=PASS' not in text
    # the other groups still ran and their complete output is attached
    assert text.count(' output') >= 4


def test_fault_count_a_missing_test_fails_even_if_every_exit_code_is_zero(tmp_path):
    ids = nodeids()
    runner = FakeRunner(ids, {'g2': dict(tests=1)})      # g2 silently ran one test too few (it holds 4 or more)
    rc, text = run(runner, tmp_path)
    assert rc == 1 and 'COUNT_MISMATCH' in text


def test_fault_count_an_extra_test_fails_too(tmp_path):
    runner = FakeRunner(nodeids(), {'g3': dict(tests=99)})
    rc, text = run(runner, tmp_path)
    assert rc == 1 and 'COUNT_MISMATCH' in text


def test_fault_count_skips_count_as_tests_but_not_as_failures(tmp_path):
    runner = FakeRunner(nodeids(), {'g1': dict(skipped=1)})
    rc, text = run(runner, tmp_path)
    assert rc == 0 and 'skipped=1' in text and 'status=PASS' in text


@pytest.mark.parametrize('how', ['rc', 'timeout', 'launch'])
def test_collect_failure_fails_before_anything_runs(tmp_path, how):
    bad = SimpleNamespace(returncode=2 if how == 'rc' else None, timed_out=how == 'timeout',
                          launch_error='OSError' if how == 'launch' else None, stdout=b'collection error', stderr=b'',
                          kill_status='NOT_NEEDED')
    runner = FakeRunner(nodeids(), collect_override=bad)
    rc, text = run(runner, tmp_path)
    assert rc == 1 and 'COLLECT_FAILED' in text and len(runner.calls) == 1


@pytest.mark.parametrize('stdout', [b'', b'no node ids here\n'])
def test_collect_with_no_tests_fails(tmp_path, stdout):
    ok = SimpleNamespace(returncode=0, timed_out=False, launch_error=None, stdout=stdout, stderr=b'', kill_status='NOT_NEEDED')
    rc, text = run(FakeRunner([], collect_override=ok), tmp_path)
    assert rc == 1 and 'COLLECT_COUNT_MISMATCH' in text


def test_collect_declared_count_must_match_the_listed_ids(tmp_path):
    ids = nodeids()
    ok = SimpleNamespace(returncode=0, timed_out=False, launch_error=None, stdout=collect_text(ids, declared=len(ids) + 1).encode(),
                         stderr=b'', kill_status='NOT_NEEDED')
    rc, text = run(FakeRunner(ids, collect_override=ok), tmp_path)
    assert rc == 1 and 'COLLECT_COUNT_MISMATCH' in text


def test_fault_deadline_phase_one_overrun_runs_no_group_and_fails(tmp_path):
    clock = Clock()
    runner = FakeRunner(nodeids(), {'seq': dict(advance=500.0)}, clock=clock)
    rc, text = run(runner, tmp_path, deadline_sec=400, clock=clock)
    assert rc == 1 and 'TIMEOUT' in text and not any('--basetemp' in c and os.path.basename(c[c.index('--basetemp') + 1]).startswith('bt-g') for c, _ in runner.calls)


def test_fault_deadline_timeouts_shrink_with_elapsed_time(tmp_path):
    clock = Clock()
    runner = FakeRunner(nodeids(), {'seq': dict(advance=100.0)}, clock=clock)
    rc, _ = run(runner, tmp_path, deadline_sec=1000, clock=clock)
    assert rc == 0
    limits = [t for c, t in runner.calls if '--collect-only' not in c]
    assert limits[0] == pytest.approx(1000) and all(t <= 900.0 + 1e-6 for t in limits[1:])


def test_default_internal_deadline_is_below_the_runner_gate_limit():
    import gate_runner
    assert g.DEADLINE_SEC < gate_runner.GATE_TIMEOUTS['PRECOMMIT'][3] and g.DEADLINE_SEC >= 3000


# ---- C8 -----------------------------------------------------------------------------------------------------------
def test_output_order_plan_then_phase_one_then_groups_then_one_result_line(tmp_path):
    runner = FakeRunner(nodeids())
    rc, text = run(runner, tmp_path)
    assert rc == 0
    order = [text.index(k) for k in ('GATE4_GROUPS mode=GROUPED', 'GATE4_PLAN phase=1', 'GATE4_PLAN group=g1',
                                      'GATE4_GROUP name=seq', 'GATE4_GROUP name=g1', 'GATE4_GROUP name=g4', 'GATE4_GROUPS_RESULT')]
    assert order == sorted(order) and text.count('GATE4_GROUPS_RESULT') == 1
    assert 'collected=16 counted=16' in text and 'reasons=NONE' in text and text.count('GATE4_GROUPS_RESULT status=PASS') == 1


def test_output_progress_line_while_groups_run_names_every_group(tmp_path):
    import threading
    release = threading.Event()
    base = FakeRunner(nodeids())

    def slow(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None, **kw):
        if '--basetemp' in cmd and os.path.basename(cmd[cmd.index('--basetemp') + 1]) == 'bt-g1':
            release.wait(5)
        return base(cmd, cwd, timeout, env=env, merge_stderr=merge_stderr, capture_path=capture_path)

    lines = []

    def out(text):
        lines.append(text)
        if text.startswith('GATE4_PROGRESS'):
            release.set()

    rc = g.run_grouped(CMD, {}, str(tmp_path), cpu_count=8, runner=slow, out=out, tmp_parent=str(tmp_path),
                       timings_path=str(tmp_path / 'none.json'), sequential=SEQ, heartbeat_sec=0.05)
    assert rc == 0
    progress = [l for l in lines if l.startswith('GATE4_PROGRESS')]
    assert progress and all(('g%d=' % i) in progress[0] for i in (1, 2, 3, 4))


# ---- C9 -----------------------------------------------------------------------------------------------------------
def unit_gate():
    return next(x for x in verify_all.GATES if x['name'] == 'unit_tests')


def test_verify_all_uses_the_grouped_result_for_the_local_gate_only(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(verify_all.gate4_groups, 'run_grouped', lambda cmd, env, cwd, **kw: seen.append(cmd) or 7)
    monkeypatch.setattr(verify_all.subprocess, 'run', lambda *a, **kw: pytest.fail('sequential command ran'))
    assert verify_all.run_gate(unit_gate(), {g.LOCAL_GATE_ENV: 'x.raw'}, REPO_ROOT) == 7 and seen == [unit_gate()['cmd']]
    # a different gate never goes through the grouped path
    other = next(x for x in verify_all.GATES if x['name'] == 'webapp_tests')
    monkeypatch.setattr(verify_all.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=0))
    assert verify_all.run_gate(other, {g.LOCAL_GATE_ENV: 'x.raw'}, REPO_ROOT) == 0 and len(seen) == 1


def test_verify_all_ci_and_direct_runs_stay_sequential(monkeypatch):
    monkeypatch.setattr(verify_all.gate4_groups, 'run_grouped', lambda *a, **kw: pytest.fail('grouped path used'))
    ran = []
    monkeypatch.setattr(verify_all.subprocess, 'run', lambda cmd, **kw: ran.append(cmd) or SimpleNamespace(returncode=0))
    assert verify_all.run_gate(unit_gate(), {'CI': 'true', 'GITHUB_ACTIONS': 'true'}, REPO_ROOT) == 0
    assert verify_all.run_gate(unit_gate(), {}, REPO_ROOT) == 0
    assert ran == [unit_gate()['cmd'] + list(verify_all.SKIP_REPORT_ARGS), unit_gate()['cmd']]


def test_verify_all_collect_only_variant_is_never_grouped(monkeypatch):
    monkeypatch.setattr(verify_all.gate4_groups, 'run_grouped', lambda *a, **kw: pytest.fail('grouped path used'))
    quick = next(x for x in verify_all.quick_gates() if x['name'] == 'unit_tests')
    monkeypatch.setattr(verify_all.subprocess, 'run', lambda cmd, **kw: SimpleNamespace(returncode=0))
    assert verify_all.run_gate(quick, {g.LOCAL_GATE_ENV: 'x.raw'}, REPO_ROOT) == 0


def test_verify_all_none_from_the_grouped_path_falls_back_to_the_sequential_command(monkeypatch):
    monkeypatch.setattr(verify_all.gate4_groups, 'run_grouped', lambda *a, **kw: None)
    ran = []
    monkeypatch.setattr(verify_all.subprocess, 'run', lambda cmd, **kw: ran.append(cmd) or SimpleNamespace(returncode=5))
    assert verify_all.run_gate(unit_gate(), {g.LOCAL_GATE_ENV: 'x.raw'}, REPO_ROOT) == 5
    assert ran == [unit_gate()['cmd'] + list(g.OUTPUT_FORM)]


def test_verify_all_canonical_gate_four_command_is_unchanged():
    assert unit_gate()['cmd'] == [sys.executable, '-m', 'pytest', os.path.join(REPO_ROOT, 'scripts', 'tests'), '-q', '--durations=25']


def test_ci_workflow_does_not_set_the_local_gate_variable():
    root = os.path.join(REPO_ROOT, '.github')
    for folder, _, names in os.walk(root):
        for name in names:
            with open(os.path.join(folder, name), 'r', encoding='utf-8', errors='replace') as handle:
                assert g.LOCAL_GATE_ENV not in handle.read()


# ---- C10: real processes -------------------------------------------------------------------------------------------
def make_suite(tmp_path, bad=False):
    suite = tmp_path / 'suite'
    suite.mkdir()
    for i in range(4):
        body = 'def test_ok_%d():\n    assert True\n\ndef test_skip_%d():\n    import pytest\n    pytest.skip("x")\n' % (i, i)
        if bad and i == 2:
            body += '\ndef test_bad():\n    assert False\n'
        (suite / ('test_f%d.py' % i)).write_text(body, encoding='utf-8', newline='\n')
    return suite


def _isolated_grouped_env(iso_tmp_dir, base_env=None):
    drop = frozenset({'PYTEST_ADDOPTS', 'FORCE_COLOR', 'PY_COLORS', 'CLICOLOR', 'CLICOLOR_FORCE', 'TEMP', 'TMP', 'TMPDIR'})
    src = os.environ if base_env is None else base_env
    env = {k: v for k, v in src.items() if k.upper() not in drop}
    iso_s = str(normalize_path(iso_tmp_dir))
    env['TEMP'] = iso_s
    env['TMP'] = iso_s
    env['TMPDIR'] = iso_s
    return env


def real_run(tmp_path, suite, **kw):
    lines = []
    tmp_resolved = normalize_path(tmp_path)
    suite_resolved = normalize_path(suite)
    cmd = [sys.executable, '-m', 'pytest', str(suite_resolved), '-q']
    with tempfile.TemporaryDirectory() as iso_tmp:
        env = _isolated_grouped_env(iso_tmp)
        rc = g.run_grouped(cmd, env, str(tmp_resolved), cpu_count=4, out=lines.append, tmp_parent=str(tmp_resolved),
                           timings_path=str(tmp_resolved / 'none.json'), sequential=(), heartbeat_sec=0, **kw)
    return rc, '\n'.join(lines)


def test_real_processes_pass_with_exact_counts(tmp_path):
    rc, text = real_run(tmp_path, make_suite(tmp_path))
    assert rc == 0 and 'collected=8 counted=8 passed=4 skipped=4 failures=0 errors=0' in text and 'groups=2' in text


def test_real_processes_a_failing_test_in_one_group_fails_the_gate(tmp_path):
    rc, text = real_run(tmp_path, make_suite(tmp_path, bad=True))
    assert rc == 1 and 'FAILED_TESTS' in text and 'EXIT_1' in text and 'failures=1' in text


def test_real_processes_leave_nothing_behind_in_the_working_directory(tmp_path):
    suite = make_suite(tmp_path)
    before = sorted(p.name for p in tmp_path.iterdir())
    rc, _ = real_run(tmp_path, suite)
    assert rc == 0 and sorted(p.name for p in tmp_path.iterdir()) == before
    assert not (tmp_path / '.pytest_cache').exists()


def test_real_processes_a_group_that_never_writes_junit_fails_the_gate(tmp_path):
    suite = make_suite(tmp_path)
    (suite / 'conftest.py').write_text(
        'import os\nimport pytest\n\n'
        '@pytest.hookimpl(trylast=True)\n'
        'def pytest_unconfigure(config):\n'
        '    xml = getattr(config.option, "xmlpath", None)\n'
        '    if xml and os.path.exists(xml) and os.path.basename(str(config.option.basetemp)) == "bt-g1":\n'
        '        os.remove(xml)\n', encoding='utf-8', newline='\n')
    rc, text = real_run(tmp_path, suite)
    assert rc == 1 and 'g1:JUNIT_UNREADABLE' in text and 'status=FAIL' in text


# ---- C11 ----------------------------------------------------------------------------------------------------------
def tsv(path, rows, header='nodeid\tsetup\tcall\tteardown\ttotal\toutcome'):
    path.write_text('# args=[]\n' + header + '\n' + '\n'.join(rows) + '\n', encoding='utf-8', newline='\n')


def test_calibrate_sums_total_per_file_and_rounds(tmp_path):
    a = tmp_path / 'a.tsv'
    tsv(a, ['scripts/tests/test_a.py::t1\t0.1\t1.0\t0.0\t1.14\tpassed', 'scripts/tests/test_a.py::t2\t0\t2\t0\t2.0\tpassed',
            'scripts/tests/test_b.py::t1\t0\t0.5\t0\t0.5\tskipped'])
    doc = json.loads(g.calibrate([str(a)]))
    assert doc == {'schema_version': 1, 'unit': 'seconds', 'files': {'scripts/tests/test_a.py': 3.1, 'scripts/tests/test_b.py': 0.5}}


@pytest.mark.parametrize('content', ['', '# only a comment\n', 'wrong\theader\n', 'nodeid\tsetup\tcall\tteardown\ttotal\toutcome\nbad row\n',
                                     'nodeid\tsetup\tcall\tteardown\ttotal\toutcome\n'])
def test_calibrate_rejects_unusable_records(tmp_path, content):
    path = tmp_path / 'x.tsv'
    path.write_text(content, encoding='utf-8', newline='\n')
    with pytest.raises(ValueError):
        g.calibrate([str(path)])


def test_calibrate_command_prints_a_usable_table_and_fails_closed(tmp_path, capsys):
    path = tmp_path / 'x.tsv'
    tsv(path, ['scripts/tests/test_a.py::t1\t0\t1\t0\t1.0\tpassed'])
    assert g.main(['calibrate', str(path)]) == 0
    assert json.loads(capsys.readouterr().out)['files'] == {'scripts/tests/test_a.py': 1.0}
    assert g.main(['calibrate', str(tmp_path / 'missing.tsv')]) == 1


# ---- C12 (alpha batch 1: TD-104 per-file count, TD-112 phase-1 heartbeat, deadline from the start, JSON record) -----
#   C12a per-file JUnit count must equal the collected count of every file, not only the total
#        test_perfile_*
#   C12b phase 1 prints the same progress line as phase 2                          test_phase_one_*
#   C12c the deadline counts from `started` (start of verify_all), not from the grouped start   test_started_*
#   C12d a typed JSON record is written beside the raw output, only when the runner variable is set; write
#        failure prints one fixed line and never changes the gate result           test_record_*
#   C12e verify_all hands its start time to the grouped run                         test_verify_all_passes_*
def raw_env(tmp_path):
    return {g.LOCAL_GATE_ENV: str(tmp_path / 'task.raw')}


def run_env(runner, tmp_path, env, **kw):
    lines = []
    kw.setdefault('timings_path', str(tmp_path / 'none.json'))
    kw.setdefault('sequential', SEQ)
    kw.setdefault('heartbeat_sec', 0)
    rc = g.run_grouped(CMD, env, str(tmp_path), cpu_count=8, runner=runner, out=lines.append, tmp_parent=str(tmp_path), **kw)
    return rc, '\n'.join(lines)


def test_perfile_equal_total_but_wrong_files_fails_with_the_file_named(tmp_path):
    ids = nodeids()
    # g1 owns test_b and test_f: it reports all four cases under test_b, so every total still matches
    runner = FakeRunner(ids, {'g1': dict(cases=['scripts/tests/test_b.py'] * 4)})
    rc, text = run(runner, tmp_path)
    assert rc == 1 and 'collected=16 counted=16' in text and 'reasons=FILE_COUNT_MISMATCH' in text
    assert 'GATE4_FILE_MISMATCH file=scripts/tests/test_b.py expected=2 counted=4' in text
    assert 'GATE4_FILE_MISMATCH file=scripts/tests/test_f.py expected=2 counted=0' in text


def test_perfile_exact_counts_pass_and_print_no_mismatch_line(tmp_path):
    rc, text = run(FakeRunner(nodeids()), tmp_path)
    assert rc == 0 and 'GATE4_FILE_MISMATCH' not in text and 'FILE_COUNT_MISMATCH' not in text


def test_perfile_unmapped_case_fails(tmp_path):
    runner = FakeRunner(nodeids(), {'g1': dict(cases=['somewhere/else.py'] * 4, tests=4)})
    rc, text = run(runner, tmp_path)
    assert rc == 1 and 'FILE_COUNT_MISMATCH' in text


def test_perfile_unmapped_case_fails_even_when_every_file_count_is_right(tmp_path):
    own = ['scripts/tests/test_b.py'] * 2 + ['scripts/tests/test_f.py'] * 2
    runner = FakeRunner(nodeids(), {'g1': dict(cases=own + ['somewhere/else.py'], tests=4)})
    rc, text = run(runner, tmp_path)
    assert rc == 1 and 'reasons=FILE_COUNT_MISMATCH' in text and 'GATE4_FILE_MISMATCH file=UNMAPPED expected=0 counted=1' in text
    assert text.count('GATE4_FILE_MISMATCH') == 1


def test_perfile_is_not_checked_again_for_a_process_without_a_record(tmp_path):
    runner = FakeRunner(nodeids(), {'g1': dict(junit=False)})
    rc, text = run(runner, tmp_path)
    assert rc == 1 and 'g1:JUNIT_UNREADABLE' in text and 'FILE_COUNT_MISMATCH' not in text


def test_perfile_lines_are_capped(tmp_path):
    ids = ['scripts/tests/test_f%02d.py::test_0' % i for i in range(30)]
    runner = FakeRunner(ids, {n: dict(cases=['scripts/tests/other.py']) for n in ('seq', 'g1', 'g2', 'g3', 'g4')})
    rc, text = run(runner, tmp_path, sequential=())
    assert rc == 1 and text.count('GATE4_FILE_MISMATCH file=') <= g.MAX_FILE_MISMATCH_LINES + 1


def test_phase_one_prints_progress_while_the_sequential_process_runs(tmp_path):
    import threading
    release = threading.Event()
    base = FakeRunner(nodeids())

    def slow(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None, **kw):
        if '--basetemp' in cmd and os.path.basename(cmd[cmd.index('--basetemp') + 1]) == 'bt-seq':
            release.wait(5)
        return base(cmd, cwd, timeout, env=env, merge_stderr=merge_stderr, capture_path=capture_path)

    lines = []

    def out(text):
        lines.append(text)
        if text.startswith('GATE4_PROGRESS'):
            release.set()

    rc = g.run_grouped(CMD, {}, str(tmp_path), cpu_count=8, runner=slow, out=out, tmp_parent=str(tmp_path),
                       timings_path=str(tmp_path / 'none.json'), sequential=SEQ, heartbeat_sec=0.05)
    first = next(l for l in lines if l.startswith('GATE4_PROGRESS'))
    assert rc == 0 and 'seq=' in first and 'g1=' not in first


def test_started_deadline_counts_from_the_start_of_the_caller(tmp_path):
    clock = Clock()
    clock.now = 1000.0
    runner = FakeRunner(nodeids(), clock=clock)
    rc, _ = run(runner, tmp_path, deadline_sec=1200, clock=clock, started=0.0)
    assert rc == 0
    limits = [t for c, t in runner.calls]
    assert limits[0] == pytest.approx(200.0) and all(t <= 200.0 + 1e-6 for t in limits)


def test_started_none_means_now(tmp_path):
    clock = Clock()
    clock.now = 1000.0
    runner = FakeRunner(nodeids(), clock=clock)
    rc, _ = run(runner, tmp_path, deadline_sec=1200, clock=clock, started=None)
    assert rc == 0 and max(t for c, t in runner.calls if '--collect-only' not in c) == pytest.approx(1200.0)


def test_started_past_the_deadline_runs_no_test_process_and_fails(tmp_path):
    clock = Clock()
    clock.now = 5000.0
    runner = FakeRunner(nodeids(), clock=clock)
    rc, text = run(runner, tmp_path, deadline_sec=1200, clock=clock, started=0.0)
    assert rc == 1 and 'TIMEOUT' in text
    assert not any('--basetemp' in c and '--collect-only' not in c and 'bt-' in ' '.join(c) and t > 1 for c, t in runner.calls)


def read_record(tmp_path):
    return json.loads((tmp_path / 'task.raw.gate4-groups.json').read_text(encoding='utf-8'))


def test_record_content_matches_the_result_line_and_group_lines(tmp_path):
    rc, text = run_env(FakeRunner(nodeids()), tmp_path, raw_env(tmp_path))
    rec = read_record(tmp_path)
    assert rc == 0 and rec['schema_version'] == 1 and rec['status'] == 'PASS' and rec['reasons'] == []
    assert (rec['collected'], rec['counted'], rec['passed'], rec['skipped'], rec['failures'], rec['errors']) == (16, 16, 16, 0, 0, 0)
    assert [x['name'] for x in rec['groups']] == ['seq', 'g1', 'g2', 'g3', 'g4']
    assert sum(x['tests'] for x in rec['groups']) == 16 and all(x['rc'] == 0 for x in rec['groups'])
    assert 'GATE4_GROUPS_RESULT status=PASS' in text


def test_record_of_a_failed_run_lists_the_reasons(tmp_path):
    runner = FakeRunner(nodeids(), {'g2': dict(rc=1, failures=1)})
    rc, _ = run_env(runner, tmp_path, raw_env(tmp_path))
    rec = read_record(tmp_path)
    assert rc == 1 and rec['status'] == 'FAIL' and 'g2:EXIT_1' in rec['reasons'] and rec['failures'] == 1
    assert next(x for x in rec['groups'] if x['name'] == 'g2')['rc'] == 1


def test_record_of_an_early_failure(tmp_path):
    bad = SimpleNamespace(returncode=2, timed_out=False, launch_error=None, stdout=b'boom', stderr=b'', kill_status='NOT_NEEDED')
    rc, _ = run_env(FakeRunner(nodeids(), collect_override=bad), tmp_path, raw_env(tmp_path))
    rec = read_record(tmp_path)
    assert rc == 1 and rec['status'] == 'FAIL' and rec['reasons'] == ['COLLECT_FAILED'] and rec['groups'] == []
    runner = FakeRunner(nodeids(), collect_override=SimpleNamespace(returncode=0, timed_out=False, launch_error=None,
                                                                    stdout=collect_text(nodeids(), declared=3).encode(), stderr=b'',
                                                                    kill_status='NOT_NEEDED'))
    rc, _ = run_env(runner, tmp_path, raw_env(tmp_path))
    assert rc == 1 and read_record(tmp_path)['reasons'] == ['COLLECT_COUNT_MISMATCH']


def test_record_is_not_written_without_the_runner_variable(tmp_path):
    rc, text = run_env(FakeRunner(nodeids()), tmp_path, {})
    assert rc == 0 and not list(tmp_path.glob('*.gate4-groups.json')) and 'RECORD_UNAVAILABLE' not in text


def test_record_write_failure_prints_one_fixed_line_and_keeps_the_result(tmp_path):
    env = {g.LOCAL_GATE_ENV: str(tmp_path / 'missing-dir' / 'task.raw')}
    rc, text = run_env(FakeRunner(nodeids()), tmp_path, env)
    assert rc == 0 and text.count('GATE4_GROUPS_RECORD_UNAVAILABLE') == 1 and 'GATE4_GROUPS_RESULT status=PASS' in text
    rc, text = run_env(FakeRunner(nodeids(), {'g1': dict(rc=1)}), tmp_path, env)
    assert rc == 1 and text.count('GATE4_GROUPS_RECORD_UNAVAILABLE') == 1


def test_record_real_processes_end_to_end(tmp_path):
    tmp_resolved = normalize_path(tmp_path)
    suite = normalize_path(make_suite(tmp_resolved))
    lines = []
    with tempfile.TemporaryDirectory() as iso_tmp:
        env = _isolated_grouped_env(iso_tmp, dict(os.environ, **raw_env(tmp_resolved)))
        rc = g.run_grouped([sys.executable, '-m', 'pytest', str(suite), '-q'], env, str(tmp_resolved), cpu_count=4, out=lines.append,
                           tmp_parent=str(tmp_resolved), timings_path=str(tmp_resolved / 'none.json'), sequential=(), heartbeat_sec=0)
    rec = read_record(tmp_resolved)
    assert rc == 0 and (rec['collected'], rec['counted'], rec['passed'], rec['skipped']) == (8, 8, 4, 4)
    assert len(rec['groups']) == 2 and not list(tmp_path.glob('*.tmp'))


def test_verify_all_passes_its_start_time_to_the_grouped_run(monkeypatch):
    seen = {}
    monkeypatch.setattr(verify_all.gate4_groups, 'run_grouped', lambda cmd, env, cwd, **kw: seen.update(kw) or 0)
    assert verify_all.run_gate(unit_gate(), {g.LOCAL_GATE_ENV: 'x.raw'}, REPO_ROOT) == 0
    assert seen == {'started': verify_all.START} and isinstance(verify_all.START, float)
def _run_grouped_missing_tmp_parent(source_text, filename='<mem>'):
    """Return AST call sites to run_grouped(...) lacking an explicit non-None tmp_parent=."""
    tree = ast.parse(source_text, filename=filename)
    bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else None)
        if name != 'run_grouped':
            continue
        kws = [kw for kw in node.keywords if kw.arg == 'tmp_parent']
        if len(kws) != 1 or (isinstance(kws[0].value, ast.Constant) and kws[0].value.value is None):
            bad.append((filename, node.lineno))
    return bad


def test_all_repo_test_calls_to_run_grouped_pass_explicit_tmp_parent():
    """TD-125 mechanical regression guard: every run_grouped() call in scripts/tests must pass tmp_parent."""
    tests_dir = os.path.join(REPO_ROOT, 'scripts', 'tests')
    violations = []
    seen_files = set()
    total_calls = 0
    for entry in sorted(os.listdir(tests_dir)):
        if not entry.endswith('.py'):
            continue
        full = os.path.join(tests_dir, entry)
        with open(full, 'r', encoding='utf-8') as fh:
            content = fh.read()
        tree = ast.parse(content, filename=entry)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else None)
                if name == 'run_grouped':
                    seen_files.add(entry)
                    total_calls += 1
        violations.extend(_run_grouped_missing_tmp_parent(content, entry))
    assert len(seen_files) >= 3 and total_calls >= 8
    assert violations == []


def test_run_grouped_tmp_parent_guard_catches_missing_and_none_calls():
    bad_attr = 'gate4_groups.run_grouped(cmd, env, cwd, out=lines.append)\n'
    bad_direct = 'run_grouped(cmd, env, cwd)\n'
    bad_none = 'gate4_groups.run_grouped(cmd, env, cwd, tmp_parent=None)\n'
    good = 'gate4_groups.run_grouped(cmd, env, cwd, tmp_parent=str(tmp_path))\n'
    assert _run_grouped_missing_tmp_parent(bad_attr, 'a.py') == [('a.py', 1)]
    assert _run_grouped_missing_tmp_parent(bad_direct, 'b.py') == [('b.py', 1)]
    assert _run_grouped_missing_tmp_parent(bad_none, 'c.py') == [('c.py', 1)]
    assert _run_grouped_missing_tmp_parent(good, 'd.py') == []


# ---- Failed artifact preservation tests (TD-135 R2) ------------------------------------------------------------------
def test_failed_preserve_pass_leaves_no_files(tmp_path):
    work = normalize_path(tmp_path / 'work')
    work.mkdir()
    preserve_root = normalize_path(tmp_path / 'preserve_pass')
    suite = make_suite(work, bad=False)
    before = sorted(p.name for p in work.iterdir())
    rc, text = real_run(work, suite, preserve_dir=str(preserve_root))
    assert rc == 0 and not preserve_root.exists()
    assert 'GATE4_FAILED_ARTIFACTS_' not in text
    assert sorted(p.name for p in work.iterdir()) == before

    preserve_env = normalize_path(tmp_path / 'preserve_env_pass')
    lines = []
    rc2 = g.run_grouped(CMD, {g.FAILED_PRESERVE_ENV: str(preserve_env)}, str(work), cpu_count=8,
                        runner=FakeRunner(nodeids()), out=lines.append, tmp_parent=str(work),
                        timings_path=str(work / 'none.json'), sequential=SEQ, heartbeat_sec=0)
    assert rc2 == 0 and not preserve_env.exists() and 'GATE4_FAILED_ARTIFACTS_' not in '\n'.join(lines)


def test_failed_preserve_keeps_only_failed_groups_junit_and_out(tmp_path):
    work = normalize_path(tmp_path / 'work')
    work.mkdir()
    preserve_root = normalize_path(tmp_path / 'preserve_fail')
    suite = make_suite(work, bad=True)
    before = sorted(p.name for p in work.iterdir())
    rc, text = real_run(work, suite, preserve_dir=str(preserve_root))
    assert rc == 1
    assert sorted(p.name for p in work.iterdir()) == before
    assert 'GATE4_FAILED_ARTIFACTS_SAVED dir=' in text
    assert text.index('GATE4_FAILED_ARTIFACTS_SAVED dir=') < text.index('GATE4_GROUPS_RESULT')
    assert 'ALL' not in text.split('GATE4_GROUPS_RESULT')[-1]

    saved_dirs = list(preserve_root.iterdir())
    assert len(saved_dirs) == 1
    sdir = saved_dirs[0]
    manifest = json.loads((sdir / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['schema_version'] == 1 and manifest['truncated'] is False
    assert len(manifest['failed_groups']) == 1 and len(manifest['files']) == 2
    fg = manifest['failed_groups'][0]
    other = 'g2' if fg == 'g1' else 'g1'
    assert (sdir / (fg + '.xml')).is_file() and (sdir / (fg + '.out')).is_file()
    assert not (sdir / (other + '.xml')).exists() and not (sdir / (other + '.out')).exists()
    xml_root = ET.parse(sdir / (fg + '.xml')).getroot()
    suites = [xml_root] if xml_root.tag == 'testsuite' else list(xml_root.iter('testsuite'))
    assert sum(int(s.attrib['failures']) for s in suites) == 1
    out_txt = (sdir / (fg + '.out')).read_text(encoding='utf-8')
    assert 'test_bad' in out_txt


def test_failed_preserve_unwritable_keeps_verdict_unchanged(tmp_path, monkeypatch):
    work = normalize_path(tmp_path / 'work')
    work.mkdir()
    blocker = normalize_path(tmp_path / 'not_a_dir')
    blocker.write_bytes(b'occupied')
    env_block = {g.FAILED_PRESERVE_ENV: str(blocker)}
    lines_f = []
    rc_f = g.run_grouped(CMD, env_block, str(work), cpu_count=8, runner=FakeRunner(nodeids(), {'g2': dict(rc=1, failures=1)}),
                         out=lines_f.append, tmp_parent=str(work), timings_path=str(work / 'none.json'),
                         sequential=SEQ, heartbeat_sec=0)
    txt_f = '\n'.join(lines_f)
    assert rc_f == 1 and 'GATE4_GROUPS_RESULT status=FAIL' in txt_f
    assert 'GATE4_FAILED_ARTIFACTS_UNAVAILABLE reason=UNWRITABLE' in txt_f

    lines_p = []
    rc_p = g.run_grouped(CMD, env_block, str(work), cpu_count=8, runner=FakeRunner(nodeids()),
                         out=lines_p.append, tmp_parent=str(work), timings_path=str(work / 'none.json'),
                         sequential=SEQ, heartbeat_sec=0)
    assert rc_p == 0 and 'GATE4_GROUPS_RESULT status=PASS' in '\n'.join(lines_p)

    # Simulate OSError / PermissionError inside copy/makedirs phase on FAIL
    target_dir = normalize_path(tmp_path / 'perm_fail')
    monkeypatch.setattr(os, 'makedirs', lambda *a, **kw: (_ for _ in ()).throw(PermissionError(13, 'denied')))
    lines_e = []
    rc_e = g.run_grouped(CMD, {}, str(work), cpu_count=8, runner=FakeRunner(nodeids(), {'g1': dict(rc=1, failures=1)}),
                         out=lines_e.append, tmp_parent=str(work), timings_path=str(work / 'none.json'),
                         sequential=SEQ, heartbeat_sec=0, preserve_dir=str(target_dir))
    assert rc_e == 1 and 'GATE4_FAILED_ARTIFACTS_UNAVAILABLE reason=UNWRITABLE' in '\n'.join(lines_e)


def test_failed_preserve_refuses_tmp_parent(tmp_path):
    work = normalize_path(tmp_path / 'work')
    work.mkdir()
    for bad_dir in (work, work / 'leak'):
        before = sorted(p.name for p in work.iterdir())
        lines = []
        rc = g.run_grouped(CMD, {}, str(work), cpu_count=8, runner=FakeRunner(nodeids(), {'g1': dict(rc=1, failures=1)}),
                           out=lines.append, tmp_parent=str(work), timings_path=str(work / 'none.json'),
                           sequential=SEQ, heartbeat_sec=0, preserve_dir=str(bad_dir))
        txt = '\n'.join(lines)
        assert rc == 1 and 'GATE4_FAILED_ARTIFACTS_UNAVAILABLE reason=TMP_OVERLAP' in txt
        assert sorted(p.name for p in work.iterdir()) == before


def test_failed_preserve_evicts_by_run_count_cap(tmp_path):
    work = normalize_path(tmp_path / 'work')
    work.mkdir()
    pdir = normalize_path(tmp_path / 'cap_runs')
    for i in range(3):
        lines = []
        rc = g.run_grouped(CMD, {}, str(work), cpu_count=8, runner=FakeRunner(nodeids(), {'g2': dict(rc=1, failures=1, out=f'run_{i}\n')}),
                           out=lines.append, tmp_parent=str(work), timings_path=str(work / 'none.json'),
                           sequential=SEQ, heartbeat_sec=0, preserve_dir=str(pdir), max_failed_runs=2)
        assert rc == 1
        dirs = sorted(pdir.iterdir(), key=lambda x: x.name)
        assert len(dirs) <= 2
        if i == 0:
            first_dir_name = dirs[0].name
    final_names = sorted(x.name for x in pdir.iterdir())
    assert len(final_names) == 2 and first_dir_name not in final_names


def test_failed_preserve_evicts_by_total_size_cap_and_single_file_cap(tmp_path):
    work = normalize_path(tmp_path / 'work')
    work.mkdir()
    pdir = normalize_path(tmp_path / 'cap_size')
    big_out = 'A' * 400 + '\n'
    for i in range(3):
        lines = []
        rc = g.run_grouped(CMD, {}, str(work), cpu_count=8, runner=FakeRunner(nodeids(), {'g2': dict(rc=1, failures=1, out=big_out)}),
                           out=lines.append, tmp_parent=str(work), timings_path=str(work / 'none.json'),
                           sequential=SEQ, heartbeat_sec=0, preserve_dir=str(pdir), max_failed_runs=8,
                           max_failed_file_bytes=2000, max_failed_total_bytes=2000)
        assert rc == 1
    dirs = list(pdir.iterdir())
    assert len(dirs) == 1
    # Single run exceeding total cap returns SIZE_CAP and cleans up without changing verdict
    pdir2 = normalize_path(tmp_path / 'cap_too_big')
    lines_cap = []
    rc_cap = g.run_grouped(CMD, {}, str(work), cpu_count=8, runner=FakeRunner(nodeids(), {'g2': dict(rc=1, failures=1, out=big_out)}),
                           out=lines_cap.append, tmp_parent=str(work), timings_path=str(work / 'none.json'),
                           sequential=SEQ, heartbeat_sec=0, preserve_dir=str(pdir2), max_failed_runs=8,
                           max_failed_file_bytes=2000, max_failed_total_bytes=100)
    assert rc_cap == 1 and 'GATE4_FAILED_ARTIFACTS_UNAVAILABLE reason=SIZE_CAP' in '\n'.join(lines_cap)
    # Single file exceeding max_failed_file_bytes sets truncated=True
    pdir3 = normalize_path(tmp_path / 'cap_file')
    lines_trunc = []
    rc_tr = g.run_grouped(CMD, {}, str(work), cpu_count=8, runner=FakeRunner(nodeids(), {'g2': dict(rc=1, failures=1, out='Z' * 300)}),
                          out=lines_trunc.append, tmp_parent=str(work), timings_path=str(work / 'none.json'),
                          sequential=SEQ, heartbeat_sec=0, preserve_dir=str(pdir3), max_failed_runs=8,
                          max_failed_file_bytes=250, max_failed_total_bytes=64 * 1024)
    assert rc_tr == 1
    m = json.loads((next(pdir3.iterdir()) / 'manifest.json').read_text(encoding='utf-8'))
    assert m['truncated'] is True and any(x['name'] == 'g2.out' for x in m['skipped_large'])


def test_failed_preserve_early_collect_fail_and_count_mismatch(tmp_path):
    work = normalize_path(tmp_path / 'work')
    work.mkdir()
    p1 = normalize_path(tmp_path / 'p_collect')
    bad_collect = SimpleNamespace(returncode=2, timed_out=False, launch_error=None, stdout=b'collect boom', stderr=b'', kill_status='NOT_NEEDED')
    def collect_runner(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None, **kw):
        if capture_path:
            with open(capture_path, 'wb') as ch:
                ch.write(b'collect boom')
        return bad_collect
    lines = []
    rc = g.run_grouped(CMD, {}, str(work), cpu_count=8, runner=collect_runner, out=lines.append, tmp_parent=str(work),
                       timings_path=str(work / 'none.json'), sequential=SEQ, heartbeat_sec=0, preserve_dir=str(p1))
    assert rc == 1 and 'COLLECT_FAILED' in '\n'.join(lines)
    d1 = next(p1.iterdir())
    assert (d1 / 'collect.out').is_file()

    p2 = normalize_path(tmp_path / 'p_mismatch')
    lines2 = []
    rc2 = g.run_grouped(CMD, {}, str(work), cpu_count=8, runner=FakeRunner(nodeids(), {'g2': dict(tests=99)}),
                        out=lines2.append, tmp_parent=str(work), timings_path=str(work / 'none.json'),
                        sequential=SEQ, heartbeat_sec=0, preserve_dir=str(p2))
    assert rc2 == 1 and 'COUNT_MISMATCH' in '\n'.join(lines2)
    d2 = next(p2.iterdir())
    assert (d2 / 'g1.xml').is_file() and (d2 / 'g2.xml').is_file()


def test_failed_preserve_color_env_and_non_ascii_path(tmp_path):
    work = normalize_path(tmp_path / 'work')
    work.mkdir()
    suite = make_suite(work, bad=True)
    p_non_ascii = normalize_path(tmp_path / '失敗保留_測試')
    lines = []
    with tempfile.TemporaryDirectory() as iso_tmp:
        env = _isolated_grouped_env(iso_tmp)
        env['FORCE_COLOR'] = '1'
        env['PY_COLORS'] = '1'
        rc = g.run_grouped([sys.executable, '-m', 'pytest', str(suite), '-q'], env, str(work), cpu_count=4,
                           out=lines.append, tmp_parent=str(work), timings_path=str(work / 'none.json'),
                           sequential=(), heartbeat_sec=0, preserve_dir=str(p_non_ascii))
    assert rc == 1
    sdir = next(p_non_ascii.iterdir())
    m = json.loads((sdir / 'manifest.json').read_text(encoding='utf-8'))
    out_raw = (sdir / (m['failed_groups'][0] + '.out')).read_text(encoding='utf-8')
    assert '\x1b[' not in out_raw



# ---- TD-203: GATE4_ENV_SLOW observe-only slowdown detection tests ----------------------------------------------------
def test_env_slow_emits_line_and_record_without_failing_pass(tmp_path):
    assert g.ENV_SLOW_RATIO_THRESHOLD == 2.5
    assert g.ENV_SLOW_MIN_BASELINE_SEC == 1.0

    # Unit exact boundary ratio == 2.5 and baseline == 1.0 + edge guards for mutant hardening
    exact = g.evaluate_env_slow(['a.py'], {'a.py': 1.0}, 2.5)
    assert exact == {'phase': 'seq', 'ratio': 2.5, 'actual_sec': 2.5, 'baseline_sec': 1.0, 'threshold': 2.5}
    sample = g.evaluate_env_slow(['a.py', 'b.py'], {'a.py': 6.0, 'b.py': 4.0, 'other.py': 99.0}, 37.44)
    assert sample == {'phase': 'seq', 'ratio': 3.74, 'actual_sec': 37.4, 'baseline_sec': 10.0, 'threshold': 2.5}
    res_sub1 = g.evaluate_env_slow(['a.py'], {'a.py': 0.5}, 0.5, threshold=0.5, min_baseline_sec=0.5)
    assert res_sub1 == {'phase': 'seq', 'ratio': 1.0, 'actual_sec': 0.5, 'baseline_sec': 0.5, 'threshold': 0.5}
    res_frac = g.evaluate_env_slow(['a.py'], {'a.py': 10.25}, 30.75)
    assert res_frac is not None and res_frac['baseline_sec'] == 10.2 and res_frac['actual_sec'] == 30.8
    assert g.evaluate_env_slow(['a.py', 'b.py'], {'a.py': 10.0, 'b.py': float('inf')}, 30.0) is not None
    assert g.evaluate_env_slow(['a.py', 'b.py'], {'a.py': 10.0, 'b.py': -5.0}, 25.0) == exact | {'ratio': 2.5, 'actual_sec': 25.0, 'baseline_sec': 10.0, 'threshold': 2.5}

    # Grouped PASS run with slow seq clock emits GATE4_ENV_SLOW before GATE4_GROUPS_RESULT and keeps rc=0
    tfile = tmp_path / 'timings.json'
    tfile.write_text(json.dumps({'schema_version': 1, 'files': {'scripts/tests/test_a.py': 10.0}}),
                     encoding='utf-8', newline='\n')
    now = [0.0]

    def slow_seq_clock():
        return now[0]

    base_runner = FakeRunner(nodeids())

    def timed_runner(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None, **kw):
        if '--basetemp' in cmd and os.path.basename(cmd[cmd.index('--basetemp') + 1]) == 'bt-seq':
            now[0] += 37.3
        return base_runner(cmd, cwd, timeout, env=env, merge_stderr=merge_stderr, capture_path=capture_path)

    lines = []
    rc = g.run_grouped(CMD, raw_env(tmp_path), str(tmp_path), cpu_count=8, runner=timed_runner, out=lines.append,
                       tmp_parent=str(tmp_path), timings_path=str(tfile), sequential=SEQ, heartbeat_sec=0,
                       clock=slow_seq_clock, started=0.0)
    text = '\n'.join(lines)
    assert rc == 0
    expected_line = 'GATE4_ENV_SLOW phase=seq ratio=3.73 actual_sec=37.3 baseline_sec=10.0 threshold=2.5'
    assert expected_line in lines
    assert text.index('GATE4_ENV_SLOW ') < text.index('GATE4_GROUPS_RESULT status=PASS')
    rec = read_record(tmp_path)
    assert rec['status'] == 'PASS' and rec['reasons'] == []
    assert rec['total_sec'] == 37.3 and rec['total_sec'] != round(rec['total_sec'], 0)
    assert rec['env_slow'] == {'phase': 'seq', 'ratio': 3.73, 'actual_sec': 37.3, 'baseline_sec': 10.0, 'threshold': 2.5}

    # Failing run with slow seq also preserves actual FAIL reasons without interference
    now[0] = 0.0
    fail_tmp = tmp_path / 'fail_run'
    fail_tmp.mkdir()
    base_fail = FakeRunner(nodeids(), {'g2': dict(rc=1, failures=1)})

    def timed_fail_runner(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None, **kw):
        if '--basetemp' in cmd and os.path.basename(cmd[cmd.index('--basetemp') + 1]) == 'bt-seq':
            now[0] += 37.3
        return base_fail(cmd, cwd, timeout, env=env, merge_stderr=merge_stderr, capture_path=capture_path)

    flines = []
    rc_f = g.run_grouped(CMD, raw_env(fail_tmp), str(fail_tmp), cpu_count=8, runner=timed_fail_runner, out=flines.append,
                         tmp_parent=str(fail_tmp), timings_path=str(tfile), sequential=SEQ, heartbeat_sec=0,
                         clock=slow_seq_clock, started=0.0)
    assert rc_f == 1 and expected_line in flines
    frec = json.loads((fail_tmp / 'task.raw.gate4-groups.json').read_text(encoding='utf-8'))
    assert frec['status'] == 'FAIL' and 'env_slow' in frec


def test_env_slow_below_threshold_or_missing_timings_emits_nothing(tmp_path):
    # Negative controls N5/N6 + invalid inputs
    assert g.evaluate_env_slow([], {'a.py': 10.0}, 50.0) is None
    assert g.evaluate_env_slow(None, {'a.py': 10.0}, 30.0) is None
    assert g.evaluate_env_slow(['a.py'], None, 50.0) is None
    assert g.evaluate_env_slow(['a.py'], {'a.py': 0.2}, True, threshold=2.5, min_baseline_sec=0.1) is None
    assert g.evaluate_env_slow(['a.py'], {'a.py': 10.0}, '100') is None
    assert g.evaluate_env_slow(['a.py'], {'a.py': 0.99}, 50.0) is None
    assert g.evaluate_env_slow(['a.py'], {'a.py': -5.0}, 50.0) is None
    assert g.evaluate_env_slow(['a.py'], {'a.py': True}, 50.0) is None
    assert g.evaluate_env_slow(['a.py'], {'a.py': float('nan')}, 50.0) is None
    assert g.evaluate_env_slow(['a.py', 'b.py'], {'a.py': 10.0, 'b.py': -5.0}, 20.0) is None
    assert g.evaluate_env_slow(['a.py'], {'a.py': 10.0}, True) is None
    assert g.evaluate_env_slow(['a.py'], {'a.py': 10.0}, -1.0) is None
    assert g.evaluate_env_slow(['a.py'], {'a.py': 10.0}, float('inf')) is None
    assert g.evaluate_env_slow(['a.py'], {'a.py': 10.0}, 50.0, threshold=0.0) is None
    assert g.evaluate_env_slow(['a.py'], {'a.py': 10.0}, 50.0, min_baseline_sec=0.0) is None
    assert g.evaluate_env_slow(['a.py'], {'a.py': 10.0}, 24.99) is None

    # Normal-speed run emits no GATE4_ENV_SLOW and omits env_slow from record JSON
    tfile = tmp_path / 'timings.json'
    tfile.write_text(json.dumps({'schema_version': 1, 'files': {'scripts/tests/test_a.py': 10.0}}),
                     encoding='utf-8', newline='\n')
    now = [0.0]
    base_runner = FakeRunner(nodeids())

    def fast_runner(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None, **kw):
        now[0] += 11.8 if ('--basetemp' in cmd and os.path.basename(cmd[cmd.index('--basetemp') + 1]) == 'bt-seq') else 0.5
        return base_runner(cmd, cwd, timeout, env=env, merge_stderr=merge_stderr, capture_path=capture_path)

    lines = []
    rc = g.run_grouped(CMD, raw_env(tmp_path), str(tmp_path), cpu_count=8, runner=fast_runner, out=lines.append,
                       tmp_parent=str(tmp_path), timings_path=str(tfile), sequential=SEQ, heartbeat_sec=0,
                       clock=lambda: now[0], started=0.0)
    assert rc == 0
    assert not any(l.startswith('GATE4_ENV_SLOW') for l in lines)
    assert 'env_slow' not in read_record(tmp_path)

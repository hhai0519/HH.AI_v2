# -*- coding: utf-8 -*-
"""G3 Delivery Core R1 unit controls: exclusive-create ledger (S1+M3), EXECUTOR-START.txt (TD-084),
single read-only PRESTART_READY block (TD-131 M2A + TD-026), assemble Block 3 self-check (M1),
.fullmatch() hardening, TD-156 boundaries, and TD-133 288-case exhaustive matrices.
"""
import builtins
import datetime
import hashlib
import itertools
import os
import stat
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import delivery_pack as dp  # noqa: E402
import prompt_builder as pb  # noqa: E402
from test_prompt_builder import TASK, _definition, repo  # noqa: E402,F401

DL = 'C:\\Users\\U\\Downloads'
WS = 'C:\\Users\\U\\Desktop\\HH.AI_v2'
ROLE = 'AUD-UNIT-261024'
NOW = datetime.datetime(2026, 12, 5, 14, 0, tzinfo=datetime.timezone.utc)
VALID_BASE = '4ff6a782e3a56046ee6a22f03ee431565433229b'


@pytest.fixture(scope='module')
def module_prompt_env(tmp_path_factory):
    from test_prompt_builder import _git, _write_rules

    base_tmp = tmp_path_factory.mktemp('g3r1_mod')
    root = base_tmp / 'repo'
    (root / 'scripts').mkdir(parents=True)
    (root / 'docs').mkdir()
    (root / 'scripts' / 'tool.py').write_bytes(b'def a():\n    return 1\n\n\ndef b():\n    return 2\n')
    (root / 'docs' / 'EXEC-LOG.md').write_bytes(b'| batch commit | date | result |\n|---|---|---|\n| BOOTSTRAP | 2026-09-01 | ok |\n')
    (root / 'docs' / 'BOARD.md').write_bytes('# Board\n**NEXT_SLICE**：old\n| X-1 | row |\n| X-2 | row |\n'.encode('utf-8'))
    _write_rules(root)
    for rel in ('scripts/readonly_probe.py', 'scripts/prompt_builder.py',
                'scripts/batch_runner.py', 'scripts/c9_base_guard.py',
                'scripts/c9_local_history_guard.py', 'scripts/c9_s1_capture_guard.py',
                'scripts/s1_evidence.py', 'scripts/s1_full_capture.py'):
        t = root / rel
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_bytes(('# fixture ' + rel + '\n').encode('utf-8'))
    (root / 'scripts' / 'batch_runner.py').write_bytes(b"PRODUCTION_STEPS = ('preflight', 'setup', 'apply')\n")
    _git(str(root), 'init', '-q')
    _git(str(root), 'add', '.')
    _git(str(root), 'commit', '-q', '-m', 'base')
    base = _git(str(root), 'rev-parse', 'HEAD').stdout.decode().strip()
    out = base_tmp / 'built'
    assert pb.main(['build', '--repo', str(root), '--definition', _definition(base_tmp, base), '--out-dir', str(out)]) == 0
    return str(root), out / (TASK + '-prompt.txt')


@pytest.fixture
def built_prompt(module_prompt_env):
    return module_prompt_env[1]


@pytest.fixture
def mod_repo_root(module_prompt_env):
    return module_prompt_env[0]


def _code(fn, *a, **kw):
    with pytest.raises((dp.PackError, pb.BuildError)) as exc:
        fn(*a, **kw)
    return str(exc.value)


def _patch_native(monkeypatch, *, native=True, base=VALID_BASE):
    real = dp.prompt_builder.batch_runner.load_spec

    def fake(lines, task):
        spec = dict(real(lines, task))
        spec.update({'kind': 'production', 'native_preview': native, 'base_oid': base})
        return spec

    monkeypatch.setattr(dp.prompt_builder.batch_runner, 'load_spec', fake)


def _valid_reply_text(pack_dir, *, include_b1=True, include_prestart=False,
                      b1_before_b3=True, b2_before_b3=True, pre_before_b3=True,
                      b3_override=None, include_auditor_time=True, combined_time=False):
    _, b1, b2, b3 = dp.parse_delivery((pack_dir / 'DELIVERY.txt').read_bytes().decode('utf-8'))
    pre_path = pack_dir / 'PRESTART.txt'
    pre_lines = pre_path.read_bytes().decode('utf-8')[:-1].split('\n') if pre_path.exists() else []
    use_b3 = b3 if b3_override is None else b3_override
    parts = ['## 交付']
    if include_prestart and pre_before_b3:
        parts.extend(pre_lines)
    if include_b1 and b1_before_b3:
        parts.extend(['```powershell'] + b1 + ['```'])
    if b2_before_b3:
        parts.extend(['```text'] + b2 + ['```'])
    parts.extend(['```text'] + use_b3 + ['```'])
    if include_prestart and not pre_before_b3:
        parts.extend(pre_lines)
    if include_b1 and not b1_before_b3:
        parts.extend(['```powershell'] + b1 + ['```'])
    if not b2_before_b3:
        parts.extend(['```text'] + b2 + ['```'])
    if combined_time:
        parts.append('- Executor 與審查官 10 至 20 分鐘。依據：合併試算。')
    else:
        parts.append('- Executor 10 至 20 分鐘。依據：實測。')
        if include_auditor_time:
            parts.append('- 審查官 20 至 30 分鐘。依據：核對。')
    return '\n'.join(parts) + '\n'


# ---- D1 / D2 / D3 / M3 / S1: exclusive-create ledger ------------------------------------------------------

def test_fast_unit_g3r1_build_requires_ledger_by_default(tmp_path, built_prompt):
    out = tmp_path / 'pack_no_flag'
    assert _code(dp.build, str(built_prompt), ROLE, DL, WS, str(out), now=NOW) == 'LEDGER_REQUIRED'
    assert not out.exists()
    assert dp.main(['build', '--prompt', str(built_prompt), '--role-code', ROLE,
                    '--download-dir', DL, '--workspace', WS, '--out-dir', str(out)]) == 1
    assert not out.exists()
    # Explicit --no-ledger opts out intentionally.
    assert dp.main(['build', '--prompt', str(built_prompt), '--role-code', ROLE,
                    '--download-dir', DL, '--workspace', WS, '--out-dir', str(out), '--no-ledger']) == 0
    assert (out / 'DELIVERY.txt').is_file()


def test_fast_unit_g3r1_build_rejects_conflicting_ledger_flags(tmp_path, built_prompt):
    out = tmp_path / 'pack_conflict'
    ledger = tmp_path / 'ledger'
    assert _code(dp.build, str(built_prompt), ROLE, DL, WS, str(out), now=NOW,
                 ledger_dir=str(ledger), allow_no_ledger=True) == 'LEDGER_FLAGS_CONFLICT'
    assert not out.exists() and not ledger.exists()
    assert dp.main(['build', '--prompt', str(built_prompt), '--role-code', ROLE,
                    '--download-dir', DL, '--workspace', WS, '--out-dir', str(out),
                    '--ledger', str(ledger), '--no-ledger']) == 1
    assert not out.exists() and not ledger.exists()


def test_fast_unit_g3r1_ledger_rejects_same_task_different_sha(tmp_path, built_prompt):
    ledger = tmp_path / 'ledger'
    out1 = tmp_path / 'pack1'
    _, _, _, sha1 = dp.build(str(built_prompt), ROLE, DL, WS, str(out1), now=NOW, ledger_dir=str(ledger))
    entry = ledger / (TASK + '.sha256')
    assert entry.read_bytes() == (sha1 + '\n').encode('ascii')

    # Same TASK_ID + identical prompt bytes succeeds idempotently.
    out_idem = tmp_path / 'pack_idem'
    _, _, _, sha_idem = dp.build(str(built_prompt), ROLE, DL, WS, str(out_idem), now=NOW, ledger_dir=str(ledger))
    assert sha_idem == sha1 and (out_idem / 'DELIVERY.txt').is_file()

    # Same TASK_ID + different prompt bytes fails closed with zero writes to out2.
    alt_prompt = tmp_path / 'alt' / (TASK + '-prompt.txt')
    alt_prompt.parent.mkdir()
    alt_prompt.write_bytes(built_prompt.read_bytes() + b' ')
    out2 = tmp_path / 'pack2'
    assert _code(dp.build, str(alt_prompt), ROLE, DL, WS, str(out2), now=NOW, ledger_dir=str(ledger)) == 'TASK_ID_SHA_CONFLICT'
    assert not out2.exists() and entry.read_bytes() == (sha1 + '\n').encode('ascii')

    # verify-reply --ledger checks ledger entry existence and SHA equality.
    reply_ok = tmp_path / 'reply.md'
    reply_ok.write_bytes(_valid_reply_text(out1).encode('utf-8'))
    assert dp.verify_reply(str(out1), reply_ok.read_bytes().decode('utf-8'), ledger_dir=str(ledger)) is True
    assert dp.main(['verify-reply', '--pack-dir', str(out1), '--reply', str(reply_ok), '--ledger', str(ledger)]) == 0
    assert _code(dp.verify_reply, str(out1), reply_ok.read_bytes().decode('utf-8'),
                 ledger_dir=str(tmp_path / 'empty_ledger')) == 'LEDGER_TASK_MISSING'
    entry.write_bytes((('0' * 64) + '\n').encode('ascii'))
    assert _code(dp.verify_reply, str(out1), reply_ok.read_bytes().decode('utf-8'),
                 ledger_dir=str(ledger)) == 'TASK_ID_SHA_CONFLICT'


def test_fast_unit_g3r1_ledger_m3_recorded_before_pack_write_failure(tmp_path, built_prompt, monkeypatch):
    """M3: ledger entry is written BEFORE pack creation; injected failure leaves entry intact and blocks drift."""
    ledger = tmp_path / 'ledger_m3'
    out1 = tmp_path / 'pack_fail'

    def boom(_path, _data):
        raise OSError('injected pack write failure')

    monkeypatch.setattr(dp, '_write_new', boom)
    with pytest.raises(OSError, match='injected pack write failure'):
        dp.build(str(built_prompt), ROLE, DL, WS, str(out1), now=NOW, ledger_dir=str(ledger))

    entry = ledger / (TASK + '.sha256')
    want_sha = hashlib.sha256(built_prompt.read_bytes()).hexdigest().upper()
    assert entry.read_bytes() == (want_sha + '\n').encode('ascii')

    monkeypatch.undo()
    # Different SHA with same TASK_ID must be refused even though pack1 never finished writing.
    alt = tmp_path / 'alt2' / (TASK + '-prompt.txt')
    alt.parent.mkdir()
    alt.write_bytes(built_prompt.read_bytes() + b'\n')
    out_conflict = tmp_path / 'pack_conflict_after_m3'
    assert _code(dp.build, str(alt), ROLE, DL, WS, str(out_conflict), now=NOW,
                 ledger_dir=str(ledger)) == 'TASK_ID_SHA_CONFLICT'
    assert not out_conflict.exists()

    # Identical SHA rerun succeeds idempotently.
    out_retry = tmp_path / 'pack_retry'
    dp.build(str(built_prompt), ROLE, DL, WS, str(out_retry), now=NOW, ledger_dir=str(ledger))
    assert (out_retry / dp.EXECUTOR_START_NAME).is_file()


def test_fast_unit_g3r1_ledger_rejects_paths_inside_out_dir_or_git_repo(tmp_path, built_prompt, mod_repo_root):
    root = mod_repo_root
    out = tmp_path / 'pack'
    assert _code(dp.build, str(built_prompt), ROLE, DL, WS, str(out), now=NOW,
                 ledger_dir=str(Path(root) / 'sub_ledger')) == 'LEDGER_INSIDE_GIT_REPO'
    assert _code(dp.build, str(built_prompt), ROLE, DL, WS, str(out), now=NOW,
                 ledger_dir=str(out / 'inside')) == 'LEDGER_INSIDE_OUT_DIR'
    assert _code(dp.build, str(built_prompt), ROLE, DL, WS, str(out), now=NOW,
                 ledger_dir=str(out)) == 'LEDGER_INSIDE_OUT_DIR'
    assert _code(dp.build, str(built_prompt), ROLE, DL, WS, str(out), now=NOW,
                 ledger_dir=str(built_prompt.parent)) == 'LEDGER_PATH_COLLISION'
    assert _code(dp.build, str(built_prompt), ROLE, DL, WS, str(out), now=NOW,
                 ledger_dir='  bad\n') == 'LEDGER_PATH_INVALID'
    assert _code(dp.build, str(built_prompt), ROLE, DL, WS, str(out), now=NOW,
                 ledger_dir='') == 'LEDGER_PATH_INVALID'
    non_dir = tmp_path / 'a_file'
    non_dir.write_bytes(b'x\n')
    assert _code(dp.build, str(built_prompt), ROLE, DL, WS, str(out), now=NOW,
                 ledger_dir=str(non_dir)) == 'LEDGER_NOT_DIR'


def test_fast_unit_g3r1_ledger_rejects_symlink_and_windows_reparse_point(tmp_path, built_prompt, monkeypatch):
    class FakeStat:
        def __init__(self, st_mode, attrs=None):
            self.st_mode = st_mode
            self.st_file_attributes = attrs

    assert dp._is_reparse_stat(FakeStat(stat.S_IFDIR, None)) is False
    assert dp._is_reparse_stat(FakeStat(stat.S_IFDIR, 0)) is False
    assert dp._is_reparse_stat(FakeStat(stat.S_IFDIR, 0x400)) is True

    # Ancestor symlink triggers LEDGER_UNSAFE_PATH.
    anc_target = tmp_path / 'anc_dir'
    anc_target.mkdir()
    real_lstat = Path.lstat

    def fake_lstat_symlink(self):
        if self == anc_target:
            return FakeStat(stat.S_IFLNK | 0o777, 0)
        return real_lstat(self)

    monkeypatch.setattr(Path, 'lstat', fake_lstat_symlink)
    assert _code(dp._validate_ledger_dir, str(anc_target / 'child')) == 'LEDGER_UNSAFE_PATH'

    # Windows 0x400 reparse point triggers LEDGER_UNSAFE_PATH even without S_IFLNK.
    def fake_lstat_reparse(self):
        if self == anc_target:
            return FakeStat(stat.S_IFDIR | 0o755, 0x400)
        return real_lstat(self)

    monkeypatch.setattr(Path, 'lstat', fake_lstat_reparse)
    assert _code(dp._validate_ledger_dir, str(anc_target / 'child')) == 'LEDGER_UNSAFE_PATH'
    monkeypatch.undo()


@pytest.mark.parametrize('payload', [
    b'',
    ('a' * 64 + '\n').encode('ascii'),
    ('A' * 64 + '\r\n').encode('ascii'),
    b'\xef\xbb\xbf' + ('A' * 64 + '\n').encode('ascii'),
    ('A' * 63 + '\n').encode('ascii'),
    ('A' * 64).encode('ascii'),
    ('Z' * 64 + '\n').encode('ascii'),
    ('A' * 64 + 'B').encode('ascii'),
])
def test_fast_unit_g3r1_ledger_rejects_corrupt_bom_crlf_and_bad_sha(tmp_path, built_prompt, payload):
    ledger = tmp_path / 'ledger_corrupt'
    ledger.mkdir()
    entry = ledger / (TASK + '.sha256')
    entry.write_bytes(payload)
    out = tmp_path / 'out'
    assert _code(dp.build, str(built_prompt), ROLE, DL, WS, str(out), now=NOW,
                 ledger_dir=str(ledger)) == 'LEDGER_CORRUPT'
    assert not out.exists() and entry.read_bytes() == payload


def test_fast_unit_g3r1_ledger_supports_non_ascii_and_long_path(tmp_path, built_prompt):
    long_sub = 'sub_' + ('測試路徑' * 3)
    ledger = tmp_path / long_sub / 'nested_dir' / 'ledger'
    out = tmp_path / 'out_non_ascii'
    _, _, _, sha = dp.build(str(built_prompt), ROLE, DL, WS, str(out), now=NOW, ledger_dir=str(ledger))
    assert (ledger / (TASK + '.sha256')).read_bytes() == (sha + '\n').encode('ascii')


def test_fast_unit_g3r1_ledger_concurrent_exclusive_create(tmp_path, built_prompt):
    ledger = tmp_path / 'ledger_race'
    p1 = built_prompt
    p2_dir = tmp_path / 'p2'
    p2_dir.mkdir()
    p2 = p2_dir / (TASK + '-prompt.txt')
    p2.write_bytes(p1.read_bytes() + b' ')
    barrier = threading.Barrier(2)
    results = []

    def worker(idx, prm):
        barrier.wait(timeout=5)
        out = tmp_path / f'out_t{idx}'
        try:
            dp.build(str(prm), ROLE, DL, WS, str(out), now=NOW, ledger_dir=str(ledger))
            results.append(('OK', idx))
        except dp.PackError as exc:
            results.append((str(exc), idx))

    threads = [threading.Thread(target=worker, args=(0, p1)), threading.Thread(target=worker, args=(1, p2))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    statuses = sorted(r[0] for r in results)
    assert statuses == ['OK', 'TASK_ID_SHA_CONFLICT']
    dp._read_ledger_entry(ledger / (TASK + '.sha256'))


# ---- TD-084 & M1: EXECUTOR-START.txt and assemble() self-check ------------------------------------------

def test_fast_unit_g3r1_executor_start_written_and_rebuild_checked(tmp_path, built_prompt, capsys):
    ledger = tmp_path / 'ledger_es'
    out = tmp_path / 'pack_es'
    assert dp.main(['build', '--prompt', str(built_prompt), '--role-code', ROLE,
                    '--download-dir', DL, '--workspace', WS, '--out-dir', str(out),
                    '--ledger', str(ledger)]) == 0
    stdout = capsys.readouterr().out
    es = out / 'EXECUTOR-START.txt'
    assert es.is_file()
    expected_es = ('\n'.join(pb.startup_lines(str(built_prompt), DL, WS)[2:5]) + '\n').encode('utf-8')
    assert es.read_bytes() == expected_es
    want_es_line = 'PACK_EXECUTOR_START=EXECUTOR-START.txt sha256=' + hashlib.sha256(expected_es).hexdigest().upper()
    assert want_es_line in stdout.splitlines()
    dp.rebuild_pack(str(out))

    # Tampering or removing EXECUTOR-START.txt fails rebuild_pack.
    es.write_bytes(expected_es + b'x')
    assert _code(dp.rebuild_pack, str(out)) == 'PACK_REBUILD_MISMATCH'
    es.unlink()
    assert _code(dp.rebuild_pack, str(out)) == 'PACK_FILE_SET_MISMATCH'


@pytest.mark.parametrize('kind', ['bad_line_count', 'bad_l0_task', 'bad_l0_ws', 'bad_task', 'bad_source',
                                  'upper_sha', 'wrong_sha', 'bad_l2_ref'])
def test_fast_unit_g3r1_assemble_selfcheck_rejects_bad_block3(tmp_path, built_prompt, monkeypatch, kind):
    real_startup = pb.startup_lines
    base_lines = real_startup(str(built_prompt), DL, WS)

    def tampered_startup(prompt_path, dl, ws):
        lines = list(base_lines)
        if kind == 'bad_line_count':
            lines = lines[:4] + lines[5:]
            # Keep startup[1] and startup[5] positions mismatched cleanly via validate direct test if shape checked.
            return real_startup(prompt_path, dl, ws)
        if kind == 'bad_l0_task':
            lines[2] = lines[2].replace(TASK, 'OTHER-TASK-261205')
        elif kind == 'bad_l0_ws':
            lines[2] = lines[2].replace(WS, 'C:\\Users\\Other\\W')
        elif kind == 'bad_task':
            lines[3] = lines[3].replace(f'--task-id {TASK}', '--task-id OTHER-TASK-261205', 1)
        elif kind == 'bad_source':
            lines[3] = lines[3].replace(DL, 'C:\\Users\\Other\\Downloads')
        elif kind == 'upper_sha':
            h = lines[3].split('--sha256 ')[1]
            lines[3] = lines[3].replace(h, h.upper())
        elif kind == 'wrong_sha':
            h = lines[3].split('--sha256 ')[1]
            flipped = ('1' if h[0] == '0' else '0') + h[1:]
            lines[3] = lines[3].replace(h, flipped)
        elif kind == 'bad_l2_ref':
            lines[4] = lines[4].replace('.git/' + TASK + '-prompt.txt', '.git/OTHER-prompt.txt')
        return lines

    if kind == 'bad_line_count':
        assert _code(dp.validate_block3_binding, base_lines[2:4], TASK,
                     hashlib.sha256(built_prompt.read_bytes()).hexdigest(), DL, WS) == 'STARTUP_BLOCK3_BINDING_MISMATCH'
        return
    monkeypatch.setattr(pb, 'startup_lines', tampered_startup)
    assert _code(dp.assemble, str(built_prompt), ROLE, DL, WS, '261205-1400') == 'STARTUP_BLOCK3_BINDING_MISMATCH'


# ---- TD-131 M2A / TD-026 / verify_reply / .fullmatch() --------------------------------------------------

def test_fast_unit_g3r1_prestart_ready_structure_and_no_git_switch():
    block = dp.prestart_ready_block(DL, TASK + '-prompt.txt', 'Z.zip', 'A' * 64, VALID_BASE, WS)
    assert 'git' in block and 'switch' not in block
    order = [
        'POWERSHELL_51_REQUIRED',
        'ExtractToFile($e, $p, $false)',
        'PROMPT_MISSING',
        'PROMPT_SHA_MISMATCH',
        'Get-Process',
        'ANTIGRAVITY_NOT_CLOSED',
        'status --porcelain --untracked-files=all',
        'W2_NOT_CLEAN',
        'rev-parse HEAD',
        "W2_HEAD_MISMATCH expected=' + $base + ' actual='",
        "'PRESTART_READY'",
    ]
    positions = [block.index(tok) for tok in order]
    assert positions == sorted(positions)
    text = '\n'.join(dp.prestart_lines(DL, TASK + '-prompt.txt', 'Z.zip', 'A' * 64, VALID_BASE, WS))
    assert text.count('```powershell') == 1
    assert 'Source Control 面板不會自動更新屬預期' in text
    assert 'switch' not in text


def test_fast_unit_g3r1_native_reply_rejects_redundant_block1(tmp_path, built_prompt, monkeypatch):
    _patch_native(monkeypatch, native=True, base=VALID_BASE)
    out = tmp_path / 'pack_np'
    dp.build(str(built_prompt), ROLE, DL, WS, str(out), now=NOW, ledger_dir=str(tmp_path / 'l_np'))
    good = _valid_reply_text(out, include_b1=False, include_prestart=True)
    assert dp.verify_reply(str(out), good) is True
    redundant = _valid_reply_text(out, include_b1=True, include_prestart=True)
    assert _code(dp.verify_reply, str(out), redundant) == 'REPLY_BLOCK1_REDUNDANT_WITH_PRESTART'
    assert _code(dp.verify_reply, str(out), _valid_reply_text(out, include_b1=False, include_prestart=False)) == 'REPLY_PRESTART_MISSING'
    assert _code(dp.verify_reply, str(out), _valid_reply_text(out, include_b1=False, include_prestart=True, pre_before_b3=False)) == 'REPLY_PRESTART_ORDER'


def test_fast_unit_g3r1_trailing_newline_rejected_everywhere(tmp_path, built_prompt, monkeypatch):
    assert _code(dp.block1_text, DL, 'T-prompt.txt\n', 'Z.zip', 'A' * 64) == 'NAME_UNSAFE'
    assert _code(dp.block1_text, DL, 'T-prompt.txt', 'Z.zip\n', 'A' * 64) == 'NAME_UNSAFE'
    assert _code(dp.block1_text, DL, 'T-prompt.txt', 'Z.zip', ('A' * 64) + '\n') == 'SHA_INVALID'
    assert _code(dp.prestart_ready_block, DL, 'T-prompt.txt', 'Z.zip', 'A' * 64, VALID_BASE + '\n', WS) == 'BASE_INVALID'
    assert _code(dp.assemble, str(built_prompt), ROLE + '\n', DL, WS, '261205-1400') == 'ROLE_CODE_INVALID'
    assert _code(dp.assemble, str(built_prompt), ROLE, DL, WS, '261205-1400\n') == 'STAMP_INVALID'
    out = tmp_path / 'pack_fm'
    dp.build(str(built_prompt), ROLE, DL, WS, str(out), now=NOW, ledger_dir=str(tmp_path / 'l_fm'))
    dpath = out / 'DELIVERY.txt'
    dpath.write_bytes(dpath.read_bytes().replace(f'PACK_TASK={TASK}\n'.encode(), f'PACK_TASK={TASK} \n'.encode(), 1))
    assert _code(dp.rebuild_pack, str(out)) == 'DELIVERY_SHAPE'


# ---- TD-133 288-case deterministic matrices ---------------------------------------------------------------

def test_fast_unit_g3r1_td133_ledger_decision_matrix(tmp_path, built_prompt, mod_repo_root):
    root = mod_repo_root
    p_bytes = built_prompt.read_bytes()
    alt_prompt = tmp_path / 'alt_m' / (TASK + '-prompt.txt')
    alt_prompt.parent.mkdir()
    alt_prompt.write_bytes(p_bytes + b' ')
    cases = list(itertools.product(
        ('safe_external', 'inside_out_or_repo', 'unsafe_reparse'),
        ('absent', 'valid_entry', 'corrupt_or_bom'),
        (False, True),
        (True, False),
        (True, False),
    ))
    assert len(cases) == 72

    for idx, (path_safety, ledger_state, task_present, sha_match, out_empty) in enumerate(cases):
        case_dir = tmp_path / f'm1_{idx}'
        case_dir.mkdir()
        out_dir = case_dir / 'pack_out'
        if not out_empty:
            out_dir.mkdir()
            (out_dir / 'keep.txt').write_bytes(b'x\n')
        use_prompt = built_prompt if sha_match else alt_prompt
        has_entry = ledger_state != 'absent' and task_present
        if path_safety == 'inside_out_or_repo':
            ledger_arg = str(Path(root) / 'repo_ledger')
        else:
            ledger_arg = str(case_dir / 'ledger')
            if has_entry:
                Path(ledger_arg).mkdir()
                entry = Path(ledger_arg) / (TASK + '.sha256')
                if ledger_state == 'valid_entry':
                    want = hashlib.sha256(p_bytes).hexdigest().upper()
                    entry.write_bytes((want + '\n').encode('ascii'))
                else:
                    entry.write_bytes(b'\xef\xbb\xbf' + ('A' * 64 + '\n').encode('ascii'))

        real_lstat = Path.lstat
        if path_safety == 'unsafe_reparse':
            class FakeLstat:
                st_mode = stat.S_IFDIR | 0o755
                st_file_attributes = 0x400

            def fake_lstat(self):
                if self == Path(os.path.abspath(ledger_arg)):
                    return FakeLstat()
                return real_lstat(self)

            old_lstat = Path.lstat
            Path.lstat = fake_lstat
        else:
            old_lstat = None

        try:
            should_pass = (out_empty and path_safety == 'safe_external'
                           and (not has_entry or (ledger_state != 'corrupt_or_bom' and sha_match)))
            if should_pass:
                dp.build(str(use_prompt), ROLE, DL, WS, str(out_dir), now=NOW, ledger_dir=ledger_arg)
                assert (out_dir / dp.EXECUTOR_START_NAME).is_file()
            else:
                code = _code(dp.build, str(use_prompt), ROLE, DL, WS, str(out_dir), now=NOW, ledger_dir=ledger_arg)
                if not out_empty:
                    assert code == 'OUT_DIR_NOT_EMPTY'
                elif path_safety == 'unsafe_reparse':
                    assert code == 'LEDGER_UNSAFE_PATH'
                elif path_safety == 'inside_out_or_repo':
                    assert code == 'LEDGER_INSIDE_GIT_REPO'
                elif ledger_state == 'corrupt_or_bom' and has_entry:
                    assert code == 'LEDGER_CORRUPT'
                else:
                    assert code == 'TASK_ID_SHA_CONFLICT'
                    assert not out_dir.exists()
        finally:
            if old_lstat is not None:
                Path.lstat = old_lstat


def test_fast_unit_g3r1_td133_reply_verify_matrix(tmp_path, built_prompt, monkeypatch):
    plain_out = tmp_path / 'plain_pack'
    dp.build(str(built_prompt), ROLE, DL, WS, str(plain_out), now=NOW, ledger_dir=str(tmp_path / 'l1'))
    blocks3_plain = dp.rebuild_pack(str(plain_out))

    _patch_native(monkeypatch, native=True, base=VALID_BASE)
    np_out = tmp_path / 'np_pack'
    dp.build(str(built_prompt), ROLE, DL, WS, str(np_out), now=NOW, ledger_dir=str(tmp_path / 'l2'))
    blocks3_np = dp.rebuild_pack(str(np_out))
    assert dp.verify_reply(str(np_out), _valid_reply_text(np_out, include_b1=False, include_prestart=True)) is True
    pre_np = (np_out / dp.PRESTART_NAME).read_bytes().decode('utf-8')[:-1].split('\n')

    _, b2_lines, b3_ok = blocks3_plain
    b3_upper = [b3_ok[0], b3_ok[1].replace('--sha256 ' + b3_ok[1].split('--sha256 ')[1],
                                          '--sha256 ' + b3_ok[1].split('--sha256 ')[1].upper()), b3_ok[2]]
    b3_bad = [b3_ok[0], b3_ok[1].replace(TASK, 'OTHER-TASK-261205', 1), b3_ok[2]]

    combos = list(itertools.product(
        (False, True),
        ('absent', 'valid_single'),
        ('absent', 'valid_before_b3', 'after_b3_or_altered'),
        ('valid_before_b3', 'missing'),
        ('valid_lower_sha', 'uppercase_sha', 'task_mismatch'),
        ('both_valid', 'missing_auditor', 'combined_line'),
    ))
    assert len(combos) == 216

    for pre_mode, b1_st, pre_st, b2_st, b3_st, t_st in combos:
        pack_dir = np_out if pre_mode else plain_out
        if pre_mode and pre_st == 'after_b3_or_altered':
            pre_kw = dict(include_prestart=True, pre_before_b3=False)
        elif pre_mode and pre_st == 'valid_before_b3':
            pre_kw = dict(include_prestart=True, pre_before_b3=True)
        else:
            pre_kw = dict(include_prestart=False, pre_before_b3=True)
        b3_ov = {'valid_lower_sha': b3_ok, 'uppercase_sha': b3_upper, 'task_mismatch': b3_bad}[b3_st]
        reply = _valid_reply_text(
            pack_dir,
            include_b1=(b1_st == 'valid_single'),
            b2_before_b3=(b2_st == 'valid_before_b3'),
            b3_override=b3_ov,
            include_auditor_time=(t_st == 'both_valid'),
            combined_time=(t_st == 'combined_line'),
            **pre_kw,
        )
        if not pre_mode and pre_st != 'absent':
            reply = reply + '```text\n' + b3_ok[0] + '\n```\n'
        if b2_st == 'missing':
            reply = reply.replace('```text\n' + '\n'.join(b2_lines) + '\n```\n', '', 1)

        blocks3 = blocks3_np if pre_mode else blocks3_plain
        pre_arg = pre_np if pre_mode else None
        should_pass = (
            ((not pre_mode and b1_st == 'valid_single' and pre_st == 'absent')
             or (pre_mode and b1_st == 'absent' and pre_st == 'valid_before_b3'))
            and b2_st == 'valid_before_b3'
            and b3_st == 'valid_lower_sha'
            and t_st == 'both_valid'
        )
        if should_pass:
            assert dp.verify_reply_blocks(blocks3, reply, prestart=pre_arg) is True
        else:
            err = _code(dp.verify_reply_blocks, blocks3, reply, prestart=pre_arg)
            assert err.startswith('REPLY_')
            if b3_st != 'valid_lower_sha' and (
                (not pre_mode and b1_st == 'valid_single' and b2_st == 'valid_before_b3')
                or (pre_mode and b1_st == 'absent' and b2_st == 'valid_before_b3')
            ):
                # M1 invariant: non-identical Block 3 always stops with REPLY_BLOCK3_MISSING.
                assert err == 'REPLY_BLOCK3_MISSING'


# ---- Exhaustive unit coverage for DSO mutation parity (Windows & Linux, 0 skips) ------------------------

def test_fast_unit_g3r1_record_ledger_flush_fsync_and_toctou(tmp_path, monkeypatch):
    nested_ledger = tmp_path / 'a' / 'b' / 'ledger'
    sha = 'A' * 64
    calls = []
    real_open = builtins.open
    real_fsync = os.fsync

    class WrappedFile:
        def __init__(self, f):
            self._f = f

        def __enter__(self):
            self._f.__enter__()
            return self

        def __exit__(self, *a):
            return self._f.__exit__(*a)

        def write(self, data):
            calls.append(('write', data))
            return self._f.write(data)

        def flush(self):
            calls.append(('flush',))
            return self._f.flush()

        def fileno(self):
            return self._f.fileno()

    def spy_open(path, mode='r', *a, **kw):
        f = real_open(path, mode, *a, **kw)
        if 'xb' in mode and str(path).endswith('.tmp'):
            return WrappedFile(f)
        return f

    def spy_fsync(fd):
        calls.append(('fsync',))
        return real_fsync(fd)

    monkeypatch.setattr(builtins, 'open', spy_open)
    monkeypatch.setattr(os, 'fsync', spy_fsync)
    p1 = dp.record_delivery_ledger(str(nested_ledger), 'TASK-ONE-261205', sha)
    assert p1.is_file()
    assert calls == [('write', (sha + '\n').encode('ascii')), ('flush',), ('fsync',)]
    # Existing ledger directory also works idempotently with same SHA.
    p2 = dp.record_delivery_ledger(str(nested_ledger), 'TASK-ONE-261205', sha)
    assert p2 == p1

    # Post-mkdir TOCTOU check triggers LEDGER_UNSAFE_PATH when second check reports unsafe.
    seq = iter([False, True])
    monkeypatch.setattr(dp, '_has_reparse_or_symlink', lambda _p: next(seq))
    assert _code(dp.record_delivery_ledger, str(tmp_path / 'toctou_ledger'), 'TASK-TWO-261205', sha) == 'LEDGER_UNSAFE_PATH'


def test_fast_unit_g3r1_reparse_lstat_error_paths_and_paths_overlap(tmp_path, monkeypatch):
    assert dp._is_reparse_stat(SimpleNamespace()) is False
    assert dp._is_reparse_stat(SimpleNamespace(st_file_attributes=0x1)) is False
    assert dp._is_reparse_stat(SimpleNamespace(st_file_attributes=0x20)) is False
    assert dp._is_reparse_stat(SimpleNamespace(st_file_attributes=0x400)) is True
    assert dp._is_reparse_stat(SimpleNamespace(st_file_attributes=0x401)) is True

    # lstat OSError fails closed as True; clean dir strictly returns False (not None).
    target = tmp_path / 'err_dir'
    target.mkdir()
    assert dp._has_reparse_or_symlink(target / 'child') is False
    real_lstat = Path.lstat

    def fake_lstat_oserr(self):
        if self == target:
            raise PermissionError('blocked')
        return real_lstat(self)

    monkeypatch.setattr(Path, 'lstat', fake_lstat_oserr)
    assert dp._has_reparse_or_symlink(target / 'child') is True
    assert _code(dp._validate_ledger_dir, str(target / 'child')) == 'LEDGER_UNSAFE_PATH'
    monkeypatch.undo()

    # _paths_overlap direct cases including sibling prefix and drive-root normalization.
    same = tmp_path / 'a'
    assert dp._paths_overlap(same, same) is True
    assert dp._paths_overlap(same / 'sub', same) is True
    assert dp._paths_overlap(same, same / 'sub') is True
    assert dp._paths_overlap(tmp_path / 'a', tmp_path / 'ab') is False
    assert dp._paths_overlap(tmp_path / 'x', tmp_path / 'y') is False

    monkeypatch.setattr(dp, '_norm_key', lambda p: str(p).lower())
    monkeypatch.setattr(os, 'sep', '\\')
    assert dp._paths_overlap('c:\\', 'c:\\sub') is True
    assert dp._paths_overlap('c:\\sub', 'c:\\') is True
    assert dp._paths_overlap('c:\\', 'd:\\sub') is False
    monkeypatch.undo()

    # _validate_ledger_dir non-string, control char, whitespace, valid space in path, .git symlink.
    assert _code(dp._validate_ledger_dir, 123) == 'LEDGER_PATH_INVALID'
    assert _code(dp._validate_ledger_dir, 'ok\x01bad') == 'LEDGER_PATH_INVALID'
    assert _code(dp._validate_ledger_dir, ' leading') == 'LEDGER_PATH_INVALID'
    space_dir = dp._validate_ledger_dir(str(tmp_path / 'dir with space' / 'ledger'))
    assert space_dir.name == 'ledger'
    fake_git_root = tmp_path / 'git_parent'
    fake_git_root.mkdir()
    (fake_git_root / '.git').write_bytes(b'gitdir: elsewhere\n')
    assert _code(dp._validate_ledger_dir, str(fake_git_root / 'sub')) == 'LEDGER_INSIDE_GIT_REPO'
    dangling_root = tmp_path / 'git_dangling'
    dangling_root.mkdir()
    real_is_symlink = Path.is_symlink
    monkeypatch.setattr(Path, 'is_symlink', lambda self: True if self == (dangling_root / '.git') else real_is_symlink(self))
    assert _code(dp._validate_ledger_dir, str(dangling_root / 'sub')) == 'LEDGER_INSIDE_GIT_REPO'
    monkeypatch.undo()


def test_fast_unit_g3r1_read_ledger_and_verify_edge_cases(tmp_path, monkeypatch):
    ledger = tmp_path / 'ledger_edge'
    ledger.mkdir()
    dir_entry = ledger / (TASK + '.sha256')
    dir_entry.mkdir()
    assert _code(dp._read_ledger_entry, dir_entry) == 'LEDGER_CORRUPT'
    assert _code(dp.verify_delivery_ledger, str(ledger), TASK, 'A' * 64) == 'LEDGER_CORRUPT'
    dir_entry.rmdir()

    # Non-ASCII bytes in entry.
    file_entry = ledger / (TASK + '.sha256')
    file_entry.write_bytes(b'\xff' * 64 + b'\n')
    assert _code(dp._read_ledger_entry, file_entry) == 'LEDGER_CORRUPT'

    # Non-regular FIFO file (even with readable 65-byte valid SHA payload) triggers S_ISREG -> LEDGER_CORRUPT.
    file_entry.write_bytes(('A' * 64 + '\n').encode('ascii'))
    real_lstat = Path.lstat
    monkeypatch.setattr(Path, 'lstat', lambda self: SimpleNamespace(st_mode=stat.S_IFIFO | 0o600, st_file_attributes=0) if self == file_entry else real_lstat(self))
    assert _code(dp._read_ledger_entry, file_entry) == 'LEDGER_CORRUPT'
    monkeypatch.undo()

    # Unreadable entry file raises PermissionError -> LEDGER_CORRUPT.
    real_read = Path.read_bytes

    def fake_read_err(self):
        if self == file_entry:
            raise PermissionError('denied')
        return real_read(self)

    monkeypatch.setattr(Path, 'read_bytes', fake_read_err)
    assert _code(dp._read_ledger_entry, file_entry) == 'LEDGER_CORRUPT'
    monkeypatch.undo()

    # verify_delivery_ledger with symlink entry -> LEDGER_UNSAFE_PATH.
    def fake_lstat_entry(self):
        if self == file_entry:
            return SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_file_attributes=0)
        return real_lstat(self)

    monkeypatch.setattr(Path, 'lstat', fake_lstat_entry)
    assert _code(dp.verify_delivery_ledger, str(ledger), TASK, 'A' * 64) == 'LEDGER_UNSAFE_PATH'
    monkeypatch.undo()

    assert _code(dp.verify_delivery_ledger, str(ledger), 'MISSING-TASK-261205', 'A' * 64) == 'LEDGER_TASK_MISSING'
    assert _code(dp.verify_delivery_ledger, str(ledger), TASK, 'B' * 64) == 'TASK_ID_SHA_CONFLICT'
    assert dp.verify_delivery_ledger(str(ledger), TASK, 'A' * 64) is True


def test_fast_unit_g3r1_validate_block3_and_prestart_guards(built_prompt):
    base_lines = pb.startup_lines(str(built_prompt), DL, WS)[2:5]
    sha_low = hashlib.sha256(built_prompt.read_bytes()).hexdigest()
    # Direct validate_block3_binding checks.
    assert dp.validate_block3_binding(base_lines, TASK, sha_low, DL, WS) is None
    assert _code(dp.validate_block3_binding, tuple(base_lines), TASK, sha_low, DL, WS) == 'STARTUP_BLOCK3_BINDING_MISMATCH'
    assert _code(dp.validate_block3_binding, base_lines + ['extra'], TASK, sha_low, DL, WS) == 'STARTUP_BLOCK3_BINDING_MISMATCH'
    assert _code(dp.validate_block3_binding, [base_lines[0], 123, base_lines[2]], TASK, sha_low, DL, WS) == 'STARTUP_BLOCK3_BINDING_MISMATCH'
    assert _code(dp.validate_block3_binding, [base_lines[0] + '\r', base_lines[1], base_lines[2]], TASK, sha_low, DL, WS) == 'STARTUP_BLOCK3_BINDING_MISMATCH'
    assert _code(dp.validate_block3_binding, [base_lines[0], 'malformed command line', base_lines[2]], TASK, sha_low, DL, WS) == 'STARTUP_BLOCK3_BINDING_MISMATCH'
    # Both l1 and expected uppercase SHA still rejected because SHA_LOWER_RE is required.
    b3_upper = [base_lines[0], base_lines[1].replace(sha_low, sha_low.upper()), base_lines[2]]
    assert _code(dp.validate_block3_binding, b3_upper, TASK, sha_low.upper(), DL, WS) == 'STARTUP_BLOCK3_BINDING_MISMATCH'

    # assemble role_code & stamp edge guards (non-str/empty role_code, single-digit hour accepted by strptime alone).
    assert _code(dp.assemble, str(built_prompt), None, DL, WS, '261205-1400') == 'ROLE_CODE_INVALID'
    assert _code(dp.assemble, str(built_prompt), '', DL, WS, '261205-1400') == 'ROLE_CODE_INVALID'
    assert _code(dp.assemble, str(built_prompt), ROLE, DL, WS, 123) == 'STAMP_INVALID'
    assert _code(dp.assemble, str(built_prompt), ROLE, DL, WS, '261205-900') == 'STAMP_INVALID'

    # prestart_ready_block input guards.
    assert _code(dp.prestart_ready_block, DL, '../bad.txt', 'Z.zip', 'A' * 64, VALID_BASE, WS) == 'NAME_UNSAFE'
    assert _code(dp.prestart_ready_block, DL, 'ok.txt\n', 'Z.zip', 'A' * 64, VALID_BASE, WS) == 'NAME_UNSAFE'
    assert _code(dp.prestart_ready_block, DL, 'ok.txt', 'ok.zip\n', 'A' * 64, VALID_BASE, WS) == 'NAME_UNSAFE'
    assert _code(dp.prestart_ready_block, DL, 'ok.txt', 'Z.zip', ('A' * 64) + '\n', VALID_BASE, WS) == 'SHA_INVALID'
    assert _code(dp.prestart_ready_block, DL, 'ok.txt', 'Z.zip', 'a' * 64, VALID_BASE, WS) == 'SHA_INVALID'
    assert _code(dp.prestart_ready_block, DL, 'ok.txt', 'Z.zip', 'A' * 64, 123, WS) == 'BASE_INVALID'
    assert _code(dp.prestart_ready_block, DL, 'ok.txt', 'Z.zip', 'A' * 64, 'bad', WS) == 'BASE_INVALID'
    assert _code(dp.prestart_ready_block, 'C:\\bad\ndir', 'ok.txt', 'Z.zip', 'A' * 64, VALID_BASE, WS) == 'DOWNLOAD_DIR_INVALID'
    assert _code(dp.prestart_ready_block, DL, 'ok.txt', 'Z.zip', 'A' * 64, VALID_BASE, 'C:\\bad\nws') == 'WORKSPACE_INVALID'


def test_fast_unit_g3r1_rebuild_pack_task_regex_and_reply_duplicates_cli(tmp_path, built_prompt, monkeypatch, capsys):
    # Native build CLI prints both PACK_EXECUTOR_START and PACK_PRESTART, and verify-reply CLI checks --ledger.
    _patch_native(monkeypatch, native=True, base=VALID_BASE)
    ledger = tmp_path / 'ledger_cli'
    out = tmp_path / 'pack_cli'
    assert dp.main(['build', '--prompt', str(built_prompt), '--role-code', ROLE,
                    '--download-dir', DL, '--workspace', WS, '--out-dir', str(out),
                    '--ledger', str(ledger)]) == 0
    stdout = capsys.readouterr().out
    pre_sha = hashlib.sha256((out / 'PRESTART.txt').read_bytes()).hexdigest().upper()
    assert ('PACK_PRESTART=PRESTART.txt sha256=' + pre_sha) in stdout.splitlines()

    # PACK_TASK trailing whitespace rejected by .fullmatch().
    dpath = out / 'DELIVERY.txt'
    orig_delivery = dpath.read_bytes()
    dpath.write_bytes(orig_delivery.replace(f'PACK_TASK={TASK}\n'.encode(), f'PACK_TASK=bad task\n'.encode(), 1))
    assert _code(dp.rebuild_pack, str(out)) == 'DELIVERY_SHAPE'
    dpath.write_bytes(orig_delivery)

    # verify_reply_blocks: REPLY_PRESTART_DUPLICATED, REPLY_BLOCK_DUPLICATED, single-char B3 drift -> REPLY_BLOCK3_MISSING.
    good = _valid_reply_text(out, include_b1=False, include_prestart=True)
    pre_lines = (out / 'PRESTART.txt').read_bytes().decode('utf-8')[:-1].split('\n')
    dup_pre = '\n'.join(pre_lines) + '\n' + good
    assert _code(dp.verify_reply, str(out), dup_pre) == 'REPLY_PRESTART_DUPLICATED'
    _, _, b3 = dp.parse_delivery(orig_delivery.decode('utf-8'))[1:]
    dup_extra_fence = good + '```text\n' + b3[0] + '\n```\n'
    assert _code(dp.verify_reply, str(out), dup_extra_fence) == 'REPLY_BLOCK_DUPLICATED'
    b3_whitespace = [b3[0] + ' ', b3[1], b3[2]]
    assert _code(dp.verify_reply, str(out),
                 _valid_reply_text(out, include_b1=False, include_prestart=True, b3_override=b3_whitespace)) == 'REPLY_BLOCK3_MISSING'

    # Valid reply with Block 2 before prestart and prestart ending immediately before Block 3 fence (run_end == b3_pos).
    _, b2_lines, b3_lines = dp.parse_delivery(orig_delivery.decode('utf-8'))[1:]
    adjacent_reply = '\n'.join([
        '## 交付',
        '```text',
        *b2_lines,
        '```',
        *pre_lines,
        '```text',
        *b3_lines,
        '```',
        '- Executor 10 至 20 分鐘。依據：實測。',
        '- 審查官 20 至 30 分鐘。依據：核對。',
    ]) + '\n'
    assert dp.verify_reply(str(out), adjacent_reply) is True

    # CLI verify-reply failures and pass.
    reply_file = tmp_path / 'reply_cli.md'
    reply_file.write_bytes(good.encode('utf-8'))
    assert dp.main(['verify-reply', '--pack-dir', str(out), '--reply', str(reply_file), '--ledger', str(ledger)]) == 0
    assert 'DELIVERY_REPLY PASS' in capsys.readouterr().out
    assert dp.main(['verify-reply', '--pack-dir', str(out), '--reply', str(reply_file),
                    '--ledger', str(tmp_path / 'other_ledger')]) == 1
    assert 'DELIVERY_PACK FAIL LEDGER_TASK_MISSING' in capsys.readouterr().out
    (ledger / (TASK + '.sha256')).write_bytes(('0' * 64 + '\n').encode('ascii'))
    assert dp.main(['verify-reply', '--pack-dir', str(out), '--reply', str(reply_file), '--ledger', str(ledger)]) == 1
    assert 'DELIVERY_PACK FAIL TASK_ID_SHA_CONFLICT' in capsys.readouterr().out


def test_fast_unit_td207_block3_brief_pairing_and_fallback(built_prompt, monkeypatch):
    base_lines = pb.startup_lines(str(built_prompt), DL, WS)[2:5]
    sha_low = hashlib.sha256(built_prompt.read_bytes()).hexdigest()
    # Non-brief rejects --brief on l1, -brief.txt on l2, both -prompt.txt&-brief.txt, and neither
    assert _code(
        dp.validate_block3_binding,
        [base_lines[0], base_lines[1] + ' --brief', base_lines[2]],
        TASK, sha_low, DL, WS, expect_brief=False,
    ) == 'STARTUP_BLOCK3_BINDING_MISMATCH'
    assert _code(
        dp.validate_block3_binding,
        [base_lines[0], base_lines[1], base_lines[2].replace('-prompt.txt', '-brief.txt')],
        TASK, sha_low, DL, WS, expect_brief=False,
    ) == 'STARTUP_BLOCK3_BINDING_MISMATCH'
    assert _code(
        dp.validate_block3_binding,
        [base_lines[0], base_lines[1], base_lines[2] + ' .git/' + TASK + '-brief.txt'],
        TASK, sha_low, DL, WS, expect_brief=False,
    ) == 'STARTUP_BLOCK3_BINDING_MISMATCH'
    assert _code(
        dp.validate_block3_binding,
        [base_lines[0], base_lines[1], base_lines[2].replace('-prompt.txt', '-other.txt')],
        TASK, sha_low, DL, WS, expect_brief=False,
    ) == 'STARTUP_BLOCK3_BINDING_MISMATCH'
    # Brief mode requires both --brief on l1 and -brief.txt on l2
    brief_l1 = base_lines[1] + ' --brief'
    brief_l2 = '命令成功後，以 IDE 原生檢視工具從第一行讀到最後一行 .git/' + TASK + '-brief.txt（閱讀用副本），並完全依其指示執行；'
    assert dp.validate_block3_binding([base_lines[0], brief_l1, brief_l2], TASK, sha_low, DL, WS, expect_brief=True) is None
    assert _code(dp.validate_block3_binding, [base_lines[0], base_lines[1], brief_l2], TASK, sha_low, DL, WS, expect_brief=True) == 'STARTUP_BLOCK3_BINDING_MISMATCH'
    assert _code(dp.validate_block3_binding, [base_lines[0], brief_l1, base_lines[2]], TASK, sha_low, DL, WS, expect_brief=True) == 'STARTUP_BLOCK3_BINDING_MISMATCH'
    # Exercise _assemble_files across production True/False/omitted and promotion+True
    monkeypatch.setattr(dp, "prestart_spec", lambda *a: (False, None))
    for spec_over, want_brief in (
        ({'kind': 'production', 'prompt_brief': True}, True),
        ({'kind': 'production', 'prompt_brief': False}, False),
        ({'kind': 'production'}, False),
        ({'kind': 'promotion', 'prompt_brief': True}, False),
    ):
        sl_mock = [
            'SHA256_UPPER=' + sha_low.upper(),
            '---STARTUP---',
            base_lines[0],
            base_lines[1] + (' --brief' if want_brief else ''),
            brief_l2 if want_brief else base_lines[2],
            '---HASHCMD---',
            'hashcmd',
        ]
        monkeypatch.setattr(dp.prompt_builder.batch_runner, "load_spec", lambda *a, _s=spec_over: _s)
        monkeypatch.setattr(dp.prompt_builder, "startup_lines", lambda *a, _sl=sl_mock: _sl)
        out = dp._assemble_files(built_prompt, 'AUD-GEMINI-261217', DL, WS, '261225-2100', check_task_format=False)
        assert (' --brief' in out[dp.EXECUTOR_START_NAME].decode('utf-8')) is want_brief

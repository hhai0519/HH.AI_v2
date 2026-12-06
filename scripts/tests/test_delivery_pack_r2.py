# -*- coding: utf-8 -*-
"""G3 Delivery Stage R2 fast unit controls: TD-103 safe Downloads staging + created-only rollback (C3/C4),
TD-036 two-layer reply composer & strict-structure verifier + files_ready.py v6 golden rules (C5/C6),
F2/TD-173 pure-Python C1 guards (MIN_FREE_MEM_MB=1024, no Docker check), TD-156 boundaries, and 168-case TD-133 matrices.
Runs with 0 skipped on both Windows and Docker Linux.
"""
import builtins
import datetime
import hashlib
import itertools
import json
import os
import re
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import delivery_pack as dp  # noqa: E402
import prompt_builder as pb  # noqa: E402
from test_prompt_builder import TASK, _definition, _git, _write_rules  # noqa: E402

DL = 'C:\\Users\\U\\Downloads'
WS = 'C:\\Users\\U\\Desktop\\HH.AI_v2'
ROLE = 'AUD-UNIT-261206'
NOW = datetime.datetime(2026, 12, 6, 8, 30, 15, tzinfo=datetime.timezone.utc)
VALID_BASE = '85ee779ae9d197680ba22cc4b3c881c958cd6b51'
GOLDEN_ITEM1_OK = '1. 檔案已放在你的 Downloads'
GOLDEN_ITEM1_FAIL = '1. 檔案未能放進你的 Downloads'
GOLDEN_AUTO_RE = re.compile(
    r'^2\. 自動核對：(?:(FILES_READY|FILES_INCOMPLETE) (\d+)/(\d+)｜SET=([0-9A-F]{8})｜'
    r'(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})（台灣）.*|未執行（([^）]+)）.*)$'
)


@pytest.fixture(scope='module')
def g3r2_prompt_env(tmp_path_factory):
    from test_prompt_builder import _git, _write_rules

    base_tmp = tmp_path_factory.mktemp('r2p')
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
    return base, out / (TASK + '-prompt.txt')


def _code(fn, *a, **kw):
    with pytest.raises((dp.PackError, pb.BuildError)) as exc:
        fn(*a, **kw)
    return str(exc.value)


def _patch_spec(monkeypatch, *, native=False, base=VALID_BASE):
    real = dp.prompt_builder.batch_runner.load_spec

    def fake(lines, task):
        spec = dict(real(lines, task))
        spec.update({'kind': 'production', 'native_preview': native, 'base_oid': base})
        return spec

    monkeypatch.setattr(dp.prompt_builder.batch_runner, 'load_spec', fake)


def _make_pack(tmp_path, prompt_path, tag='pk', *, dl_dir=DL):
    out = tmp_path / tag
    lg = tmp_path / ('l' + tag)
    _, zip_name, zip_sha, prompt_sha = dp.build(
        str(prompt_path), ROLE, dl_dir, WS, str(out), now=NOW, ledger_dir=str(lg),
    )
    pname = TASK + '-prompt.txt'
    items = [
        (zip_name, zip_sha, len((out / zip_name).read_bytes())),
        (pname, prompt_sha, len((out / pname).read_bytes())),
    ]
    return out, lg, items


def _sample_meta(base=VALID_BASE):
    return {
        'schema_version': 1,
        'base_oid': base,
        'header_line': f'本輪基準：origin/main HEAD=Base={base[:8]}（測試基準）',
        'reasoning_level': '中',
        'layer1_bullets': ['已完成打包，請確認下載並啟動 Executor。'],
        'layer2_sections': [{'heading': '細節', 'bullets': ['只含兩個交付檔。']}],
        'exec_status': '等待 Executor 執行',
        'target_role': 'Executor',
        'second_opinion': 'M-261206-0806-SO-1（SPEC 0/0）',
        'manual_step': '核對 Downloads 後執行區塊三',
        'est_executor': '30 至 45 分鐘（依據：同類批實測）',
        'est_auditor': '20 至 30 分鐘（依據：雙軌獨立查證）',
    }


def _recompute_set_line(reply_text):
    shas = [h for h, _ in dp.WANT_RE.findall(reply_text)]
    return dp.set_id(shas)


# -- 9 dedicated ablation-target & C4 rollback tests (E1-E8, E13) ----------------------------------------

def test_fast_unit_g3r2_stage_aborts_all_on_conflict_zero_write(tmp_path, g3r2_prompt_env, monkeypatch):
    base, prompt = g3r2_prompt_env
    _patch_spec(monkeypatch, native=False, base=base)
    pk, lg, items = _make_pack(tmp_path, prompt, 'p1')
    dl = tmp_path / 'dl'
    dl.mkdir()
    keep_bytes = b'preexisting-conflict-bytes\n'
    (dl / items[1][0]).write_bytes(keep_bytes)
    assert _code(dp.stage_pack, str(pk), str(dl), ledger_dir=str(lg), now=NOW) == 'STAGE_CONFLICT'
    assert not (dl / items[0][0]).exists()
    assert (dl / items[1][0]).read_bytes() == keep_bytes


def test_fast_unit_g3r2_stage_uses_exclusive_create_never_overwrites(tmp_path, g3r2_prompt_env, monkeypatch):
    base, prompt = g3r2_prompt_env
    _patch_spec(monkeypatch, native=False, base=base)
    pk, _, items = _make_pack(tmp_path, prompt, 'p2')
    dl = tmp_path / 'dl'
    dl.mkdir()
    real_plan = dp.precopy_plan
    calls = []
    real_open = builtins.open

    def race_open(path, mode='r', *a, **kw):
        if mode == 'xb':
            calls.append((Path(path).name, mode))
        return real_open(path, mode, *a, **kw)

    monkeypatch.setattr(builtins, 'open', race_open)
    res = dp.stage_pack(str(pk), str(dl), now=NOW)
    assert res['status'] == 'FILES_READY'
    assert sorted(calls) == sorted([(items[0][0], 'xb'), (items[1][0], 'xb')])
    # Even if precopy_plan is bypassed, open('xb') fails closed with STAGE_CONFLICT without overwriting!
    monkeypatch.setattr(dp, 'precopy_plan', lambda d, it, pack_dir=None: [
        (items[0][0], 'COPY', items[0][1], items[0][2]),
        (items[1][0], 'COPY', items[1][1], items[1][2]),
    ])
    (dl / items[1][0]).unlink()
    before_bytes = (dl / items[0][0]).read_bytes()
    assert _code(dp.stage_pack, str(pk), str(dl), now=NOW) == 'STAGE_CONFLICT'
    assert (dl / items[0][0]).read_bytes() == before_bytes
    monkeypatch.setattr(dp, 'precopy_plan', real_plan)


def test_fast_unit_g3r2_stage_only_selects_zip_and_prompt_txt(tmp_path, g3r2_prompt_env, monkeypatch):
    base, prompt = g3r2_prompt_env
    _patch_spec(monkeypatch, native=True, base=base)
    pk, lg, items = _make_pack(tmp_path, prompt, 'p3')
    dl = tmp_path / 'dl'
    dl.mkdir()
    assert (pk / 'DELIVERY.txt').exists() and (pk / 'PRESTART.txt').exists() and (pk / 'EXECUTOR-START.txt').exists()
    res = dp.stage_pack(str(pk), str(dl), ledger_dir=str(lg), now=NOW)
    assert sorted(p.name for p in dl.iterdir()) == sorted([items[0][0], items[1][0]])
    assert len(res['items']) == 2
    for forbidden in ('DELIVERY.txt', 'EXECUTOR-START.txt', 'PRESTART.txt'):
        assert not (dl / forbidden).exists()


def test_fast_unit_g3r2_stage_rejects_symlink_reparse_and_overlap(tmp_path, g3r2_prompt_env, monkeypatch):
    base, prompt = g3r2_prompt_env
    _patch_spec(monkeypatch, native=False, base=base)
    pk, _, items = _make_pack(tmp_path, prompt, 'p4')
    sub = pk / 'nested_dl'
    sub.mkdir()
    # Pack overlap check (remove subdir afterwards so pack remains valid for stage_pack below)
    assert _code(dp.precopy_plan, str(sub), items, pack_dir=str(pk)) == 'STAGE_DEST_UNSAFE'
    sub.rmdir()
    # Inside git repo (even clean dir containing .git ancestor):
    git_parent = tmp_path / 'g'
    (git_parent / '.git').mkdir(parents=True)
    inside_git = git_parent / 'dl'
    inside_git.mkdir()
    assert _code(dp.precopy_plan, str(inside_git), items) == 'STAGE_DEST_UNSAFE'
    # Reparse attribute / symlink target:
    dl = tmp_path / 'dl_ok'
    dl.mkdir()
    (dl / items[0][0]).write_bytes((pk / items[0][0]).read_bytes() + b'conflict')
    target_path = dl / items[1][0]
    target_path.write_bytes(b'x')
    monkeypatch.setattr(dp, '_is_reparse_stat', lambda st: True)
    assert _code(dp.precopy_plan, str(dl), items) == 'STAGE_DEST_UNSAFE'
    monkeypatch.undo()
    # Also ensure stage_pack catches reparse/symlink ancestor without skipping on Windows:
    monkeypatch.setattr(dp, '_has_reparse_or_symlink', lambda p: p == dl)
    assert _code(dp.stage_pack, str(pk), str(dl), now=NOW) == 'STAGE_DEST_UNSAFE'


def test_fast_unit_g3r2_stage_rollback_removes_only_created_and_preserves_existing(tmp_path, g3r2_prompt_env, monkeypatch):
    """C4 + E13: 2nd file failure removes only files newly created via xb; SKIP_SAME and preexisting stay intact."""
    base, prompt = g3r2_prompt_env
    _patch_spec(monkeypatch, native=False, base=base)
    pk, lg, items = _make_pack(tmp_path, prompt, 'p5')
    zip_name, _, _ = items[0]
    prm_name, _, _ = items[1]
    zip_bytes = (pk / zip_name).read_bytes()
    prm_bytes = (pk / prm_name).read_bytes()

    # Case A: 1st file COPY, 2nd file write fails -> 1st removed, preexisting unrelated file preserved
    dl_a = tmp_path / 'da'
    dl_a.mkdir()
    (dl_a / 'keep.txt').write_bytes(b'keep-me\n')
    real_open = builtins.open

    class FailOnSecondWrite:
        def __init__(self, f):
            self._f = f
        def __enter__(self):
            return self
        def __exit__(self, *a):
            self._f.close()
        def write(self, data):
            raise OSError('disk full')

    def open_fail_second(path, mode='r', *a, **kw):
        f = real_open(path, mode, *a, **kw)
        if mode == 'xb' and Path(path).name == prm_name:
            return FailOnSecondWrite(f)
        return f

    monkeypatch.setattr(builtins, 'open', open_fail_second)
    assert _code(dp.stage_pack, str(pk), str(dl_a), ledger_dir=str(lg), now=NOW) == 'STAGE_WRITE_FAILED'
    assert not (dl_a / zip_name).exists()
    assert not (dl_a / prm_name).exists()
    assert (dl_a / 'keep.txt').read_bytes() == b'keep-me\n'

    # Case B (kills E13!): 1st file SKIP_SAME already in Downloads, 2nd file COPY write fails -> SKIP_SAME MUST survive!
    dl_b = tmp_path / 'db'
    dl_b.mkdir()
    (dl_b / zip_name).write_bytes(zip_bytes)
    assert _code(dp.stage_pack, str(pk), str(dl_b), ledger_dir=str(lg), now=NOW) == 'STAGE_WRITE_FAILED'
    assert (dl_b / zip_name).read_bytes() == zip_bytes
    assert not (dl_b / prm_name).exists()
    monkeypatch.setattr(builtins, 'open', real_open)

    # Case C: Race FileExistsError on 2nd file after precopy_plan -> 1st removed, racing 2nd preserved, STAGE_CONFLICT
    dl_c = tmp_path / 'dc'
    dl_c.mkdir()
    monkeypatch.setattr(dp, 'precopy_plan', lambda d, it, pack_dir=None: [
        (zip_name, 'COPY', items[0][1], items[0][2]),
        (prm_name, 'COPY', items[1][1], items[1][2]),
    ])
    (dl_c / prm_name).write_bytes(b'racing-other\n')
    assert _code(dp.stage_pack, str(pk), str(dl_c), ledger_dir=str(lg), now=NOW) == 'STAGE_CONFLICT'
    assert not (dl_c / zip_name).exists()
    assert (dl_c / prm_name).read_bytes() == b'racing-other\n'
    monkeypatch.undo()

    # Case D: Rollback unlink itself fails -> STAGE_PARTIAL <leftover>
    monkeypatch.setattr(builtins, 'open', open_fail_second)
    real_unlink = Path.unlink
    monkeypatch.setattr(Path, 'unlink', lambda self, *a, **kw: (_ for _ in ()).throw(OSError('perm'))
                        if self.name == prm_name else real_unlink(self, *a, **kw))
    dl_d = tmp_path / 'dd'
    dl_d.mkdir()
    err = _code(dp.stage_pack, str(pk), str(dl_d), now=NOW)
    assert err == 'STAGE_PARTIAL ' + prm_name
    assert not (dl_d / zip_name).exists() and (dl_d / prm_name).exists()
    monkeypatch.undo()
    (dl_d / prm_name).unlink()
    assert dl_b / zip_name and len(prm_bytes) > 0


def test_fast_unit_g3r2_compose_never_emits_block1_with_prestart(tmp_path, g3r2_prompt_env, monkeypatch):
    base, prompt = g3r2_prompt_env
    _patch_spec(monkeypatch, native=True, base=base)
    pk, lg, _ = _make_pack(tmp_path, prompt, 'p6')
    dl = tmp_path / 'dl'
    dl.mkdir()
    staged = dp.stage_pack(str(pk), str(dl), ledger_dir=str(lg), now=NOW)
    reply = dp.compose_delivery_reply(str(pk), _sample_meta(base), staged_result=staged, ledger_dir=str(lg), now=NOW)
    _, b1, _, _ = dp.parse_delivery((pk / 'DELIVERY.txt').read_bytes().decode('utf-8'))
    assert dp.verify_reply(str(pk), reply, ledger_dir=str(lg), strict_structure=True) is True
    assert b1[0] not in reply
    assert '### 區塊一' not in reply


def test_fast_unit_g3r2_strict_structure_rejects_set_mismatch(tmp_path, g3r2_prompt_env, monkeypatch):
    base, prompt = g3r2_prompt_env
    _patch_spec(monkeypatch, native=False, base=base)
    pk, lg, _ = _make_pack(tmp_path, prompt, 'p7')
    reply = dp.compose_delivery_reply(str(pk), _sample_meta(base), staged_result=dp.stage_pack(str(pk), str(tmp_path / 'dl' if (tmp_path / 'dl').exists() else (tmp_path / 'dl').mkdir() or str(tmp_path / 'dl'))), now=NOW)
    sid = _recompute_set_line(reply)
    wrong_sid = ('00000000' if sid != '00000000' else 'FFFFFFFF')
    bad = reply.replace(f'SET={sid}', f'SET={wrong_sid}')
    assert _code(dp.verify_reply_structure, bad) == 'REPLY_STRUCTURE_SET_MISMATCH'
    assert _code(dp.verify_reply, str(pk), bad, ledger_dir=str(lg), strict_structure=True) == 'REPLY_STRUCTURE_SET_MISMATCH'


def test_fast_unit_g3r2_strict_structure_requires_fixed_five_fields(tmp_path, g3r2_prompt_env, monkeypatch):
    base, prompt = g3r2_prompt_env
    _patch_spec(monkeypatch, native=False, base=base)
    pk, _, _ = _make_pack(tmp_path, prompt, 'p8')
    reply = dp.compose_delivery_reply(str(pk), _sample_meta(base), not_run_reason='環境未連線', now=NOW)
    for marker in ('**執行狀態**：', '**對象**：', '**第二意見**：', '本輪人工步驟：'):
        dropped = '\n'.join(l for l in reply.splitlines() if not l.startswith(marker)) + '\n'
        assert _code(dp.verify_reply_structure, dropped) == 'REPLY_STRUCTURE_META_MISSING'
    # Empty **預估時間** line missing
    dropped_time = '\n'.join(l for l in reply.splitlines() if not l.startswith('**預估時間**：')) + '\n'
    assert _code(dp.verify_reply_structure, dropped_time) == 'REPLY_STRUCTURE_META_MISSING'


def test_fast_unit_g3r2_strict_structure_enforces_layer_order(tmp_path, g3r2_prompt_env, monkeypatch):
    base, prompt = g3r2_prompt_env
    _patch_spec(monkeypatch, native=False, base=base)
    pk, _, _ = _make_pack(tmp_path, prompt, 'p9')
    reply = dp.compose_delivery_reply(str(pk), _sample_meta(base), not_run_reason='未連線', now=NOW)
    swapped = reply.replace('# 第一層：白話結論與你需要做的事', '# XTEMPX').replace(
        '# 第二層：依據與細節', '# 第一層：白話結論與你需要做的事'
    ).replace('# XTEMPX', '# 第二層：依據與細節')
    assert _code(dp.verify_reply_structure, swapped) == 'REPLY_STRUCTURE_LAYER_ORDER'
    missing_l2 = reply.replace('# 第二層：依據與細節', '## 第二層')
    assert _code(dp.verify_reply_structure, missing_l2) == 'REPLY_STRUCTURE_LAYER_ORDER'


# -- C5 Golden fixture pinned to files_ready.py v6 (4e25e60a95ba010e) -----------------------------------

def test_fast_unit_g3r2_c5_files_ready_v6_golden_fixture(tmp_path, g3r2_prompt_env, monkeypatch):
    """Golden contract pinned to files_ready.py v6 (4e25e60a95ba010e)."""
    base, prompt = g3r2_prompt_env
    _patch_spec(monkeypatch, native=False, base=base)
    pk, _, items = _make_pack(tmp_path, prompt, 'pg')
    dl = tmp_path / 'dl'
    dl.mkdir()
    staged = dp.stage_pack(str(pk), str(dl), now=NOW)
    expected_set = hashlib.sha256('\n'.join(sorted(x[1] for x in items)).encode('ascii')).hexdigest()[:8].upper()
    assert dp.set_id([x[1] for x in items]) == expected_set
    assert staged['set_id'] == expected_set

    fr_ok = dp.format_files_ready_section(str(dl), items, status='FILES_READY', now=NOW)
    assert fr_ok['step1_line'].startswith(GOLDEN_ITEM1_OK)
    m = GOLDEN_AUTO_RE.fullmatch(fr_ok['step2_line'])
    assert m is not None and m.group(1) == 'FILES_READY' and (m.group(2), m.group(3)) == ('2', '2') and m.group(4) == expected_set

    fr_nr = dp.format_files_ready_section(str(dl), items, status='NOT_RUN', not_run_reason='離線環境', now=NOW)
    assert fr_nr['step1_line'].startswith(GOLDEN_ITEM1_FAIL)
    m_nr = GOLDEN_AUTO_RE.fullmatch(fr_nr['step2_line'])
    assert m_nr is not None and m_nr.group(1) is None and m_nr.group(6) == '離線環境'

    fwd = dp.format_forward_files(str(dl), items)
    assert fwd[0] == f'【檔案：已放在 {dl}，請直接讀取並逐檔核對 SHA-256；讀不到或不符即停止並回報】'
    assert fwd[1:] == [f'- {n}｜{s}｜{sz}' for n, s, sz in items]

    reply = dp.compose_delivery_reply(str(pk), _sample_meta(base), staged_result=staged, now=NOW)
    lines = reply.splitlines()
    heads = [i for i, l in enumerate(lines) if l == '## 使用者下一步']
    tail = [l.strip() for l in lines[heads[-1] + 1:] if l.strip()]
    assert tail[0].startswith(GOLDEN_ITEM1_OK) and GOLDEN_AUTO_RE.fullmatch(tail[1]) is not None


# -- F2/TD-173 C1 pure-Python contract & guards (0 skip on Docker Linux & Windows) ----------------------

def test_fast_unit_g3r2_prestart_f2_c1_contract_and_guards():
    assert dp.MIN_FREE_MEM_MB == 1024
    assert dp.AUDITOR_WORK_DIR == r'C:\Users\HH.AI_260806\Desktop\HH.AI_審查官專用'
    block = dp.prestart_ready_block(DL, TASK + '-prompt.txt', 'Z.zip', 'A' * 64, VALID_BASE, WS)
    assert 'docker' not in block.lower() and 'DOCKER_CONTAINERS' not in block
    assert "'MACHINE_INFO free_mb=' + $mb" in block
    assert "if ($mb -lt 1024) { 'MACHINE_BUSY LOW_MEMORY free_mb=' + $mb + ' min_mb=' + 1024; throw 'MACHINE_BUSY' }" in block
    assert "$ap=@(Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and " in block
    assert "MACHINE_BUSY AUDITOR_PYTHON pids=" in block
    # Strict check on min_free_mem_mb and auditor_dir
    custom = dp.prestart_ready_block(DL, TASK + '-prompt.txt', 'Z.zip', 'A' * 64, VALID_BASE, WS,
                                     min_free_mem_mb=2048, auditor_dir=r'C:\Custom\Aud')
    assert "if ($mb -lt 2048)" in custom and "min_mb=' + 2048" in custom
    assert "$aud='C:\\Custom\\Aud'" in custom
    for bad_mem in (0, -1, True, False, '1024', 1024.0, None):
        assert _code(dp.prestart_ready_block, DL, TASK + '-prompt.txt', 'Z.zip', 'A' * 64,
                     VALID_BASE, WS, min_free_mem_mb=bad_mem) == 'MIN_FREE_MEM_INVALID'
    for bad_aud in ('', 'rel\\path', 'C:\\bad"quote', 'C:\\bad\nline'):
        assert _code(dp.prestart_ready_block, DL, TASK + '-prompt.txt', 'Z.zip', 'A' * 64,
                     VALID_BASE, WS, auditor_dir=bad_aud) == 'AUDITOR_DIR_INVALID'


# -- TD-133 72-case Matrix 1 (TD-103) + 96-case Matrix 2 (TD-036) ----------------------------------------

def test_fast_unit_g3r2_td133_stage_matrix_72(tmp_path, g3r2_prompt_env, monkeypatch):
    """3 (f1) x 3 (f2) x 2 (dest_safe) x 2 (pack_valid) x 2 (mode) = 72 cases with C3 priority precedence."""
    base, prompt = g3r2_prompt_env
    _patch_spec(monkeypatch, native=False, base=base)
    pk, lg, items = _make_pack(tmp_path, prompt, 'm1p')
    git_root = tmp_path / 'gm1'
    (git_root / '.git').mkdir(parents=True)
    raw_bytes = [(n, (pk / n).read_bytes()) for n, _, _ in items]

    combos = list(itertools.product(
        ('absent', 'same_sha', 'diff_sha'),
        ('absent', 'same_sha', 'diff_sha'),
        ('normal_dir', 'unsafe_dir'),
        ('valid', 'tampered'),
        ('precopy_only', 'stage_exec'),
    ))
    assert len(combos) == 72

    for idx, (f1_st, f2_st, dest_st, pk_st, mode) in enumerate(combos):
        work = tmp_path / f'm1_{idx}'
        work.mkdir()
        pk_copy = work / 'pk'
        pk_copy.mkdir()
        for p in pk.iterdir():
            (pk_copy / p.name).write_bytes(p.read_bytes())
        if pk_st == 'tampered':
            (pk_copy / items[0][0]).write_bytes(raw_bytes[0][1] + b'X')

        dl = (git_root / f'd{idx}') if dest_st == 'unsafe_dir' else (work / 'dl')
        dl.mkdir(parents=True, exist_ok=True)
        for st_val, (nm, data) in zip((f1_st, f2_st), raw_bytes):
            if st_val == 'same_sha':
                (dl / nm).write_bytes(data)
            elif st_val == 'diff_sha':
                (dl / nm).write_bytes(b'OTHER_' + data)
        before_snap = {p.name: p.read_bytes() for p in dl.iterdir()}

        fn = dp.precopy_pack if mode == 'precopy_only' else dp.stage_pack
        # C3 fixed precedence: PACK_REBUILD_MISMATCH -> STAGE_DEST_UNSAFE -> STAGE_CONFLICT
        if pk_st == 'tampered':
            assert _code(fn, str(pk_copy), str(dl), ledger_dir=str(lg)) == 'PACK_REBUILD_MISMATCH'
            assert {p.name: p.read_bytes() for p in dl.iterdir()} == before_snap
        elif dest_st == 'unsafe_dir':
            assert _code(fn, str(pk_copy), str(dl), ledger_dir=str(lg)) == 'STAGE_DEST_UNSAFE'
            assert {p.name: p.read_bytes() for p in dl.iterdir()} == before_snap
        elif 'diff_sha' in (f1_st, f2_st):
            assert _code(fn, str(pk_copy), str(dl), ledger_dir=str(lg)) == 'STAGE_CONFLICT'
            assert {p.name: p.read_bytes() for p in dl.iterdir()} == before_snap
        else:
            res = fn(str(pk_copy), str(dl), ledger_dir=str(lg))
            want_act = {'absent': 'COPY', 'same_sha': 'SKIP_SAME'}
            if mode == 'precopy_only':
                assert [(a, b) for a, b, _, _ in res] == [(items[0][0], want_act[f1_st]), (items[1][0], want_act[f2_st])]
            else:
                assert res['status'] == 'FILES_READY'
                assert {p.name: p.read_bytes() for p in dl.iterdir()} == dict(raw_bytes)


def test_fast_unit_g3r2_td133_reply_structure_matrix_96(tmp_path, g3r2_prompt_env, monkeypatch):
    """2 (has_prestart) x 2 (stage_mode) x 3 (integrity) x 2 (structure) x 2 (strict) x 2 (output_target) = 96 cases."""
    base, prompt = g3r2_prompt_env
    packs = {}
    for hp in (False, True):
        _patch_spec(monkeypatch, native=hp, base=base)
        pk, lg, _ = _make_pack(tmp_path, prompt, f'm2_{int(hp)}')
        dl = tmp_path / f'm2d_{int(hp)}'
        dl.mkdir()
        staged = dp.stage_pack(str(pk), str(dl), ledger_dir=str(lg), now=NOW)
        meta = _sample_meta(base)
        meta_file = tmp_path / f'm2m_{int(hp)}.json'
        meta_file.write_bytes(json.dumps(meta, ensure_ascii=False).encode('utf-8'))
        packs[hp] = (
            pk, lg, dl, meta_file,
            dp.compose_delivery_reply(str(pk), meta, staged_result=staged, ledger_dir=str(lg), now=NOW),
            dp.compose_delivery_reply(str(pk), meta, not_run_reason='環境限制', ledger_dir=str(lg), now=NOW),
        )

    combos = list(itertools.product(
        (False, True),
        ('FILES_READY', 'NOT_RUN'),
        ('valid', 'set_mismatch', 'auto_count_bad'),
        ('ok', 'bad_structure'),
        (False, True),
        ('new_file', 'existing_file'),
    ))
    assert len(combos) == 96

    for idx, (hp, st_mode, integ, struct, strict, out_tgt) in enumerate(combos):
        _patch_spec(monkeypatch, native=hp, base=base)
        pk, lg, dl, meta_file, ok_ready, ok_notrun = packs[hp]
        txt = ok_ready if st_mode == 'FILES_READY' else ok_notrun
        if integ == 'set_mismatch':
            if st_mode == 'FILES_READY':
                sid = _recompute_set_line(txt)
                txt = txt.replace(f'SET={sid}', f'SET={"00000000" if sid != "00000000" else "FFFFFFFF"}')
                want_err = 'REPLY_STRUCTURE_SET_MISMATCH'
            else:
                txt = txt.replace('1. 檔案未能放進你的 Downloads', '1. 檔案已放在你的 Downloads')
                want_err = 'REPLY_STRUCTURE_NEXT_STEPS'
        elif integ == 'auto_count_bad':
            txt += '\n自動核對：額外重複行\n'
            want_err = 'REPLY_STRUCTURE_AUTO_COUNT'
        else:
            want_err = None

        if struct == 'bad_structure':
            txt = txt.replace('# 第二層：依據與細節', '## 第二層')
            want_err = 'REPLY_STRUCTURE_LAYER_ORDER'

        if strict and (integ != 'valid' or struct != 'ok'):
            assert _code(dp.verify_reply, str(pk), txt, ledger_dir=str(lg), strict_structure=True) == want_err
        else:
            assert dp.verify_reply(str(pk), txt, ledger_dir=str(lg), strict_structure=strict) is True

        # Positive CLI render-reply + OUTPUT_EXISTS check on slice subset covering both targets without slow FS loops
        if integ == 'valid' and struct == 'ok' and not strict:
            out_md = tmp_path / f'out_{idx}.md'
            if out_tgt == 'existing_file':
                out_md.write_bytes(b'already-there\n')
                rc = dp.main(['render-reply', '--pack-dir', str(pk), '--meta-json', str(meta_file),
                              '--out', str(out_md), '--not-run-reason', '未放置', '--ledger', str(lg)])
                assert rc == 1 and out_md.read_bytes() == b'already-there\n'
            else:
                args = ['render-reply', '--pack-dir', str(pk), '--meta-json', str(meta_file),
                        '--out', str(out_md), '--ledger', str(lg)]
                args += ['--stage-download-dir', str(dl)] if st_mode == 'FILES_READY' else ['--not-run-reason', '未連線']
                assert dp.main(args) == 0
                assert dp.verify_reply(str(pk), out_md.read_bytes().decode('utf-8'), ledger_dir=str(lg), strict_structure=True)


# -- CLI + 8-class TD-156 negative boundary checks -------------------------------------------------------

def test_fast_unit_g3r2_cli_stage_render_verify_and_td156_boundaries(tmp_path, g3r2_prompt_env, monkeypatch, capsys):
    base, prompt = g3r2_prompt_env
    _patch_spec(monkeypatch, native=False, base=base)
    pk, lg, items = _make_pack(tmp_path, prompt, 'pc')
    dl = tmp_path / 'dlc'
    dl.mkdir()
    json_out = tmp_path / 'st.json'

    # CLI stage + json-out + no prompt/reply leak
    assert dp.main(['stage', '--pack-dir', str(pk), '--download-dir', str(dl),
                    '--ledger', str(lg), '--json-out', str(json_out)]) == 0
    out_txt = capsys.readouterr().out.strip()
    expected_sid = dp.set_id([s for _, s, _ in items])
    assert out_txt == f'DELIVERY_PACK STAGED set={expected_sid} files=2'
    assert json.loads(json_out.read_bytes().decode('utf-8'))['set_id'] == expected_sid
    # Re-using json_out fails closed (OUTPUT_EXISTS)
    assert dp.main(['stage', '--pack-dir', str(pk), '--download-dir', str(dl), '--json-out', str(json_out)]) == 1
    assert capsys.readouterr().out.strip() == 'DELIVERY_PACK FAIL OUTPUT_EXISTS'

    # CLI render-reply + verify-reply --strict-structure
    meta = _sample_meta(base)
    mf = tmp_path / 'meta.json'
    mf.write_bytes(json.dumps(meta, ensure_ascii=False).encode('utf-8'))
    md_out = tmp_path / 'r.md'
    assert dp.main(['render-reply', '--pack-dir', str(pk), '--meta-json', str(mf),
                    '--out', str(md_out), '--stage-download-dir', str(dl), '--ledger', str(lg)]) == 0
    assert capsys.readouterr().out.strip() == f'DELIVERY_REPLY RENDERED {md_out} set={expected_sid}'
    assert dp.main(['verify-reply', '--pack-dir', str(pk), '--reply', str(md_out),
                    '--ledger', str(lg), '--strict-structure']) == 0
    assert capsys.readouterr().out.strip() == 'DELIVERY_REPLY PASS'

    # Negative CLI boundaries (mutual exclusion, bad meta json, unreadable reply)
    assert dp.main(['render-reply', '--pack-dir', str(pk), '--meta-json', str(mf),
                    '--out', str(tmp_path / 'x1.md')]) == 1
    assert capsys.readouterr().out.strip() == 'DELIVERY_PACK FAIL STAGE_MODE_CONFLICT'
    assert dp.main(['render-reply', '--pack-dir', str(pk), '--meta-json', str(mf),
                    '--out', str(tmp_path / 'x2.md'), '--stage-download-dir', str(dl),
                    '--not-run-reason', 'x']) == 1
    assert capsys.readouterr().out.strip() == 'DELIVERY_PACK FAIL STAGE_MODE_CONFLICT'
    bad_mf = tmp_path / 'bad.json'
    bad_mf.write_bytes(b'{not json')
    assert dp.main(['render-reply', '--pack-dir', str(pk), '--meta-json', str(bad_mf),
                    '--out', str(tmp_path / 'x3.md'), '--not-run-reason', 'ok']) == 1
    assert capsys.readouterr().out.strip() == 'DELIVERY_PACK FAIL REPLY_META_INVALID'
    assert dp.main(['verify-reply', '--pack-dir', str(pk), '--reply', str(tmp_path / 'missing.md')]) == 1
    assert capsys.readouterr().out.strip() == 'DELIVERY_PACK FAIL REPLY_UNREADABLE'

    # TD-156 boundaries on helpers & validators
    assert _code(dp.set_id, []) == 'SHA_INVALID'
    assert _code(dp.set_id, ['a' * 64]) == 'SHA_INVALID'
    assert _code(dp.format_forward_files, str(dl), []) == 'FORWARD_ITEMS_EMPTY'
    assert _code(dp.format_files_ready_section, str(dl), [], status='FILES_READY', now=NOW) == 'STAGE_ITEM_INVALID'
    assert _code(dp.format_files_ready_section, str(dl), items, status='BAD', now=NOW) == 'STAGE_STATUS_INVALID'
    assert _code(dp.format_files_ready_section, str(dl), items, status='FILES_READY', not_run_reason='x', now=NOW) == 'STAGE_REASON_INVALID'
    assert _code(dp.format_files_ready_section, str(dl), items, status='NOT_RUN', not_run_reason='bad）', now=NOW) == 'STAGE_REASON_INVALID'
    assert _code(dp.format_files_ready_section, str(dl), items, status='NOT_RUN', not_run_reason=' ', now=NOW) == 'STAGE_REASON_INVALID'
    naive = datetime.datetime(2026, 12, 6, 8, 30)
    assert _code(dp.format_files_ready_section, str(dl), items, status='FILES_READY', now=naive) == 'CLOCK_NOT_AWARE'

    # Download dir & item guards
    assert _code(dp.precopy_plan, '', items) == 'DOWNLOAD_DIR_INVALID'
    assert _code(dp.precopy_plan, 'rel/path', items) == 'DOWNLOAD_DIR_INVALID'
    assert _code(dp.precopy_plan, '\\\\server\\share', items) == 'DOWNLOAD_DIR_INVALID'
    assert _code(dp.precopy_plan, os.path.join(str(tmp_path), '..', 'dl'), items) == 'DOWNLOAD_DIR_INVALID'
    assert _code(dp.precopy_plan, str(tmp_path / 'no_dir'), items) == 'DOWNLOAD_DIR_MISSING'
    f_not_dir = tmp_path / 'f.txt'
    f_not_dir.write_bytes(b'x')
    assert _code(dp.precopy_plan, str(f_not_dir), items) == 'DOWNLOAD_DIR_NOT_DIR'
    assert _code(dp.precopy_plan, str(dl), [('a.bin', 'A' * 64, 0)]) == 'STAGE_ITEM_INVALID'
    assert _code(dp.precopy_plan, str(dl), [('a.bin', 'A' * 64, True)]) == 'STAGE_ITEM_INVALID'
    assert _code(dp.precopy_plan, str(dl), [('a.bin', 'A' * 64, 1), ('a.bin', 'A' * 64, 1)]) == 'STAGE_ITEM_INVALID'
    assert _code(dp.precopy_plan, str(dl), ['abc']) == 'STAGE_ITEM_INVALID'

    # verify_staged_dir fails on corrupted or missing file
    bad_dl = tmp_path / 'bdl'
    bad_dl.mkdir()
    (bad_dl / items[0][0]).write_bytes(b'corrupt')
    assert _code(dp.verify_staged_dir, str(bad_dl), items) == 'STAGE_VERIFY_FAILED'

    # validate_reply_meta strict checks
    assert _code(dp.validate_reply_meta, None) == 'REPLY_META_INVALID'
    for mutate in (
        lambda m: m.pop('base_oid'),
        lambda m: m.update({'extra': 1}),
        lambda m: m.update({'schema_version': True}),
        lambda m: m.update({'schema_version': 2}),
        lambda m: m.update({'base_oid': base.upper()}),
        lambda m: m.update({'header_line': '錯誤開頭 Base=' + base[:8]}),
        lambda m: m.update({'reasoning_level': '極高'}),
        lambda m: m.update({'layer1_bullets': []}),
        lambda m: m.update({'layer1_bullets': ['bad<!--']}),
        lambda m: m.update({'layer2_sections': []}),
        lambda m: m.update({'layer2_sections': [{'heading': 'h'}]}),
        lambda m: m.update({'layer2_sections': [{'heading': 'h', 'bullets': []}]}),
        lambda m: m.update({'exec_status': 'line\n2'}),
        lambda m: m.update({'est_executor': '審查官 10 至 20 分鐘（依據：x）'}),
        lambda m: m.update({'est_auditor': 'Executor 10 至 20 分鐘（依據：x）'}),
        lambda m: m.update({'est_auditor': 'bad range'}),
    ):
        mm = json.loads(json.dumps(meta))
        mutate(mm)
        assert _code(dp.validate_reply_meta, mm) == 'REPLY_META_INVALID'

    # compose_delivery_reply & verify_reply_structure additional negative cases
    assert _code(dp.compose_delivery_reply, str(pk), meta) == 'STAGE_MODE_CONFLICT'
    bad_base_meta = _sample_meta('0' * 40)
    assert _code(dp.compose_delivery_reply, str(pk), bad_base_meta, not_run_reason='x', now=NOW) == 'REPLY_META_BASE_MISMATCH'
    assert _code(dp.compose_delivery_reply, str(pk), meta, staged_result={'status': 'WRONG'}, now=NOW) == 'STAGE_VERIFY_FAILED'

    valid_txt = md_out.read_bytes().decode('utf-8')
    assert _code(dp.verify_reply_structure, valid_txt.replace('\n', '\r\n')) == 'REPLY_CR'
    assert _code(dp.verify_reply_structure, valid_txt + '<!-- hidden -->\n') == 'REPLY_HIDDEN_CONTENT'
    assert _code(dp.verify_reply_structure, 'bad head\n' + valid_txt) == 'REPLY_STRUCTURE_HEADER'
    assert _code(dp.verify_reply_structure, valid_txt + '\n```text\n| col |\n```\n') == 'REPLY_STRUCTURE_FENCE_CONTENT'
    assert _code(dp.verify_reply_structure, valid_txt + '\n```powershell\nPS C:\\> dir\n```\n') == 'REPLY_STRUCTURE_FENCE_CONTENT'
    assert _code(dp.verify_reply_structure, valid_txt + '\n```powershell\n& { $dl=1\n\'FILES_READY\' }\n```\n') == 'REPLY_STRUCTURE_FENCE_CONTENT'
    fr_line = next(l for l in valid_txt.splitlines() if l.startswith("& { $dl="))
    dup_fr = valid_txt + f'\n```powershell\n{fr_line}\n```\n'
    assert _code(dp.verify_reply_structure, dup_fr) == 'REPLY_STRUCTURE_MULTI_FILES_READY'
    assert _code(dp.verify_reply_structure, valid_txt.replace('自動核對：FILES_READY 2/2', '自動核對：FILES_READY 1/2')) == 'REPLY_STRUCTURE_NEXT_STEPS'
    assert _code(dp.verify_reply_structure, valid_txt.replace('1. 檔案已放在你的 Downloads', '1. 自訂開頭')) == 'REPLY_STRUCTURE_NEXT_STEPS'
    assert _code(dp.verify_reply_structure, valid_txt.replace('自動核對：FILES_READY', '自動核對：BAD')) == 'REPLY_STRUCTURE_AUTO_FORMAT'


def test_fast_unit_g3r2_mutation_boundaries_helpers_and_structure(tmp_path, g3r2_prompt_env, monkeypatch, capsys):
    base, prompt = g3r2_prompt_env
    _patch_spec(monkeypatch, native=False, base=base)
    pk, lg, items = _make_pack(tmp_path, prompt, 'pm1')
    expected_sid = dp.set_id([s for _, s, _ in items])

    # _clean_line, _match_str, prestart_ready_block min_free_mem_mb boundary (1 vs 0)
    assert _code(dp.format_files_ready_section, 123, items, now=NOW) == 'DOWNLOAD_DIR_INVALID'
    assert _code(dp.format_files_ready_section, '', items, now=NOW) == 'DOWNLOAD_DIR_INVALID'
    assert _code(dp.format_files_ready_section, 'bad\ndir', items, now=NOW) == 'DOWNLOAD_DIR_INVALID'
    assert _code(dp.format_forward_files, '', items) == 'DOWNLOAD_DIR_INVALID'
    assert _code(dp.format_forward_files, 'bad\ndir', items) == 'DOWNLOAD_DIR_INVALID'
    assert _code(dp.set_id, [123]) == 'SHA_INVALID'
    assert _code(dp.prestart_ready_block, DL, 'p.txt', 'z.zip', 'A' * 64, VALID_BASE, WS, min_free_mem_mb=0) == 'MIN_FREE_MEM_INVALID'
    assert 'if ($mb -lt 1)' in dp.prestart_ready_block(
        DL, 'p.txt', 'z.zip', 'A' * 64, VALID_BASE, WS, min_free_mem_mb=1,
    )

    # _validate_items exact type, entry type, regex & size=1 lower bound
    dl = tmp_path / 'dlm1'
    dl.mkdir()
    assert _code(dp.precopy_plan, str(dl), {(items[0][0], items[0][1], items[0][2])}) == 'STAGE_ITEM_INVALID'
    assert _code(dp.precopy_plan, str(dl), [(x for x in items[0])]) == 'STAGE_ITEM_INVALID'
    assert _code(dp.format_files_ready_section, DL, [('bad/name', 'A' * 64, 1)], now=NOW) == 'STAGE_ITEM_INVALID'
    assert _code(dp.format_files_ready_section, DL, [('a.zip', 'not-sha', 1)], now=NOW) == 'STAGE_ITEM_INVALID'
    assert dp.format_files_ready_section(DL, [('a.bin', 'A' * 64, 1)], now=NOW)['set_id'] == dp.set_id(['A' * 64])

    # _validate_download_dir non-str, dangling symlink, pack_dir=None with local 'None' dir
    assert _code(dp.verify_staged_dir, 123, items) == 'DOWNLOAD_DIR_INVALID'
    none_dl = tmp_path / 'None'
    none_dl.mkdir()
    with monkeypatch.context() as mc:
        mc.chdir(tmp_path)
        plan_none = dp.precopy_plan(str(none_dl), items)
        assert [a for _, a, _, _ in plan_none] == ['COPY', 'COPY']
    with monkeypatch.context() as mc:
        mc.setattr(dp, '_has_reparse_or_symlink', lambda p: p.name == 'dangling_dl')
        assert _code(dp.precopy_plan, str(tmp_path / 'dangling_dl'), items) == 'STAGE_DEST_UNSAFE'

    # _deliverable_items ledger enforcement & empty-file defense
    assert _code(dp.stage_pack, str(pk), str(dl), ledger_dir=str(tmp_path / 'empty_lg')) == 'LEDGER_TASK_MISSING'
    bad_lg = tmp_path / 'bad_lg'
    bad_lg.mkdir()
    (bad_lg / f'{TASK}.sha256').write_bytes(('0' * 64 + '\n').encode('ascii'))
    assert _code(dp.stage_pack, str(pk), str(dl), ledger_dir=str(bad_lg)) == 'TASK_ID_SHA_CONFLICT'
    pk_empty = tmp_path / 'pk_empty'
    pk_empty.mkdir()
    for src in pk.iterdir():
        (pk_empty / src.name).write_bytes(src.read_bytes())
    (pk_empty / f'{TASK}-prompt.txt').write_bytes(b'')
    with monkeypatch.context() as mc:
        mc.setattr(dp, 'rebuild_pack', lambda p: None)
        assert _code(dp.precopy_pack, str(pk_empty), str(tmp_path / 'no_such_dl')) == 'STAGE_ITEM_INVALID'

    # validate_reply_meta tuple vs list, dict vs tuple sec, base prefix mismatch, bad heading, return value
    meta = _sample_meta(base)
    assert dp.validate_reply_meta(meta) == meta
    for mutate in (
        lambda m: m.update({'layer1_bullets': ('ok',)}),
        lambda m: m.update({'header_line': '本輪基準：origin/main HEAD=Base=deadbeef（測試）'}),
        lambda m: m.update({'layer2_sections': tuple(m['layer2_sections'])}),
        lambda m: m.update({'layer2_sections': [('heading', 'bullets')]}),
        lambda m: m.update({'layer2_sections': [{'heading': 'bad\nhead', 'bullets': ['x']}]}),
    ):
        mm = json.loads(json.dumps(meta))
        mutate(mm)
        assert _code(dp.validate_reply_meta, mm) == 'REPLY_META_INVALID'

    # compose_delivery_reply invalid meta, staged_result invariants, strict verify_reply gate
    bad_m = _sample_meta(base)
    bad_m.pop('est_auditor')
    assert _code(dp.compose_delivery_reply, str(pk), bad_m, not_run_reason='未放置', now=NOW) == 'REPLY_META_INVALID'
    fake_ns = SimpleNamespace(get=lambda k, d=None: {
        'status': 'FILES_READY',
        'items': [{'name': n, 'sha256': s, 'bytes': sz} for n, s, sz in items],
        'set_id': expected_sid,
    }.get(k, d))
    assert _code(dp.compose_delivery_reply, str(pk), meta, staged_result=fake_ns, now=NOW) == 'STAGE_VERIFY_FAILED'
    assert _code(dp.compose_delivery_reply, str(pk), meta, staged_result={
        'status': 'NOT_READY',
        'items': [{'name': n, 'sha256': s, 'bytes': sz} for n, s, sz in items],
        'set_id': expected_sid,
    }, now=NOW) == 'STAGE_VERIFY_FAILED'
    assert _code(dp.compose_delivery_reply, str(pk), meta, staged_result={
        'status': 'FILES_READY', 'items': [], 'set_id': expected_sid,
    }, now=NOW) == 'STAGE_VERIFY_FAILED'
    assert _code(dp.compose_delivery_reply, str(pk), meta, staged_result={
        'status': 'FILES_READY',
        'items': [{'name': n, 'sha256': s, 'bytes': sz} for n, s, sz in items],
        'set_id': '00000000',
    }, now=NOW) == 'STAGE_VERIFY_FAILED'
    seen_strict = []
    real_vr = dp.verify_reply

    def spy_vr(pdir, rtxt, ledger_dir=None, strict_structure=False):
        seen_strict.append(strict_structure)
        return real_vr(pdir, rtxt, ledger_dir=ledger_dir, strict_structure=strict_structure)

    with monkeypatch.context() as mc:
        mc.setattr(dp, 'verify_reply', spy_vr)
        dp.compose_delivery_reply(str(pk), meta, not_run_reason='未放置', ledger_dir=str(lg), now=NOW)
    assert seen_strict == [True]

    # Strict reply structure precedence, 0-SHA fr_block, wrong tot, item1/status mismatch, strict=False legacy compat
    st_ok = dp.stage_pack(str(pk), str(dl), ledger_dir=str(lg), now=NOW)
    valid_txt = dp.compose_delivery_reply(str(pk), meta, staged_result=st_ok, ledger_dir=str(lg), now=NOW)
    assert dp.verify_reply_structure(valid_txt) is True
    assert _code(dp.verify_reply_structure, valid_txt.replace('## 使用者下一步\n', '')) == 'REPLY_STRUCTURE_NEXT_STEPS'
    bad_both = valid_txt.replace('1. 檔案已放在你的 Downloads', '1. 亂寫').replace('2. 自動核對：FILES_READY', '2. 自動核對：BAD')
    assert _code(dp.verify_reply_structure, bad_both) == 'REPLY_STRUCTURE_NEXT_STEPS'
    fr_line = next(l for l in valid_txt.splitlines() if l.startswith('& { $dl='))
    no_sha_txt = valid_txt.replace(fr_line, "& { $dl='C:\\\\Users\\\\U\\\\Downloads'; 'FILES_READY' }").replace(
        f'2. 自動核對：FILES_READY 2/2｜SET={expected_sid}｜',
        f"2. 自動核對：FILES_READY 0/0｜SET={dp.set_id(['A' * 64])}｜",
    )
    assert _code(dp.verify_reply_structure, no_sha_txt) == 'REPLY_STRUCTURE_SET_MISMATCH'
    assert _code(dp.verify_reply_structure, valid_txt.replace('FILES_READY 2/2｜', 'FILES_READY 2/3｜')) == 'REPLY_STRUCTURE_SET_MISMATCH'
    assert _code(dp.verify_reply_structure, valid_txt.replace('1. 檔案已放在你的 Downloads', '1. 檔案未能放進你的 Downloads')) == 'REPLY_STRUCTURE_NEXT_STEPS'

    _, b1, b2, b3 = dp.parse_delivery((pk / 'DELIVERY.txt').read_bytes().decode('utf-8'))
    legacy_txt = '\n'.join([
        '```powershell', *b1, '```', '```text', *b2, '```', '```text', *b3, '```',
        f"- Executor：{meta['est_executor']}", f"- 審查官：{meta['est_auditor']}",
    ]) + '\n'
    assert dp.verify_reply(str(pk), legacy_txt) is True
    assert _code(dp.verify_reply, str(pk), valid_txt.replace('\n'.join(b3), 'wrong-b3-cmd')) == 'REPLY_BLOCK3_MISSING'

    # CLI missing required arg, stage without --json-out, render-reply arg precedence, verify-reply failure
    with pytest.raises(SystemExit) as se:
        dp.main(['stage', '--pack-dir', str(pk)])
    assert se.value.code == 2
    dl_nj = tmp_path / 'dl_nj'
    dl_nj.mkdir()
    assert dp.main(['stage', '--pack-dir', str(pk), '--download-dir', str(dl_nj), '--ledger', str(lg)]) == 0
    capsys.readouterr()
    assert dp.main(['render-reply', '--pack-dir', str(pk), '--meta-json', str(tmp_path / 'missing_meta.json'),
                    '--out', str(tmp_path / 'x0.md')]) == 1
    assert capsys.readouterr().out.strip() == 'DELIVERY_PACK FAIL STAGE_MODE_CONFLICT'
    bad_rep = tmp_path / 'bad_rep.md'
    bad_rep.write_bytes(b'no blocks\n')
    assert dp.main(['verify-reply', '--pack-dir', str(pk), '--reply', str(bad_rep)]) == 1
    assert capsys.readouterr().out.strip() == 'DELIVERY_PACK FAIL REPLY_BLOCK1_MISSING'


def test_fast_unit_g3r2_mutation_boundaries_precopy_and_verify_dir(tmp_path, g3r2_prompt_env, monkeypatch):
    base, prompt = g3r2_prompt_env
    _patch_spec(monkeypatch, native=False, base=base)
    pk, _, items = _make_pack(tmp_path, prompt, 'pm2')
    dl = tmp_path / 'dlm2'
    dl.mkdir()

    # Same size as target, 1 flipped byte -> STAGE_CONFLICT (must not SKIP_SAME!)
    same_len = bytearray((pk / items[0][0]).read_bytes())
    same_len[-1] ^= 1
    (dl / items[0][0]).write_bytes(bytes(same_len))
    assert _code(dp.precopy_plan, str(dl), items) == 'STAGE_CONFLICT'

    # Wrong size skips read_bytes hash computation in precopy_plan
    (dl / items[0][0]).write_bytes(b'tiny-wrong-size')
    orig_read = Path.read_bytes
    read_names = []

    def spy_read(self):
        read_names.append(self.name)
        return orig_read(self)

    with monkeypatch.context() as mc:
        mc.setattr(Path, 'read_bytes', spy_read)
        assert _code(dp.precopy_plan, str(dl), items) == 'STAGE_CONFLICT'
        assert items[0][0] not in read_names

    # Destination symlink & reparse-point checks inside precopy_plan (both predicates independently)
    orig_lstat = Path.lstat
    target0 = dl / items[0][0]

    def sym_lstat(self):
        if self == target0:
            return os.stat_result((stat.S_IFLNK | 0o777, 0, 0, 1, 0, 0, 0, 0, 0, 0))
        return orig_lstat(self)

    with monkeypatch.context() as mc:
        mc.setattr(Path, 'lstat', sym_lstat)
        assert _code(dp.precopy_plan, str(dl), items) == 'STAGE_DEST_UNSAFE'

    target0.write_bytes(b'1234567')
    with monkeypatch.context() as mc:
        mc.setattr(dp, '_is_reparse_stat', lambda st: st.st_size == 7)
        assert _code(dp.precopy_plan, str(dl), items) == 'STAGE_DEST_UNSAFE'

    # verify_staged_dir: regular file & non-reparse required + size-filter avoids reading unrelated files
    dl_ok = tmp_path / 'dlm2_ok'
    dl_ok.mkdir()
    for name, _, _ in items:
        (dl_ok / name).write_bytes((pk / name).read_bytes())
    (dl_ok / 'unrelated_other_size.dat').write_bytes(b'len-13-bytes!')

    read_names.clear()
    with monkeypatch.context() as mc:
        mc.setattr(Path, 'read_bytes', spy_read)
        res = dp.verify_staged_dir(str(dl_ok), items)
        assert res['status'] == 'FILES_READY'
        assert 'unrelated_other_size.dat' not in read_names

    def sym_lstat_verify(self):
        if self == (dl_ok / items[0][0]):
            return os.stat_result((stat.S_IFLNK | 0o777, 0, 0, 1, 0, 0, items[0][2], 0, 0, 0))
        return orig_lstat(self)

    with monkeypatch.context() as mc:
        mc.setattr(Path, 'lstat', sym_lstat_verify)
        assert _code(dp.verify_staged_dir, str(dl_ok), items) == 'STAGE_VERIFY_FAILED'

    with monkeypatch.context() as mc:
        mc.setattr(dp, '_is_reparse_stat', lambda st: stat.S_ISREG(st.st_mode) and st.st_size == items[0][2])
        assert _code(dp.verify_staged_dir, str(dl_ok), items) == 'STAGE_VERIFY_FAILED'

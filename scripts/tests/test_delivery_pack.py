# -*- coding: utf-8 -*-
"""B-119 G1 Q1 delivery package: create-only build, deterministic ZIP, block 1 behaviour in a real PowerShell,
native-command exit lint and the delivery-reply check. Files are written and compared as bytes."""
import datetime
import hashlib
import io
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import delivery_pack as dp  # noqa: E402
import prompt_builder as pb  # noqa: E402
from test_prompt_builder import TASK, _definition, repo  # noqa: E402,F401 - reuse the real-prompt fixture

DL = 'C:\\Users\\U\\Downloads'
WS = 'C:\\Users\\U\\Desktop\\HH.AI_v2'
ROLE = 'AUD-UNIT-261024'
NOW = datetime.datetime(2026, 10, 24, 9, 28, tzinfo=datetime.timezone.utc)      # 17:28 in Taiwan


@pytest.fixture
def prompt(tmp_path, repo):  # noqa: F811
    root, base = repo
    out = tmp_path / 'built'
    assert pb.main(['build', '--repo', root, '--definition', _definition(tmp_path, base), '--out-dir', str(out)]) == 0
    return out / (TASK + '-prompt.txt')


def _build(prompt, out, now=NOW, **kw):
    args = dict(role_code=ROLE, download_dir=DL, workspace=WS)
    if 'ledger_dir' not in kw and not kw.get('allow_no_ledger'):
        args['ledger_dir'] = str(Path(out).parent / (Path(out).name + '_ledger'))
    args.update(kw)
    return dp.build(str(prompt), args['role_code'], args['download_dir'], args['workspace'], str(out), now=now,
                    ledger_dir=args.get('ledger_dir'), allow_no_ledger=args.get('allow_no_ledger', False))


def _code(fn, *a, **kw):
    with pytest.raises((dp.PackError, pb.BuildError)) as e:
        fn(*a, **kw)
    return str(e.value)


# ---- build -------------------------------------------------------------------------------------------------

def test_build_writes_prompt_zip_and_delivery_bound_to_the_prompt_bytes(tmp_path, prompt):
    out = tmp_path / 'pack'
    delivery, zip_name, zip_sha, prompt_sha = _build(prompt, out)
    data = prompt.read_bytes()
    assert sorted(p.name for p in out.iterdir()) == sorted([TASK + '-prompt.txt', zip_name, 'DELIVERY.txt',
                                                             'EXECUTOR-START.txt'])
    assert zip_name == 'HHAI_' + ROLE + '_' + TASK + '_261024-1728.zip'
    assert (out / (TASK + '-prompt.txt')).read_bytes() == data
    assert prompt_sha == hashlib.sha256(data).hexdigest().upper()
    zdata = (out / zip_name).read_bytes()
    assert zip_sha == hashlib.sha256(zdata).hexdigest().upper()
    with zipfile.ZipFile(io.BytesIO(zdata)) as zf:
        assert zf.namelist() == [TASK + '-prompt.txt', 'SHA256SUMS.txt']
        assert zf.read(TASK + '-prompt.txt') == data
        assert zf.read('SHA256SUMS.txt') == (hashlib.sha256(data).hexdigest() + '  ' + TASK + '-prompt.txt\n').encode()
    header, block1, block2, block3 = dp.parse_delivery(delivery.read_bytes().decode('utf-8'))
    assert header == {'PACK_SCHEMA': '1', 'PACK_TASK': TASK, 'PACK_ROLE': ROLE, 'PACK_STAMP': '261024-1728',
                      'PACK_DOWNLOAD_DIR': DL, 'PACK_WORKSPACE': WS}
    block1 = block1[0]
    assert dp.rebuild_pack(str(out)) == ([block1], block2, block3)
    assert block2 == [TASK + '-prompt.txt  ' + prompt_sha, zip_name + '  ' + zip_sha]
    assert block3 == pb.startup_lines(str(prompt), DL, WS)[2:5]
    assert ("'" + prompt_sha + "'") in block1 and ("'" + zip_name + "'") in block1 and ("'" + DL + "'") in block1


def test_build_is_deterministic_for_the_same_clock(tmp_path, prompt):
    _build(prompt, tmp_path / 'one')
    _build(prompt, tmp_path / 'two')
    for name in os.listdir(tmp_path / 'one'):
        assert (tmp_path / 'one' / name).read_bytes() == (tmp_path / 'two' / name).read_bytes()


def test_build_refuses_a_non_empty_out_dir_and_never_overwrites(tmp_path, prompt):
    out = tmp_path / 'pack'
    out.mkdir()
    (out / 'SHA256SUMS.txt').write_bytes(b'keep me\n')
    assert _code(_build, prompt, out) == 'OUT_DIR_NOT_EMPTY'
    assert sorted(os.listdir(out)) == ['SHA256SUMS.txt'] and (out / 'SHA256SUMS.txt').read_bytes() == b'keep me\n'


@pytest.mark.parametrize('role', ['', 'aud-claude', 'AUD CLAUDE', 'AUD_CLAUDE', 'AUD-', '-AUD', 'AUD--X', 'AUD/X'])
def test_build_rejects_an_unsafe_role_code_without_writing(tmp_path, prompt, role):
    assert _code(_build, prompt, tmp_path / 'pack', role_code=role) == 'ROLE_CODE_INVALID'
    assert not (tmp_path / 'pack').exists()


@pytest.mark.parametrize('download', ['C:\\Users\\U V\\Downloads', "C:\\Users\\U'x", 'Users\\U', 'C:/Users/U'])
def test_build_rejects_a_download_dir_that_is_not_one_literal_token(tmp_path, prompt, download):
    assert _code(_build, prompt, tmp_path / 'pack', download_dir=download) == 'DOWNLOAD_DIR_INVALID'
    assert not (tmp_path / 'pack').exists()


def test_build_rejects_a_prompt_whose_name_and_task_differ(tmp_path, prompt):
    renamed = tmp_path / 'OTHER-TASK-261024-prompt.txt'
    renamed.write_bytes(prompt.read_bytes())
    assert _code(_build, renamed, tmp_path / 'pack') == 'PROMPT_TASK_MISMATCH'
    assert not (tmp_path / 'pack').exists()


def test_taiwan_stamp_is_utc_plus_8_and_refuses_a_naive_clock():
    assert dp.taiwan_stamp(datetime.datetime(2026, 10, 24, 16, 5, tzinfo=datetime.timezone.utc)) == '261025-0005'
    assert dp.taiwan_stamp(NOW) == '261024-1728'
    assert _code(dp.taiwan_stamp, datetime.datetime(2026, 10, 24, 9, 28)) == 'CLOCK_NOT_AWARE'


@pytest.mark.parametrize('kw,code', [
    (dict(prompt_name='a b.txt'), 'NAME_UNSAFE'), (dict(zip_name="x'.zip"), 'NAME_UNSAFE'),
    (dict(sha_upper='a' * 64), 'SHA_INVALID'), (dict(sha_upper='A' * 63), 'SHA_INVALID'),
])
def test_block1_rejects_unsafe_names_and_hashes(kw, code):
    args = dict(download_dir=DL, prompt_name='T-prompt.txt', zip_name='Z.zip', sha_upper='A' * 64)
    args.update(kw)
    assert _code(dp.block1_text, **args) == code


# ---- block 1 token allowlist (Q1 $LASTEXITCODE: block 1 runs no native command) ----------------------------

BLOCK1 = dp.block1_text(DL, 'T-prompt.txt', 'Z.zip', 'A' * 64)


def test_lint_accepts_the_block1_template_exactly_as_generated():
    assert dp.lint_block1(BLOCK1) is True


@pytest.mark.parametrize('text,code', [
    ("& { & 'git' status }", 'PS_CALL_OPERATOR_FORBIDDEN'),                       # quoted native command
    ("& { $cmd='git'; & $cmd status }", 'PS_CALL_OPERATOR_FORBIDDEN'),             # command held in a variable
    ("& { ./git.exe status }", 'PS_TOKEN_NOT_ALLOWED'),                             # path invocation
    ("& { . 'x.ps1' }", 'PS_TOKEN_NOT_ALLOWED'),                                    # dot-sourcing
    ("& { git status; $saved=$LASTEXITCODE; 'DONE' }", 'PS_TOKEN_NOT_ALLOWED'),     # exit code only recorded
    ("& { git status; if ($LASTEXITCODE -ne 0) { 'ignored' }; 'DONE' }", 'PS_TOKEN_NOT_ALLOWED'),
    ("& { Fake-Native argument }", 'PS_TOKEN_NOT_ALLOWED'),                          # Verb-Noun shape is not enough
    ("& { Start-Process x }", 'PS_TOKEN_NOT_ALLOWED'),
    ("& { [IO.File]::WriteAllText('x', 'y') }", 'PS_TOKEN_NOT_ALLOWED'),            # other .NET writer
    ("& { [IO.File]::OpenRead('x') }", 'PS_TOKEN_NOT_ALLOWED'),                   # allowed member, other type
    ("& { $p.Delete() }", 'PS_TOKEN_NOT_ALLOWED'),                                  # other member
    ("& { $h=(git rev-parse HEAD) }", 'PS_TOKEN_NOT_ALLOWED'),                      # native inside a subexpression
    (BLOCK1.replace('$e, $p, $false', '$e, $p, $true'), 'PS_TOKEN_NOT_ALLOWED'),    # overwrite flag
    ("git status", 'PS_CALL_OPERATOR_FORBIDDEN'),                                   # not a script block
    ("& { 'x' > f }", 'PS_CONSTRUCT_UNSUPPORTED'),                                  # redirection writes a file
    ("& { Get-Item x | git y }", 'PS_CONSTRUCT_UNSUPPORTED'),                        # pipeline
    ('& { Write-Output "$(git status)" }', 'PS_CONSTRUCT_UNSUPPORTED'),             # expanding string
    ("& { 'a' `\n; git x }", 'PS_CONSTRUCT_UNSUPPORTED'),                            # backtick
    ("& { 'a' # git x }", 'PS_CONSTRUCT_UNSUPPORTED'),                               # comment
    ("& { $s=@'\ngit x\n'@ }", 'PS_CONSTRUCT_UNSUPPORTED'),                         # here-string
    ("& { Write-Output 'unterminated }", 'PS_UNTERMINATED_STRING'),
])
def test_lint_rejects_every_form_outside_the_template_vocabulary(text, code):
    assert _code(dp.lint_block1, text) == code


# ---- verify-reply ------------------------------------------------------------------------------------------

@pytest.fixture
def pack(tmp_path, prompt):
    out = tmp_path / 'pack'
    _build(prompt, out)
    return out


def _blocks(pack):
    _, b1, b2, b3 = dp.parse_delivery((pack / 'DELIVERY.txt').read_bytes().decode('utf-8'))
    return b1, b2, b3


def _reply(pack, times=None, before='', after=''):
    b1, b2, b3 = _blocks(pack)
    times = times if times is not None else [
        '  - Executor 30 至 40 分鐘。依據：同類工具批 R3 實測 27 分鐘。',
        '  - 審查官 25 至 45 分鐘。依據：候選 diff 與 raw log 審查。']
    parts = ['## 交付', before, '**區塊一**', '```powershell'] + b1 + ['```', '**區塊二**', '```text'] + b2 + ['```',
             '**區塊三**', '```text'] + b3 + ['```', '- **預估時間**：'] + times + [after]
    return '\n'.join(parts) + '\n'


def test_verify_reply_accepts_the_exact_delivered_blocks_and_both_time_ranges(pack):
    assert dp.verify_reply(str(pack), _reply(pack)) is True


def test_verify_reply_cli_reports_pass_and_fail_without_content(tmp_path, pack, capsys):
    r = tmp_path / 'R.txt'
    r.write_bytes(_reply(pack).encode('utf-8'))
    assert dp.main(['verify-reply', '--pack-dir', str(pack), '--reply', str(r)]) == 0
    assert capsys.readouterr().out.strip() == 'DELIVERY_REPLY PASS'
    r.write_bytes(b'nothing\n')
    assert dp.main(['verify-reply', '--pack-dir', str(pack), '--reply', str(r)]) == 1
    assert capsys.readouterr().out.strip() == 'DELIVERY_PACK FAIL REPLY_BLOCK1_MISSING'


def _reply_cases(pack):
    b1, b2, b3 = _blocks(pack)
    good = _reply(pack)
    fence = lambda lines: '\n'.join(['```text'] + lines + ['```'])
    return [
        ('hidden in HTML comment', '<!--\n' + good + '-->\n', 'REPLY_HIDDEN_CONTENT'),
        ('extra command in block 1', good.replace(b1[0] + '\n```', b1[0] + "\nSet-Content x y\n```", 1),
         'REPLY_BLOCK1_MISSING'),
        ('block 1 altered', good.replace('PROMPT_READY', 'PROMPT_READY.', 1), 'REPLY_BLOCK1_MISSING'),
        ('block 1 delivered twice', _reply(pack, after='```powershell\n' + b1[0] + '\n```'), 'REPLY_BLOCK1_DUPLICATED'),
        ('modified copy elsewhere', _reply(pack, after=fence([b3[1], 'Remove-Item x'])), 'REPLY_BLOCK_DUPLICATED'),
        ('block 2 line missing', good.replace(b2[1] + '\n', '', 1), 'REPLY_BLOCK2_MISSING'),
        ('block 2 split in two fences', good.replace(b2[0] + '\n', b2[0] + '\n```\n```text\n', 1),
         'REPLY_BLOCK2_MISSING'),
        ('block 3 altered', good.replace('--sha256 ', '--sha256  ', 1), 'REPLY_BLOCK3_MISSING'),
        ('blocks out of order', _reply(pack, before=fence(b3)).replace('```text\n' + '\n'.join(b3) + '\n```\n- **預估',
                                                                    '- **預估', 1), 'REPLY_BLOCK_ORDER'),
        ('unclosed fence', good + '```text\nx\n', 'REPLY_FENCE_UNCLOSED'),
        ('fence closed by another opener', good + '```text\nx\n```text\n', 'REPLY_FENCE_UNCLOSED'),
        ('one combined time line', _reply(pack, times=['- Executor 與審查官合計 30 至 40 分鐘。依據：合計估算。']),
         'REPLY_TIME_EXECUTOR_MISSING'),
        ('auditor missing', _reply(pack, times=['  - Executor 30 至 40 分鐘。依據：實測。']), 'REPLY_TIME_AUDITOR_MISSING'),
        ('executor in words', _reply(pack, times=['- Executor 三十分鐘。依據：x', '- 審查官 1 至 2 分鐘。依據：y']),
         'REPLY_TIME_EXECUTOR_MISSING'),
        ('reversed range', _reply(pack, times=['- Executor 40 至 30 分鐘。依據：x', '- 審查官 1 至 2 分鐘。依據：y']),
         'REPLY_TIME_EXECUTOR_MISSING'),
        ('zero', _reply(pack, times=['- Executor 0 至 30 分鐘。依據：x', '- 審查官 1 至 2 分鐘。依據：y']),
         'REPLY_TIME_EXECUTOR_MISSING'),
        ('empty basis', _reply(pack, times=['- Executor 1 至 2 分鐘。依據：x', '- 審查官 1 至 2 分鐘。依據：  ']),
         'REPLY_TIME_AUDITOR_MISSING'),
        ('time only inside a fence', _reply(pack, times=['- Executor 1 至 2 分鐘。依據：x'],
                                             after=fence(['審查官 1 至 2 分鐘。依據：y'])), 'REPLY_TIME_AUDITOR_MISSING'),
        ('carriage return', good.replace('\n', '\r\n', 1), 'REPLY_CR'),
    ]


def test_verify_reply_fails_closed_on_every_hidden_altered_or_missing_part(pack):
    for name, text, code in _reply_cases(pack):
        assert _code(dp.verify_reply, str(pack), text) == code, name


def _tamper_delivery(pack, old, new):
    p = pack / 'DELIVERY.txt'
    text = p.read_bytes().decode('utf-8')
    assert text.count(old) >= 1
    p.write_bytes(text.replace(old, new, 1).encode('utf-8'))


@pytest.mark.parametrize('name', ['task', 'role', 'stamp', 'zip_hash', 'block1_overwrite', 'hashcmd', 'zip_bytes',
                                  'prompt_bytes', 'extra_file', 'shape'])
def test_verify_reply_rebuilds_the_pack_and_rejects_any_tampering(pack, name):
    reply = _reply(pack)                                       # the reply a Macro would send for the genuine pack
    zip_path = next(pack.glob('*.zip'))
    if name == 'task':
        _tamper_delivery(pack, 'PACK_TASK=' + TASK, 'PACK_TASK=OTHER-TASK-261024')
    elif name == 'role':
        _tamper_delivery(pack, 'PACK_ROLE=' + ROLE, 'PACK_ROLE=AUD-OTHER')
    elif name == 'stamp':
        _tamper_delivery(pack, 'PACK_STAMP=261024-1728', 'PACK_STAMP=261024-1729')
    elif name == 'zip_hash':
        text = (pack / 'DELIVERY.txt').read_bytes().decode('utf-8')
        sha = text.split('PACK_ZIP=')[1].split('sha256=')[1].split('\n')[0]
        _tamper_delivery(pack, 'sha256=' + sha, 'sha256=' + '0' * 64)
    elif name == 'block1_overwrite':
        _tamper_delivery(pack, '$e, $p, $false', '$e, $p, $true')
    elif name == 'hashcmd':
        _tamper_delivery(pack, 'Get-FileHash -Algorithm SHA256 -LiteralPath', 'Get-FileHash -Algorithm MD5 -LiteralPath')
    elif name == 'zip_bytes':
        zip_path.write_bytes(zip_path.read_bytes() + b'\0')
    elif name == 'prompt_bytes':
        p = pack / (TASK + '-prompt.txt')
        p.write_bytes(p.read_bytes() + b'\n')
    elif name == 'extra_file':
        (pack / 'notes.txt').write_bytes(b'x\n')
    else:
        _tamper_delivery(pack, '---HASHCMD---\n', '')
    expect = {'task': 'PROMPT_UNREADABLE',                    # no prompt of that task in the pack
              'role': 'PACK_FILE_SET_MISMATCH', 'stamp': 'PACK_FILE_SET_MISMATCH',   # rebuilt ZIP name differs
              'extra_file': 'PACK_FILE_SET_MISMATCH', 'shape': 'DELIVERY_SHAPE'}
    assert _code(dp.verify_reply, str(pack), reply) == expect.get(name, 'PACK_REBUILD_MISMATCH'), name


# ---- block 1 in a real PowerShell (Windows PowerShell 5.1 on Windows) ----------------------------------------

def _powershell():
    if os.name == 'nt':
        exe = shutil.which('powershell.exe')
        assert exe, 'Windows PowerShell must be present on Windows'          # never a skip on Windows
        return exe
    exe = os.environ.get('HHAI_TEST_POWERSHELL')
    if not exe:
        pytest.skip('block 1 runs in a real PowerShell only on Windows or with HHAI_TEST_POWERSHELL')
    return exe


def _run_block(exe, block):
    import base64
    encoded = base64.b64encode(block.encode('utf-16-le')).decode('ascii')       # no stdin echo, no script policy
    env = {k: v for k, v in os.environ.items() if k.upper() != 'PSMODULEPATH'}  # never a PowerShell 7 module path
    p = subprocess.run([exe, '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded], stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=120, env=env)
    lines = [l.strip() for l in p.stdout.decode('utf-8', 'replace').splitlines() if l.strip()]
    return p.returncode, lines


@pytest.mark.parametrize('case', ['ZIP_ONLY', 'TXT_ONLY', 'BOTH', 'NONE', 'BAD_TXT', 'TAMPERED_ZIP'])
def test_block1_in_powershell_never_overwrites_and_prints_one_verdict(tmp_path, prompt, case):
    exe = _powershell()
    pack = tmp_path / 'pack'
    _, zip_name, _, prompt_sha = _build(prompt, pack)
    dl = tmp_path / 'dl'
    dl.mkdir()
    name, data = TASK + '-prompt.txt', prompt.read_bytes()
    (dl / 'SHA256SUMS.txt').write_bytes(b'unrelated earlier file\n')
    if case in ('ZIP_ONLY', 'BOTH', 'BAD_TXT'):
        shutil.copy(pack / zip_name, dl / zip_name)
    if case in ('TXT_ONLY', 'BOTH'):
        shutil.copy(pack / name, dl / name)
    if case == 'BAD_TXT':
        (dl / name).write_bytes(b'stale bytes\n')
    if case == 'TAMPERED_ZIP':
        (dl / zip_name).write_bytes(dp.zip_bytes(name, b'tampered\n', '261024-1728'))
    block = dp.block1_text(str(dl), name, zip_name, prompt_sha)
    code, lines = _run_block(exe, block)
    expect = {'ZIP_ONLY': 'PROMPT_READY', 'TXT_ONLY': 'PROMPT_READY', 'BOTH': 'PROMPT_READY', 'NONE': 'PROMPT_MISSING',
              'BAD_TXT': 'MISMATCH ' + hashlib.sha256(b'stale bytes\n').hexdigest().upper(),
              'TAMPERED_ZIP': 'MISMATCH ' + hashlib.sha256(b'tampered\n').hexdigest().upper()}[case]
    assert code == 0 and lines == [expect], (code, lines)
    assert (dl / 'SHA256SUMS.txt').read_bytes() == b'unrelated earlier file\n'      # never extracted over
    if case in ('ZIP_ONLY', 'TXT_ONLY', 'BOTH'):
        assert (dl / name).read_bytes() == data
    if case == 'BAD_TXT':
        assert (dl / name).read_bytes() == b'stale bytes\n'                           # existing file kept as is
    if case == 'NONE':
        assert not (dl / name).exists()


@pytest.mark.parametrize('flag', ['$false', '$true'])
def test_block1_second_layer_never_overwrites_a_file_created_after_the_first_check(tmp_path, prompt, flag):
    """Deterministic injection between Test-Path and ExtractToFile: a wrapper creates the target inside Add-Type.
    The delivered template ($false) keeps the file and stops without a verdict; the $true mutant overwrites it."""
    exe = _powershell()
    pack = tmp_path / 'pack'
    _, zip_name, _, prompt_sha = _build(prompt, pack)
    dl = tmp_path / 'dl'
    dl.mkdir()
    shutil.copy(pack / zip_name, dl / zip_name)
    target = dl / (TASK + '-prompt.txt')
    prelude = ("function Add-Type { param([string]$AssemblyName) [IO.File]::WriteAllText("
               + pb.ps_literal(str(target)) + ", 'SENTINEL'); "
               "Microsoft.PowerShell.Utility\\Add-Type -AssemblyName $AssemblyName }; ")
    block = dp.block1_text(str(dl), target.name, zip_name, prompt_sha).replace('$e, $p, $false', '$e, $p, ' + flag)
    code, lines = _run_block(exe, prelude + block)
    if flag == '$false':
        assert target.read_bytes() == b'SENTINEL' and code != 0 and not any('PROMPT_READY' in l for l in lines)
    else:                                                  # proves the injection reaches the second layer
        assert target.read_bytes() == prompt.read_bytes() and code == 0 and lines == ['PROMPT_READY']


def test_block1_stops_on_an_unreadable_zip_without_a_verdict_or_a_file(tmp_path, prompt):
    exe = _powershell()
    pack = tmp_path / 'pack'
    _, zip_name, _, prompt_sha = _build(prompt, pack)
    dl = tmp_path / 'dl'
    dl.mkdir()
    (dl / zip_name).write_bytes(b'not a zip archive\n')
    code, lines = _run_block(exe, dp.block1_text(str(dl), TASK + '-prompt.txt', zip_name, prompt_sha))
    assert code != 0 and not any(l.startswith(('PROMPT_', 'MISMATCH')) for l in lines), (code, lines)
    assert sorted(p.name for p in dl.iterdir()) == [zip_name]


# ---- pre-execution sequence of a native_preview production (PRESTART.txt, TD-131 M2A + TD-026) --------------

SAMPLE_WS = 'C:\\Users\\U\\Desktop\\W'
REAL_BASE = '87734aba2619244032c65199686e9dbfe5fe2004'
OTHER_BASE = '0123456789abcdef0123456789abcdef01234567'


def _native(monkeypatch, native=True, kind='production', base=OTHER_BASE):
    real = dp.prompt_builder.batch_runner.load_spec

    def fake(lines, task):
        spec = dict(real(lines, task))
        spec.update({'kind': kind, 'native_preview': native, 'base_oid': base})
        return spec
    monkeypatch.setattr(dp.prompt_builder.batch_runner, 'load_spec', fake)


@pytest.fixture
def native_pack(tmp_path, prompt, monkeypatch):
    out = tmp_path / 'native'
    _native(monkeypatch)
    _build(prompt, out)
    return out


def _pre(pack):
    return (pack / 'PRESTART.txt').read_bytes().decode('utf-8')[:-1].split('\n')


def test_prestart_ready_block_is_read_only_and_deterministic():
    b1 = dp.prestart_ready_block(DL, 'T-prompt.txt', 'Z.zip', 'A' * 64, REAL_BASE, SAMPLE_WS)
    b2 = dp.prestart_ready_block(DL, 'T-prompt.txt', 'Z.zip', 'A' * 64, OTHER_BASE, 'C:\\Users\\V\\Desktop\\W2')
    assert b1 == dp.prestart_ready_block(DL, 'T-prompt.txt', 'Z.zip', 'A' * 64, REAL_BASE, SAMPLE_WS)
    assert REAL_BASE in b1 and REAL_BASE not in b2 and OTHER_BASE in b2
    assert 'git' in b1 and 'switch' not in b1
    assert 'W2_HEAD_MISMATCH expected=' in b1 and "'PRESTART_READY'" in b1


@pytest.mark.parametrize('base', ['', 'abc', REAL_BASE.upper(), REAL_BASE[:39], REAL_BASE + '0', REAL_BASE[:39] + "'",
                                  REAL_BASE[:39] + 'g', None])
def test_prestart_rejects_a_base_that_is_not_a_full_lowercase_oid(base):
    assert _code(dp.prestart_ready_block, DL, 'T-prompt.txt', 'Z.zip', 'A' * 64, base, SAMPLE_WS) == 'BASE_INVALID'


@pytest.mark.parametrize('ws', ['Users\\U', "C:\\Users\\U'x", 'C:\\Users\\U V', 'C:/Users/U', 'C:\\Users\\$x'])
def test_prestart_rejects_a_workspace_that_is_not_one_literal_token(ws):
    assert _code(dp.prestart_ready_block, DL, 'T-prompt.txt', 'Z.zip', 'A' * 64, REAL_BASE, ws) == 'WORKSPACE_INVALID'


def test_prestart_lines_hold_the_whole_sequence_in_order():
    block = dp.prestart_ready_block(DL, 'T-prompt.txt', 'Z.zip', 'A' * 64, REAL_BASE, SAMPLE_WS)
    text = '\n'.join(dp.prestart_lines(DL, 'T-prompt.txt', 'Z.zip', 'A' * 64, REAL_BASE, SAMPLE_WS))
    order = [block, 'Antigravity IDE.exe', 'git.autorefresh', 'git.autofetch',
             'Source Control 面板不會自動更新屬預期', '不要動分支選擇器', 'RUN_END']
    at = [text.index(x) for x in order]
    assert at == sorted(at) and len(set(at)) == len(at)
    assert text.count('```powershell') == 1 and text.count('\n```\n') == 1
    assert 'switch' not in text and 'B-R' not in text
    assert 'C:\\Users\\HH.AI_260806\\AppData\\Local\\Programs\\Antigravity IDE\\Antigravity IDE.exe' in text
    assert '本批 Base：`' + REAL_BASE + '`' in text


def test_a_production_without_native_preview_gets_no_prestart_file(tmp_path, prompt, monkeypatch):
    out = tmp_path / 'plain-native-false'
    _native(monkeypatch, native=False)
    _build(prompt, out)
    assert sorted(p.name for p in out.iterdir()) == sorted([TASK + '-prompt.txt', 'DELIVERY.txt', 'EXECUTOR-START.txt',
                                                             next(out.glob('*.zip')).name])


@pytest.mark.parametrize('spec,expect', [
    ({'kind': 'production', 'native_preview': True, 'base_oid': OTHER_BASE}, (True, OTHER_BASE)),
    ({'kind': 'production', 'native_preview': False, 'base_oid': OTHER_BASE}, (False, OTHER_BASE)),
    ({'kind': 'production', 'base_oid': OTHER_BASE}, (False, OTHER_BASE)),
    ({'kind': 'production', 'native_preview': 1, 'base_oid': OTHER_BASE}, (False, OTHER_BASE)),
    ({'kind': 'promotion', 'native_preview': True, 'base_oid': OTHER_BASE}, (False, OTHER_BASE)),
    ({'kind': 'readonly', 'native_preview': True}, (False, None)),
])
def test_the_sequence_applies_only_to_a_production_declaring_native_preview_true(prompt, monkeypatch, spec, expect):
    monkeypatch.setattr(dp.prompt_builder.batch_runner, 'load_spec', lambda lines, task: dict(spec))
    assert dp.prestart_spec(str(prompt)) == expect


def test_an_unreadable_spec_fails_the_build_closed(tmp_path, prompt, monkeypatch):
    def boom(lines, task):
        raise dp.prompt_builder.batch_runner.Halt('SPEC_X')
    monkeypatch.setattr(dp.prompt_builder.batch_runner, 'load_spec', boom)
    assert _code(dp.prestart_spec, str(prompt)) == 'PRESTART_SPEC_SPEC_X'


def test_a_native_preview_production_gets_prestart_and_executor_start_bound_to_the_pack(native_pack):
    names = sorted(p.name for p in native_pack.iterdir())
    assert names == sorted([TASK + '-prompt.txt', 'DELIVERY.txt', 'EXECUTOR-START.txt',
                            'PRESTART.txt', next(native_pack.glob('*.zip')).name])
    header, _, _, _ = dp.parse_delivery((native_pack / 'DELIVERY.txt').read_bytes().decode('utf-8'))
    zip_name = next(native_pack.glob('*.zip')).name
    prompt_sha = hashlib.sha256((native_pack / (TASK + '-prompt.txt')).read_bytes()).hexdigest().upper()
    assert _pre(native_pack) == dp.prestart_lines(
        header['PACK_DOWNLOAD_DIR'], TASK + '-prompt.txt', zip_name, prompt_sha, OTHER_BASE, WS
    )
    assert dp.rebuild_pack(str(native_pack))


def test_build_prints_the_prestart_and_executor_start_hashes(tmp_path, prompt, monkeypatch, capsys):
    _native(monkeypatch)
    assert dp.main(['build', '--prompt', str(prompt), '--role-code', ROLE, '--download-dir', DL, '--workspace', WS,
                    '--out-dir', str(tmp_path / 'cli1'), '--ledger', str(tmp_path / 'cli_l1')]) == 0
    out = capsys.readouterr().out
    pre = (tmp_path / 'cli1' / 'PRESTART.txt').read_bytes()
    es = (tmp_path / 'cli1' / 'EXECUTOR-START.txt').read_bytes()
    assert 'PACK_PRESTART=PRESTART.txt sha256=' + hashlib.sha256(pre).hexdigest().upper() in out
    assert 'PACK_EXECUTOR_START=EXECUTOR-START.txt sha256=' + hashlib.sha256(es).hexdigest().upper() in out
    _native(monkeypatch, native=False)
    assert dp.main(['build', '--prompt', str(prompt), '--role-code', ROLE, '--download-dir', DL, '--workspace', WS,
                    '--out-dir', str(tmp_path / 'cli2'), '--ledger', str(tmp_path / 'cli_l2')]) == 0
    assert 'PACK_PRESTART' not in capsys.readouterr().out


def _native_reply(pack, mutate=None, **kw):
    b1, b2, b3 = _blocks(pack)
    pre = _pre(pack)
    times = ['  - Executor 30 至 40 分鐘。依據：同類批實測。', '  - 審查官 25 至 45 分鐘。依據：候選 diff 與 raw log 審查。']
    parts = {'b1': ['**區塊一**', '```powershell'] + b1 + ['```'], 'b2': ['**區塊二**', '```text'] + b2 + ['```'],
             'pre': list(pre), 'b3': ['**區塊三**', '```text'] + b3 + ['```'], 'time': ['- **預估時間**：'] + times}
    order = kw.get('order', ['b2', 'pre', 'b3', 'time'])
    if mutate:
        mutate(parts)
    lines = ['## 交付']
    for k in order:
        lines += parts[k]
    return '\n'.join(lines + [kw.get('after', '')]) + '\n'


def test_verify_reply_accepts_the_prestart_and_rejects_redundant_block1(native_pack):
    assert dp.verify_reply(str(native_pack), _native_reply(native_pack)) is True
    assert dp.verify_reply(str(native_pack), _native_reply(native_pack, order=['pre', 'b2', 'b3', 'time'])) is True
    assert _code(dp.verify_reply, str(native_pack),
                 _native_reply(native_pack, order=['b1', 'b2', 'pre', 'b3', 'time'])) == 'REPLY_BLOCK1_REDUNDANT_WITH_PRESTART'


def _drop(parts):
    del parts['pre'][2:5]


def _alter_block(parts):
    i = next(i for i, l in enumerate(parts['pre']) if "'PRESTART_READY'" in l)
    parts['pre'][i] = parts['pre'][i].replace("'PRESTART_READY'", "'PRESTART_READY.'")


def _alter_prose(parts):
    parts['pre'] = [l.replace('不要動分支選擇器', '可以動分支選擇器') for l in parts['pre']]


def _split(parts):
    parts['pre'] = parts['pre'][:4] + ['補充一行'] + parts['pre'][4:]


def test_verify_reply_fails_closed_on_a_missing_altered_split_duplicated_or_misplaced_prestart(native_pack):
    run = lambda text: _code(dp.verify_reply, str(native_pack), text)
    assert run(_native_reply(native_pack, lambda p: p.update(pre=[]))) == 'REPLY_PRESTART_MISSING'
    assert run(_native_reply(native_pack, _drop)) == 'REPLY_PRESTART_MISSING'
    assert run(_native_reply(native_pack, _alter_block)) == 'REPLY_PRESTART_MISSING'
    assert run(_native_reply(native_pack, _alter_prose)) == 'REPLY_PRESTART_MISSING'
    assert run(_native_reply(native_pack, _split)) == 'REPLY_PRESTART_MISSING'
    assert run(_native_reply(native_pack, after='\n'.join(_pre(native_pack)))) == 'REPLY_PRESTART_DUPLICATED'
    assert run(_native_reply(native_pack, order=['b2', 'b3', 'pre', 'time'])) == 'REPLY_PRESTART_ORDER'


def test_verify_reply_rejects_a_copy_of_the_prestart_block_in_another_fence(native_pack):
    block = next(l for l in _pre(native_pack) if l.startswith('& {') and "'PRESTART_READY'" in l)
    text = _native_reply(native_pack, after='```text\n' + block + '\n```')
    assert _code(dp.verify_reply, str(native_pack), text) == 'REPLY_BLOCK_DUPLICATED'
    text = _native_reply(native_pack, after='```text\n' + block + '\nRemove-Item x\n```')
    assert _code(dp.verify_reply, str(native_pack), text) == 'REPLY_BLOCK_DUPLICATED'


def test_a_pack_without_prestart_still_verifies_exactly_as_before(pack):
    assert not (pack / 'PRESTART.txt').exists()
    assert dp.verify_reply(str(pack), _reply(pack)) is True


@pytest.mark.parametrize('name', ['missing', 'altered_base', 'altered_text', 'extra_bytes', 'planted_on_plain_pack'])
def test_verify_reply_rejects_a_prestart_file_that_is_not_the_rebuild(tmp_path, prompt, monkeypatch, name):
    if name == 'planted_on_plain_pack':
        out = tmp_path / 'plain'
        _build(prompt, out)
        (out / 'PRESTART.txt').write_bytes(b'x\n')
        assert _code(dp.verify_reply, str(out), _reply(out)) == 'PACK_FILE_SET_MISMATCH'
        return
    out = tmp_path / 'native2'
    _native(monkeypatch)
    _build(prompt, out)
    reply = _native_reply(out)
    p = out / 'PRESTART.txt'
    if name == 'missing':
        p.unlink()
    elif name == 'altered_base':
        p.write_bytes(p.read_bytes().replace(OTHER_BASE.encode(), REAL_BASE.encode()))
    elif name == 'altered_text':
        p.write_bytes(p.read_bytes().replace('一律停止'.encode(), '可以繼續'.encode()))
    else:
        p.write_bytes(p.read_bytes() + b'\n')
    want = 'PACK_FILE_SET_MISMATCH' if name == 'missing' else 'PACK_REBUILD_MISMATCH'
    assert _code(dp.verify_reply, str(out), reply) == want


def test_verify_reply_cli_checks_the_prestart_without_printing_content(tmp_path, native_pack, capsys):
    r = tmp_path / 'R.txt'
    r.write_bytes(_native_reply(native_pack).encode('utf-8'))
    assert dp.main(['verify-reply', '--pack-dir', str(native_pack), '--reply', str(r)]) == 0
    assert capsys.readouterr().out.strip() == 'DELIVERY_REPLY PASS'
    r.write_bytes(_native_reply(native_pack, lambda p: p.update(pre=[])).encode('utf-8'))
    assert dp.main(['verify-reply', '--pack-dir', str(native_pack), '--reply', str(r)]) == 1
    assert capsys.readouterr().out.strip() == 'DELIVERY_PACK FAIL REPLY_PRESTART_MISSING'


def _temp_git_commit(ws, filename, text):
    (ws / filename).write_bytes(text.encode('utf-8'))
    subprocess.run(['git', '-C', str(ws), 'add', filename], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(ws), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                    'commit', '-q', '-m', filename], check=True, capture_output=True)
    return subprocess.run(['git', '-C', str(ws), 'rev-parse', 'HEAD'], check=True, capture_output=True).stdout.decode().strip()


@pytest.mark.parametrize('scenario', [
    'ready_zip',
    'prompt_missing',
    'prompt_mismatch',
    'ide_running',
    'low_memory',
    'normal_memory',
    'docker_containers_running',
    'auditor_python',
    'dirty_w2',
    'head_child_of_base',
    'head_unrelated_to_base',
    'head_ancestor_of_base',
    'sync_client_running',
    'desktop_ini_in_w2',
    'desktop_ini_in_git_refs',
    'desktop_ini_scan_error',
])
def test_prestart_ready_in_powershell_never_switches_branch_and_uses_temp_repo(tmp_path, prompt, scenario):
    exe = _powershell()
    ws = tmp_path / 'temp_ws'
    ws.mkdir()
    subprocess.run(['git', '-C', str(ws), 'init', '-q'], check=True, capture_output=True)
    anc_oid = _temp_git_commit(ws, 'f0.txt', 'anc\n')
    base_oid = _temp_git_commit(ws, 'f1.txt', 'base\n')
    child_oid = _temp_git_commit(ws, 'f2.txt', 'child\n')
    # Create unrelated orphan commit.
    subprocess.run(['git', '-C', str(ws), 'checkout', '-q', '--orphan', 'unrel'], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(ws), 'rm', '-rfq', '.'], check=True, capture_output=True)
    unrel_oid = _temp_git_commit(ws, 'u.txt', 'unrelated\n')

    head_by_scenario = {
        'head_child_of_base': child_oid,
        'head_unrelated_to_base': unrel_oid,
        'head_ancestor_of_base': anc_oid,
    }
    target_oid = head_by_scenario.get(scenario, base_oid)
    subprocess.run(['git', '-C', str(ws), 'checkout', '-q', '--detach', target_oid], check=True, capture_output=True)

    pack = tmp_path / 'pack'
    _, zip_name, _, prompt_sha = _build(prompt, pack)
    dl = tmp_path / 'dl'
    dl.mkdir()
    aud = tmp_path / 'aud'
    aud.mkdir()
    pname = TASK + '-prompt.txt'
    if scenario == 'prompt_mismatch':
        (dl / pname).write_bytes(b'wrong prompt\n')
    elif scenario != 'prompt_missing':
        shutil.copy(pack / zip_name, dl / zip_name)
    if scenario == 'dirty_w2':
        (ws / 'dirty.txt').write_bytes(b'dirty\n')
    elif scenario == 'desktop_ini_in_w2':
        (ws / 'desktop.ini').write_bytes(b'[.ShellClassInfo]\n')
    elif scenario == 'desktop_ini_in_git_refs':
        (ws / '.git' / 'refs' / 'desktop.ini').write_bytes(b'[.ShellClassInfo]\n')

    block = dp.prestart_ready_block(str(dl), pname, zip_name, prompt_sha, base_oid, str(ws), auditor_dir=str(aud))
    assert 'HH.AI_v2_W2' not in block and 'switch' not in block and 'docker' not in block.lower()

    free_kb = 512 * 1024 if scenario == 'low_memory' else 3000 * 1024 if scenario == 'normal_memory' else 4096 * 1024
    if scenario == 'ide_running':
        gp = 'function Get-Process { @([pscustomobject]@{ ProcessName="Antigravity IDE"; Id=999 }) }; '
    elif scenario == 'sync_client_running':
        gp = 'function Get-Process { @([pscustomobject]@{ ProcessName="GoogleDriveFS"; Id=555 }) }; '
    elif scenario == 'docker_containers_running':
        gp = 'function Get-Process { @([pscustomobject]@{ ProcessName="com.docker.backend"; Id=888 }) }; '
    else:
        gp = 'function Get-Process { @() }; '
    if scenario == 'auditor_python':
        aud_py_path = dp.prompt_builder.ps_literal(str(aud / '.venv' / 'Scripts' / 'python.exe'))
        win32_proc = f'@([pscustomobject]@{{ Name="python.exe"; ProcessId=777; ExecutablePath={aud_py_path}; CommandLine={aud_py_path} }})'
    else:
        win32_proc = '@()'
    cim = (
        'function Get-CimInstance { param([string]$ClassName) '
        f'if ($ClassName -eq "Win32_OperatingSystem") {{ [pscustomobject]@{{ FreePhysicalMemory={free_kb} }} }} '
        f'elseif ($ClassName -eq "Win32_Process") {{ {win32_proc} }} else {{ @() }} }}; '
    )
    dk = 'function docker { param([Parameter(ValueFromRemainingArguments=$true)]$a) @("c1","c2","c3","c4","c5","c6") }; '
    gci = ''
    if scenario == 'desktop_ini_scan_error':
        gci = ('function Get-ChildItem { param([Parameter(ValueFromRemainingArguments=$true)]$a) '
               'Write-Error "simulated denied" -ErrorVariable +iniErr; @() }; ')

    code, lines = _run_block(exe, gp + cim + dk + gci + block)
    after_head = subprocess.run(['git', '-C', str(ws), 'rev-parse', 'HEAD'], check=True, capture_output=True).stdout.decode().strip()
    assert after_head == target_oid

    if scenario in ('ready_zip', 'docker_containers_running'):
        assert code == 0 and lines == ['MACHINE_INFO free_mb=4096', 'PRESTART_READY']
    elif scenario == 'normal_memory':
        assert code == 0 and lines == ['MACHINE_INFO free_mb=3000', 'PRESTART_READY']
    elif scenario == 'low_memory':
        assert code != 0 and lines == ['MACHINE_INFO free_mb=512', 'MACHINE_BUSY LOW_MEMORY free_mb=512 min_mb=1024']
    elif scenario == 'auditor_python':
        assert code != 0 and lines == ['MACHINE_INFO free_mb=4096', 'MACHINE_BUSY AUDITOR_PYTHON pids=777']
    elif scenario == 'prompt_mismatch':
        assert code != 0 and (dl / pname).read_bytes() == b'wrong prompt\n'
        assert any(l.startswith('MISMATCH ') for l in lines)
    elif scenario == 'ide_running':
        assert code != 0 and lines == ['STILL_RUNNING Antigravity IDE 999']
    elif scenario == 'sync_client_running':
        assert code != 0 and lines == ['MACHINE_INFO free_mb=4096', 'SYNC_CLIENT_RUNNING GoogleDriveFS 555']
    elif scenario in ('desktop_ini_in_w2', 'desktop_ini_in_git_refs'):
        assert code != 0 and any(l.endswith('desktop.ini') for l in lines) and 'PRESTART_READY' not in lines
    elif scenario == 'desktop_ini_scan_error':
        assert code != 0 and any(l.startswith('W2_DESKTOP_INI_SCAN_FAILED count=') for l in lines)
    elif scenario in head_by_scenario:
        assert code != 0 and lines == ['MACHINE_INFO free_mb=4096',
                                      f'W2_HEAD_MISMATCH expected={base_oid} actual={target_oid}']
    else:
        assert code != 0 and 'PRESTART_READY' not in lines

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/delivery_pack.py
Macro-side delivery package generator and delivery-reply check (B-119 G1 Q1, G3 R1).

The Macro Auditor builds and checks a prompt with scripts/prompt_builder.py; this tool turns the finished prompt
into what the USER receives, so no delivery block is hand-written or hand-copied:

  python scripts/delivery_pack.py build --prompt <dir>/<TASK_ID>-prompt.txt --role-code <CODE>
                                        --download-dir <C:\\...> --workspace <C:\\...> --out-dir <new dir>
                                        (--ledger <dir> | --no-ledger)
  python scripts/delivery_pack.py verify-reply --pack-dir <out dir> --reply <reply text file> [--ledger <dir>]

build enforces delivery uniqueness via per-TASK_ID exclusive-create ledger entries (<ledger>/<TASK_ID>.sha256,
64 uppercase hex + LF) recorded BEFORE writing --out-dir files (or explicit --no-ledger opt-out), and writes
create-only into an empty or new --out-dir:
  <TASK_ID>-prompt.txt                         the prompt bytes, unchanged (TXT backup)
  HHAI_<CODE>_<TASK_ID>_<YYMMDD-HHMM>.zip      the prompt plus SHA256SUMS.txt (primary file); the time is the
                                               Taiwan time (UTC+08:00) read from the clock at build time
  DELIVERY.txt                                 header (task, role, stamp, directories, file names and hashes),
                                               then block 1, block 2, block 3 and the hash command between markers
  EXECUTOR-START.txt                           exact Block 3 startup text (lines 1-3), byte-identical to DELIVERY.txt
  PRESTART.txt                                 only when the prompt is a production with native_preview true: single
                                               read-only PRESTART_READY PowerShell 5.1 block + IDE/TD-026/new-chat guide
                                               (checks prompt extract/SHA, Antigravity closed, clean W2, HEAD == Base;
                                               never executes git switch)

Fails closed with "DELIVERY_PACK FAIL <CODE>" and exit 1; never prints prompt or reply content.
"""

import argparse
import datetime
import hashlib
import io
import os
import re
import stat
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import prompt_builder  # noqa: E402 - prompt name, task binding, startup text and literal quoting
finally:
    sys.path.pop(0)

TAIWAN = datetime.timezone(datetime.timedelta(hours=8))
ROLE_RE = re.compile(r'^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*$')
SAFE_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')
STAMP_RE = re.compile(r'^\d{6}-\d{4}$')
SHA_UPPER_RE = re.compile(r'^[0-9A-F]{64}$')
SHA_LOWER_RE = re.compile(r'^[0-9a-f]{64}$')
MARKERS = ('---BLOCK1---', '---BLOCK2---', '---BLOCK3---', '---HASHCMD---', '---END---')
HEADER = ('PACK_SCHEMA', 'PACK_TASK', 'PACK_ROLE', 'PACK_STAMP', 'PACK_DOWNLOAD_DIR', 'PACK_WORKSPACE')
SUMS_NAME = 'SHA256SUMS.txt'
DELIVERY_NAME = 'DELIVERY.txt'
EXECUTOR_START_NAME = 'EXECUTOR-START.txt'
PRESTART_NAME = 'PRESTART.txt'
LEDGER_EXT = '.sha256'
BASE_RE = re.compile(r'^[0-9a-f]{40}$')
_WINDOWS_REPARSE_ATTR = 0x400
_BLOCK3_CMD_RE = re.compile(r'.*scripts/prompt_intake\.py --task-id (\S+) --source (\S+) --sha256 (\S+)$')


class PackError(Exception):
    """Fixed failure code; never carries file content."""


def _require(cond, code):
    if not cond:
        raise PackError(code)


def taiwan_stamp(now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    _require(now.tzinfo is not None, 'CLOCK_NOT_AWARE')
    return now.astimezone(TAIWAN).strftime('%y%m%d-%H%M')


# -- block 1 and its token allowlist --------------------------------------------------------------------

BARE_WORDS = {w.lower() for w in ('Join-Path', 'Test-Path', 'Add-Type', 'Get-FileHash', 'if', 'else', 'try',
                                  'finally', 'Leaf', 'SHA256', 'System.IO.Compression.FileSystem')}
PARAMETERS = {p.lower() for p in ('-LiteralPath', '-PathType', '-AssemblyName', '-Algorithm', '-not', '-and', '-ceq')}
TYPES = {t.lower() for t in ('[IO.Compression.ZipFile]', '[IO.Compression.ZipFileExtensions]')}
VARIABLES = {v.lower() for v in ('$ErrorActionPreference', '$dl', '$n', '$p', '$z', '$a', '$e', '$h', '$false')}
MEMBERS = {m.lower() for m in ('::OpenRead', '::ExtractToFile', '.GetEntry', '.Dispose', '.Hash')}
TOKEN_RE = re.compile(r"\s+|''|\$[A-Za-z_]\w*|\[[A-Za-z.]+\]|::[A-Za-z]\w*|\.[A-Za-z]\w*|-[A-Za-z]+"
                      r"|[A-Za-z][\w.-]*|[{}();,=+]|.", re.S)


def _strip_literals(text):
    """Replace every single-quoted literal by '' so its contents are never read as code."""
    _require(not any(c in text for c in '"`#@|<>'), 'PS_CONSTRUCT_UNSUPPORTED')
    out, i, n = [], 0, len(text)
    while i < n:
        if text[i] == "'":
            j = i + 1
            while j < n:
                if text[j] == "'" and j + 1 < n and text[j + 1] == "'":
                    j += 2
                    continue
                if text[j] == "'":
                    break
                j += 1
            _require(j < n, 'PS_UNTERMINATED_STRING')
            out.append("''")
            i = j + 1
            continue
        out.append(text[i])
        i += 1
    return ''.join(out)


def lint_block1(text):
    """Token allowlist of the block 1 template: anything that could invoke another command or write elsewhere fails."""
    _require(text.startswith('& { ') and text.endswith(' }'), 'PS_CALL_OPERATOR_FORBIDDEN')
    body = _strip_literals(text[2:])
    _require('&' not in body, 'PS_CALL_OPERATOR_FORBIDDEN')
    for m in TOKEN_RE.finditer(body):
        tok = m.group(0)
        low = tok.lower()
        if tok.isspace() or tok == "''" or (len(tok) == 1 and tok in '{}();,=+'):
            continue
        if tok.startswith('$') and low in VARIABLES:
            continue
        if (tok.startswith('[') and low in TYPES) or (tok.startswith(('::', '.')) and low in MEMBERS):
            continue
        if tok.startswith('-') and low in PARAMETERS:
            continue
        if tok[0].isalpha() and low in BARE_WORDS:
            continue
        raise PackError('PS_TOKEN_NOT_ALLOWED')
    return True


def block1_text(download_dir, prompt_name, zip_name, sha_upper):
    _require(SAFE_NAME_RE.fullmatch(prompt_name) and SAFE_NAME_RE.fullmatch(zip_name), 'NAME_UNSAFE')
    _require(SHA_UPPER_RE.fullmatch(sha_upper) is not None, 'SHA_INVALID')
    lit = prompt_builder.ps_literal
    text = ("& { $ErrorActionPreference='Stop'; $dl=" + lit(download_dir) + "; $n=" + lit(prompt_name)
            + "; $p=Join-Path $dl $n; $z=Join-Path $dl " + lit(zip_name)
            + "; if (-not (Test-Path -LiteralPath $p) -and (Test-Path -LiteralPath $z -PathType Leaf)) "
            "{ Add-Type -AssemblyName System.IO.Compression.FileSystem; $a=[IO.Compression.ZipFile]::OpenRead($z); "
            "try { $e=$a.GetEntry($n); if ($e) { [IO.Compression.ZipFileExtensions]::ExtractToFile($e, $p, $false) } } "
            "finally { $a.Dispose() } }; if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { 'PROMPT_MISSING' } "
            "else { $h=(Get-FileHash -Algorithm SHA256 -LiteralPath $p).Hash; if ($h -ceq " + lit(sha_upper)
            + ") { 'PROMPT_READY' } else { 'MISMATCH ' + $h } } }")
    lint_block1(text)
    return text


# -- pre-execution sequence of a native_preview production ------------------------------------------------

# Standing USER constraint: Antigravity IDE is opened only through this executable.
IDE_EXE = 'C:\\Users\\HH.AI_260806\\AppData\\Local\\Programs\\Antigravity IDE\\Antigravity IDE.exe'
PS51_GUARD = ("if (-not ($PSVersionTable.PSVersion.Major -eq 5 -and $PSVersionTable.PSVersion.Minor -eq 1)) "
              "{ throw 'POWERSHELL_51_REQUIRED' }; ")
STATUS_CHECK = ("$s=@(git -C $ws --no-optional-locks status --porcelain --untracked-files=all); "
                "if ($LASTEXITCODE -ne 0) { throw 'W2_STATUS_FAILED' }; "
                "if ($s.Count -ne 0) { $s | Select-Object -First 20; throw 'W2_NOT_CLEAN' }; ")


def prestart_ready_block(download_dir, prompt_name, zip_name, sha_upper, base_oid, workspace):
    """Single read-only PowerShell 5.1 prestart check merging prompt extract/SHA, IDE closed, clean W2 and HEAD == Base.

    Strictly read-only on git workspace: never executes git switch (M2 Option A).
    """
    _require(SAFE_NAME_RE.fullmatch(prompt_name) and SAFE_NAME_RE.fullmatch(zip_name), 'NAME_UNSAFE')
    _require(SHA_UPPER_RE.fullmatch(sha_upper) is not None, 'SHA_INVALID')
    _require(isinstance(base_oid, str) and BASE_RE.fullmatch(base_oid) is not None, 'BASE_INVALID')
    dl = prompt_builder.windows_dir(download_dir, 'DOWNLOAD_DIR_INVALID')
    ws = prompt_builder.windows_dir(workspace, 'WORKSPACE_INVALID')
    lit = prompt_builder.ps_literal
    return (
        "& { $ErrorActionPreference='Stop'; " + PS51_GUARD
        + "$dl=" + lit(dl) + "; $n=" + lit(prompt_name) + "; $p=Join-Path $dl $n; $z=Join-Path $dl " + lit(zip_name)
        + "; if (-not (Test-Path -LiteralPath $p) -and (Test-Path -LiteralPath $z -PathType Leaf)) "
        "{ Add-Type -AssemblyName System.IO.Compression.FileSystem; $a=[IO.Compression.ZipFile]::OpenRead($z); "
        "try { $e=$a.GetEntry($n); if ($e) { [IO.Compression.ZipFileExtensions]::ExtractToFile($e, $p, $false) } } "
        "finally { $a.Dispose() } }; "
        "if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { throw 'PROMPT_MISSING' }; "
        "$h=(Get-FileHash -Algorithm SHA256 -LiteralPath $p).Hash; "
        "if ($h -cne " + lit(sha_upper) + ") { 'MISMATCH ' + $h; throw 'PROMPT_SHA_MISMATCH' }; "
        "$proc=@(Get-Process | Where-Object { $_.ProcessName -like '*Antigravity*' }); "
        "if ($proc.Count -ne 0) { $proc | ForEach-Object { 'STILL_RUNNING ' + $_.ProcessName + ' ' + $_.Id }; "
        "throw 'ANTIGRAVITY_NOT_CLOSED' }; "
        "$ws=" + lit(ws) + "; $base=" + lit(base_oid) + "; " + STATUS_CHECK
        + "$hd=@(git -C $ws --no-optional-locks rev-parse HEAD); "
        "if ($LASTEXITCODE -ne 0) { throw 'W2_REVPARSE_FAILED' }; "
        "if ($hd[0].Trim() -ne $base) { 'W2_HEAD_MISMATCH expected=' + $base + ' actual=' + $hd[0].Trim(); "
        "throw 'W2_HEAD_MISMATCH' }; "
        "'PRESTART_READY' }"
    )


def prestart_lines(download_dir, prompt_name, zip_name, sha_upper, base_oid, workspace):
    """Fixed reply segment for native_preview productions: one PRESTART_READY block plus IDE/TD-026/new-chat guide."""
    block = prestart_ready_block(download_dir, prompt_name, zip_name, sha_upper, base_oid, workspace)
    ws = prompt_builder.windows_dir(workspace, 'WORKSPACE_INVALID')
    return [
        '**執行前固定檢查（單一區塊）**：關閉 Antigravity IDE 後，執行一次下方區塊（預期輸出 `PRESTART_READY`）；'
        '任何錯誤（含 `W2_HEAD_MISMATCH expected=… actual=…`、`W2_NOT_CLEAN` 等）一律停止並回報，切勿自行切換分支或覆寫檔案。',
        '本批 Base：`' + base_oid + '`（已代入檢查）。',
        '```powershell',
        block,
        '```',
        '### 開啟 IDE 並等待',
        '1. 只以 `' + IDE_EXE + '` 開啟 Antigravity IDE，開啟 `' + ws + '` 工作區。',
        '2. 確認使用者層級（不是工作區層級）的 Git 自動刷新（`git.autorefresh`）與自動 fetch（`git.autofetch`）仍為關閉；'
        '**提醒**：自動刷新關閉時 Source Control 面板不會自動更新屬預期，切勿手動按 Commit 或同步。',
        '3. 等約 1 分鐘讓 IDE 安定。Git 閒置檢查已併入 Executor 的 run 命令，由 runner 自己執行並回報；'
        'Executor 啟動後約 4 分鐘內（閒置檢查期間）不要在 IDE 存檔、切換分支、開啟原始檔控制面板或執行任何 git 命令。',
        '### 新的 Agent 對話',
        '- 開新對話；**不要動分支選擇器**（runner 只檢查 HEAD＝Base 與工作區乾淨，不檢查分支）。',
        '- 貼上區塊三的文字，一字不改。Executor 只會執行提示詞列出的 run 命令；它必須等到該命令真正結束，'
        '並依其印出的固定行（`RUN_END` 或 `RUN_STOPPED`…）判斷，不看 exit code。',
    ]


def prestart_spec(prompt_path):
    """(needed, base OID): the sequence applies to a production that declares native_preview true."""
    task, data = prompt_builder.prompt_task(prompt_path)
    try:
        spec = prompt_builder.batch_runner.load_spec(prompt_builder.batch_runner.prompt_lines(data), task)
    except prompt_builder.batch_runner.Halt as h:
        raise PackError('PRESTART_SPEC_' + str(h))
    return spec.get('kind') == 'production' and spec.get('native_preview') is True, spec.get('base_oid')


def validate_block3_binding(block3_lines, expected_task_id, expected_prompt_sha_lower,
                            expected_download_dir, expected_workspace):
    """Generator-side self-check inside assemble() ensuring Block 3 binds task, lowercase sha256, source and workspace."""
    _require(isinstance(block3_lines, list) and len(block3_lines) == 3
             and all(isinstance(line, str) and '\r' not in line for line in block3_lines),
             'STARTUP_BLOCK3_BINDING_MISMATCH')
    l0, l1, l2 = block3_lines
    _require(expected_task_id in l0 and expected_workspace in l0, 'STARTUP_BLOCK3_BINDING_MISMATCH')
    m = _BLOCK3_CMD_RE.fullmatch(l1)
    expected_source = expected_download_dir + '\\' + expected_task_id + '-prompt.txt'
    _require(m is not None and m.group(1) == expected_task_id and m.group(2) == expected_source
             and SHA_LOWER_RE.fullmatch(m.group(3)) is not None and m.group(3) == expected_prompt_sha_lower,
             'STARTUP_BLOCK3_BINDING_MISMATCH')
    _require('.git/' + expected_task_id + '-prompt.txt' in l2, 'STARTUP_BLOCK3_BINDING_MISMATCH')


# -- assembly (shared by build and verify-reply) ---------------------------------------------------------

def zip_bytes(prompt_name, data, stamp):
    """Deterministic ZIP: stored entries, fixed order, timestamp and attributes taken from the stamp."""
    dt = datetime.datetime.strptime(stamp, '%y%m%d-%H%M')
    sums = (hashlib.sha256(data).hexdigest() + '  ' + prompt_name + '\n').encode('ascii')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_STORED) as zf:
        for name, payload in ((prompt_name, data), (SUMS_NAME, sums)):
            info = zipfile.ZipInfo(name, date_time=(dt.year, dt.month, dt.day, dt.hour, dt.minute, 0))
            info.create_system = 0
            info.external_attr = 0
            zf.writestr(info, payload)
    return buf.getvalue()


def assemble(prompt_path, role_code, download_dir, workspace, stamp):
    """Every output file as bytes, from the prompt and the five parameters only."""
    _require(ROLE_RE.fullmatch(role_code or '') is not None, 'ROLE_CODE_INVALID')
    _require(isinstance(stamp, str) and STAMP_RE.fullmatch(stamp) is not None, 'STAMP_INVALID')
    try:
        datetime.datetime.strptime(stamp, '%y%m%d-%H%M')
    except ValueError:
        raise PackError('STAMP_INVALID')
    task, data = prompt_builder.prompt_task(prompt_path)
    startup = prompt_builder.startup_lines(prompt_path, download_dir, workspace)
    dl = prompt_builder.windows_dir(download_dir, 'DOWNLOAD_DIR_INVALID')
    ws = prompt_builder.windows_dir(workspace, 'WORKSPACE_INVALID')
    prompt_name = task + '-prompt.txt'
    zip_name = 'HHAI_' + role_code + '_' + task + '_' + stamp + '.zip'
    prompt_sha_lower = hashlib.sha256(data).hexdigest()
    prompt_sha = prompt_sha_lower.upper()
    zdata = zip_bytes(prompt_name, data, stamp)
    zip_sha = hashlib.sha256(zdata).hexdigest().upper()
    _require(len(startup) == 7 and startup[1] == '---STARTUP---' and startup[5] == '---HASHCMD---', 'STARTUP_SHAPE')
    _require(startup[0] == 'SHA256_UPPER=' + prompt_sha, 'STARTUP_SHA_MISMATCH')
    block3 = startup[2:5]
    validate_block3_binding(block3, task, prompt_sha_lower, dl, ws)
    lines = ['PACK_SCHEMA=1', 'PACK_TASK=' + task, 'PACK_ROLE=' + role_code, 'PACK_STAMP=' + stamp,
             'PACK_DOWNLOAD_DIR=' + dl, 'PACK_WORKSPACE=' + ws,
             'PACK_PROMPT=' + prompt_name + ' sha256=' + prompt_sha,
             'PACK_ZIP=' + zip_name + ' sha256=' + zip_sha,
             MARKERS[0], block1_text(dl, prompt_name, zip_name, prompt_sha),
             MARKERS[1], prompt_name + '  ' + prompt_sha, zip_name + '  ' + zip_sha,
             MARKERS[2]] + block3 + [MARKERS[3], startup[6], MARKERS[4]]
    files = {
        prompt_name: data,
        zip_name: zdata,
        DELIVERY_NAME: ('\n'.join(lines) + '\n').encode('utf-8'),
        EXECUTOR_START_NAME: ('\n'.join(block3) + '\n').encode('utf-8'),
    }
    needed, base_oid = prestart_spec(prompt_path)
    if needed:
        files[PRESTART_NAME] = ('\n'.join(prestart_lines(dl, prompt_name, zip_name, prompt_sha, base_oid, ws))
                                + '\n').encode('utf-8')
    return files


# -- G3 D exclusive-create per-TASK_ID ledger (S1 + M3) --------------------------------------------------

def _is_reparse_stat(st):
    attrs = getattr(st, 'st_file_attributes', None)
    return attrs is not None and bool(attrs & _WINDOWS_REPARSE_ATTR)


def _has_reparse_or_symlink(path):
    cur = Path(os.path.abspath(str(path)))
    for anc in (cur, *cur.parents):
        try:
            st = anc.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return True
        if stat.S_ISLNK(st.st_mode) or _is_reparse_stat(st):
            return True
    return False


def _norm_key(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(str(path))))


def _paths_overlap(a, b):
    na, nb = _norm_key(a), _norm_key(b)
    na_sep = na.rstrip(os.sep) + os.sep
    nb_sep = nb.rstrip(os.sep) + os.sep
    return na == nb or na.startswith(nb_sep) or nb.startswith(na_sep)


def _validate_ledger_dir(ledger_dir, out_dir=None, prompt_path=None):
    _require(isinstance(ledger_dir, str) and ledger_dir.strip() == ledger_dir and bool(ledger_dir)
             and not any(ord(c) < 32 for c in ledger_dir), 'LEDGER_PATH_INVALID')
    p = Path(os.path.abspath(ledger_dir))
    _require(not _has_reparse_or_symlink(p), 'LEDGER_UNSAFE_PATH')
    if p.exists():
        _require(p.is_dir(), 'LEDGER_NOT_DIR')
    for anc in (p, *p.parents):
        git_entry = anc / '.git'
        _require(not (git_entry.exists() or git_entry.is_symlink()), 'LEDGER_INSIDE_GIT_REPO')
    if out_dir is not None:
        _require(not _paths_overlap(p, Path(os.path.abspath(str(out_dir)))), 'LEDGER_INSIDE_OUT_DIR')
    if prompt_path is not None:
        _require(not _paths_overlap(p, Path(os.path.abspath(str(prompt_path)))), 'LEDGER_PATH_COLLISION')
    return p


def _read_ledger_entry(entry_path, missing_code='LEDGER_CORRUPT'):
    _require(not _has_reparse_or_symlink(entry_path), 'LEDGER_UNSAFE_PATH')
    try:
        st = entry_path.lstat()
        _require(stat.S_ISREG(st.st_mode), 'LEDGER_CORRUPT')
        raw = entry_path.read_bytes()
    except FileNotFoundError:
        raise PackError(missing_code) from None
    except OSError:
        raise PackError('LEDGER_CORRUPT') from None
    _require(raw.endswith(b'\n'), 'LEDGER_CORRUPT')
    try:
        sha = raw[:-1].decode('ascii')
    except UnicodeDecodeError:
        raise PackError('LEDGER_CORRUPT') from None
    _require(SHA_UPPER_RE.fullmatch(sha) is not None, 'LEDGER_CORRUPT')
    return sha


def record_delivery_ledger(ledger_dir, task_id, prompt_sha_upper, out_dir=None, prompt_path=None):
    """Record <TASK_ID>.sha256 atomically via O_CREAT|O_EXCL before writing any pack file (S1 + M3)."""
    ldir = _validate_ledger_dir(ledger_dir, out_dir=out_dir, prompt_path=prompt_path)
    ldir.mkdir(parents=True, exist_ok=True)
    _require(not _has_reparse_or_symlink(ldir), 'LEDGER_UNSAFE_PATH')
    entry_path = ldir / (task_id + LEDGER_EXT)
    try:
        with open(entry_path, 'xb') as f:
            f.write((prompt_sha_upper + '\n').encode('ascii'))
            f.flush()
            os.fsync(f.fileno())
    except FileExistsError:
        existing = _read_ledger_entry(entry_path)
        _require(existing == prompt_sha_upper, 'TASK_ID_SHA_CONFLICT')
    return entry_path


def verify_delivery_ledger(ledger_dir, task_id, prompt_sha_upper):
    ldir = _validate_ledger_dir(ledger_dir)
    existing = _read_ledger_entry(ldir / (task_id + LEDGER_EXT), missing_code='LEDGER_TASK_MISSING')
    _require(existing == prompt_sha_upper, 'TASK_ID_SHA_CONFLICT')
    return True


def _write_new(path, data):
    with open(path, 'xb') as f:
        f.write(data)


def build(prompt_path, role_code, download_dir, workspace, out_dir, now=None,
          ledger_dir=None, allow_no_ledger=False):
    _require(not (ledger_dir is not None and allow_no_ledger), 'LEDGER_FLAGS_CONFLICT')
    _require(ledger_dir is not None or allow_no_ledger, 'LEDGER_REQUIRED')
    files = assemble(prompt_path, role_code, download_dir, workspace, taiwan_stamp(now))
    out = Path(out_dir)
    _require(not out.exists() or (out.is_dir() and not any(out.iterdir())), 'OUT_DIR_NOT_EMPTY')
    prompt_name = next(n for n in files if n.endswith('-prompt.txt'))
    zip_name = next(n for n in files if n.endswith('.zip'))
    task = prompt_name[:-len('-prompt.txt')]
    prompt_sha = hashlib.sha256(files[prompt_name]).hexdigest().upper()
    if ledger_dir is not None:
        record_delivery_ledger(ledger_dir, task, prompt_sha, out_dir=out, prompt_path=prompt_path)
    out.mkdir(parents=True, exist_ok=True)
    try:
        for name, data in files.items():
            _write_new(out / name, data)
    except FileExistsError:
        raise PackError('OUTPUT_EXISTS')
    return (out / DELIVERY_NAME, zip_name, hashlib.sha256(files[zip_name]).hexdigest().upper(), prompt_sha)


# -- verify-reply ---------------------------------------------------------------------------------------

def parse_delivery(text):
    """Header values and the three delivered blocks, from a DELIVERY.txt of exactly the build layout."""
    _require(text.endswith('\n') and '\r' not in text, 'DELIVERY_SHAPE')
    lines = text[:-1].split('\n')
    _require(len(lines) == 20, 'DELIVERY_SHAPE')
    header = {}
    for i, key in enumerate(HEADER):
        _require(lines[i].startswith(key + '='), 'DELIVERY_SHAPE')
        header[key] = lines[i][len(key) + 1:]
    _require(header['PACK_SCHEMA'] == '1', 'DELIVERY_SHAPE')
    _require([lines[8], lines[10], lines[13], lines[17], lines[19]] == list(MARKERS), 'DELIVERY_SHAPE')
    return header, [lines[9]], lines[11:13], lines[14:17]


def rebuild_pack(pack_dir):
    """The pack directory must equal a rebuild from its own prompt and header; returns the three blocks."""
    pack = Path(pack_dir)
    try:
        names = sorted(p.name for p in pack.iterdir())
        delivery = (pack / DELIVERY_NAME).read_bytes()
        text = delivery.decode('utf-8')
    except (OSError, UnicodeDecodeError):
        raise PackError('PACK_UNREADABLE')
    header, b1, b2, b3 = parse_delivery(text)
    task = header['PACK_TASK']
    _require(prompt_builder.batch_runner.TASK_RE.fullmatch(task) is not None, 'DELIVERY_SHAPE')
    prompt_path = pack / (task + '-prompt.txt')
    expected = assemble(str(prompt_path), header['PACK_ROLE'], header['PACK_DOWNLOAD_DIR'],
                        header['PACK_WORKSPACE'], header['PACK_STAMP'])
    _require(names == sorted(expected), 'PACK_FILE_SET_MISMATCH')
    for name, data in expected.items():
        try:
            _require((pack / name).read_bytes() == data, 'PACK_REBUILD_MISMATCH')
        except OSError:
            raise PackError('PACK_UNREADABLE')
    return b1, b2, b3                              # equal to the rebuild, so block 1 is the linted template


RANGE_RE = re.compile(r'(\d+)\s*至\s*(\d+)\s*分鐘')
BASIS_RE = re.compile(r'依據[：:]\s*\S')
ROLES = ('Executor', '審查官')


def fenced_blocks(lines):
    """(start index, content lines) of every fenced block, and the indices of all lines outside fences."""
    blocks, outside, i = [], [], 0
    while i < len(lines):
        if lines[i].lstrip().startswith('```'):
            j = i + 1
            while j < len(lines) and not lines[j].lstrip().startswith('```'):
                j += 1
            _require(j < len(lines), 'REPLY_FENCE_UNCLOSED')
            _require(lines[j].strip() == '```', 'REPLY_FENCE_UNCLOSED')
            blocks.append((i, lines[i + 1:j]))
            i = j + 1
            continue
        outside.append(i)
        i += 1
    return blocks, outside


def _time_line_ok(line):
    m = RANGE_RE.search(line)
    if not m or not BASIS_RE.search(line[m.end():]):
        return False
    a, b = int(m.group(1)), int(m.group(2))
    return 0 < a <= b


def _runs(lines, run):
    return [i for i in range(len(lines) - len(run) + 1) if lines[i:i + len(run)] == run]


def verify_reply_blocks(blocks3, reply_text, prestart=None):
    b1, b2, b3 = blocks3
    _require('\r' not in reply_text, 'REPLY_CR')
    _require('<!--' not in reply_text, 'REPLY_HIDDEN_CONTENT')
    lines = reply_text.split('\n')
    blocks, outside = fenced_blocks(lines)
    delivered = set(b1) | set(b2) | set(b3)
    positions = []
    if prestart is None:
        required = ((b1, 'REPLY_BLOCK1'), (b2, 'REPLY_BLOCK2'), (b3, 'REPLY_BLOCK3'))
    else:
        b1_hits = [start for start, content in blocks if content == b1]
        _require(not b1_hits, 'REPLY_BLOCK1_REDUNDANT_WITH_PRESTART')
        required = ((b2, 'REPLY_BLOCK2'), (b3, 'REPLY_BLOCK3'))
    for want, code in required:
        hits = [start for start, content in blocks if content == want]
        _require(len(hits) == 1, code + ('_MISSING' if not hits else '_DUPLICATED'))
        positions.append(hits[0])
    _require(positions == sorted(positions), 'REPLY_BLOCK_ORDER')
    b3_pos = positions[-1]
    run_start, run_end = len(lines), len(lines)                  # an empty range when there is no PRESTART.txt
    if prestart is not None:
        hits = _runs(lines, prestart)
        _require(len(hits) == 1, 'REPLY_PRESTART_' + ('MISSING' if not hits else 'DUPLICATED'))
        run_start, run_end = hits[0], hits[0] + len(prestart)
        _require(run_end <= b3_pos, 'REPLY_PRESTART_ORDER')
        for _, content in fenced_blocks(prestart)[0]:
            delivered |= set(content)
    for start, content in blocks:
        if start not in positions and not run_start <= start < run_end:
            _require(not (set(content) & delivered), 'REPLY_BLOCK_DUPLICATED')
    text_lines = [lines[i] for i in outside]
    for role, code in zip(ROLES, ('REPLY_TIME_EXECUTOR_MISSING', 'REPLY_TIME_AUDITOR_MISSING')):
        other = [r for r in ROLES if r != role][0]
        _require(any(role in l and other not in l and _time_line_ok(l) for l in text_lines), code)
    return True


def verify_reply(pack_dir, reply_text, ledger_dir=None):
    blocks3 = rebuild_pack(pack_dir)                 # the pack equals its rebuild, so PRESTART.txt is the template
    if ledger_dir is not None:
        header, *_ = parse_delivery((Path(pack_dir) / DELIVERY_NAME).read_bytes().decode('utf-8'))
        task = header['PACK_TASK']
        prompt_sha = hashlib.sha256((Path(pack_dir) / (task + '-prompt.txt')).read_bytes()).hexdigest().upper()
        verify_delivery_ledger(ledger_dir, task, prompt_sha)
    path = Path(pack_dir) / PRESTART_NAME
    prestart = path.read_bytes().decode('utf-8')[:-1].split('\n') if path.exists() else None
    return verify_reply_blocks(blocks3, reply_text, prestart)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Macro-side delivery package generator (B-119 G1 Q1).')
    sub = parser.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('build')
    b.add_argument('--prompt', required=True)
    b.add_argument('--role-code', required=True)
    b.add_argument('--download-dir', required=True)
    b.add_argument('--workspace', required=True)
    b.add_argument('--out-dir', required=True)
    b.add_argument('--ledger', default=None)
    b.add_argument('--no-ledger', action='store_true')
    v = sub.add_parser('verify-reply')
    v.add_argument('--pack-dir', required=True)
    v.add_argument('--reply', required=True)
    v.add_argument('--ledger', default=None)
    args = parser.parse_args(argv)
    try:
        if args.cmd == 'build':
            path, zip_name, zip_sha, prompt_sha = build(args.prompt, args.role_code, args.download_dir,
                                                        args.workspace, args.out_dir,
                                                        ledger_dir=args.ledger, allow_no_ledger=args.no_ledger)
            print('DELIVERY_PACK BUILT ' + str(path))
            print('PACK_PROMPT_SHA256=' + prompt_sha)
            print('PACK_ZIP=' + zip_name + ' sha256=' + zip_sha)
            exec_start = Path(path).parent / EXECUTOR_START_NAME
            print('PACK_EXECUTOR_START=' + EXECUTOR_START_NAME + ' sha256='
                  + hashlib.sha256(exec_start.read_bytes()).hexdigest().upper())
            pre = Path(path).parent / PRESTART_NAME
            if pre.exists():
                print('PACK_PRESTART=' + PRESTART_NAME + ' sha256=' + hashlib.sha256(pre.read_bytes()).hexdigest().upper())
        else:
            try:
                reply = Path(args.reply).read_bytes().decode('utf-8')
            except (OSError, UnicodeDecodeError):
                raise PackError('REPLY_UNREADABLE')
            verify_reply(args.pack_dir, reply, ledger_dir=args.ledger)
            print('DELIVERY_REPLY PASS')
    except (PackError, prompt_builder.BuildError) as e:
        print('DELIVERY_PACK FAIL ' + str(e))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

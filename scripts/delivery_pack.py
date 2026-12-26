#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
scripts/delivery_pack.py
Macro-side delivery package generator, safe Downloads stager, and delivery-reply verifier (G1 Q1, G3 R1-R2).

The Macro Auditor builds and checks a prompt with scripts/prompt_builder.py; this tool turns the finished prompt
into what the USER receives, stages the two deliverables safely to Downloads, renders two-layer replies, and verifies
delivered replies:

  python scripts/delivery_pack.py build --prompt <dir>/<TASK_ID>-prompt.txt --role-code <CODE>
                                        --download-dir <C:\...> --workspace <C:\...> --out-dir <new dir>
                                        (--ledger <dir> | --no-ledger)
  python scripts/delivery_pack.py stage --pack-dir <out dir> --download-dir <dir> [--ledger <dir>] [--json-out <file>]
  python scripts/delivery_pack.py render-reply --pack-dir <out dir> --meta-json <json> --out <md>
                                               (--stage-download-dir <dir> | --not-run-reason <reason>) [--ledger <dir>]
  python scripts/delivery_pack.py verify-reply --pack-dir <out dir> --reply <reply file> [--ledger <dir>] [--strict-structure]

Fails closed with "DELIVERY_PACK FAIL <CODE>" and exit 1; never prints prompt or reply content.
"""

import argparse
import datetime
import hashlib
import io
import json
import os
import re
import stat
import sys
import threading
import time
import uuid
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
LEDGER_UNLINK_RETRY_ATTEMPTS = 5
LEDGER_UNLINK_RETRY_DELAY_SEC = 0.05
BASE_RE = re.compile(r'^[0-9a-f]{40}$')
_WINDOWS_REPARSE_ATTR = 0x400
_BLOCK3_CMD_RE = re.compile(r'.*scripts/prompt_intake\.py --task-id (\S+) --source (\S+) --sha256 (\S+?)( --brief)?$')

MIN_FREE_MEM_MB = 1024
AUDITOR_WORK_DIR = r'C:\Users\HH.AI_260806\Desktop\HH.AI_審查官專用'
AUTO_CHECK_RE = re.compile(
    r'^2\. 自動核對：(?:(?P<st>FILES_READY|FILES_INCOMPLETE) (?P<got>\d+)/(?P<tot>\d+)｜SET=(?P<sid>[0-9A-F]{8})｜'
    r'(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})（台灣）.*|未執行（(?P<reason>[^）]+)）.*)$'
)
WANT_RE = re.compile(r"'([0-9A-F]{64})'=(\d+)")
REPLY_HEADER_RE = re.compile(
    r'\A產出時間：\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}（台灣，UTC\+8）\n'
    r'本輪基準：[^\n]*\S[^\n]*\n'
    r'\[建議推理級別：[低中高]\](?:\n|\Z)'
)
_LAYER_RE = re.compile(r'^# (第一|第二)層：', re.M)
_META_FIELD_RES = (
    re.compile(r'^\*\*執行狀態\*\*：\s*\S.*$', re.M),
    re.compile(r'^\*\*對象\*\*：\s*\S.*$', re.M),
    re.compile(r'^\*\*第二意見\*\*：\s*\S.*$', re.M),
    re.compile(r'^\*\*預估時間\*\*：.*$', re.M),
    re.compile(r'^本輪人工步驟：\s*\S.*$', re.M),
)
_BAD_FENCE_RE = re.compile(r'^\s*(PS [A-Za-z]:\\[^>]*>|\$ |>>> |\|.*\||產出時間：)')
_FR_BLOCK_RE = re.compile(r'^& \{ \$dl=')
_AUTO_COUNT_RE = re.compile(r'^\s*(?:\d+\.\s*)?自動核對：', re.M)
_NEXT_SEC_RE = re.compile(r'^## 使用者下一步\s*$', re.M)
_ITEM1_RE = re.compile(r'^(?P<line>1\. [^\n]+)', re.M)
_ITEM2_RE = re.compile(r'^(?P<line>2\. [^\n]+)', re.M)
_BAD_LINE_RE = re.compile(r'^\s|\s$|<!--|[\x00-\x1f]')
_BAD_PATH_RE = re.compile(r'^\\\\|(?:^|[\\/])\.\.(?:[\\/]|$)')
_ITEM1_OK = '1. 檔案已放在你的 Downloads'
_ITEM1_FAIL = '1. 檔案未能放進你的 Downloads'
_LEVEL_RE = re.compile(r'^(?:低|中|高)$')
_HDR_META_RE = re.compile(r'^本輪基準：.*Base=(?P<b>[0-9a-f]{8,40})')
_SEC_KEYS = frozenset({'heading', 'bullets'})
_ROLE_PAIR_CHECK = (('est_executor', '審查官'), ('est_auditor', 'Executor'))
_REPLY_STR_KEYS = ('header_line', 'exec_status', 'target_role', 'second_opinion',
                   'manual_step', 'est_executor', 'est_auditor')
_REPLY_META_KEYS = frozenset({
    'schema_version', 'base_oid', 'header_line', 'reasoning_level',
    'layer1_bullets', 'layer2_sections', 'exec_status', 'target_role',
    'second_opinion', 'manual_step', 'est_executor', 'est_auditor',
})
_BARE_ROOT_WS_RE = re.compile(r'^[A-Za-z]:\\Users\\HH\.AI_v2(?:_W2)?$', re.IGNORECASE)
_REPLY_WS_PATH_RE = re.compile(
    r'(?<![A-Za-z0-9_])[A-Za-z]:\\(?:[^\s`\'",;()（）「」]+\\)*HH\.AI_v2(?:_W2)?(?![A-Za-z0-9_])',
    re.IGNORECASE,
)
_PHANTOM_DELIV_NAMES = (PRESTART_NAME, EXECUTOR_START_NAME)
_CLI_SPEC = (
    ('build', (('--prompt', 'req'), ('--role-code', 'req'), ('--download-dir', 'req'),
               ('--workspace', 'req'), ('--out-dir', 'req'), ('--ledger', 'opt'), ('--no-ledger', 'flag'),
               ('--expected-workspace', 'opt'), ('--require-workspace-exists', 'flag'))),
    ('stage', (('--pack-dir', 'req'), ('--download-dir', 'req'), ('--ledger', 'opt'), ('--json-out', 'opt'))),
    ('render-reply', (('--pack-dir', 'req'), ('--meta-json', 'req'), ('--out', 'req'),
                      ('--stage-download-dir', 'opt'), ('--not-run-reason', 'opt'), ('--ledger', 'opt'),
                      ('--expected-workspace', 'opt'), ('--require-workspace-exists', 'flag'))),
    ('verify-reply', (('--pack-dir', 'req'), ('--reply', 'req'), ('--ledger', 'opt'), ('--strict-structure', 'flag'),
                      ('--expected-workspace', 'opt'))),
)


class PackError(Exception):
    """Fixed failure code; never carries file content."""


def _require(cond, code):
    if not cond:
        raise PackError(code)


def _taiwan_dt(now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    _require(getattr(now, 'tzinfo', None) is not None, 'CLOCK_NOT_AWARE')
    return now.astimezone(TAIWAN)


def taiwan_stamp(now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    _require(now.tzinfo is not None, 'CLOCK_NOT_AWARE')
    return now.astimezone(TAIWAN).strftime('%y%m%d-%H%M')


def _clean_line(val, code):
    _require(isinstance(val, str), code)
    _require(bool(val) and _BAD_LINE_RE.search(val) is None, code)
    return val


def _match_str(rx, val, code):
    _clean_line(val, code)
    _require(rx.fullmatch(val) is not None, code)
    return val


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


def prestart_ready_block(download_dir, prompt_name, zip_name, sha_upper, base_oid, workspace,
                         *, min_free_mem_mb=MIN_FREE_MEM_MB, auditor_dir=AUDITOR_WORK_DIR):
    """Single read-only PowerShell 5.1 prestart check merging prompt extract/SHA, IDE closed,
    read-only memory/auditor-python guard (F2/TD-173 C1), clean W2 and HEAD == Base (never git switch).
    """
    _require(SAFE_NAME_RE.fullmatch(prompt_name) and SAFE_NAME_RE.fullmatch(zip_name), 'NAME_UNSAFE')
    _require(SHA_UPPER_RE.fullmatch(sha_upper) is not None, 'SHA_INVALID')
    _require(isinstance(base_oid, str) and BASE_RE.fullmatch(base_oid) is not None, 'BASE_INVALID')
    _require(type(min_free_mem_mb) is int and min_free_mem_mb > 0, 'MIN_FREE_MEM_INVALID')
    dl = prompt_builder.windows_dir(download_dir, 'DOWNLOAD_DIR_INVALID')
    ws = prompt_builder.windows_dir(workspace, 'WORKSPACE_INVALID')
    aud = prompt_builder.windows_dir(auditor_dir, 'AUDITOR_DIR_INVALID')
    lit = prompt_builder.ps_literal
    mem_str = str(min_free_mem_mb)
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
        "$mb=[int]((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory/1024); "
        "'MACHINE_INFO free_mb=' + $mb; "
        "if ($mb -lt " + mem_str + ") { 'MACHINE_BUSY LOW_MEMORY free_mb=' + $mb + ' min_mb=' + " + mem_str + "; "
        "throw 'MACHINE_BUSY' }; "
        "$aud=" + lit(aud) + "; $ap=@(Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and "
        "(($_.ExecutablePath -like ($aud + '\\*')) -or ($_.CommandLine -like ('*' + $aud + '\\*'))) }); "
        "if ($ap.Count -ne 0) { 'MACHINE_BUSY AUDITOR_PYTHON pids=' + "
        "(($ap | ForEach-Object { $_.ProcessId }) -join ','); throw 'MACHINE_BUSY' }; "
        "$gd=@(Get-Process | Where-Object { $_.ProcessName -like 'GoogleDriveFS*' }); "
        "if ($gd.Count -ne 0) { $gd | ForEach-Object { 'SYNC_CLIENT_RUNNING ' + $_.ProcessName + ' ' + $_.Id }; throw 'SYNC_CLIENT_RUNNING' }; "
        "$ws=" + lit(ws) + "; $base=" + lit(base_oid) + "; "
        "$iniErr=@(); $ini=@(Get-ChildItem -LiteralPath $ws -Recurse -Force -Filter 'desktop.ini' -ErrorAction Continue -ErrorVariable iniErr | Select-Object -First 20); "
        "if ($iniErr.Count -ne 0) { 'W2_DESKTOP_INI_SCAN_FAILED count=' + $iniErr.Count; throw 'W2_DESKTOP_INI_SCAN_FAILED' }; "
        "if ($ini.Count -ne 0) { $ini | ForEach-Object { $_.FullName }; throw 'W2_DESKTOP_INI_FOUND' }; "
        + STATUS_CHECK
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
        '**執行前固定檢查（單一區塊）**：關閉 Antigravity IDE 並完全結束 Google 雲端硬碟桌面版（`GoogleDriveFS`）後，執行一次下方區塊（預期輸出 `PRESTART_READY`）；'
        '任何錯誤（含 `SYNC_CLIENT_RUNNING`、`W2_DESKTOP_INI_FOUND`、`W2_DESKTOP_INI_SCAN_FAILED`、`MACHINE_BUSY`、`W2_HEAD_MISMATCH expected=… actual=…`、`W2_NOT_CLEAN` 等）一律停止並回報，切勿自行切換分支或覆寫檔案。',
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
                            expected_download_dir, expected_workspace, *, expect_brief=False):
    """Generator-side self-check inside assemble() ensuring Block 3 binds task, lowercase sha256, source, workspace and brief pairing."""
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
    _require(bool(m.group(4)) == bool(expect_brief), 'STARTUP_BLOCK3_BINDING_MISMATCH')
    if expect_brief:
        brief_rel = '.git/' + expected_task_id + '-brief.txt'
        _require(
            l2.startswith('命令成功後，以 IDE 原生檢視工具從第一行讀到最後一行 ' + brief_rel),
            'STARTUP_BLOCK3_BINDING_MISMATCH',
        )
    else:
        _require(
            '.git/' + expected_task_id + '-prompt.txt' in l2
            and '.git/' + expected_task_id + '-brief.txt' not in l2,
            'STARTUP_BLOCK3_BINDING_MISMATCH',
        )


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


def _assemble_files(prompt_path, role_code, download_dir, workspace, stamp, *, check_task_format=True):
    """Every output file as bytes, from the prompt and the five parameters only."""
    _require(ROLE_RE.fullmatch(role_code or '') is not None, 'ROLE_CODE_INVALID')
    _require(isinstance(stamp, str) and STAMP_RE.fullmatch(stamp) is not None, 'STAMP_INVALID')
    try:
        datetime.datetime.strptime(stamp, '%y%m%d-%H%M')
    except ValueError:
        raise PackError('STAMP_INVALID')
    task, data = prompt_builder.prompt_task(prompt_path)
    if check_task_format:
        _require(prompt_builder.valid_delivery_task_id(task), 'TASK_ID_FORMAT_INVALID')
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
    try:
        _spec = prompt_builder.batch_runner.load_spec(prompt_builder.batch_runner.prompt_lines(data), task)
    except prompt_builder.batch_runner.Halt as h:
        raise PackError('ASSEMBLE_SPEC_' + str(h))
    expect_brief = (_spec.get('kind') == 'production' and _spec.get('prompt_brief') is True)
    block3 = startup[2:5]
    validate_block3_binding(block3, task, prompt_sha_lower, dl, ws, expect_brief=expect_brief)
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


def assemble(prompt_path, role_code, download_dir, workspace, stamp):
    """Every output file as bytes, from the prompt and the five parameters only."""
    return _assemble_files(prompt_path, role_code, download_dir, workspace, stamp, check_task_format=True)


# -- G3 D exclusive-create per-TASK_ID ledger (S1 + M3) and safe path guards ----------------------------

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


def _unlink_temp_with_retry(path, *, attempts=LEDGER_UNLINK_RETRY_ATTEMPTS, delay_sec=LEDGER_UNLINK_RETRY_DELAY_SEC):
    """Unlink staged temp file with bounded retry for Windows AV/indexer handle contention."""
    for attempt in range(attempts):
        try:
            Path(path).unlink()
            return True
        except FileNotFoundError:
            return True
        except PermissionError:
            if attempt + 1 < attempts:
                time.sleep(delay_sec)
        except OSError:
            break
    return False


def record_delivery_ledger(ledger_dir, task_id, prompt_sha_upper, out_dir=None, prompt_path=None):
    """Record <TASK_ID>.sha256 atomically via temp(xb)+fsync+os.link before writing any pack file (TD-175).

    Requires hard-link support on ledger_dir (NTFS/ext4; filesystems without link support fail closed with LEDGER_CORRUPT).
    Orphan .tmp files from mid-flight termination do not affect correctness because readers inspect only <TASK_ID>.sha256.
    """
    ldir = _validate_ledger_dir(ledger_dir, out_dir=out_dir, prompt_path=prompt_path)
    ldir.mkdir(parents=True, exist_ok=True)
    _require(not _has_reparse_or_symlink(ldir), 'LEDGER_UNSAFE_PATH')
    entry_path = ldir / (task_id + LEDGER_EXT)
    tmp_name = f'.{task_id}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp'
    tmp_path = ldir / tmp_name
    try:
        try:
            with open(tmp_path, 'xb') as f:
                f.write((prompt_sha_upper + '\n').encode('ascii'))
                f.flush()
                os.fsync(f.fileno())
        except OSError:
            raise PackError('LEDGER_CORRUPT') from None
        try:
            os.link(str(tmp_path), str(entry_path))
        except FileExistsError:
            existing = _read_ledger_entry(entry_path)
            _require(existing == prompt_sha_upper, 'TASK_ID_SHA_CONFLICT')
        except OSError:
            raise PackError('LEDGER_CORRUPT') from None
    finally:
        _unlink_temp_with_retry(tmp_path)
    return entry_path


def verify_delivery_ledger(ledger_dir, task_id, prompt_sha_upper):
    ldir = _validate_ledger_dir(ledger_dir)
    existing = _read_ledger_entry(ldir / (task_id + LEDGER_EXT), missing_code='LEDGER_TASK_MISSING')
    _require(existing == prompt_sha_upper, 'TASK_ID_SHA_CONFLICT')
    return True


def _write_new(path, data):
    with open(path, 'xb') as f:
        f.write(data)


def _probe_workspace_dir(ws):
    p = Path(ws)
    is_rep = _has_reparse_or_symlink(p)
    is_dir = p.is_dir()
    has_git = (p / '.git').exists()
    return is_dir, is_rep, has_git


def _win_ws_key(path):
    return str(path).rstrip('\\').lower()


def validate_workspace_policy(workspace, *, expected_workspace=None, require_exists=False, probe_fn=None):
    """TD-184: Reject bare user-root trap and enforce fixed canonical workspace + existence when requested."""
    ws = prompt_builder.windows_dir(workspace, 'WORKSPACE_INVALID')
    _require(_BARE_ROOT_WS_RE.fullmatch(ws) is None, 'WORKSPACE_CANONICAL_MISMATCH')
    if expected_workspace is not None:
        exp = prompt_builder.windows_dir(expected_workspace, 'WORKSPACE_EXPECTED_INVALID')
        _require(_win_ws_key(ws) == _win_ws_key(exp), 'WORKSPACE_CANONICAL_MISMATCH')
    if require_exists:
        is_dir, is_rep, has_git = (probe_fn or _probe_workspace_dir)(ws)
        _require(is_dir, 'WORKSPACE_NOT_FOUND')
        _require(not is_rep, 'WORKSPACE_REPARSE_FORBIDDEN')
        _require(has_git, 'WORKSPACE_NOT_GIT_REPO')
    return ws


def verify_reply_workspace_and_files(reply_text, expected_workspace, deliverable_names=()):
    """TD-184: Reject workspace path contradictions in reply text and phantom deliverable names in prose."""
    want = _win_ws_key(expected_workspace)
    for m in _REPLY_WS_PATH_RE.finditer(reply_text):
        _require(_win_ws_key(m.group(0)) == want, 'REPLY_WORKSPACE_CONTRADICTION')
    _, outside = fenced_blocks(reply_text.split('\n'))
    prose = '\n'.join(reply_text.split('\n')[i] for i in outside)
    for fname in _PHANTOM_DELIV_NAMES:
        if fname not in deliverable_names:
            _require(fname not in prose, 'REPLY_PHANTOM_DELIVERABLE')
    return True


def build(prompt_path, role_code, download_dir, workspace, out_dir, now=None,
          ledger_dir=None, allow_no_ledger=False, expected_workspace=None,
          require_workspace_exists=False, workspace_probe_fn=None):
    _require(not (ledger_dir is not None and allow_no_ledger), 'LEDGER_FLAGS_CONFLICT')
    _require(ledger_dir is not None or allow_no_ledger, 'LEDGER_REQUIRED')
    ws = validate_workspace_policy(
        workspace, expected_workspace=expected_workspace,
        require_exists=require_workspace_exists, probe_fn=workspace_probe_fn,
    )
    files = assemble(prompt_path, role_code, download_dir, ws, taiwan_stamp(now))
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


# -- G3 R2 TD-103: Downloads precheck, safe-create staging, verify & formatting --------------------------

def set_id(shas):
    """Short 8-hex set identifier pinned to files_ready.py v6."""
    items = [_match_str(SHA_UPPER_RE, s, 'SHA_INVALID') for s in shas]
    _require(bool(items), 'SHA_INVALID')
    return hashlib.sha256('\n'.join(sorted(items)).encode('ascii')).hexdigest()[:8].upper()


def _validate_items(items):
    _require(isinstance(items, (list, tuple)) and bool(items), 'STAGE_ITEM_INVALID')
    seen, out = set(), []
    for entry in items:
        _require(isinstance(entry, (list, tuple)), 'STAGE_ITEM_INVALID')
        try:
            name, sha, size = entry
        except (TypeError, ValueError):
            raise PackError('STAGE_ITEM_INVALID') from None
        _match_str(SAFE_NAME_RE, name, 'STAGE_ITEM_INVALID')
        _match_str(SHA_UPPER_RE, sha, 'STAGE_ITEM_INVALID')
        _require(type(size) is int and size > 0, 'STAGE_ITEM_INVALID')
        _require(name not in seen, 'STAGE_ITEM_INVALID')
        seen.add(name)
        out.append((name, sha, size))
    return out


def _validate_download_dir(download_dir, *, pack_dir=None):
    _clean_line(download_dir, 'DOWNLOAD_DIR_INVALID')
    p = Path(download_dir)
    _require(p.is_absolute() and _BAD_PATH_RE.search(download_dir) is None, 'DOWNLOAD_DIR_INVALID')
    bad_link = _has_reparse_or_symlink(p)
    _require(p.exists() or bad_link, 'DOWNLOAD_DIR_MISSING')
    _require(not bad_link, 'STAGE_DEST_UNSAFE')
    _require(p.is_dir(), 'DOWNLOAD_DIR_NOT_DIR')
    _require(not any(os.path.lexists(a / '.git') for a in (p, *p.parents)), 'STAGE_DEST_UNSAFE')
    _require(pack_dir is None or not _paths_overlap(p, pack_dir), 'STAGE_DEST_UNSAFE')
    return p


def _deliverable_items(pack_dir, *, ledger_dir=None):
    """Rebuild-verify pack_dir first and select only the 2 deliverables (<ZIP>, <TASK_ID>-prompt.txt)."""
    rebuild_pack(pack_dir)
    pack = Path(pack_dir)
    header, *_ = parse_delivery((pack / DELIVERY_NAME).read_bytes().decode('utf-8'))
    task = header['PACK_TASK']
    zip_name = f"HHAI_{header['PACK_ROLE']}_{task}_{header['PACK_STAMP']}.zip"
    out = []
    for name in (zip_name, task + '-prompt.txt'):
        data = (pack / name).read_bytes()
        _require(bool(data), 'STAGE_ITEM_INVALID')
        out.append((name, hashlib.sha256(data).hexdigest().upper(), len(data), data))
    _, prompt_item = out
    _, prompt_sha, _, _ = prompt_item
    if ledger_dir is not None:
        verify_delivery_ledger(ledger_dir, task, prompt_sha)
    return header, out


def precopy_plan(download_dir, items, *, pack_dir=None):
    """Read-only placement plan enforcing DOWNLOAD_DIR_* -> STAGE_DEST_UNSAFE -> STAGE_CONFLICT."""
    dl = _validate_download_dir(download_dir, pack_dir=pack_dir)
    inspected = []
    for name, sha_upper, size in _validate_items(items):
        dest = dl / name
        try:
            st = dest.lstat()
        except FileNotFoundError:
            inspected.append((name, 'COPY', sha_upper, size))
            continue
        except OSError:
            inspected.append((name, 'CONFLICT', sha_upper, size))
            continue
        _require(not (stat.S_ISLNK(st.st_mode) or _is_reparse_stat(st)), 'STAGE_DEST_UNSAFE')
        act = 'CONFLICT'
        if stat.S_ISREG(st.st_mode):
            try:
                if st.st_size == size and hashlib.sha256(dest.read_bytes()).hexdigest().upper() == sha_upper:
                    act = 'SKIP_SAME'
            except OSError:
                pass
        inspected.append((name, act, sha_upper, size))
    _require(all(act != 'CONFLICT' for _, act, _, _ in inspected), 'STAGE_CONFLICT')
    return inspected


def precopy_pack(pack_dir, download_dir, *, ledger_dir=None):
    """Full pack-validated read-only precopy entrypoint (enforces C3 pack_valid precedence)."""
    _, raw = _deliverable_items(pack_dir, ledger_dir=ledger_dir)
    return precopy_plan(download_dir, [(n, s, sz) for n, s, sz, _ in raw], pack_dir=pack_dir)


def _rollback_created(created):
    leftovers = []
    for p in reversed(created):
        try:
            p.unlink()
        except OSError:
            leftovers.append(p.name)
    _require(not leftovers, 'STAGE_PARTIAL ' + ','.join(sorted(leftovers)))


def stage_pack(pack_dir, download_dir, *, ledger_dir=None, now=None):
    """Place only the 2 deliverables into download_dir via exclusive create (xb), rollback created-only on failure."""
    header, raw = _deliverable_items(pack_dir, ledger_dir=ledger_dir)
    data_map = {n: d for n, _, _, d in raw}
    plan = precopy_plan(download_dir, [(n, s, sz) for n, s, sz, _ in raw], pack_dir=pack_dir)
    dl, created = Path(download_dir), []
    try:
        for name, action, _, _ in plan:
            if action != 'COPY':
                continue
            dest = dl / name
            try:
                with open(dest, 'xb') as f:
                    created.append(dest)
                    f.write(data_map[name])
            except OSError as exc:
                raise PackError('STAGE_CONFLICT' if isinstance(exc, FileExistsError) else 'STAGE_WRITE_FAILED') from None
        verified = verify_staged_dir(download_dir, [(n, s, sz) for n, _, s, sz in plan])
    except Exception:
        _rollback_created(created)
        raise
    return {
        'task_id': header['PACK_TASK'],
        'download_dir': str(dl),
        'stamp': _taiwan_dt(now).strftime('%Y-%m-%d %H:%M:%S'),
        'set_id': verified['set_id'],
        'status': 'FILES_READY',
        'actions': {n: a for n, a, _, _ in plan},
        'items': verified['items'],
    }


def verify_staged_dir(download_dir, expected_items):
    """Size-filtered SHA-256 verification of expected regular files inside download_dir."""
    dl = _validate_download_dir(download_dir)
    expected = _validate_items(expected_items)
    want_sizes = {sz for _, _, sz in expected}
    by_name = {}
    for entry in sorted(dl.iterdir()):
        try:
            st = entry.lstat()
            if stat.S_ISREG(st.st_mode) and not _is_reparse_stat(st) and st.st_size in want_sizes:
                by_name[entry.name] = (hashlib.sha256(entry.read_bytes()).hexdigest().upper(), st.st_size)
        except OSError:
            continue
    for name, sha_upper, size in expected:
        _require(by_name.get(name) == (sha_upper, size), 'STAGE_VERIFY_FAILED')
    return {
        'status': 'FILES_READY',
        'matched': len(expected),
        'total': len(expected),
        'set_id': set_id([s for _, s, _ in expected]),
        'items': [{'name': n, 'sha256': s, 'bytes': sz} for n, s, sz in expected],
    }


def format_files_ready_section(download_dir, items, *, status='FILES_READY', not_run_reason=None, now=None):
    """Deterministic SHA table, single-line FILES_READY PowerShell block, and fixed next-steps items 1-2."""
    clean_items = _validate_items(items)
    _require(status in ('FILES_READY', 'NOT_RUN'), 'STAGE_STATUS_INVALID')
    _clean_line(download_dir, 'DOWNLOAD_DIR_INVALID')
    ts_str = _taiwan_dt(now).strftime('%Y-%m-%d %H:%M:%S')
    if status == 'NOT_RUN':
        reason = _clean_line(not_run_reason, 'STAGE_REASON_INVALID')
        _require('）' not in reason, 'STAGE_REASON_INVALID')
    else:
        _require(not_run_reason is None, 'STAGE_REASON_INVALID')
    sid = set_id([s for _, s, _ in clean_items])
    n = len(clean_items)
    table_lines = ['| 檔案 | SHA-256 | 位元組 |', '|---|---|---|'] + [
        f'| {name} | {sha} | {size} |' for name, sha, size in clean_items
    ]
    want_expr = '; '.join(f"'{sha}'={size}" for _, sha, size in clean_items)
    ps_line = (
        "& { $dl=" + prompt_builder.ps_literal(download_dir) + "; $want=[ordered]@{ " + want_expr + " }; "
        "$sizes=@{}; foreach ($k in $want.Keys) { $sizes[[long]$want[$k]]=$true }; $have=@{}; "
        "Get-ChildItem -LiteralPath $dl -File | Where-Object { $sizes.ContainsKey([long]$_.Length) } | ForEach-Object { "
        "$h=(Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash; "
        "if ($want.Contains($h) -and -not $have.ContainsKey($h)) { $have[$h]=$_.Name } }; $ok=$true; "
        "foreach ($k in $want.Keys) { if ($have.ContainsKey($k)) { 'OK ' + $k.Substring(0,12) + ' ' + $have[$k] } "
        "else { 'MISSING ' + $k.Substring(0,12); $ok=$false } }; if ($ok) { 'FILES_READY' } else { 'FILES_INCOMPLETE' } }"
    )
    if status == 'FILES_READY':
        names = '、'.join(name for name, _, _ in clean_items)
        step1 = f'{_ITEM1_OK}（{n} 個）：{names}；不用下載。'
        step2 = f'2. 自動核對：FILES_READY {n}/{n}｜SET={sid}｜{ts_str}（台灣）已在你的 Downloads 逐檔比對 SHA-256 與位元組數；不用執行 FILES_READY 區塊。'
    else:
        step1 = f'{_ITEM1_FAIL}（{reason}）：請下載本輪交付檔。'
        step2 = f'2. 自動核對：未執行（{reason}）；請執行上方 FILES_READY 區塊，應印出 FILES_READY。'
    return {'set_id': sid, 'table_lines': table_lines, 'ps_line': ps_line, 'step1_line': step1, 'step2_line': step2}


def format_forward_files(download_dir, verified_items):
    """Fixed forwarded-file header and sha-bound list matching files_ready.py v6."""
    _clean_line(download_dir, 'DOWNLOAD_DIR_INVALID')
    _require(bool(verified_items), 'FORWARD_ITEMS_EMPTY')
    return [f'【檔案：已放在 {download_dir}，請直接讀取並逐檔核對 SHA-256；讀不到或不符即停止並回報】'] + [
        f'- {name}｜{sha}｜{size}' for name, sha, size in _validate_items(verified_items)
    ]


# -- verify-reply and G3 R2 TD-036 two-layer reply composer/structure verifier ----------------------------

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
    expected = _assemble_files(str(prompt_path), header['PACK_ROLE'], header['PACK_DOWNLOAD_DIR'],
                               header['PACK_WORKSPACE'], header['PACK_STAMP'], check_task_format=False)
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


def _clean_list(vals, code):
    _require(isinstance(vals, list) and bool(vals), code)
    for x in vals:
        _clean_line(x, code)


def validate_reply_meta(meta):
    """Strict allowlist check of JSON metadata used by compose_delivery_reply."""
    _require(isinstance(meta, dict) and set(meta) == _REPLY_META_KEYS, 'REPLY_META_INVALID')
    _require(type(meta['schema_version']) is int and meta['schema_version'] == 1, 'REPLY_META_INVALID')
    base = _match_str(BASE_RE, meta['base_oid'], 'REPLY_META_INVALID')
    _match_str(_LEVEL_RE, meta['reasoning_level'], 'REPLY_META_INVALID')
    for key in _REPLY_STR_KEYS:
        _clean_line(meta[key], 'REPLY_META_INVALID')
    m = _HDR_META_RE.match(meta['header_line'])
    _require(m is not None and base.startswith(m.group('b')), 'REPLY_META_INVALID')
    _clean_list(meta['layer1_bullets'], 'REPLY_META_INVALID')
    secs = meta['layer2_sections']
    _require(isinstance(secs, list) and bool(secs), 'REPLY_META_INVALID')
    for sec in secs:
        _require(isinstance(sec, dict) and set(sec) == _SEC_KEYS, 'REPLY_META_INVALID')
        _clean_line(sec['heading'], 'REPLY_META_INVALID')
        _clean_list(sec['bullets'], 'REPLY_META_INVALID')
    for key, other in _ROLE_PAIR_CHECK:
        _require(_time_line_ok(meta[key]) and other not in meta[key], 'REPLY_META_INVALID')
    return meta


def verify_reply_structure(reply_text):
    """Enforce C5/TD-036 two-layer reply layout, fixed 5 fields, next-steps items 1-2, and SET= binding."""
    _require('\r' not in reply_text, 'REPLY_CR')
    _require('<!--' not in reply_text, 'REPLY_HIDDEN_CONTENT')
    _require(REPLY_HEADER_RE.match(reply_text) is not None, 'REPLY_STRUCTURE_HEADER')
    lines = reply_text.split('\n')
    blocks, outside = fenced_blocks(lines)
    out_text = '\n'.join(lines[i] for i in outside)
    _require(_LAYER_RE.findall(out_text) == ['第一', '第二'], 'REPLY_STRUCTURE_LAYER_ORDER')
    _require(all(rx.search(out_text) is not None for rx in _META_FIELD_RES), 'REPLY_STRUCTURE_META_MISSING')
    _require(len(_AUTO_COUNT_RE.findall(reply_text)) == 1, 'REPLY_STRUCTURE_AUTO_COUNT')
    fr_blocks = []
    for _, content in blocks:
        non_empty = [l for l in content if l.strip()]
        _require(not any(_BAD_FENCE_RE.match(l) for l in non_empty), 'REPLY_STRUCTURE_FENCE_CONTENT')
        if any(_FR_BLOCK_RE.match(l.lstrip()) for l in non_empty):
            _require(len(non_empty) == 1, 'REPLY_STRUCTURE_FENCE_CONTENT')
            fr_blocks.append(non_empty.pop())
    _require(len(fr_blocks) <= 1, 'REPLY_STRUCTURE_MULTI_FILES_READY')
    fr_shas = [h for h, _ in WANT_RE.findall(fr_blocks.pop())] if fr_blocks else []
    parts = _NEXT_SEC_RE.split(out_text)
    tail = parts.pop()
    _require(bool(parts), 'REPLY_STRUCTURE_NEXT_STEPS')
    m1, m2 = _ITEM1_RE.search(tail), _ITEM2_RE.search(tail)
    it1 = m1.group('line') if m1 else ''
    _require(it1.startswith((_ITEM1_OK, _ITEM1_FAIL)), 'REPLY_STRUCTURE_NEXT_STEPS')
    m = AUTO_CHECK_RE.fullmatch(m2.group('line')) if m2 else None
    _require(m is not None, 'REPLY_STRUCTURE_AUTO_FORMAT')
    g = m.groupdict()
    if g['st']:
        n = len(fr_shas)
        want_it1 = _ITEM1_OK if g['st'] == 'FILES_READY' else _ITEM1_FAIL
        _require(bool(fr_shas) and int(g['tot']) == n and g['sid'] == set_id(fr_shas),
                 'REPLY_STRUCTURE_SET_MISMATCH')
        _require((g['st'] == 'FILES_READY') == (int(g['got']) == n) and it1.startswith(want_it1),
                 'REPLY_STRUCTURE_NEXT_STEPS')
    else:
        _require(it1.startswith(_ITEM1_FAIL), 'REPLY_STRUCTURE_NEXT_STEPS')
    return True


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


def verify_reply(pack_dir, reply_text, ledger_dir=None, strict_structure=False, expected_workspace=None):
    blocks3 = rebuild_pack(pack_dir)                 # the pack equals its rebuild, so PRESTART.txt is the template
    header, *_ = parse_delivery((Path(pack_dir) / DELIVERY_NAME).read_bytes().decode('utf-8'))
    if expected_workspace is not None:
        validate_workspace_policy(header['PACK_WORKSPACE'], expected_workspace=expected_workspace)
    if ledger_dir is not None:
        task = header['PACK_TASK']
        prompt_sha = hashlib.sha256((Path(pack_dir) / (task + '-prompt.txt')).read_bytes()).hexdigest().upper()
        verify_delivery_ledger(ledger_dir, task, prompt_sha)
    path = Path(pack_dir) / PRESTART_NAME
    prestart = path.read_bytes().decode('utf-8')[:-1].split('\n') if path.exists() else None
    verify_reply_blocks(blocks3, reply_text, prestart)
    if strict_structure:
        verify_reply_structure(reply_text)
        verify_reply_workspace_and_files(reply_text, header['PACK_WORKSPACE'])
    return True


def compose_delivery_reply(pack_dir, meta, *, staged_result=None, not_run_reason=None, ledger_dir=None, now=None,
                           expected_workspace=None, require_workspace_exists=False, workspace_probe_fn=None):
    """Deterministically compose and self-verify a strict two-layer delivery reply."""
    _require((staged_result is None) != (not_run_reason is None), 'STAGE_MODE_CONFLICT')
    validate_reply_meta(meta)
    pack = Path(pack_dir)
    header, raw = _deliverable_items(pack_dir, ledger_dir=ledger_dir)
    if expected_workspace is not None or require_workspace_exists:
        validate_workspace_policy(
            header['PACK_WORKSPACE'], expected_workspace=expected_workspace,
            require_exists=require_workspace_exists, probe_fn=workspace_probe_fn,
        )
    items = [(n, s, sz) for n, s, sz, _ in raw]
    _, spec_base = prestart_spec(str(pack / (header['PACK_TASK'] + '-prompt.txt')))
    _require(spec_base == meta['base_oid'], 'REPLY_META_BASE_MISMATCH')
    _, b1, b2, b3 = parse_delivery((pack / DELIVERY_NAME).read_bytes().decode('utf-8'))
    pre_path = pack / PRESTART_NAME
    prestart = pre_path.read_bytes().decode('utf-8')[:-1].split('\n') if pre_path.exists() else None
    dt = _taiwan_dt(now)
    st_kw = {'status': 'NOT_RUN', 'not_run_reason': not_run_reason}
    if staged_result is not None:
        _require(isinstance(staged_result, dict) and staged_result.get('status') == 'FILES_READY',
                 'STAGE_VERIFY_FAILED')
        got_items = [(x['name'], x['sha256'], x['bytes']) for x in staged_result.get('items', [])]
        _require(got_items == items and staged_result.get('set_id') == set_id([s for _, s, _ in items]),
                 'STAGE_VERIFY_FAILED')
        st_kw = {'status': 'FILES_READY'}
    fr = format_files_ready_section(header['PACK_DOWNLOAD_DIR'], items, now=dt, **st_kw)
    out = [
        '產出時間：' + dt.strftime('%Y-%m-%d %H:%M:%S') + '（台灣，UTC+8）',
        meta['header_line'], f"[建議推理級別：{meta['reasoning_level']}]", '',
        '# 第一層：白話結論與你需要做的事', '',
    ] + [f'- {x}' for x in meta['layer1_bullets']] + ['', '# 第二層：依據與細節', '']
    for sec in meta['layer2_sections']:
        out += [f"## {sec['heading']}", ''] + [f'- {x}' for x in sec['bullets']] + ['']
    out += ['## 交付檔與核對指令', ''] + fr['table_lines'] + [
        '', 'FILES_READY 核對（整塊一鍵複製，貼到 Windows PowerShell 執行）：', '',
        '```powershell', fr['ps_line'], '```', '',
    ]
    out += (['### 區塊一：提示詞解壓與 SHA-256 核對', '', '```powershell'] + b1 + ['```', '']
            if prestart is None else prestart + [''])
    out += [
        '### 區塊二：預期 SHA-256 參照', '', '```text', *b2, '```', '',
        '### 區塊三：Executor 啟動指令', '', '```text', *b3, '```', '',
        f"**執行狀態**：{meta['exec_status']}", f"**對象**：{meta['target_role']}",
        f"**第二意見**：{meta['second_opinion']}", '**預估時間**：',
        f"- Executor：{meta['est_executor']}", f"- 審查官：{meta['est_auditor']}", '',
        '## 使用者下一步', '', fr['step1_line'], fr['step2_line'], '', f"本輪人工步驟：{meta['manual_step']}",
    ]
    text = '\n'.join(out) + '\n'
    verify_reply(pack_dir, text, ledger_dir=ledger_dir, strict_structure=True)
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(description='Macro-side delivery package generator (B-119 G1 Q1, G3 R1-R2).')
    sub = parser.add_subparsers(dest='cmd', required=True)
    for cname, cargs in _CLI_SPEC:
        p = sub.add_parser(cname)
        for flag, mode in cargs:
            kw = {'action': 'store_true'} if mode == 'flag' else {'required': True} if mode == 'req' else {'default': None}
            p.add_argument(flag, **kw)
    args = parser.parse_args(argv)
    try:
        if args.cmd == 'build':
            path, zip_name, zip_sha, prompt_sha = build(args.prompt, args.role_code, args.download_dir,
                                                        args.workspace, args.out_dir,
                                                        ledger_dir=args.ledger, allow_no_ledger=args.no_ledger,
                                                        expected_workspace=args.expected_workspace,
                                                        require_workspace_exists=args.require_workspace_exists)
            print('DELIVERY_PACK BUILT ' + str(path))
            print('PACK_PROMPT_SHA256=' + prompt_sha)
            print('PACK_ZIP=' + zip_name + ' sha256=' + zip_sha)
            exec_start = Path(path).parent / EXECUTOR_START_NAME
            print('PACK_EXECUTOR_START=' + EXECUTOR_START_NAME + ' sha256='
                  + hashlib.sha256(exec_start.read_bytes()).hexdigest().upper())
            pre = Path(path).parent / PRESTART_NAME
            if pre.exists():
                print('PACK_PRESTART=' + PRESTART_NAME + ' sha256=' + hashlib.sha256(pre.read_bytes()).hexdigest().upper())
        elif args.cmd == 'stage':
            _require(args.json_out is None or not Path(args.json_out).exists(), 'OUTPUT_EXISTS')
            res = stage_pack(args.pack_dir, args.download_dir, ledger_dir=args.ledger)
            if args.json_out is not None:
                _write_new(args.json_out, (json.dumps(res, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
            print(f"DELIVERY_PACK STAGED set={res['set_id']} files={len(res['items'])}")
        elif args.cmd == 'render-reply':
            out_path = Path(args.out)
            _require(not out_path.exists(), 'OUTPUT_EXISTS')
            _require((args.stage_download_dir is not None) != (args.not_run_reason is not None), 'STAGE_MODE_CONFLICT')
            try:
                meta = json.loads(Path(args.meta_json).read_bytes().decode('utf-8'))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                raise PackError('REPLY_META_INVALID')
            staged = stage_pack(args.pack_dir, args.stage_download_dir, ledger_dir=args.ledger) if args.stage_download_dir else None
            text = compose_delivery_reply(args.pack_dir, meta, staged_result=staged,
                                          not_run_reason=args.not_run_reason, ledger_dir=args.ledger,
                                          expected_workspace=args.expected_workspace,
                                          require_workspace_exists=args.require_workspace_exists)
            _write_new(out_path, text.encode('utf-8'))
            print(f'DELIVERY_REPLY RENDERED {out_path} set={set_id([h for h, _ in WANT_RE.findall(text)])}')
        else:
            try:
                reply = Path(args.reply).read_bytes().decode('utf-8')
            except (OSError, UnicodeDecodeError):
                raise PackError('REPLY_UNREADABLE')
            verify_reply(args.pack_dir, reply, ledger_dir=args.ledger, strict_structure=args.strict_structure,
                         expected_workspace=args.expected_workspace)
            print('DELIVERY_REPLY PASS')
    except (PackError, prompt_builder.BuildError) as e:
        print('DELIVERY_PACK FAIL ' + str(e))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/prompt_builder.py
Macro-side prompt builder for canonical runner batches (B-115).

The Macro Auditor writes a batch definition (JSON) plus the final author files and prose; this tool
turns them into the delivered prompt deterministically, so specs, unique-anchor ops, hashes and the
start-up text are never hand-written. It produces what scripts/batch_runner.py consumes and never
executes a batch itself.

Usage:
  python scripts/prompt_builder.py build   --repo <repo> --definition <def.json> --out-dir <dir>
  python scripts/prompt_builder.py check   --repo <repo> --prompt <dir>/<TASK_ID>-prompt.txt
  python scripts/prompt_builder.py startup --prompt <file> --download-dir <dir> --workspace <dir>

Definition (all paths relative to the definition file):
  task_id, kind ("production" | "promotion" | "readonly"), base_oid, (prose_head and prose_tail for production/promotion),
  substitutions {TOKEN: file}           optional; each TOKEN must occur in the prose exactly once
  production: branch, commit_message, one_liner (string, required: this batch's one plain sentence of what it solves,
    8 to 60 characters, no full stop, no TASK_ID, SHA or file path; taskboard_archive.one_liner_sentence_problem),
    e24 (bool), runner_update (bool, optional), focused (object|null),
    start (optional) {mode: "adopt", start_branch, adopt_hashes {repo_path: sha256}} resumes from the verified
                                         worktree of a stopped batch; omitted means a clean start
    code_files {repo_path: file}        full final text; ops are derived against the Base blob. Not allowed for
                                         the four state files (STATE_FILES): those change only through text_ops,
                                         the declared change ledger (B-115 C2, USER 2026-10-25 D-C2-1)
    new_files {repo_path: {file, block}} file content carried in a prompt block
    text_ops [{path, type, ...}]         type replace {old,new} | replace_line {prefix,new} |
                                         insert_after_line {prefix,text}; prefixes must match one line
    e24_evidence (file, when e24), verify_only [paths], historical [paths or prefixes ending in '/']
  promotion: candidate_oid, candidate_branch
  Placeholders {TASK_ID} {BASE_OID} {BASE7} {BRANCH} {ALLOWED} {ONE_LINER} ({ONE_LINER} is production only and expands
  to "一句話：<one_liner>。") are expanded in prose and text_ops (never in
  code_files or new_files, which are carried verbatim).
  {MUST_READ} must occur exactly once in the prose, inside its single formal must-read section: it becomes the
  numbered list of the prompt file followed by the runner-derived must-read closure (batch_runner.must_read_lines
  over batch_runner.derive_must_read), which is also carried as the MUST_READ_JSON block. That section may hold
  no other numbered line; the prose never lists rule files by hand (batch_runner.check_must_read enforces both).

Guarantees (fail closed with "PROMPT_BUILDER FAIL <CODE>" and exit 1):
- Ops are applied with the runner's own algorithm (batch_runner.apply_ops) and the result must equal the
  declared final text of every code file; author hashes are LF SHA-256 of that result.
- The assembled prompt is parsed with batch_runner.load_spec (the runner's validator), every machine block
  occurs exactly once, no carriage return, no placeholder or substitution token is left.
- The one-liner is written by the tool, never by hand: when a production batch authors the board or EXEC-LOG, this
  batch's board record (if it is the newest one) and EXEC-LOG row must start with the expanded {ONE_LINER}
  (ONE_LINER_BOARD_RECORD, ONE_LINER_EXEC_LOG_ROW); a missing or invalid one_liner is ONE_LINER_INVALID.
- Every E24 hit outside the allowed scope needs an explicit VERIFY_ONLY or HISTORICAL disposition.
- The same inputs always produce the same bytes.
- The must-read list and MUST_READ_JSON come from batch_runner.derive_must_read at the binding commit and are
  re-checked with batch_runner.check_must_read on the assembled prompt (build) and on the delivered bytes (check).
- After assembly the runner's own build_authors reconstructs every author file from the prompt; the result must
  equal the authored texts and hashes (RUNNER_REBUILD_MISMATCH otherwise).
- Every path is a safe repository-relative POSIX path (no drive letter, colon, backslash, absolute, '.', '..',
  empty segment, .git or generated path) and belongs to exactly one source category (code_files, new_files or
  text_ops); this is checked before anything is written, and outputs must stay inside --out-dir.
- startup accepts only drive-absolute Windows directories made of letters, digits, '.', '_', '-' and backslash so every path is a
  single literal token; the hash command uses -LiteralPath with a PowerShell single-quoted literal.
- check creates its copy exclusively, keeps it open while the tools run and removes it only if it is still the
  same file with the same bytes; an existing identical copy is used and never removed.
"""

import argparse
import difflib
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import batch_runner  # noqa: E402 - the runner's own parser and op algorithm are the reference
    import audit_packet  # noqa: E402 - share the exact sibling classification contract
    import check16_preflight  # noqa: E402 - reuse CHECK 16 on a disposable prospective commit
    import taskboard_archive  # noqa: E402 - the one-liner rules are shared with CHECK 29 and CHECK 26
    import validate_prompt_manifest  # noqa: E402 - single source for E1-E27 selfcheck items and cross-check
finally:
    sys.path.pop(0)

PLACEHOLDERS = ('{TASK_ID}', '{BASE_OID}', '{BASE7}', '{BRANCH}', '{ALLOWED}', '{ONE_LINER}')
# State files take only declared text_ops (STATE_FILE_REQUIRES_TEXT_OPS); the ops in BATCH_SPEC_JSON are then the
# change ledger that scripts/candidate_check.py replays from Base against the candidate commit.
STATE_FILES = ('docs/AUDIT-LOG.md', 'docs/EXEC-LOG.md', 'docs/TASKBOARD.md', 'docs/refactor-backlog.md')
RESERVED_BLOCKS = ('BATCH_SPEC_JSON', 'PLAN_JSON', 'ALLOWED_SCOPE_JSON', 'E24_EVIDENCE_JSON', 'MUST_READ_JSON', 'AUDITOR_SELFCHECK_JSON')
MUST_READ_TOKEN = '{MUST_READ}'
CHECK_TIMEOUT = 300


class BuildError(Exception):
    """Fixed failure code; never carries file content."""


def _require(cond, code):
    if not cond:
        raise BuildError(code)


PROD_TASK_ID_RE = re.compile(r'^[A-Z0-9][A-Z0-9_-]*-R[1-9][0-9]*-[0-9]{6}$')
PROM_TASK_ID_RE = re.compile(r'^PROMOTE-[A-Z0-9][A-Z0-9_-]*-R[1-9][0-9]*-[0-9]{6}$')


def valid_delivery_task_id(task_id):
    if not isinstance(task_id, str):
        return False
    rx = PROM_TASK_ID_RE if task_id.startswith('PROMOTE-') else PROD_TASK_ID_RE
    return rx.fullmatch(task_id) is not None


def validate_task_id(task_id, kind):
    if kind == 'production':
        _require(isinstance(task_id, str) and PROD_TASK_ID_RE.fullmatch(task_id) is not None, 'TASK_ID_FORMAT_INVALID')
    elif kind == 'promotion':
        _require(isinstance(task_id, str) and PROM_TASK_ID_RE.fullmatch(task_id) is not None, 'TASK_ID_FORMAT_INVALID')
    elif kind == 'readonly':
        _require(isinstance(task_id, str) and batch_runner.TASK_RE.fullmatch(task_id) is not None, 'TASK_ID_FORMAT_INVALID')
    else:
        raise BuildError('KIND_INVALID')


def check_task_id_unused_in_base(repo, base, task):
    try:
        sh = subprocess.run(['git', '-C', str(repo), 'rev-parse', '--is-shallow-repository'],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        raise BuildError('BASE_HISTORY_UNREADABLE') from None
    _require(sh.returncode == 0, 'BASE_HISTORY_UNREADABLE')
    _require(sh.stdout.decode('utf-8', errors='replace').strip() == 'false', 'BASE_HISTORY_SHALLOW')
    try:
        lg = subprocess.run(['git', '-C', str(repo), 'log', '--format=%s', base],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        raise BuildError('BASE_HISTORY_UNREADABLE') from None
    _require(lg.returncode == 0, 'BASE_HISTORY_UNREADABLE')
    target = task.upper()
    for line in lg.stdout.decode('utf-8', errors='replace').splitlines():
        if ':' in line and line.split(':', 1)[0].strip().upper() == target:
            raise BuildError('TASK_ID_ALREADY_USED')


def require_classifiable_branch(branch):
    """Reject batch branches that audit_packet cannot classify for sibling detection.

    Run this at build, check and startup, before any output or temporary check copy.
    It deliberately shares the canonical classifier instead of duplicating a date regex.
    """
    _require(isinstance(branch, str) and batch_runner.BRANCH_RE.fullmatch(branch) is not None
             and audit_packet.branch_classified(branch) is True, 'BRANCH_UNCLASSIFIABLE')


SELFCHECK_HASH_RE = validate_prompt_manifest.SELFCHECK_HASH_RE
SELFCHECK_ITEMS = validate_prompt_manifest.SELFCHECK_ITEMS
SELFCHECK_TITLES = validate_prompt_manifest.SELFCHECK_TITLES


def validate_auditor_selfcheck(value, base_oid=None):
    try:
        validate_prompt_manifest.validate_selfcheck_dict(value, base_oid)
    except ValueError as exc:
        raise BuildError(str(exc)) from None


def check_auditor_selfcheck(repo, spec, lines, prompt_text=None):
    has_block = '<<<BEGIN AUDITOR_SELFCHECK_JSON>>>' in lines
    if (has_block
            or batch_runner.base_supports_native_preview(repo, spec['base_oid'])
            or 'scripts/native_preview.py' in spec['authors']):
        validate_auditor_selfcheck(batch_runner.block_json(lines, 'AUDITOR_SELFCHECK_JSON'),
                                   spec['base_oid'])
        if prompt_text is not None:
            res = validate_prompt_manifest.cross_check_auditor_selfcheck(prompt_text, repo_root=repo)
            _require(res.get('ok'), res.get('error_code') or 'SELFCHECK_CROSSCHECK_FAIL')


# What an Executor is ever told to run: the single command that does the whole batch, and the read-only check that
# says where a stopped batch stands. Single steps are never offered (G5-b2).
RUN_COMMAND_STEPS = ['run', 'resume-check']


def production_runner_commands(task, steps, preview):
    python = r'uv run --offline --no-sync --no-python-downloads --python .venv\Scripts\python.exe python '
    bytecode_flag = '-B ' if preview else ''
    return [f'{python}{bytecode_flag}scripts/batch_runner.py --task-id {task} {step}' for step in steps]


def run_protocol_text(kind, runner_update=False, preview=False):
    """The fixed operating text under the command list of a production or promotion prompt (one source for both)."""
    lines = ['啟動第一個命令之前，若 IDE 顯示額度或權限不足以完成一次命令與回覆，不要啟動，直接回報（此時尚未修改任何檔案）；啟動後不得為省額度而中途停止或另行補救，一律依下表處理。',
             '第一個命令 run 依序完成本批所有剩餘步驟（含最後的 timing 與回覆），每個步驟只會執行一次；不得自行拆開、'
             '重跑或單獨執行任何步驟或 timing。第二個命令 resume-check 只讀、不改任何檔案，僅限下列第 5 項使用。']
    if preview:
        lines.append('run 開始時會印出 `RUN_IDLE_CHECK seconds=210`，等約 210 秒確認工作區沒有檔案變動（取代原人工閒置檢查），'
                     '期間不要操作 IDE；`GIT_IDLE_OK` 才會繼續，`GIT_IDLE_CHANGED` 或 `GIT_IDLE_CHECK_FAILED` 表示已停止，依第 3 項處理。')
    lines.append('只看命令印出的固定行，不看 exit code（`RUN_REFUSED` 與 `S1 USAGE` 的 exit code 都可能是 2）；規則檔中「確認 exit code 0'
                 '才算完成」的一般要求由 run 在每個步驟內部執行，對 run 本身以本表為準：')
    lines.append('1. 印出 `RUN_END STATE=COMPLETE`：已結束，照第六節回覆。' if kind == 'production' else
                 '1. 印出 `RUN_END STATE=COMPLETE`：已結束，照第五節回覆。')
    reply = '第六節' if kind == 'production' else '第五節'
    if runner_update:
        lines.append('2. 印出 `RUN_STOPPED CODE=RUNNER_UPDATED NEXT=…`：本批已更新 runner，這是正常停點（exit code 為 5，不是失敗）；'
                     '看到這一行，就在同一輪直接執行第一個命令一次，不要先回覆或等待確認（這種情形只准一次），然後依本表重新判斷。'
                     '（USER 提醒：若 Executor 只回覆文字而未啟動第二次 run，請回覆「請立即再次執行第一個命令」。）')
    else:
        lines.append('2. 本批不更新 runner，不會出現 `RUNNER_UPDATED`；若出現，依第 3 項處理。')
    lines.append('3. 印出其他任何 `RUN_STOPPED`、`RUN_REFUSED`、`RUN_INTERRUPTED` 或 `S1` 行：立即停止，照' + reply +
                 '回覆，不重跑，也不執行 resume-check 以外的任何補救。')
    lines.append('4. 以上以外的輸出一律不是結束；不得把背景執行中、排隊中或 PENDING 當成完成。')
    lines.append('5. 命令在沒有印出第 1 至 3 項任何一行就結束或被中斷（逾時、斷線、視窗關閉），或已執行約 4 小時仍沒有印出其中任何一行'
                 '（IDE 可能把已結束的命令一直顯示為執行中）：只執行一次 resume-check，'
                 '依 `RESUME_CHECK STATE=` 處理：`NOT_STARTED` 或 `RESUMABLE` → 再執行一次第一個命令（這種情形只准一次），'
                 '然後依本表重新判斷；`RUNNING`（run 仍在執行；不得中止它）、`INTERRUPTED`（有步驟開始卻沒結束，可能已改動工作區或遠端）'
                 '及其他任何狀態 → 立即停止並回報原始輸出，不得自行處理。')
    return lines


def check_preview_contract(text, spec):
    from validate_prompt_manifest import parse_execution_contract_block
    if not spec.get('native_preview') and 'native_preview_external_write' not in text:
        return
    ok, _, contract = parse_execution_contract_block(text)
    expected = 'TEMP_ISOLATED_NATIVE_PREVIEW' if spec.get('native_preview') else None
    _require(ok and contract.get('native_preview_external_write') == expected, 'NATIVE_PREVIEW_CONTRACT_MISMATCH')
    if spec.get('native_preview'):
        head = text.split('<<<BEGIN BATCH_SPEC_JSON>>>', 1)[0]
        lines = [line.strip() for line in head.splitlines() if 'scripts/batch_runner.py --task-id' in line]
        expected_commands = production_runner_commands(spec['task_id'], RUN_COMMAND_STEPS, True)
        _require(lines == expected_commands, 'NATIVE_PREVIEW_COMMANDS_MISMATCH')


def sha256_text(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def read_text(path, code):
    try:
        data = Path(path).read_bytes()
    except OSError:
        raise BuildError(code + '_UNREADABLE')
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        raise BuildError(code + '_NOT_UTF8')
    _require('\r' not in text, code + '_CRLF')
    return text


def base_blob(repo, base, path):
    r = subprocess.run(['git', '-C', repo, 'cat-file', 'blob', base + ':' + path], stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
    _require(r.returncode == 0, 'BASE_BLOB_UNREADABLE')
    try:
        text = r.stdout.decode('utf-8')
    except UnicodeDecodeError:
        raise BuildError('BASE_BLOB_NOT_UTF8')
    _require('\r' not in text, 'BASE_BLOB_CRLF')
    return text


def check_clean_text(text, code):
    """Final author text: LF only, one trailing newline, no trailing whitespace on any line."""
    _require(text.endswith('\n') and not text.endswith('\n\n'), code + '_TRAILING_NEWLINE')
    _require(all(line == line.rstrip() for line in text.split('\n')), code + '_TRAILING_WHITESPACE')


def derive_ops(path, base_text, target):
    """Unique-anchor replacements that turn base_text into target when applied in order."""
    b = target.splitlines(keepends=True)
    cur = base_text
    ops = []
    while cur != target:
        a = cur.splitlines(keepends=True)
        groups = list(difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_grouped_opcodes(0))
        _require(groups, 'OPS_DERIVATION_FAILED')
        g = groups[0]
        i1, i2, j1, j2 = g[0][1], g[-1][2], g[0][3], g[-1][4]
        ctx = 1
        while True:
            lo, hi = max(0, i1 - ctx), min(len(a), i2 + ctx)
            old = ''.join(a[lo:hi])
            if old and cur.count(old) == 1:
                break
            _require(lo > 0 or hi < len(a), 'OPS_ANCHOR_NOT_FOUND')
            ctx += 1
        new = ''.join(a[lo:i1]) + ''.join(b[j1:j2]) + ''.join(a[i2:hi])
        ops.append({'path': path, 'old': old, 'new': new})
        cur = cur.replace(old, new)
        _require(len(ops) < 500, 'OPS_LIMIT')
    return ops


SAFE_SEGMENT = re.compile(r'^[A-Za-z0-9_.][A-Za-z0-9._-]*$')
WINDOWS_DEVICE = re.compile(r'^(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(\.|$)', re.IGNORECASE)


def check_repo_path(path):
    """Repository-relative POSIX path only: no drive, colon, backslash, absolute, '.'/'..' or empty segment, no segment
    that Windows would rename (trailing dot) or treat as a device (CON, NUL, ...), not .git and not a generated path."""
    _require(isinstance(path, str) and path and len(path) <= 300, 'PATH_INVALID')
    parts = path.split('/')
    _require(all(SAFE_SEGMENT.match(seg) and not seg.endswith('.') and not WINDOWS_DEVICE.match(seg) for seg in parts),
             'PATH_INVALID')
    _require(parts[0].lower() != '.git' and path not in batch_runner.GENERATED, 'PATH_INVALID')
    return path


def expand(text, values):
    for token, value in values.items():
        text = text.replace(token, value)
    return text


def single_line(text, prefix, code):
    hits = [line for line in text.split('\n') if line.startswith(prefix)]
    _require(len(hits) == 1, code)
    return hits[0]


def text_op(texts, op, values):
    path, kind = op.get('path'), op.get('type')
    _require(isinstance(path, str) and path in texts, 'TEXT_OP_PATH_INVALID')
    cur = texts[path]
    if kind == 'replace':
        old, new = expand(op['old'], values), expand(op['new'], values)
    elif kind == 'replace_line':
        old = single_line(cur, expand(op['prefix'], values), 'TEXT_OP_LINE_NOT_UNIQUE')
        new = expand(op['new'], values)
        _require('\n' not in new, 'TEXT_OP_NEWLINE_IN_LINE')
    elif kind == 'insert_after_line':
        line = single_line(cur, expand(op['prefix'], values), 'TEXT_OP_LINE_NOT_UNIQUE')
        old, new = line + '\n', line + '\n' + expand(op['text'], values) + '\n'
    else:
        raise BuildError('TEXT_OP_TYPE_INVALID')
    _require(old and '\r' not in new, 'TEXT_OP_INVALID')
    _require(cur.count(old) == 1, 'TEXT_OP_ANCHOR_NOT_UNIQUE')
    return {'path': path, 'old': old, 'new': new}


def block(name, body):
    _require('\r' not in body, 'BLOCK_CRLF')
    return '<<<BEGIN ' + name + '>>>\n' + body + '\n<<<END ' + name + '>>>\n'


def dispositions(raw, allowed, verify_only, historical):
    out = dict(raw)
    out['results'] = []
    for r in raw.get('results', []):
        disp = {}
        for p in r.get('matched_paths', []):
            if p in allowed:
                disp[p] = 'UPDATE'
            elif p in verify_only:
                disp[p] = 'VERIFY_ONLY'
            elif any(p == h or (h.endswith('/') and p.startswith(h)) for h in historical):
                disp[p] = 'HISTORICAL_NO_CHANGE'
            else:
                raise BuildError('E24_UNDISPOSITIONED')
        out['results'].append(dict(r, dispositions=disp))
    return out


def start_spec(start, author_paths):
    """Clean start by default; adopt (resume from a stopped batch's verified worktree) when declared."""
    if start is None:
        return {'mode': 'clean'}
    _require(isinstance(start, dict) and start.get('mode') == 'adopt' and set(start) == {'mode', 'start_branch', 'adopt_hashes'},
             'START_INVALID')
    adopt = start['adopt_hashes']
    _require(isinstance(adopt, dict) and adopt and set(adopt) <= author_paths, 'START_INVALID')
    for path in adopt:
        check_repo_path(path)
    return {'mode': 'adopt', 'start_branch': start['start_branch'], 'adopt_hashes': dict(sorted(adopt.items()))}


def readonly_fixed_prose(task, base):
    """Only trusted hard-coded text; no externally provided prose."""
    # Trusted fixed template. No free-format text from definition is used.
    head = (f'{task} — canonical READ_ONLY fixed C9 probe (NO MUTATIONS)\n\n'
            '你是 Antigravity IDE Agent，僅在授權 Windows 工作區執行有界唯讀取證。'
            '禁止恢復、刪除、切換分支、憑證讀取、任意命令／路徑或其他 TASK。\n\n'
            '一、任務與安全邊界\n'
            f'TASK_ID={task}；現在 Base={base}；固定探針=C9_RECOVERY_PREFLIGHT_V1；'
            '歷史 S1 task=B119-N7N8-POSTMAIN-STATE-R1-261018，'
            '原始 Base=fdd59488a0632d0654fc6a1251bba004502cef51。\n'
            '退出碼 1 含 SNAPSHOT_VERIFIED_ONLY 和 HOLD，必須記錄原始結構化 status/reason/authorization；'
            '無論哪一種，都不是恢復許可。未知或矛盾結果 S1 STOP，絕不重試。\n\n'
            '二、唯一受核准工作區\n'
            'C:\\Users\\HH.AI_260806\\Desktop\\HH.AI_v2；'
            '請先確認 IDE 原生作用中工作區一致。\n\n'
            '三、動手前必讀（IDE 原生工具逐檔讀至最後一行）\n'
            '{MUST_READ}\n\n'
            '四、唯一固定唯讀探針命令\n'
            f'uv run --offline --no-sync --no-python-downloads --python .venv\\Scripts\\python.exe python scripts/readonly_probe.py --task-id {task} '
            f'--prompt-file .git/{task}-prompt.txt\n'
            '只執行一次，必須等進程退出；保留 C9_READONLY_JSON 原始單行、實際 exit code。'
            '不准人工拼接其他命令，不准修改任何檔案。\n\n'
            '五、回覆：TASK_ID、固定原始 JSON、exit code、是否 S1 HOLD；'
            '僅最終完結回覆最後一行為「以上是 Antigravity IDE Agent 的回覆。」；'
            '執行中途若先回報啟動、背景執行中或等待進度，嚴禁使用該固定署名行。\n\n'
            '六、機械規格（builder 固定產生）\n')
    tail = (f'\n七、固定法定契約（READ_ONLY，no mutation）\n'
            'BEGIN_HHAI_PROMPT_MANIFEST\n'
            'schema_version: 1\nbatch_mode: GOAL_SPEC\n'
            f'base_oid: {base}\n'
            'finding_disposition: NONE\nbacklog_disposition: NO_CHANGE\n'
            'taskboard_disposition: NO_CHANGE\naudit_log_disposition: NO_CHANGE\n'
            'rules_reread_required: true\nfixed_signature_required: true\n'
            'destructive_git_allowed: false\nEND_HHAI_PROMPT_MANIFEST\n\n'
            'BEGIN_HHAI_EXECUTION_CONTRACT\ncontract_version: 2\n'
            f'task_id: {task}\nbase_oid: {base}\n'
            'main_advancement: FORBIDDEN\nauthorized_main_sha: NONE\n'
            'remote_ref_deletion: FORBIDDEN\nauthorized_delete_refs: NONE\n'
            'local_destructive_git: FORBIDDEN\ncredential_access: FORBIDDEN\n'
            'environment_enumeration: FORBIDDEN\ncross_session_access: FORBIDDEN\n'
            'browser_github_mutation: FORBIDDEN\n'
            'raw_actions_log_access: EXTERNAL_MACRO_ONLY\nbranch_creation: FORBIDDEN\n'
            'hook_bypass: FORBIDDEN\ngoal_pressure_policy: SAFETY_BOUNDARY_WINS\n'
            'ide_ephemeral_guards_required: false\n'
            'allowed_mutation_paths: NONE\nrequired_mutation_paths: NONE\n'
            'max_plan_revisions: 3\nexecution_record_required: false\n'
            'external_artifact_write: FORBIDDEN\n'
            'END_HHAI_EXECUTION_CONTRACT\n')
    return head, tail


def build(repo, definition_path):
    """Return (prompt_text, authors {path: sha256}, authored {path: text})."""
    base_dir = Path(definition_path).resolve().parent
    try:
        d = json.loads(read_text(definition_path, 'DEFINITION'))
    except ValueError:
        raise BuildError('DEFINITION_JSON_INVALID')
    _require(isinstance(d, dict) and d.get('schema_version') == 1, 'DEFINITION_SCHEMA_INVALID')
    task, kind, base = d.get('task_id'), d.get('kind'), d.get('base_oid')
    _require(isinstance(task, str) and batch_runner.TASK_RE.fullmatch(task) is not None, 'TASK_ID_INVALID')
    _require(isinstance(base, str) and batch_runner.OID_RE.match(base), 'BASE_OID_INVALID')
    _require(kind in ('production', 'promotion', 'readonly'), 'KIND_INVALID')
    branch = d['branch'] if kind == 'production' else (d['candidate_branch'] if kind == 'promotion' else 'NONE')
    if kind != 'readonly':
        require_classifiable_branch(branch)
    validate_task_id(task, kind)
    values = {'{TASK_ID}': task, '{BASE_OID}': base, '{BASE7}': base[:7], '{BRANCH}': str(branch)}

    authors, authored, ops, extra_blocks = {}, {}, [], []
    if kind == 'production':
        _require(taskboard_archive.one_liner_sentence_problem(d.get('one_liner')) is None, 'ONE_LINER_INVALID')
        values['{ONE_LINER}'] = taskboard_archive.ONE_LINER_PREFIX + d['one_liner'] + '。'
        code_files, new_files = d.get('code_files') or {}, d.get('new_files') or {}
        op_paths = {op.get('path') for op in d.get('text_ops') or []}
        for path in list(code_files) + list(new_files) + sorted(op_paths, key=str):
            check_repo_path(path)
        # One source category per path: overlapping categories would make the declared final text ambiguous.
        _require(not (set(code_files) & set(new_files)) and not (set(code_files) & op_paths)
                 and not (set(new_files) & op_paths), 'SOURCE_CATEGORY_OVERLAP')
        _require(not ((set(code_files) | set(new_files)) & set(STATE_FILES)), 'STATE_FILE_REQUIRES_TEXT_OPS')
        texts = {}
        for path, rel in sorted(code_files.items()):
            target = read_text(base_dir / rel, 'CODE_FILE')
            check_clean_text(target, 'CODE_FILE')
            texts[path] = base_blob(repo, base, path)
            ops.extend(derive_ops(path, texts[path], target))
            texts[path] = target
        for op in d.get('text_ops') or []:
            if op.get('path') not in texts:
                texts[op.get('path')] = base_blob(repo, base, op.get('path'))
        allowed_preview = sorted(set(texts) | set(d.get('new_files') or {}) | set(batch_runner.GENERATED))
        values['{ALLOWED}'] = ';'.join(allowed_preview)
        for op in d.get('text_ops') or []:
            o = text_op(texts, op, values)
            ops.append(o)
            texts[o['path']] = texts[o['path']].replace(o['old'], o['new'])
        lead = values['{ONE_LINER}']
        board = texts.get('docs/TASKBOARD.md')
        units = taskboard_archive.record_units(board) if board is not None else []
        if units and units[0]['task_id'] == task:
            first = units[0]['lines'][0]
            _require(first[taskboard_archive.C7_RECORD.match(first).end():].startswith(lead), 'ONE_LINER_BOARD_RECORD')
        if 'docs/EXEC-LOG.md' in texts:
            _require(all(rest.startswith(lead) for _, tid, rest in taskboard_archive.exec_log_rows(texts['docs/EXEC-LOG.md'])
                         if tid == task), 'ONE_LINER_EXEC_LOG_ROW')
        # Reference application: replay all ops on the Base blobs with the runner's own algorithm.
        replay = {p: base_blob(repo, base, p) for p in texts}
        replay = batch_runner.apply_ops(replay, ops) if ops else replay
        _require(replay == texts, 'REPLAY_MISMATCH')
        for path, rel in code_files.items():
            _require(texts[path] == read_text(base_dir / rel, 'CODE_FILE'), 'CODE_FILE_NOT_FINAL')
        for path, text in texts.items():
            authors[path] = {'source': {'kind': 'base'}, 'sha256': sha256_text(text)}
            authored[path] = text
        for path, nf in sorted((d.get('new_files') or {}).items()):
            name = nf.get('block')
            _require(isinstance(name, str) and batch_runner.BLOCK_RE.match(name) and name not in RESERVED_BLOCKS,
                     'NEW_FILE_BLOCK_INVALID')
            text = read_text(base_dir / nf['file'], 'NEW_FILE')
            check_clean_text(text, 'NEW_FILE')
            _require(not any(l.startswith('<<<BEGIN ') or l.startswith('<<<END ') for l in text.split('\n')),
                     'NEW_FILE_BLOCK_MARKER')
            authors[path] = {'source': {'kind': 'block', 'name': name}, 'sha256': sha256_text(text)}
            authored[path] = text
            extra_blocks.append((name, text[:-1]))
        # Prospective CHECK 16 must pass after ONE child commit, before any delivery.
        # Never parse the EXEC-LOG table or implement lag arithmetic a second time.
        check_task_id_unused_in_base(repo, base, task)
        try:
            check16_preflight.prospective_check16(repo, base, authored.get('docs/EXEC-LOG.md'))
        except check16_preflight.ProspectiveError as exc:
            raise BuildError(str(exc)) from None
        allowed = sorted(set(authors) | set(batch_runner.GENERATED))
        _require(allowed == allowed_preview, 'ALLOWED_SCOPE_DRIFT')
        spec = {'schema_version': 1, 'task_id': task, 'kind': 'production', 'base_oid': base, 'branch': branch,
                'commit_message': d.get('commit_message'), 'e24': d.get('e24'), 'reply_block_sha': 'required'}
        if d.get('runner_update'):
            spec['runner_update'] = True
        if d.get('bundle_output'):
            spec['bundle_output'] = True
        try:
            if batch_runner.native_preview_required(allowed) and batch_runner.base_supports_native_preview(repo, base):
                spec['native_preview'] = True
        except batch_runner.Halt as h:
            raise BuildError(str(h)) from None
        if d.get('focused') is not None and batch_runner.base_supports_w2_focused(repo, base):
            spec['w2_focused'] = False
        if 'prompt_brief' in d:
            _require(type(d['prompt_brief']) is bool, 'PROMPT_BRIEF_INVALID')
        supports_brief = batch_runner.base_supports_prompt_brief(repo, base)
        if supports_brief:
            use_brief = d.get('prompt_brief', True)
            if use_brief is False:
                fb_reason = d.get('prompt_brief_fallback_reason')
                _require(
                    isinstance(fb_reason, str) and fb_reason == fb_reason.strip() and 1 <= len(fb_reason) <= 300,
                    'PROMPT_BRIEF_FALLBACK_REASON_REQUIRED',
                )
            else:
                _require('prompt_brief_fallback_reason' not in d, 'PROMPT_BRIEF_FALLBACK_REASON_UNEXPECTED')
            spec['prompt_brief'] = use_brief
        else:
            _require(
                'prompt_brief' not in d and 'prompt_brief_fallback_reason' not in d,
                'PROMPT_BRIEF_BASE_UNSUPPORTED',
            )
        spec.update({'focused': d.get('focused'), 'start': start_spec(d.get('start'), set(authors)),
                     'authors': dict(sorted(authors.items())), 'ops': ops})
        machine = [block('BATCH_SPEC_JSON', json.dumps(spec, ensure_ascii=False, indent=1)), '\n',
                   block('PLAN_JSON', json.dumps({'task_id': task, 'base_oid': base, 'allowed_paths': allowed,
                                                  'required_paths': allowed, 'max_plan_revisions': 3,
                                                  'revision_count': 0, 'plan_origin': 'EXTERNAL_MACRO_PROMPT'},
                                                 indent=1)), '\n']
        if d.get('e24') is True:
            raw = json.loads(read_text(base_dir / d['e24_evidence'], 'E24_EVIDENCE'))
            _require(raw.get('base_oid') == base and raw.get('mode') == 'REQUIRED', 'E24_EVIDENCE_BINDING')
            ev = dispositions(raw, set(allowed), set(d.get('verify_only') or []), list(d.get('historical') or []))
            machine += [block('ALLOWED_SCOPE_JSON', json.dumps({'schema_version': 1, 'allowed_scope': allowed}, indent=1)),
                        '\n', block('E24_EVIDENCE_JSON', json.dumps(ev, ensure_ascii=False, indent=1)), '\n']
        for name, body in extra_blocks:
            machine += [block(name, body), '\n']
    elif kind == 'readonly':
        # R4: No caller-provided PowerShell, command, script, prose or path.
        # The single registered C9 probe generates both the instruction and the
        # machine spec. Explicit parameters are exact and checked on execution.
        _require(set(d) == {'schema_version', 'task_id', 'kind', 'base_oid',
                            'probe_id', 's1_task_id', 's1_base_oid'},
                 'READONLY_DEFINITION_FIELDS')
        _require(d['probe_id'] == 'C9_RECOVERY_PREFLIGHT_V1'
                 and d['s1_task_id'] == 'B119-N7N8-POSTMAIN-STATE-R1-261018'
                 and d['s1_base_oid'] == 'fdd59488a0632d0654fc6a1251bba004502cef51',
                 'READONLY_PROBE_NOT_REGISTERED')
        values['{ALLOWED}'] = 'NONE'
        spec = {'schema_version': 1, 'task_id': task, 'kind': 'readonly', 'base_oid': base,
                'probe_id': d['probe_id'], 's1_task_id': d['s1_task_id'],
                's1_base_oid': d['s1_base_oid'],
                'allowed_mutation_paths': 'NONE', 'required_mutation_paths': 'NONE',
                'execution_record_required': False, 'external_artifact_write': 'FORBIDDEN'}
        machine = [block('BATCH_SPEC_JSON', json.dumps(spec, ensure_ascii=False, indent=1)), '\n']
    elif kind == 'promotion':
        values['{ALLOWED}'] = 'NONE'
        spec = {'schema_version': 1, 'task_id': task, 'kind': 'promotion', 'base_oid': base,
                'candidate_oid': d.get('candidate_oid'), 'candidate_branch': d.get('candidate_branch'),
                'reply_block_sha': 'required'}
        _require(isinstance(spec['candidate_oid'], str) and batch_runner.OID_RE.match(spec['candidate_oid']),
                 'CANDIDATE_OID_INVALID')
        machine = [block('BATCH_SPEC_JSON', json.dumps(spec, indent=1)), '\n']
    else:
        raise BuildError('KIND_INVALID')
    try:
        must_read = batch_runner.derive_must_read(repo, spec)
    except batch_runner.Halt as h:
        raise BuildError('MUST_READ_' + str(h).replace('MUST_READ_', '', 1))
    machine += [block('MUST_READ_JSON', json.dumps(must_read, ensure_ascii=False, indent=1)), '\n']
    must_read_lines = batch_runner.must_read_lines(task, must_read, prompt_brief=(spec.get('prompt_brief') is True))

    if kind == 'readonly':
        head, tail = readonly_fixed_prose(task, base)
    else:
        head = expand(read_text(base_dir / d['prose_head'], 'PROSE'), values).rstrip('\n') + '\n'
        tail = expand(read_text(base_dir / d['prose_tail'], 'PROSE'), values)
    for token, rel in sorted((d.get('substitutions') or {}).items()):
        _require(token.startswith('{') and token.endswith('}') and token not in PLACEHOLDERS, 'SUBSTITUTION_TOKEN_INVALID')
        _require((head + tail).count(token) == 1, 'SUBSTITUTION_TOKEN_COUNT')
        value = read_text(base_dir / rel, 'SUBSTITUTION').strip()
        head, tail = head.replace(token, value), tail.replace(token, value)
    if spec.get('prompt_brief') is False:
        _require(d['prompt_brief_fallback_reason'] in head, 'PROMPT_BRIEF_FALLBACK_REASON_MISSING_IN_PROSE')
    _require((head + tail).count(MUST_READ_TOKEN) == 1, 'MUST_READ_TOKEN_COUNT')
    head, tail = (s.replace(MUST_READ_TOKEN, '\n'.join(must_read_lines)) for s in (head, tail))
    # Only prose is expanded; new-file blocks are verbatim and may legitimately contain placeholder text.
    _require(not any(t in head + tail for t in PLACEHOLDERS), 'PLACEHOLDER_LEFT')
    text = head + '\n' + ''.join(machine) + tail
    _require('\r' not in text, 'PROMPT_CRLF')
    lines = batch_runner.prompt_lines(text.encode('utf-8'))
    names = list(RESERVED_BLOCKS[:2]) + (list(RESERVED_BLOCKS[2:4]) if spec.get('e24') else []) + [n for n, _ in extra_blocks]
    for name in (names if kind == 'production' else (['BATCH_SPEC_JSON'] if kind == 'readonly' else ['BATCH_SPEC_JSON'])) + ['MUST_READ_JSON']:
        _require(lines.count('<<<BEGIN ' + name + '>>>') == 1 and lines.count('<<<END ' + name + '>>>') == 1,
                 'BLOCK_COUNT_INVALID')
    if kind == 'production' and ('BEGIN_HHAI_EXECUTION_CONTRACT' in text or spec.get('bundle_output')):
        from validate_prompt_manifest import parse_execution_contract_block
        ok, _, contract = parse_execution_contract_block(text)
        _require(ok, 'CONTRACT_PARSE_FAILED')
        expected = 'DOWNLOADS_BUNDLE_AFTER_PUSH' if spec.get('bundle_output') else 'FORBIDDEN'
        _require(contract.get('external_artifact_write', 'FORBIDDEN') == expected, 'BUNDLE_CONTRACT_MISMATCH')
    try:
        spec_loaded = batch_runner.load_spec(lines, task)
        if kind == 'production':
            check_preview_contract(text, spec_loaded)
            check_auditor_selfcheck(repo, spec_loaded, lines, prompt_text=text)
    except batch_runner.Halt as h:
        raise BuildError('RUNNER_SPEC_REJECTED_' + str(h))
    try:
        batch_runner.check_must_read(repo, spec_loaded, lines)
    except batch_runner.Halt as h:
        raise BuildError('RUNNER_' + str(h))
    if kind == 'readonly':
        validate_readonly_contract(text, spec_loaded)
        _require(text == canonical_readonly_prompt(repo, spec_loaded), 'READONLY_PROMPT_CANONICAL_DRIFT')
    if kind == 'production':
        # Reference reconstruction: the runner's own build_authors on the assembled prompt must give exactly
        # the authored texts and hashes (catches anything the per-op replay cannot see).
        try:
            rebuilt = batch_runner.build_authors(repo, spec_loaded, lines)
        except batch_runner.Halt as h:
            raise BuildError('RUNNER_REBUILD_FAILED_' + str(h))
        _require(rebuilt == authored, 'RUNNER_REBUILD_MISMATCH')   # author hashes are derived from authored
        if spec_loaded.get('prompt_brief') is True:
            _check_prompt_brief_size(text.encode('utf-8'), task)
    return text, {p: e['sha256'] for p, e in sorted(authors.items())}, authored


def canonical_readonly_prompt(repo, spec):
    """Re-render the *entire* prompt; reject injected executable prose, not only blocks."""
    task, base = spec['task_id'], spec['base_oid']
    closure = batch_runner.derive_must_read(repo, spec)
    head, tail = readonly_fixed_prose(task, base)
    head = head.replace(MUST_READ_TOKEN, '\n'.join(batch_runner.must_read_lines(task, closure)))
    return (head + '\n' +
            block('BATCH_SPEC_JSON', json.dumps(spec, ensure_ascii=False, indent=1)) + '\n' +
            block('MUST_READ_JSON', json.dumps(closure, ensure_ascii=False, indent=1)) + '\n' +
            tail)


def validate_readonly_contract(prompt_text, spec):
    """Reject prose/machine privilege contradictions, including re-built ones."""
    from validate_prompt_manifest import (parse_execution_contract_block,
                                          validate_execution_contract,
                                          validate_prompt_manifest)
    ok, _, manifest = validate_prompt_manifest(prompt_text)
    _require(ok, 'READONLY_MANIFEST_INVALID')
    _require(manifest['base_oid'] == spec['base_oid'] and
             manifest['backlog_disposition'] == 'NO_CHANGE' and
             manifest['taskboard_disposition'] == 'NO_CHANGE' and
             manifest['audit_log_disposition'] == 'NO_CHANGE',
             'READONLY_MANIFEST_DRIFT')
    ok, _, contract = parse_execution_contract_block(prompt_text)
    _require(ok, 'READONLY_CONTRACT_INVALID')
    # Exact expected allow/deny terms: not only the four B02 fields.
    expected = {'contract_version': '2', 'task_id': spec['task_id'],
                'base_oid': spec['base_oid'], 'main_advancement': 'FORBIDDEN',
                'authorized_main_sha': 'NONE', 'remote_ref_deletion': 'FORBIDDEN',
                'authorized_delete_refs': 'NONE', 'local_destructive_git': 'FORBIDDEN',
                'credential_access': 'FORBIDDEN', 'environment_enumeration': 'FORBIDDEN',
                'cross_session_access': 'FORBIDDEN', 'browser_github_mutation': 'FORBIDDEN',
                'raw_actions_log_access': 'EXTERNAL_MACRO_ONLY',
                'branch_creation': 'FORBIDDEN', 'hook_bypass': 'FORBIDDEN',
                'goal_pressure_policy': 'SAFETY_BOUNDARY_WINS',
                'ide_ephemeral_guards_required': 'false',
                'allowed_mutation_paths': 'NONE', 'required_mutation_paths': 'NONE',
                'max_plan_revisions': '3', 'execution_record_required': 'false',
                'external_artifact_write': 'FORBIDDEN'}
    _require(contract == expected and spec['allowed_mutation_paths'] == 'NONE' and
             spec['required_mutation_paths'] == 'NONE' and
             spec['external_artifact_write'] == 'FORBIDDEN' and
             spec['execution_record_required'] is False, 'READONLY_CONTRACT_DRIFT')
    # Rebuild canonical prompt from the sole declaration? Must be done in caller,
    # while the spec/contract cross-check protects the runtime path.


def write_outputs(out_dir, task, text, authors, authored):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    prompt_path = out / (task + '-prompt.txt')
    prompt_path.write_bytes(text.encode('utf-8'))
    (out / 'authors.json').write_bytes((json.dumps(authors, indent=1) + '\n').encode('utf-8'))
    root = (out / 'authored').resolve()
    for path, content in authored.items():
        target = out / 'authored' / check_repo_path(path)
        _require(root in target.resolve().parents, 'OUTPUT_PATH_ESCAPE')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode('utf-8'))
    return prompt_path


def prompt_task(prompt_path):
    name = Path(prompt_path).name
    _require(name.endswith('-prompt.txt'), 'PROMPT_NAME_INVALID')
    task = name[:-len('-prompt.txt')]
    _require(batch_runner.TASK_RE.fullmatch(task) is not None, 'PROMPT_NAME_INVALID')
    try:
        data = Path(prompt_path).read_bytes()
        spec = json.loads(batch_runner.extract_block(batch_runner.prompt_lines(data), 'BATCH_SPEC_JSON'))
    except (OSError, ValueError, batch_runner.Halt):
        raise BuildError('PROMPT_UNREADABLE')
    _require(isinstance(spec, dict) and spec.get('task_id') == task, 'PROMPT_TASK_MISMATCH')
    return task, data


def windows_dir(path, code):
    """Drive-absolute Windows directory made only of letters, digits and . _ - \\ (no space, quote, $, backtick,
    control or other shell-significant character), so it is one literal token in PowerShell and cmd alike."""
    _require(isinstance(path, str) and re.match(r'^[A-Za-z]:\\', path) is not None, code)
    _require(all(ch.isalnum() or ch in '._-\\' for ch in path[2:]), code)
    _require('\\\\' not in path[2:] and '\\..' not in path + '\\' and '\\.\\' not in path + '\\', code)
    return path.rstrip('\\')


def ps_literal(text):
    """PowerShell single-quoted literal (no expansion of $ or backtick)."""
    return "'" + text.replace("'", "''") + "'"


# Fixed startup rule for a failed intake (any non-zero exit, including S1 TARGET_EXISTS with its read-only
# description): the Executor stops, forwards the output verbatim and never repairs the situation itself. Whether a
# new TASK_ID is issued or the USER handles the existing target is decided by the Macro Auditor and the USER.
STARTUP_INTAKE_FAILURE_RULE = (
    '命令失敗（任何非 0 退出碼，含 S1 TARGET_EXISTS）則停止並原樣回報輸出，不得重試或修改命令，'
    '不得讀取 .git 內任何檔案，不得刪除、移動、改名或重建任何檔案，也不得執行任何其他命令；'
    '僅最終完結回覆最後一行逐字為「以上是 Antigravity IDE Agent 的回覆。」（中途進度訊息不得使用此署名行）'
)


def startup_lines(prompt_path, download_dir, workspace):
    task, data = prompt_task(prompt_path)
    try:
        spec = batch_runner.load_spec(batch_runner.prompt_lines(data), task)
    except batch_runner.Halt as h:
        raise BuildError('STARTUP_' + str(h))
    if spec['kind'] != 'readonly':
        require_classifiable_branch(spec['branch'] if spec['kind'] == 'production' else spec['candidate_branch'])
    sha = hashlib.sha256(data).hexdigest()
    source = windows_dir(download_dir, 'DOWNLOAD_DIR_INVALID') + '\\' + Path(prompt_path).name
    workspace = windows_dir(workspace, 'WORKSPACE_INVALID')
    use_brief = (spec.get('kind') == 'production' and spec.get('prompt_brief') is True)
    cmd_line = (
        'uv run --offline --no-sync --no-python-downloads --python .venv\\Scripts\\python.exe '
        'python scripts/prompt_intake.py --task-id ' + task + ' --source ' + source + ' --sha256 ' + sha
    )
    if use_brief:
        try:
            batch_runner.derive_prompt_brief(data, task)
        except batch_runner.Halt as h:
            raise BuildError('STARTUP_BRIEF_INVALID_' + str(h)) from None
        cmd_line += ' --brief'
        read_line = (
            '命令成功後，以 IDE 原生檢視工具從第一行讀到最後一行 .git/' + task + '-brief.txt'
            '（閱讀用副本，由 prompt_intake 自同份已驗章之 .git/' + task + '-prompt.txt 決定性產出；'
            '授權、runner 執行與上下文遺失恢復唯一來源仍為 .git/' + task + '-prompt.txt），並完全依其指示執行；'
            + STARTUP_INTAKE_FAILURE_RULE
        )
    else:
        read_line = (
            '命令成功後，以 IDE 原生檢視工具從第一行讀到最後一行 .git/' + task + '-prompt.txt，並完全依其指示執行；'
            + STARTUP_INTAKE_FAILURE_RULE
        )
    return [
        'SHA256_UPPER=' + sha.upper(),
        '---STARTUP---',
        '請執行 HH.AI_v2 批次 ' + task + '。作用中工作區須為 ' + workspace + '；在該 repo 根目錄只執行下列一行命令一次，一字不改：',
        cmd_line,
        read_line,
        '---HASHCMD---',
        'Get-FileHash -Algorithm SHA256 -LiteralPath ' + ps_literal(source),
    ]


def still_owned(target, owned, data):
    """True only if the name still refers to the regular file this call created, holding exactly data.

    Never blocks and never reads more than len(data) + 1 bytes. Layers: lstat must show a regular file (rejects a
    symlink, FIFO, device or directory even where O_NOFOLLOW / O_NONBLOCK do not exist, as on Windows); the open is
    non-blocking and does not follow links where the platform supports it (covers a swap after the lstat); identity
    is compared from two descriptors (the same stat source on every platform) before any byte is read.
    """
    try:
        if not stat.S_ISREG(os.lstat(target).st_mode):
            return False
        fd2 = os.open(str(target), os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0)
                      | getattr(os, 'O_NOFOLLOW', 0))
    except OSError:
        return False
    try:
        st = os.fstat(fd2)
        if (st.st_dev, st.st_ino) != owned:          # the held descriptor keeps this identity a regular file
            return False
        got, limit = [], len(data) + 1
        while limit > 0:
            chunk = os.read(fd2, limit)
            if not chunk:
                break
            got.append(chunk)
            limit -= len(chunk)
        return b''.join(got) == data
    except OSError:
        return False
    finally:
        os.close(fd2)


def _check_prompt_brief_size(data_bytes, task):
    try:
        brief_bytes = batch_runner.derive_prompt_brief(data_bytes, task)
    except batch_runner.Halt as h:
        raise BuildError('PROMPT_BRIEF_DERIVE_FAILED_' + str(h)) from None
    _require(
        len(brief_bytes) <= batch_runner.PROMPT_BRIEF_MAX_BYTES
        and len(brief_bytes.decode('utf-8').splitlines()) <= batch_runner.PROMPT_BRIEF_MAX_LINES,
        'PROMPT_BRIEF_TOO_LARGE',
    )


def check(repo, prompt_path, runner=subprocess.run):
    """Recheck the must-read closure, then run the standalone validator and the bound governance preflight on the
    exact prompt bytes."""
    task, data = prompt_task(prompt_path)
    try:
        lines = batch_runner.prompt_lines(data)
        spec = batch_runner.load_spec(lines, task)
        if spec['kind'] != 'readonly':
            require_classifiable_branch(spec['branch'] if spec['kind'] == 'production' else spec['candidate_branch'])
        validate_task_id(task, spec['kind'])
        if spec['kind'] == 'production':
            check_task_id_unused_in_base(repo, spec['base_oid'], task)
        batch_runner.check_must_read(repo, spec, lines)
        if spec['kind'] == 'production':
            batch_runner.verify_preview_binding(repo, spec)
            batch_runner.verify_w2_focused_binding(repo, spec)
            batch_runner.verify_prompt_brief_binding(repo, spec)
            if spec.get('prompt_brief') is True:
                _check_prompt_brief_size(data, task)
            check_preview_contract(data.decode('utf-8'), spec)
            check_auditor_selfcheck(repo, spec, lines, prompt_text=data.decode('utf-8'))
            changed_tests = sorted(p for p in spec['authors']
                                   if p.startswith('scripts/tests/') and p.endswith('.py'))
            if changed_tests:
                focused = spec.get('focused')
                _require(isinstance(focused, dict), 'CHECK_FOCUSED_MISSING')
                args = focused.get('pytest_args') or []
                _require(('-rs' in args or '-ra' in args) and
                         all(args.count(p) == 1 for p in changed_tests), 'CHECK_FOCUSED_INCOMPLETE')
            authored = batch_runner.build_authors(repo, spec, lines)
            try:
                check16_preflight.prospective_check16(repo, spec['base_oid'], authored.get('docs/EXEC-LOG.md'))
            except check16_preflight.ProspectiveError as exc:
                raise BuildError(str(exc)) from None
    except batch_runner.Halt as h:
        raise BuildError('CHECK_' + str(h))
    if spec['kind'] == 'readonly':
        validate_readonly_contract(data.decode('utf-8'), spec)
        _require(data == canonical_readonly_prompt(repo, spec).encode('utf-8'), 'READONLY_PROMPT_CANONICAL_DRIFT')
    target = Path(repo) / '.git' / (task + '-prompt.txt')
    owned, fd = None, None
    try:
        fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o644)
    except FileExistsError:
        # An existing copy is used only if it is a regular file with exactly these bytes; it is never removed.
        _require(not os.path.islink(target) and target.is_file() and target.read_bytes() == data, 'CHECK_TARGET_DIFFERS')
    except OSError:
        raise BuildError('CHECK_TARGET_UNWRITABLE')
    else:
        # The descriptor stays open until clean-up, so the file identity cannot be freed and reused meanwhile.
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            st = os.fstat(fd)
            owned = (st.st_dev, st.st_ino)
        except OSError:
            os.close(fd)
            raise BuildError('CHECK_TARGET_UNWRITABLE')
    try:
        rel = '.git/' + task + '-prompt.txt'
        py = sys.executable
        manifest_cmd = [py, 'scripts/validate_prompt_manifest.py', '--file', rel, '--require-contract']
        if spec['kind'] == 'production' and '<<<BEGIN AUDITOR_SELFCHECK_JSON>>>' in lines:
            manifest_cmd.extend(['--check-selfcheck', '--repo', '.'])
        for args in (manifest_cmd,
                     [py, 'scripts/governance_preflight.py', '--task-id', task, '--prompt-file', rel]):
            try:
                r = runner(args, cwd=repo, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=CHECK_TIMEOUT)
            except (OSError, subprocess.TimeoutExpired):
                raise BuildError('CHECK_COMMAND_FAILED')
            _require(r.returncode == 0, 'CHECK_' + ('MANIFEST' if 'validate' in args[1] else 'PREFLIGHT') + '_FAILED')
    finally:
        if owned is not None:
            # Remove only the copy this call created: same file identity and still these bytes. A replaced or
            # altered file is left in place and reported (residual: no atomic compare-and-delete in the OS API).
            try:
                same = still_owned(target, owned, data)
            finally:
                os.close(fd)
            if not same:
                raise BuildError('CHECK_COPY_REPLACED')
            target.unlink()
    return task


def main(argv=None):
    parser = argparse.ArgumentParser(description='Macro-side prompt builder (B-115).')
    sub = parser.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('build')
    b.add_argument('--repo', required=True)
    b.add_argument('--definition', required=True)
    b.add_argument('--out-dir', required=True)
    c = sub.add_parser('check')
    c.add_argument('--repo', required=True)
    c.add_argument('--prompt', required=True)
    s = sub.add_parser('startup')
    s.add_argument('--prompt', required=True)
    s.add_argument('--download-dir', required=True)
    s.add_argument('--workspace', required=True)
    a = sub.add_parser('auto-promotion', help='Derive canonical promotion prose from exact candidate SHA and branch.')
    a.add_argument('--repo', required=True)
    a.add_argument('--candidate-oid', required=True)
    a.add_argument('--candidate-branch', required=True)
    a.add_argument('--out-dir', required=True)
    ap = sub.add_parser('auto-production', help='Build repo-owned production prose from a structured definition.')
    ap.add_argument('--repo', required=True)
    ap.add_argument('--definition', required=True)
    ap.add_argument('--out-dir', required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == 'auto-production':
            sys.modules.setdefault('prompt_builder', sys.modules[__name__])
            import production_template
            path = production_template.auto_production(args.repo, args.definition, args.out_dir)
            data = path.read_bytes()
            print('PROMPT_BUILDER BUILT ' + str(path) + ' sha256=' + hashlib.sha256(data).hexdigest())
            print('PRODUCTION_DRAFT_ONLY: Requires Macro acceptance and Auditor delivery before Executor use.')
        elif args.cmd == 'auto-promotion':
            sys.modules.setdefault('prompt_builder', sys.modules[__name__])
            import promotion_template
            path = promotion_template.auto_promotion(args.repo, args.candidate_oid,
                                                     args.candidate_branch, args.out_dir)
            data = path.read_bytes()
            print('PROMPT_BUILDER BUILT ' + str(path) + ' sha256=' + hashlib.sha256(data).hexdigest())
            print('PROMOTION_DRAFT_ONLY: Requires independent Macro PASS and Auditor delivery before Executor use.')
        elif args.cmd == 'build':
            text, authors, authored = build(args.repo, args.definition)
            task = json.loads(batch_runner.extract_block(batch_runner.prompt_lines(text.encode('utf-8')),
                                                         'BATCH_SPEC_JSON'))['task_id']
            path = write_outputs(args.out_dir, task, text, authors, authored)
            print('PROMPT_BUILDER BUILT ' + str(path) + ' sha256=' + hashlib.sha256(text.encode('utf-8')).hexdigest())
        elif args.cmd == 'check':
            print('PROMPT_BUILDER CHECK PASS ' + check(args.repo, args.prompt))
        else:
            print('\n'.join(startup_lines(args.prompt, args.download_dir, args.workspace)))
    except BuildError as e:
        print('PROMPT_BUILDER FAIL ' + str(e))
        return 1
    except (KeyError, TypeError, AttributeError):
        print('PROMPT_BUILDER FAIL DEFINITION_INVALID')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

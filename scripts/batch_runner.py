#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/batch_runner.py
Canonical fixed-step batch runner (B-107).

The Macro Auditor delivers a prompt whose machine blocks describe one batch as data
(BATCH_SPEC_JSON, plus PLAN_JSON / ALLOWED_SCOPE_JSON / E24_EVIDENCE_JSON and any content
blocks). The Executor never writes or transcribes code: it runs one fixed command per step.

Usage (from the repository root):
  python scripts/batch_runner.py --task-id <TASK_ID> <step>
  python scripts/batch_runner.py --task-id <TASK_ID> timing

Prompt source: .git/<TASK_ID>-prompt.txt (created by scripts/prompt_intake.py).

Steps
  production: preflight setup [e24] apply [focused] generate precommit stage commit postcommit push
              (e24 when spec "e24" is true; focused when spec "focused" is not null)
  promotion:  preflight verify promote postmain
  timing:     prints TIMING and STATE and, when complete task-local step evidence
              exists, emits a one-time verified EXECUTOR_REPLY block. It never changes
              tracked files or the control state.

Invariants (fail closed; a failing step prints one "S1 <CODE> | step <name>" line and exits 1):
- .git/<TASK_ID>-control.json enforces the exact step order, each step exactly once, and locks the
  task after any failure. The control record binds the SHA-256 of the prompt and of this file; any
  later change to either is rejected (CONTROL_BINDING_DRIFT).
- preflight rejects a working-tree copy of this file that differs from the committed blob at HEAD.
- Every git call keeps stderr separate from stdout; path lists come only from NUL-separated stdout,
  so warnings such as CRLF conversion notices can never be parsed as paths.
- Author files are rebuilt only from declared sources (base blob, pinned blob, prompt block, or the
  verified current file in adopt mode) plus unique-anchor replacements, and must match the declared
  LF SHA-256 before anything is written.
- Author paths (which also bound the text operations and adopt hashes) are safe repository-relative
  POSIX paths: no drive letter or any other colon (also rejecting NTFS alternate data streams), no
  backslash, no leading '/', no empty, '.' or '..' segment, no segment ending in '.' or a space (Windows
  would alias it), no '.git' segment in any letter case, no control character, but .github and .gitignore
  are valid ordinary tracked paths; no generator output in any letter case, no Windows device-name segment (windows_device_segment: the part
  before the first '.', trailing spaces removed, equal in any letter case to CON, PRN, AUX, NUL, COM1-9,
  LPT1-9, or COM/LPT followed by a superscript one, two or three (U+00B9, U+00B2, U+00B3) as Microsoft
  lists them, or to COM0, LPT0, CONIN$ or CONOUT$ by project policy; so NUL.txt and aux.tar.gz are
  rejected too), and no two author paths equal apart from letter case
  (SPEC_AUTHOR_PATH_INVALID).
- Every author file is read (adopt sources and every worktree hash check) and written only through
  author_target: the work tree and the file's parent directory are resolved strictly, the resolved parent
  must equal the literal parent (no link or junction anywhere on the way, so neither a place outside the
  work tree nor .git or a generator output inside it can be reached), and the file must not be a link
  (AUTHOR_PATH_UNSAFE_TARGET; a resolution or access failure is the same stop; a missing parent is
  PARENT_DIRECTORY_MISSING). An existing file must also be a regular file with exactly one hard link
  (lstat st_nlink == 1): a hard-linked file shares its content with another name, possibly outside the work
  tree, which an in-place write would change too; a directory or other non-regular entry, a link count
  other than 1 (0 means it cannot be determined) and an lstat failure are the same stop. A missing file is
  a new author file. The check runs before the read child process starts and, in apply, for every target
  before the first write, so a rejected path leaves the work tree untouched. The writes themselves are not
  atomic as a set: a write that fails after the checks (for example an access error on a later target) can
  leave earlier author files already written; the step then stops and the task stays locked.
- Single-writer assumption: these checks hold for a work tree that nothing else changes while the batch
  runs (the Executor runs only the fixed commands). They are not concurrency isolation: another process
  could still replace a checked path before it is opened. Later steps re-verify the author hashes and the
  scope, which detects changed content but cannot prove who wrote it.
- Must-read closure (G4 slice 2): the rule files the Executor reads before any step are derived, not
  chosen. derive_must_read lists, at the binding commit (production: base_oid; promotion: candidate_oid),
  the kernel (AGENTS.md, PRINCIPLES.md and the always-read rules), the production rules, the path-bound
  rules (skills/ rules when any allowed path is under skills/) and every directory-scoped AGENTS.md on the
  way to an allowed path (root excluded), each with the LF SHA-256 of its blob. Every .md under .agents/rules/ at
  the binding commit must belong to one of these lists (MUST_READ_RULE_UNMAPPED), so a new rule file cannot
  be left out silently. The prompt carries the list as MUST_READ_JSON; preflight recomputes it and stops on
  any difference in commit, files, order or hash (MUST_READ_MISMATCH; a missing or invalid block is
  MUST_READ_BLOCK_INVALID). The numbered lines of the prompt's single formal must-read section (located by
  validate_prompt_manifest.extract_must_read_section: outside code fences, comments and machine blocks) must
  be exactly must_read_lines (the prompt file, then the derived files in order) and nothing else
  (MUST_READ_SECTION_MISMATCH), so what the Executor is told to read is the derived list. Preflight also reads
  every listed file in the work tree through author_target and requires its LF SHA-256 to equal the bound
  value (MUST_READ_WORKTREE_DRIFT), so an adopt start or a local edit of a rule file stops before any
  mutation. No rule is dropped from what earlier prompts listed.
- generate verifies the author hashes before it runs the two generators (GENERATE_AUTHOR_DRIFT), so no
  generator runs on drifted author content, and verifies them again afterwards.
- Bounded steps (focused and the three gates) run through scripts/bounded_process.py run_bounded, the
  same primitive the gate runner uses: output goes to temporary files (never pipes), the whole process
  tree is terminated on timeout, and the tree-kill status is reported in a fixed vocabulary. The
  captured output is written to the step's .git/<TASK_ID>-bounded-<stage>.txt record.
- Main advancement exists only in promotion specs: native pinned full-SHA refspec push with a
  single-use MAIN_EXACT_SHA authorization consumed by the repository pre-push hook.
- Only task artifacts with the .git/<TASK_ID>- prefix, the declared author paths and the two
  canonical generator outputs are written. Nothing is deleted, reset, stashed or force-pushed.
- Author content is re-verified at every step that can change it: working tree before staging,
  index blobs after staging, after the STAGED gate and immediately before the commit, and committed
  blobs after the commit.
- A failing child command adds one "S1_DETAIL exit=<code> class=<CLASS>" line after the S1 line. The
  class comes from a fixed vocabulary matched against the output; no output text is ever printed and
  anything unrecognised is DETAIL_UNAVAILABLE. Bounded-step summaries print the last line only when it
  has a fixed known shape (gate runner result, pytest totals); otherwise a fixed placeholder.
- Runner update (spec "runner_update": true, scripts/batch_runner.py declared as an author): the
  control record stays bound to the Base runner; after apply, a different runner file is accepted
  only if the Base blob of the runner hashes to the bound value and the file hashes to the declared
  author value. Every other runner change remains CONTROL_BINDING_DRIFT.
"""

import argparse
import ast
import codecs
import contextlib
import ctypes
import hashlib
import inspect
import json
import os
import re
import signal
import stat
import tempfile
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from bounded_process import run_bounded, KILL_GRACE_SECONDS  # noqa: E402 - shared bounded primitive
    from gate_runner import GATE_TIMEOUT_EXIT_CODE, STAGES as CANONICAL_GATES, stage_timeouts  # noqa: E402
    import gate_report  # noqa: E402 - fixed-shape S1 failed list, timeout progress and gate 4 group lines (alpha 1)
    import gate4_groups  # noqa: E402 - OUTPUT_FORM: the one pytest output form scripts/gate_report.py reads (alpha 1 R4)
    from validate_prompt_manifest import extract_must_read_section  # noqa: E402 - the validator's section rule
    from bundle_after_push import create_bundle, BundleFailure, preflight_remote_refs  # noqa: E402
    from s1_evidence import create_metadata, EvidenceError  # noqa: E402
    from s1_full_capture import create_full_capture, FullCaptureError  # noqa: E402
    from s1_draft import create_s1_draft, DraftError  # noqa: E402
finally:
    sys.path.pop(0)

SCHEMA_VERSION = 1
RUNNER_REL = 'scripts/batch_runner.py'
GENERATED = ('docs/fingerprints/exec-latest.json', 'docs/governance/execution-record.json')
AUTH_REL = '.git/hhai-sensitive-push-auth.json'
REPO = 'hhai0519/HH.AI_v2'
CI_INITIAL_DELAY_SECONDS = 360
CI_POLL_ATTEMPTS = 24
CI_POLL_INTERVAL_SECONDS = 60
CI_RATE_LIMIT_WAIT_BUDGET = 3660
MAX_RATE_LIMIT_WAITS_DISPLAY = 10
CI_RATE_LIMIT_UNTIL_RE = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$')
OID_RE = re.compile(r'^[0-9a-f]{40}$')
SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
TASK_RE = re.compile(r'^[A-Za-z0-9_-]+$')
BRANCH_RE = re.compile(r'^batch/[a-z0-9][a-z0-9._-]*$')
BLOCK_RE = re.compile(r'^[A-Z][A-Z0-9_]*$')
# Windows device names: Microsoft "Naming Files, Paths, and Namespaces" lists CON, PRN, AUX, NUL, COM1-9,
# LPT1-9, and COM/LPT followed by superscript digit 1, 2 or 3 (also followed by an extension);
# COM0, LPT0, CONIN$ and CONOUT$ are added by project policy.
WINDOWS_DEVICE_NAMES = frozenset(['CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$']
                                 + [p + d for p in ('COM', 'LPT') for d in '0123456789\u00b9\u00b2\u00b3'])
PY = sys.executable
# Failure classes: output text is matched but never printed. Order matters; the first match wins.
FAILURE_CLASSES = (
    ('PYTEST_MISMATCH', re.compile(r'(?m)^RUNTIME_MISMATCH PYTEST_MISMATCH\r?$')),
    ('PYTEST_UNAVAILABLE', re.compile(r'(?m)^RUNTIME_MISMATCH PYTEST_UNAVAILABLE\r?$')),
    ('NODE_MISSING', re.compile(r'(?m)^RUNTIME_MISMATCH NODE_MISSING\r?$')),
    ('NODE_RANGE_MISMATCH', re.compile(r'(?m)^RUNTIME_MISMATCH NODE_RANGE_MISMATCH\r?$')),
    ('ENGINES_UNSUPPORTED', re.compile(r'(?m)^RUNTIME_MISMATCH ENGINES_UNSUPPORTED\r?$')),
    ('PYTHON_ALIAS_FORBIDDEN', re.compile(r'(?m)^RUNTIME_MISMATCH PYTHON_ALIAS_FORBIDDEN\r?$')),
    ('NODE_ALIAS_FORBIDDEN', re.compile(r'(?m)^RUNTIME_MISMATCH NODE_ALIAS_FORBIDDEN\r?$')),
    ('PROCESS_NONZERO', re.compile(r'(?m)^RUNTIME_MISMATCH PROCESS_NONZERO\r?$')),
    ('PROCESS_UNAVAILABLE', re.compile(r'(?m)^RUNTIME_MISMATCH PROCESS_UNAVAILABLE\r?$')),
    ('SOURCE_INVALID', re.compile(r'(?m)^RUNTIME_MISMATCH SOURCE_INVALID\r?$')),
    ('SOURCE_UNREADABLE', re.compile(r'(?m)^RUNTIME_MISMATCH SOURCE_UNREADABLE\r?$')),
    ('PYTEST_PIN_INVALID', re.compile(r'(?m)^RUNTIME_MISMATCH PYTEST_PIN_INVALID\r?$')),
    ('NVMRC_INVALID', re.compile(r'(?m)^RUNTIME_MISMATCH NVMRC_INVALID\r?$')),
    ('ENGINES_INVALID', re.compile(r'(?m)^RUNTIME_MISMATCH ENGINES_INVALID\r?$')),
    ('NODE_VERSION_INVALID', re.compile(r'(?m)^RUNTIME_MISMATCH NODE_VERSION_INVALID\r?$')),
    ('PROCESS_OUTPUT_INVALID', re.compile(r'(?m)^RUNTIME_MISMATCH PROCESS_OUTPUT_INVALID\r?$')),
    ('SECRET_SCAN_BLOCK', re.compile(r'(?m)^SECRET_SCAN BLOCK\b|\[SECRET_SCAN BLOCK\]')),
    ('GIT_INDEX_LOCKED', re.compile(r'index\.lock')),
    ('GIT_REMOTE_REJECTED', re.compile(r'\[rejected\]|\[remote rejected\]|non-fast-forward|pre-receive hook declined')),
    ('GIT_AUTH_FAILED', re.compile(r'Authentication failed|could not read Username|Permission denied \(publickey')),
    ('NETWORK_UNAVAILABLE', re.compile(r'Could not resolve host|Failed to connect|Connection timed out|Connection refused')),
    ('ARTIFACT_HARDLINK_UNSAFE', re.compile(r'S1 TASK_ARTIFACT_SCOPE: Existing artifact hard-link count is unsafe')),
    ('ARTIFACT_REPARSE_POINT', re.compile(r'S1 TASK_ARTIFACT_SCOPE: Existing artifact is a reparse point')),
    ('ARTIFACT_SYMLINK', re.compile(r'S1 TASK_ARTIFACT_SCOPE: Existing artifact is a symlink')),
    ('ARTIFACT_NOT_REGULAR', re.compile(r'S1 TASK_ARTIFACT_SCOPE: Existing artifact is not a regular file')),
    ('GIT_DIR_LINK_OR_MISSING', re.compile(r'S1 TASK_ARTIFACT_SCOPE: Git directory does not exist or is a link/reparse point')),
    ('FILE_IN_USE', re.compile(r'being used by another process')),
    ('ACCESS_DENIED', re.compile(r'Permission denied|Access is denied')),
    ('SELFCHECK_SOURCE_MISSING', re.compile(r'SELFCHECK_SOURCE_MISSING')),
    ('SELFCHECK_ITEM_MISMATCH', re.compile(r'SELFCHECK_ITEM_MISMATCH')),
    ('SELFCHECK_CROSSCHECK_FAIL', re.compile(r'SELFCHECK_CROSSCHECK_FAIL')),
)
# Bounded summaries are printed only when the last line has one of these fixed shapes.
BUDGET_WARN_RE = re.compile(
    r'^GATE_BUDGET_WARN stage=(PRECOMMIT|STAGED|POSTCOMMIT) gate=([1-9][0-9]*) '
    r'elapsed=([0-9]+\.[0-9]{3}) limit=([1-9][0-9]*) pct=([0-9]+\.[0-9])$')


def checked_budget_warnings(output, expected_stage):
    """Fixed vocabulary only, validated against stage limits (no raw child output leakage)."""
    warnings = []
    seen = set()
    for line in output.splitlines():
        if not line.startswith('GATE_BUDGET_WARN'):
            continue
        m = BUDGET_WARN_RE.fullmatch(line)
        if not m or m.group(1) != expected_stage:
            raise Halt('GATE_BUDGET_WARN_INVALID')
        gate, elapsed, limit, pct = int(m.group(2)), float(m.group(3)), int(m.group(4)), float(m.group(5))
        budgets = stage_timeouts(expected_stage)
        if (gate in seen or gate > len(budgets) or limit != budgets[gate-1]
                or elapsed / limit < 0.69995 or abs(pct - 100 * elapsed / limit) > 0.055):
            raise Halt('GATE_BUDGET_WARN_INVALID')
        seen.add(gate)
        warnings.append(line)
    return warnings


SUMMARY_SHAPES = (
    re.compile(r'GATE_RUNNER (?:PASS|FAIL) stage=[A-Z]+'),
    re.compile(r'=* ?(?:\d+ (?:passed|failed|skipped|errors?|xfailed|xpassed|deselected|warnings?)(?:, )?)+'
               r' in \d+(?:\.\d+)?s(?: \(\d+:\d\d:\d\d\))? ?=*'),
)
PRODUCTION_STEPS = ('preflight', 'native_preview', 'setup', 'e24', 'apply', 'focused', 'generate', 'precommit', 'stage', 'commit',
                    'postcommit', 'push', 'bundle')
PROMOTION_STEPS = ('preflight', 'verify', 'promote', 'postmain')
# D9 batch 2 (TD-019): optional production-spec flags a runner declares. "w2_focused": false makes the runner on the
# user's workstation skip the focused step. Native preview and the batch simulator still rehearse it: the simulator
# marks every process it starts with SIM_ROOT_ENV (the variable gate_runner and native_preview already use to recognise
# a simulation), and derive_steps keeps the focused step whenever that variable is set. A spec may carry the flag only
# when its Base runner declares it here (verify_w2_focused_binding).
SPEC_FLAGS = ('w2_focused', 'prompt_brief')
RUNNER_CAPABILITIES = ('auto_resume',)
# Single-source timeout constants shared by step methods and step_timeout_limit (C2 / TD-230(3)).
RUN_DEFAULT_TIMEOUT = 600
RETURNCODE_DEFAULT_TIMEOUT = 300
GIT_BYTES_TIMEOUT = 120
ARTIFACT_GUARD_TIMEOUT = 120
REMOTE_PROBE_TIMEOUT = 60
FETCH_TIMEOUT = 300
PUSH_TIMEOUT = 600
COMMIT_TIMEOUT = 900
RUNTIME_READINESS_TIMEOUT = 50
REPLY_SELF_CHECK_TIMEOUT = 90
NATIVE_PREVIEW_INNER_TIMEOUT = 7200
UV_CHECK_TIMEOUT = 300
BUNDLE_GIT_TIMEOUT = 120
S1_CAPTURE_GIT_TIMEOUT = 180
S1_DRAFT_GIT_TIMEOUT = 30
STEP_S1_DIAG_OVERHEAD = 4 * S1_CAPTURE_GIT_TIMEOUT + S1_DRAFT_GIT_TIMEOUT + REPLY_SELF_CHECK_TIMEOUT
STEP_OUTER_MARGIN = 300
RUN_TOTAL_TIMEOUT_SECONDS = 14400
# TD-207: single source of truth for prompt_brief limits (enforced only at builder time per B1).
PROMPT_BRIEF_MAX_BYTES = 25000
PROMPT_BRIEF_MAX_LINES = 300
PROMPT_BRIEF_KEEP_BLOCKS = frozenset(('AUDITOR_SELFCHECK_JSON',))
PROMPT_BRIEF_BEGIN_RE = re.compile(r'^<<<BEGIN ([A-Z][A-Z0-9_]*)>>>$')
PROMPT_BRIEF_END_RE = re.compile(r'^<<<END ([A-Z][A-Z0-9_]*)>>>$')
SIM_ROOT_ENV = 'HHAI_BATCH_SIM_ROOT'
# The outer bounded envelope must dominate every inner gate, including each
# process-tree kill + reap grace. Pure derivation prevents silent drift.
GATE_MARGIN_SECONDS = 120


def expected_gate_limit(stage):
    budgets = stage_timeouts(stage)
    if len(budgets) != len(CANONICAL_GATES[stage]):
        raise ValueError('GATE_BUDGET_SHAPE_MISMATCH')
    return sum(budgets) + len(budgets) * 2 * KILL_GRACE_SECONDS + GATE_MARGIN_SECONDS


GATE_LIMITS = {stage: expected_gate_limit(stage) for stage in CANONICAL_GATES}


def validate_gate_limits(limits=GATE_LIMITS):
    if set(limits) != set(CANONICAL_GATES):
        return False
    return all(type(limits[stage]) is int and limits[stage] >= expected_gate_limit(stage)
               for stage in CANONICAL_GATES)

# Must-read closure (G4 slice 2). Changing these lists is a runner change (E27).
MUST_READ_KERNEL = ('AGENTS.md', 'PRINCIPLES.md', '.agents/rules/role-boundaries.md', '.agents/rules/git-and-reporting.md',
                    '.agents/rules/governance-gate-integrity.md', '.agents/rules/powershell-encoding-protocol.md')
MUST_READ_PRODUCTION = ('.agents/rules/prompt-preflight.md', '.agents/rules/secret-output-safety.md')
MUST_READ_BY_PREFIX = (('skills/', ('.agents/rules/skills-architecture.md', '.agents/rules/skill-engineering-guardrails.md')),)
RULES_DIR = '.agents/rules/'


PREVIEW_STOP_CODES = frozenset({
    'BASE_NOT_IN_SOURCE', 'NATIVE_PREVIEW_LAUNCH_FAILED',
    'NATIVE_PREVIEW_LOG_INVALID', 'NATIVE_PREVIEW_NONZERO', 'NATIVE_PREVIEW_SIM_IDENTITY',
    'NATIVE_PREVIEW_SOURCE_MODIFIED', 'NATIVE_PREVIEW_SOURCE_UNREADABLE',
    'NATIVE_PREVIEW_TEMP_OVERLAP', 'NATIVE_PREVIEW_TIMEOUT', 'NATIVE_PREVIEW_UV_CACHE_INCOMPLETE',
    'NATIVE_PREVIEW_UV_CACHE_INVALID', 'NATIVE_PREVIEW_UV_VERSION_MISMATCH', 'NATIVE_PREVIEW_WINDOWS_REQUIRED',
})


def preview_stop_code(exc):
    code = str(exc)
    return code if code in PREVIEW_STOP_CODES else 'NATIVE_PREVIEW_UNAVAILABLE'


class Halt(Exception):
    """A fail-closed stop; str() is a fixed code. detail is an optional fixed-vocabulary classification."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.detail = detail


def classify_failure(code, stderr, stdout):
    """Fixed one-line detail for a failed child command: exit code plus a class from FAILURE_CLASSES.

    The output is only matched, never echoed; anything unrecognised is DETAIL_UNAVAILABLE.
    """
    text = (stderr + b'\n' + stdout).decode('utf-8', 'replace')
    for name, pattern in FAILURE_CLASSES:
        if pattern.search(text):
            return 'exit=' + str(code) + ' class=' + name
    return 'exit=' + str(code) + ' class=DETAIL_UNAVAILABLE'


def bounded_summary(lines):
    """Last output line only when it has a fixed known shape; otherwise a fixed placeholder."""
    if not lines:
        return '(no output)'
    last = lines[-1].strip()
    if any(shape.fullmatch(last) for shape in SUMMARY_SHAPES):
        return last
    return '(summary withheld)'


# ---------------------------------------------------------------------------
# Process helpers: stdout and stderr are always separate; only stdout is parsed.
# ---------------------------------------------------------------------------

def child_env():
    env = dict(os.environ)
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    return env


def run(args, label, root, timeout=RUN_DEFAULT_TIMEOUT):
    try:
        r = subprocess.run(args, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=timeout, env=child_env())
    except subprocess.TimeoutExpired:
        raise Halt(label + '_TIMEOUT')
    except OSError:
        raise Halt(label + '_LAUNCH_FAILED')
    if r.returncode != 0:
        raise Halt(label, classify_failure(r.returncode, r.stderr, r.stdout))
    return r.stdout.decode('utf-8', 'replace')


def returncode(args, root, timeout=RETURNCODE_DEFAULT_TIMEOUT):
    try:
        return subprocess.run(args, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=timeout, env=child_env()).returncode
    except subprocess.TimeoutExpired:
        raise Halt('COMMAND_TIMEOUT')
    except OSError:
        raise Halt('COMMAND_LAUNCH_FAILED')


def git(root, *args, label='GIT_FAILED', timeout=RUN_DEFAULT_TIMEOUT):
    return run(['git', *args], label, root, timeout).strip()


def git_paths(root, *args):
    out = run(['git', *args], 'GIT_FAILED', root)
    return [p for p in out.split(chr(0)) if p]


def git_bytes(root, *args):
    try:
        r = subprocess.run(['git', *args], cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=GIT_BYTES_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        raise Halt('GIT_READ_FAILED')
    if r.returncode != 0:
        raise Halt('GIT_READ_FAILED')
    return r.stdout


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


_BRANCH_TOKEN_RE = re.compile(r'^[A-Za-z0-9._/-]+$')


def canonical_reply_block_sha256(lines_or_text):
    """Canonical UTF-8 SHA-256 for TD-132 reply block: CRLF->LF, strip trailing spaces/tabs."""
    if isinstance(lines_or_text, str):
        lines = lines_or_text.replace('\r\n', '\n').split('\n')
        if lines[-1] == '':
            lines = lines[:-1]
    else:
        lines = [line.replace('\r\n', '\n') for line in lines_or_text]
    normalized = [line.rstrip(' \t') for line in lines]
    return sha256_bytes(('\n'.join(normalized) + '\n').encode('utf-8'))


def git_blob_sha1(data):
    return hashlib.sha1(b'blob ' + str(len(data)).encode() + bytes([0]) + data).hexdigest()


def reject_duplicate_json_keys(pairs):
    """Fail closed for contradictory JSON records, including nested job objects.

    Share the same decoder policy between ci_status and the Q1-a candidate card.
    """
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError('CI_STATUS_DUPLICATE_JSON_KEY')
        obj[key] = value
    return obj


# ---------------------------------------------------------------------------
# Prompt blocks and batch specification
# ---------------------------------------------------------------------------

def prompt_lines(data):
    return data.decode('utf-8').replace(chr(13) + chr(10), chr(10)).split(chr(10))


def extract_block(lines, name):
    if not BLOCK_RE.match(name):
        raise Halt('BLOCK_NAME_INVALID')
    b = [i for i, s in enumerate(lines) if s == '<<<BEGIN ' + name + '>>>']
    e = [i for i, s in enumerate(lines) if s == '<<<END ' + name + '>>>']
    if not (len(b) == 1 and len(e) == 1 and b[0] < e[0]):
        raise Halt('BLOCK_BOUNDARY_INVALID')
    return chr(10).join(lines[b[0] + 1:e[0]])


def block_json(lines, name):
    try:
        return json.loads(extract_block(lines, name))
    except ValueError:
        raise Halt('BLOCK_JSON_INVALID')


def _require(cond, code):
    if not cond:
        raise Halt(code)


def windows_device_segment(seg):
    """True when Windows may treat the path segment as a device (see WINDOWS_DEVICE_NAMES)."""
    return seg.split('.', 1)[0].rstrip(' ').upper() in WINDOWS_DEVICE_NAMES


def safe_author_path(path):
    """True for a safe repository-relative POSIX author path (see the module invariants)."""
    if not isinstance(path, str) or not path or path.startswith('/') or ':' in path or '\\' in path:
        return False
    if any(ord(c) < 32 or ord(c) == 127 for c in path):
        return False
    for seg in path.split('/'):
        if seg in ('', '.', '..') or seg.endswith(('.', ' ')) or seg.lower() == '.git' or windows_device_segment(seg):
            return False
    return path.lower() not in {g.lower() for g in GENERATED}


def author_target(root, path):
    """Path of an author file whose parent chain contains no link and which, if it exists, is a regular file with
    exactly one hard link; stops otherwise (see the module invariants)."""
    parts = path.split('/')
    try:
        base = os.path.realpath(root, strict=True)
        literal_parent = os.path.join(base, *parts[:-1])
        resolved_parent = os.path.realpath(literal_parent, strict=True)
    except (FileNotFoundError, NotADirectoryError):
        raise Halt('PARENT_DIRECTORY_MISSING')
    except (OSError, ValueError, RuntimeError):
        raise Halt('AUTHOR_PATH_UNSAFE_TARGET')
    target = os.path.join(literal_parent, parts[-1])
    try:
        unsafe = os.path.normcase(resolved_parent) != os.path.normcase(literal_parent) or os.path.islink(target)
        is_dir = os.path.isdir(resolved_parent)
    except (OSError, ValueError):
        unsafe, is_dir = True, False
    if unsafe:
        raise Halt('AUTHOR_PATH_UNSAFE_TARGET')
    if not is_dir:
        raise Halt('PARENT_DIRECTORY_MISSING')
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return target
    except (OSError, ValueError):
        raise Halt('AUTHOR_PATH_UNSAFE_TARGET')
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise Halt('AUTHOR_PATH_UNSAFE_TARGET')
    return target


def production_branch_for_task(task_id):
    """The only valid branch of a production batch: batch/ plus the lowercase TASK_ID."""
    return 'batch/' + task_id.lower()


def promotion_task_for_branch(candidate_branch):
    """The only valid TASK_ID of a promotion of candidate_branch (same rule as promotion_template.auto_promotion)."""
    return 'PROMOTE-' + candidate_branch.removeprefix('batch/').upper().replace('.', '-')


def load_spec(lines, task_id):
    """Parse and validate BATCH_SPEC_JSON together with its paired blocks."""
    spec = block_json(lines, 'BATCH_SPEC_JSON')
    _require(isinstance(spec, dict) and spec.get('schema_version') == SCHEMA_VERSION, 'SPEC_SCHEMA_INVALID')
    _require(spec.get('task_id') == task_id and TASK_RE.fullmatch(task_id) is not None, 'SPEC_TASK_MISMATCH')
    _require(isinstance(spec.get('base_oid'), str) and OID_RE.match(spec['base_oid']), 'SPEC_BASE_INVALID')
    kind = spec.get('kind')
    if kind == 'readonly':
        # Declarative fixed probe only. No free-form shell or scripts.
        _require(set(spec) == {'schema_version', 'task_id', 'kind', 'base_oid',
                               'probe_id', 's1_task_id', 's1_base_oid',
                               'allowed_mutation_paths', 'required_mutation_paths',
                               'execution_record_required', 'external_artifact_write'},
                 'READONLY_SPEC_FIELDS')
        _require(spec['allowed_mutation_paths'] == 'NONE'
                 and spec['required_mutation_paths'] == 'NONE'
                 and spec['external_artifact_write'] == 'FORBIDDEN'
                 and spec['execution_record_required'] is False, 'READONLY_MUTATION_FORBIDDEN')
        _require(spec['probe_id'] == 'C9_RECOVERY_PREFLIGHT_V1'
                 and spec['s1_task_id'] == 'B119-N7N8-POSTMAIN-STATE-R1-261018'
                 and spec['s1_base_oid'] == 'fdd59488a0632d0654fc6a1251bba004502cef51',
                 'READONLY_PROBE_NOT_REGISTERED')
        _require(not any('<<<BEGIN READONLY_SCRIPT>>>' in x or
                         '<<<BEGIN READONLY_COMMAND>>>' in x for x in lines),
                 'READONLY_ARBITRARY_SCRIPT_FORBIDDEN')
        return spec
    rbs = spec.get('reply_block_sha')
    _require(rbs is None or rbs == 'required', 'SPEC_REPLY_BLOCK_SHA_INVALID')
    if kind == 'promotion':
        _require(isinstance(spec.get('candidate_oid'), str) and OID_RE.match(spec['candidate_oid']), 'SPEC_CANDIDATE_INVALID')
        _require(spec['candidate_oid'] != spec['base_oid'], 'SPEC_CANDIDATE_INVALID')
        _require(isinstance(spec.get('candidate_branch'), str) and BRANCH_RE.match(spec['candidate_branch']), 'SPEC_BRANCH_INVALID')
        _require(task_id == promotion_task_for_branch(spec['candidate_branch']), 'SPEC_BRANCH_TASK_MISMATCH')
        return spec
    _require(kind == 'production', 'SPEC_KIND_INVALID')
    _require(isinstance(spec.get('branch'), str) and BRANCH_RE.match(spec['branch']), 'SPEC_BRANCH_INVALID')
    _require(spec['branch'] == production_branch_for_task(task_id), 'SPEC_BRANCH_TASK_MISMATCH')
    msg = spec.get('commit_message')
    _require(isinstance(msg, str) and msg.strip() == msg and msg and chr(10) not in msg and len(msg) <= 120, 'SPEC_MESSAGE_INVALID')
    _require(isinstance(spec.get('e24'), bool), 'SPEC_E24_INVALID')
    focused = spec.get('focused')
    if focused is not None:
        _require(isinstance(focused, dict) and isinstance(focused.get('pytest_args'), list) and focused['pytest_args']
                 and all(isinstance(a, str) and a for a in focused['pytest_args'])
                 and isinstance(focused.get('limit_sec'), int) and 60 <= focused['limit_sec'] <= 3600, 'SPEC_FOCUSED_INVALID')
    if 'w2_focused' in spec:
        # Only false is meaningful (absent keeps the step), and it needs a focused selection to skip.
        _require(spec['w2_focused'] is False and focused is not None, 'SPEC_W2_FOCUSED_INVALID')
    if 'prompt_brief' in spec:
        _require(type(spec['prompt_brief']) is bool, 'SPEC_PROMPT_BRIEF_INVALID')
    start = spec.get('start')
    _require(isinstance(start, dict) and start.get('mode') in ('clean', 'adopt'), 'SPEC_START_INVALID')
    authors = spec.get('authors')
    _require(isinstance(authors, dict) and authors, 'SPEC_AUTHORS_INVALID')
    for path, entry in authors.items():
        _require(safe_author_path(path), 'SPEC_AUTHOR_PATH_INVALID')
        _require(sum(1 for p in authors if p.lower() == path.lower()) == 1, 'SPEC_AUTHOR_PATH_INVALID')
        _require(isinstance(entry, dict) and isinstance(entry.get('sha256'), str) and SHA256_RE.match(entry['sha256']), 'SPEC_AUTHOR_HASH_INVALID')
        src = entry.get('source')
        _require(isinstance(src, dict), 'SPEC_SOURCE_INVALID')
        if src.get('kind') == 'base':
            pass
        elif src.get('kind') == 'blob':
            _require(isinstance(src.get('oid'), str) and OID_RE.match(src['oid']), 'SPEC_SOURCE_INVALID')
        elif src.get('kind') == 'block':
            _require(isinstance(src.get('name'), str) and BLOCK_RE.match(src['name']) and src['name'] not in (
                'BATCH_SPEC_JSON', 'PLAN_JSON', 'ALLOWED_SCOPE_JSON', 'E24_EVIDENCE_JSON', 'MUST_READ_JSON', 'AUDITOR_SELFCHECK_JSON'), 'SPEC_SOURCE_INVALID')
        elif src.get('kind') == 'keep':
            _require(start['mode'] == 'adopt', 'SPEC_SOURCE_INVALID')
        else:
            raise Halt('SPEC_SOURCE_INVALID')
    ops = spec.get('ops')
    _require(isinstance(ops, list), 'SPEC_OPS_INVALID')
    for op in ops:
        _require(isinstance(op, dict) and op.get('path') in authors and isinstance(op.get('old'), str) and op['old']
                 and isinstance(op.get('new'), str), 'SPEC_OPS_INVALID')
        _require(authors[op['path']]['source']['kind'] != 'keep', 'SPEC_OPS_INVALID')
    if start['mode'] == 'adopt':
        _require(isinstance(start.get('start_branch'), str) and BRANCH_RE.match(start['start_branch'])
                 and start['start_branch'] != spec['branch'], 'SPEC_START_INVALID')
        adopt = start.get('adopt_hashes')
        _require(isinstance(adopt, dict) and adopt and set(adopt) <= set(authors)
                 and all(isinstance(v, str) and SHA256_RE.match(v) for v in adopt.values()), 'SPEC_START_INVALID')
        for path, entry in authors.items():
            if entry['source']['kind'] == 'keep':
                _require(adopt.get(path) == entry['sha256'], 'SPEC_START_INVALID')
    bundle_output = spec.get('bundle_output', False)
    _require(isinstance(bundle_output, bool), 'SPEC_BUNDLE_OUTPUT_INVALID')
    runner_update = spec.get('runner_update', False)
    _require(isinstance(runner_update, bool), 'SPEC_RUNNER_UPDATE_INVALID')
    _require(runner_update == (RUNNER_REL in authors), 'SPEC_RUNNER_UPDATE_UNDECLARED')
    if runner_update:
        _require(authors[RUNNER_REL]['source']['kind'] != 'keep', 'SPEC_RUNNER_UPDATE_INVALID')
    allowed = sorted(set(authors) | set(GENERATED))
    plan = block_json(lines, 'PLAN_JSON')
    _require(isinstance(plan, dict) and plan.get('task_id') == task_id and plan.get('base_oid') == spec['base_oid'], 'PLAN_BINDING_INVALID')
    _require(sorted(plan.get('allowed_paths') or []) == allowed and sorted(plan.get('required_paths') or []) == allowed, 'PLAN_SCOPE_MISMATCH')
    preview = spec.get('native_preview', False)
    _require(type(preview) is bool and (not preview or native_preview_required(allowed)), 'NATIVE_PREVIEW_SPEC_INVALID')
    if spec['e24']:
        scope = block_json(lines, 'ALLOWED_SCOPE_JSON')
        _require(isinstance(scope, dict) and sorted(scope.get('allowed_scope') or []) == allowed, 'E24_SCOPE_MISMATCH')
        evidence = block_json(lines, 'E24_EVIDENCE_JSON')
        _require(isinstance(evidence, dict) and evidence.get('base_oid') == spec['base_oid'], 'E24_BINDING_DRIFT')
    return spec


def must_read_commit(spec):
    return spec['candidate_oid'] if spec['kind'] == 'promotion' else spec['base_oid']


def derive_must_read(root, spec):
    """Ordered must-read list with blob hashes at the binding commit (see the module invariants)."""
    commit = must_read_commit(spec)
    tracked = set(git_paths(root, 'ls-tree', '-r', '-z', '--name-only', commit))
    mapped = set(MUST_READ_KERNEL) | set(MUST_READ_PRODUCTION) | {r for _, rules in MUST_READ_BY_PREFIX for r in rules}
    rules = {p for p in tracked if p.startswith(RULES_DIR) and p.endswith('.md')}
    if not rules <= mapped:
        raise Halt('MUST_READ_RULE_UNMAPPED')
    paths = list(MUST_READ_KERNEL)
    if spec['kind'] == 'readonly':
        paths += ['scripts/readonly_probe.py', 'scripts/prompt_builder.py',
                  'scripts/batch_runner.py', 'scripts/c9_base_guard.py',
                  'scripts/c9_local_history_guard.py', 'scripts/c9_s1_capture_guard.py',
                  'scripts/s1_evidence.py', 'scripts/s1_full_capture.py']
    if spec['kind'] == 'production':
        allowed = allowed_paths(spec)
        paths += list(MUST_READ_PRODUCTION)
        for prefix, extra in MUST_READ_BY_PREFIX:
            if any(p.startswith(prefix) for p in allowed):
                paths += list(extra)
        scoped = set()
        for p in allowed:
            parts = p.split('/')[:-1]
            for i in range(1, len(parts) + 1):
                candidate = '/'.join(parts[:i]) + '/AGENTS.md'
                if candidate in tracked:
                    scoped.add(candidate)
        paths += sorted(scoped)
    files, seen = [], set()
    for p in paths:
        if p in seen:
            continue
        seen.add(p)
        if p not in tracked:
            raise Halt('MUST_READ_FILE_MISSING')
        data = git_bytes(root, 'cat-file', 'blob', commit + ':' + p)
        files.append({'path': p, 'sha256': sha256_bytes(data.replace(b'\r\n', b'\n'))})
    return {'schema_version': 1, 'commit': commit, 'files': files}


MUST_READ_ITEM_LINE = re.compile(r'^\s*\d+\.\s')


def must_read_lines(task_id, closure, *, prompt_brief=False):
    """The exact numbered lines of the must-read section: brief/prompt file, then derived files in order."""
    if prompt_brief:
        first = (
            '1. .git/' + task_id + '-brief.txt（本提示詞閱讀用副本，由 prompt_intake 自同份 SHA-256 驗證之 '
            '.git/' + task_id + '-prompt.txt 決定性產出；授權、runner 執行與上下文遺失恢復唯一來源仍為 '
            '.git/' + task_id + '-prompt.txt）'
        )
    else:
        first = '1. .git/' + task_id + '-prompt.txt（本提示詞；機器區塊由 runner 使用，確認存在即可）'
    return [first] + [str(i) + '. ' + f['path'] for i, f in enumerate(closure['files'], start=2)]


def check_must_read(root, spec, lines):
    """MUST_READ_JSON equals the derived closure, the formal section lists exactly it (see the module invariants)."""
    try:
        declared = json.loads(extract_block(lines, 'MUST_READ_JSON'))
    except (ValueError, Halt):
        raise Halt('MUST_READ_BLOCK_INVALID')
    if not isinstance(declared, dict):
        raise Halt('MUST_READ_BLOCK_INVALID')
    derived = derive_must_read(root, spec)
    if declared != derived:
        raise Halt('MUST_READ_MISMATCH')
    try:
        ok, _, section = extract_must_read_section(chr(10).join(lines))
    except Exception:
        ok = False
    if not ok:
        raise Halt('MUST_READ_SECTION_MISMATCH')
    items = [s for s in section.split(chr(10)) if MUST_READ_ITEM_LINE.match(s)]
    if items != must_read_lines(spec['task_id'], derived, prompt_brief=(spec.get('prompt_brief') is True)):
        raise Halt('MUST_READ_SECTION_MISMATCH')


def check_must_read_worktree(root, closure):
    """Every listed file in the work tree, read through author_target, has the bound LF SHA-256."""
    for f in closure['files']:
        try:
            with open(author_target(root, f['path']), 'rb') as fh:
                data = fh.read()
        except OSError:
            raise Halt('MUST_READ_WORKTREE_DRIFT')
        if sha256_bytes(data.replace(b'\r\n', b'\n')) != f['sha256']:
            raise Halt('MUST_READ_WORKTREE_DRIFT')


# Only these reviewed prose-only surfaces may omit native rehearsal. Files outside
# this allowlist (including unknown docs directories and generated lookalikes) require it.
NATIVE_PREVIEW_DOCS = frozenset(('docs/TASKBOARD.md', 'docs/refactor-backlog.md', 'docs/AUDIT-LOG.md',
                                 'docs/EXEC-LOG.md', 'README.md', 'docs/ARCHIVE-INDEX.md'))


def native_preview_required(plan_paths):
    return bool(set(plan_paths) - set(GENERATED) - NATIVE_PREVIEW_DOCS)


def base_supports_native_preview(root, base_oid):
    return runner_declares_native_preview(git_bytes(root, 'cat-file', 'blob', base_oid + ':' + RUNNER_REL))


def runner_declares_native_preview(blob):
    try:
        for node in ast.parse(blob).body:
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'PRODUCTION_STEPS'):
                steps = ast.literal_eval(node.value)
                if isinstance(steps, tuple) and all(isinstance(step, str) for step in steps):
                    return 'native_preview' in steps
    except (SyntaxError, ValueError):
        pass
    raise Halt('NATIVE_PREVIEW_BASE_STEPS_INVALID')


def verify_preview_binding(root, spec):
    required = (native_preview_required(allowed_paths(spec))
                and base_supports_native_preview(root, spec['base_oid']))
    _require(spec.get('native_preview', False) == required, 'NATIVE_PREVIEW_SPEC_MISMATCH')


def ci_status_timeout(attempts, interval, initial_delay=0, rate_limit_wait_budget=0):
    """Single timeout derivation shared by Batch.ci_status and step_inner_timeout_budget (C2)."""
    return min(initial_delay + attempts * (interval + 60) + 120, 1920) + rate_limit_wait_budget


def runner_declares_auto_resume(blob):
    """True when the runner source declares RUNNER_CAPABILITIES as a literal tuple containing 'auto_resume'."""
    try:
        for node in ast.parse(blob).body:
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'RUNNER_CAPABILITIES'):
                caps = ast.literal_eval(node.value)
                if isinstance(caps, tuple) and all(isinstance(c, str) for c in caps):
                    return 'auto_resume' in caps
                raise Halt('RUNNER_CAPABILITIES_BASE_INVALID')
    except (SyntaxError, ValueError):
        raise Halt('RUNNER_CAPABILITIES_BASE_INVALID') from None
    return False


def base_supports_auto_resume(root, base_oid):
    return runner_declares_auto_resume(git_bytes(root, 'cat-file', 'blob', base_oid + ':' + RUNNER_REL))


def step_inner_timeout_budget(step, spec=None):
    """Worst-case inner timeout sum for every known step plus timing (C2); unknown steps fail closed."""
    if step == 'focused':
        focused = spec.get('focused') if isinstance(spec, dict) else None
        limit_sec = focused.get('limit_sec') if isinstance(focused, dict) else None
        if type(limit_sec) is not int or limit_sec <= 0:
            raise Halt('UNKNOWN_STEP_TIMEOUT')
        return limit_sec + 2 * KILL_GRACE_SECONDS + RUN_DEFAULT_TIMEOUT
    table = {
        'preflight': (GIT_FSCK_TIMEOUT_SECONDS + REMOTE_PROBE_TIMEOUT + RUNTIME_READINESS_TIMEOUT
                      + 3 * RUN_DEFAULT_TIMEOUT + 2 * BUNDLE_GIT_TIMEOUT + 2 * UV_CHECK_TIMEOUT),
        'native_preview': NATIVE_PREVIEW_INNER_TIMEOUT + 2 * UV_CHECK_TIMEOUT,
        'setup': FETCH_TIMEOUT + RETURNCODE_DEFAULT_TIMEOUT + REMOTE_PROBE_TIMEOUT + RUN_DEFAULT_TIMEOUT,
        'e24': 2 * ARTIFACT_GUARD_TIMEOUT + RUN_DEFAULT_TIMEOUT,
        'apply': ARTIFACT_GUARD_TIMEOUT + RUN_DEFAULT_TIMEOUT,
        'generate': 3 * RUN_DEFAULT_TIMEOUT,
        'precommit': GATE_LIMITS['PRECOMMIT'] + 2 * KILL_GRACE_SECONDS + RUN_DEFAULT_TIMEOUT,
        'stage': GATE_LIMITS['STAGED'] + 2 * KILL_GRACE_SECONDS + 2 * RUN_DEFAULT_TIMEOUT,
        'commit': COMMIT_TIMEOUT + RUN_DEFAULT_TIMEOUT,
        'postcommit': GATE_LIMITS['POSTCOMMIT'] + 2 * KILL_GRACE_SECONDS + RUN_DEFAULT_TIMEOUT,
        'push': (6 * RUN_DEFAULT_TIMEOUT + FETCH_TIMEOUT + PUSH_TIMEOUT + REMOTE_PROBE_TIMEOUT
                 + ci_status_timeout(CI_POLL_ATTEMPTS, CI_POLL_INTERVAL_SECONDS,
                                     CI_INITIAL_DELAY_SECONDS, CI_RATE_LIMIT_WAIT_BUDGET)),
        'bundle': 2 * REMOTE_PROBE_TIMEOUT + 4 * BUNDLE_GIT_TIMEOUT + 4 * ARTIFACT_GUARD_TIMEOUT,
        'verify': (FETCH_TIMEOUT + 2 * REMOTE_PROBE_TIMEOUT + 120 + RUN_DEFAULT_TIMEOUT
                   + ci_status_timeout(3, 10, 0, CI_RATE_LIMIT_WAIT_BUDGET)),
        'promote': 3 * RUN_DEFAULT_TIMEOUT + 3 * REMOTE_PROBE_TIMEOUT + PUSH_TIMEOUT,
        'postmain': REMOTE_PROBE_TIMEOUT + ci_status_timeout(
            CI_POLL_ATTEMPTS, CI_POLL_INTERVAL_SECONDS, CI_INITIAL_DELAY_SECONDS, CI_RATE_LIMIT_WAIT_BUDGET),
        'timing': REPLY_SELF_CHECK_TIMEOUT + ARTIFACT_GUARD_TIMEOUT + 2 * GIT_BYTES_TIMEOUT,
    }
    if step not in table:
        raise Halt('UNKNOWN_STEP_TIMEOUT')
    return table[step]


def step_timeout_limit(step, spec=None):
    """Outer step limit strictly above the step's worst-case inner timeout sum plus diagnostics and margin."""
    inner = step_inner_timeout_budget(step, spec)
    return inner + (0 if step == 'timing' else STEP_S1_DIAG_OVERHEAD) + STEP_OUTER_MARGIN


def runner_declares_spec_flag(blob, flag):
    """True when the runner source assigns SPEC_FLAGS as a literal tuple of strings containing the flag.

    A runner without SPEC_FLAGS (older Base) declares nothing; a SPEC_FLAGS that is not such a literal is refused.
    """
    try:
        for node in ast.parse(blob).body:
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'SPEC_FLAGS'):
                flags = ast.literal_eval(node.value)
                if isinstance(flags, tuple) and all(isinstance(f, str) for f in flags):
                    return flag in flags
                raise Halt('SPEC_FLAGS_BASE_INVALID')
    except (SyntaxError, ValueError):
        raise Halt('SPEC_FLAGS_BASE_INVALID') from None
    return False


def base_supports_w2_focused(root, base_oid):
    return runner_declares_spec_flag(git_bytes(root, 'cat-file', 'blob', base_oid + ':' + RUNNER_REL), 'w2_focused')


def w2_focused_required(root, spec):
    """The flag is required exactly when the Base runner declares it and the batch has a focused selection."""
    return spec.get('focused') is not None and base_supports_w2_focused(root, spec['base_oid'])


def verify_w2_focused_binding(root, spec):
    expected = w2_focused_required(root, spec)
    _require(('w2_focused' in spec) == expected, 'W2_FOCUSED_SPEC_MISMATCH')


def base_supports_prompt_brief(root, base_oid):
    return runner_declares_spec_flag(git_bytes(root, 'cat-file', 'blob', base_oid + ':' + RUNNER_REL), 'prompt_brief')


def verify_prompt_brief_binding(root, spec):
    expected = base_supports_prompt_brief(root, spec['base_oid'])
    _require(('prompt_brief' in spec) == expected, 'PROMPT_BRIEF_SPEC_MISMATCH')


def _extract_named_segment(text, begin_marker, end_marker):
    b = text.find(begin_marker)
    e = text.find(end_marker)
    if b < 0 and e < 0:
        return None
    if b < 0 or e < b:
        raise Halt('PROMPT_BRIEF_SECTION8_DRIFT')
    return text[b:e + len(end_marker)]


def derive_prompt_brief(data, task_id):
    """Deterministically derive Executor reading brief from a production prompt (no size cap here; builder owns cap)."""
    if not isinstance(data, (bytes, bytearray)) or b'\r' in data:
        raise Halt('PROMPT_BRIEF_CRLF')
    try:
        text = bytes(data).decode('utf-8')
    except UnicodeDecodeError:
        raise Halt('PROMPT_BRIEF_ENCODING') from None
    lines = text.split('\n')
    out = []
    outside = []
    seen = set()
    spec_obj = None
    in_name = None
    inner = []
    for ln in lines:
        if in_name is not None:
            end_m = PROMPT_BRIEF_END_RE.match(ln)
            if end_m is not None:
                if end_m.group(1) != in_name:
                    raise Halt('PROMPT_BRIEF_BLOCK_MALFORMED')
                payload_bytes = '\n'.join(inner).encode('utf-8')
                if in_name == 'BATCH_SPEC_JSON':
                    try:
                        spec_obj = json.loads(payload_bytes.decode('utf-8'))
                    except (ValueError, UnicodeDecodeError):
                        raise Halt('PROMPT_BRIEF_SPEC_INVALID') from None
                if in_name in PROMPT_BRIEF_KEEP_BLOCKS:
                    out.append('<<<BEGIN ' + in_name + '>>>')
                    out.extend(inner)
                    out.append(ln)
                else:
                    out.append(
                        '<<<OMITTED_MACHINE_BLOCK name=' + in_name
                        + ' lines=' + str(len(inner))
                        + ' bytes=' + str(len(payload_bytes))
                        + ' sha256=' + sha256_bytes(payload_bytes)
                        + ' source=.git/' + task_id + '-prompt.txt>>>'
                    )
                in_name = None
                inner = []
                continue
            if PROMPT_BRIEF_BEGIN_RE.match(ln):
                raise Halt('PROMPT_BRIEF_BLOCK_NESTED')
            inner.append(ln)
            continue
        m = PROMPT_BRIEF_BEGIN_RE.match(ln)
        if m:
            name = m.group(1)
            if name in seen:
                raise Halt('PROMPT_BRIEF_BLOCK_DUPLICATE')
            seen.add(name)
            in_name = name
            inner = []
            continue
        if PROMPT_BRIEF_END_RE.match(ln):
            raise Halt('PROMPT_BRIEF_BLOCK_MALFORMED')
        out.append(ln)
        outside.append(ln)
    if in_name is not None:
        raise Halt('PROMPT_BRIEF_BLOCK_MALFORMED')
    if not isinstance(spec_obj, dict) or spec_obj.get('kind') != 'production' or spec_obj.get('task_id') != task_id:
        raise Halt('PROMPT_BRIEF_SPEC_INVALID')
    if spec_obj.get('prompt_brief') is not True:
        raise Halt('PROMPT_BRIEF_DISABLED')
    brief_text = '\n'.join(out)
    outside_text = '\n'.join(outside)
    for bm, em in (
        ('BEGIN_HHAI_PROMPT_MANIFEST', 'END_HHAI_PROMPT_MANIFEST'),
        ('BEGIN_HHAI_EXECUTION_CONTRACT', 'END_HHAI_EXECUTION_CONTRACT'),
    ):
        orig_seg = _extract_named_segment(outside_text, bm, em)
        if orig_seg is None and (bm in text or em in text):
            raise Halt('PROMPT_BRIEF_SECTION8_DRIFT')
        if _extract_named_segment(brief_text, bm, em) != orig_seg:
            raise Halt('PROMPT_BRIEF_SECTION8_DRIFT')
    return brief_text.encode('utf-8')


def rehearsal_spec(spec):
    """The spec as the simulator's own process lists its steps: the focused step is kept (its child processes get the
    same result from SIM_ROOT_ENV)."""
    return {k: v for k, v in spec.items() if k != 'w2_focused'}


def derive_steps(spec):
    if spec['kind'] == 'readonly':
        return []  # No runner steps, no control artifact: explicit fail-closed non-executable kind.
    if spec['kind'] == 'promotion':
        return list(PROMOTION_STEPS)
    steps = list(PRODUCTION_STEPS)
    if not spec.get('native_preview', False):
        steps.remove('native_preview')
    if not spec['e24']:
        steps.remove('e24')
    if spec.get('focused') is None or (spec.get('w2_focused') is False and SIM_ROOT_ENV not in os.environ):
        steps.remove('focused')
    if not spec.get('bundle_output', False):
        steps.remove('bundle')
    return steps


def allowed_paths(spec):
    return sorted(set(spec['authors']) | set(GENERATED))


# ---------------------------------------------------------------------------
# Author content
# ---------------------------------------------------------------------------

def apply_ops(texts, ops):
    for op in ops:
        text = texts[op['path']]
        if text.count(op['old']) != 1:
            raise Halt('ANCHOR_NOT_UNIQUE')
        texts[op['path']] = text.replace(op['old'], op['new'])
    return texts


def source_text(root, spec, lines, path):
    src = spec['authors'][path]['source']
    kind = src['kind']
    if kind == 'base':
        data = git_bytes(root, 'cat-file', 'blob', spec['base_oid'] + ':' + path)
    elif kind == 'blob':
        data = git_bytes(root, 'cat-file', 'blob', src['oid'])
        if git_blob_sha1(data) != src['oid']:
            raise Halt('SOURCE_BLOB_MISMATCH')
    elif kind == 'block':
        return extract_block(lines, src['name']) + chr(10)
    else:
        with open(author_target(root, path), 'rb') as f:
            data = f.read()
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        raise Halt('SOURCE_NOT_UTF8')
    if chr(13) in text:
        raise Halt('CRLF_INPUT')
    return text


def build_authors(root, spec, lines):
    texts = {path: source_text(root, spec, lines, path) for path in sorted(spec['authors'])}
    apply_ops(texts, spec['ops'])
    for path, text in texts.items():
        if sha256_bytes(text.encode('utf-8')) != spec['authors'][path]['sha256']:
            raise Halt('PREWRITE_HASH_MISMATCH')
    return texts


def verify_hashes(root, table, label):
    # Canonical LF-normalized comparison (CRLF -> LF) by the repository verification primitive.
    # Every path passes author_target before any child process reads it.
    for path in sorted(table):
        author_target(root, path)
    for path in sorted(table):
        run([PY, 'scripts/verification_primitives.py', 'sha256', '--file', path, '--expect-lf', table[path]], label, root)


def final_hashes(spec):
    return {path: entry['sha256'] for path, entry in spec['authors'].items()}


def verify_blob_hashes(root, table, rev, label):
    """Compare LF-normalized SHA-256 of each blob at rev ('' = index, 'HEAD' = commit) with table."""
    for path in sorted(table):
        data = git_bytes(root, 'cat-file', 'blob', rev + ':' + path)
        if sha256_bytes(data.replace(b'\r\n', b'\n')) != table[path]:
            raise Halt(label)


# ---------------------------------------------------------------------------
# Working tree state
# ---------------------------------------------------------------------------

def changed_paths(root, base):
    tracked = git_paths(root, 'diff', '--name-only', '-z', base)
    untracked = git_paths(root, 'ls-files', '--others', '--exclude-standard', '-z')
    return sorted(set(tracked) | set(untracked))


def staged_paths(root):
    return sorted(set(git_paths(root, 'diff', '--cached', '--name-only', '-z')))


def status_lines(root):
    return [x for x in git(root, '--no-optional-locks', 'status', '--porcelain=v1', '--untracked-files=all').split(chr(10)) if x.strip()]


def _safe_branch_token(value):
    if value == '':
        return 'DETACHED'
    if isinstance(value, str) and _BRANCH_TOKEN_RE.fullmatch(value) is not None:
        return value
    return 'UNKNOWN'


def _head_drift_detail(root, expected_oid, expected_branch=None, actual_oid=None, actual_branch=None):
    exp = expected_oid if isinstance(expected_oid, str) and OID_RE.fullmatch(expected_oid) is not None else 'UNAVAILABLE'
    if actual_oid is None:
        try:
            actual_oid = git(root, 'rev-parse', 'HEAD')
        except (Halt, OSError):
            actual_oid = ''
    act = actual_oid if isinstance(actual_oid, str) and OID_RE.fullmatch(actual_oid) is not None else 'UNAVAILABLE'
    detail = f'expected={exp} actual={act}'
    if expected_branch is not None:
        if actual_branch is None:
            try:
                actual_branch = git(root, 'branch', '--show-current')
            except (Halt, OSError):
                actual_branch = None
        detail += f' expected_branch={_safe_branch_token(expected_branch)} actual_branch={_safe_branch_token(actual_branch)}'
    return detail


def expect_head_clean(root, head, label):
    actual = git(root, 'rev-parse', 'HEAD')
    if actual != head:
        raise Halt(label + '_HEAD_DRIFT', _head_drift_detail(root, head, actual_oid=actual))
    if status_lines(root):
        raise Halt(label + '_DIRTY')


def _expect_head_branch(root, spec, label):
    actual_oid = git(root, 'rev-parse', 'HEAD')
    actual_branch = git(root, 'branch', '--show-current')
    if actual_oid != spec['base_oid'] or actual_branch != spec['branch']:
        raise Halt(label + '_HEAD_DRIFT', _head_drift_detail(
            root, spec['base_oid'], spec['branch'], actual_oid=actual_oid, actual_branch=actual_branch))


def expect_scope(root, spec, label, exact):
    _expect_head_branch(root, spec, label)
    actual = changed_paths(root, spec['base_oid'])
    allowed = allowed_paths(spec)
    if exact and actual != allowed:
        raise Halt(label + '_SCOPE_MISMATCH')
    if not set(actual) <= set(allowed):
        raise Halt(label + '_SCOPE_DRIFT')


def expect_adopt_scope(root, spec, label):
    """Adopt start: changes stay inside the allowed set and include every adopted file.

    A stop before generate leaves the generator outputs unchanged, a later stop leaves them changed;
    both are accepted because generate rewrites them and then requires the exact allowed set.
    """
    actual = set(changed_paths(root, spec['base_oid']))
    if not actual <= set(allowed_paths(spec)):
        raise Halt(label + '_SCOPE_DRIFT')
    if not set(spec['start']['adopt_hashes']) <= actual:
        raise Halt(label + '_SCOPE_MISMATCH')


SYNC_CLIENT_PREFIXES = ('googledrivefs',)
_TH32CS_SNAPPROCESS = 0x00000002
_ERROR_NO_MORE_FILES = 18
_WIN_MAX_PATH = 260
_REPARSE_ATTR = stat.FILE_ATTRIBUTE_REPARSE_POINT
HYGIENE_SKIP_DIRS = frozenset({'.venv', 'node_modules'})
HYGIENE_BUDGET_SECONDS = 30.0
GIT_FSCK_TIMEOUT_SECONDS = 60
PRECONTROL_SYNC_CODES = frozenset({
    'SYNC_CLIENT_RUNNING', 'SYNC_CLIENT_PROBE_FAILED', 'W2_DESKTOP_INI_FOUND',
    'W2_HARDLINK_FOUND', 'W2_REPARSE_FOUND', 'W2_HYGIENE_READ_FAILED',
    'W2_GIT_FSCK_FAILED', 'W2_GIT_FSCK_TIMEOUT',
})


def _list_windows_process_entries(kernel32=None, *, get_last_error=None, set_last_error=None):
    from ctypes import wintypes

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ('dwSize', wintypes.DWORD),
            ('cntUsage', wintypes.DWORD),
            ('th32ProcessID', wintypes.DWORD),
            ('th32DefaultHeapID', ctypes.c_size_t),
            ('th32ModuleID', wintypes.DWORD),
            ('cntThreads', wintypes.DWORD),
            ('th32ParentProcessID', wintypes.DWORD),
            ('pcPriClassBase', wintypes.LONG),
            ('dwFlags', wintypes.DWORD),
            ('szExeFile', wintypes.WCHAR * _WIN_MAX_PATH),
        ]

    if kernel32 is None:
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        kernel32.Process32FirstW.restype = wintypes.BOOL
        kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        kernel32.Process32NextW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
    snap = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        raise Halt('SYNC_CLIENT_PROBE_FAILED')
    entries = []
    try:
        err_get = get_last_error if get_last_error is not None else ctypes.get_last_error
        err_set = set_last_error if set_last_error is not None else ctypes.set_last_error
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        err_set(0)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        if not ok:
            raise Halt('SYNC_CLIENT_PROBE_FAILED')
        while ok:
            entries.append((int(entry.th32ProcessID), str(entry.szExeFile)))
            err_set(0)
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
        if err_get() != _ERROR_NO_MORE_FILES:
            raise Halt('SYNC_CLIENT_PROBE_FAILED')
    finally:
        kernel32.CloseHandle(snap)
    return tuple(entries)


def _list_posix_process_entries(proc_root='/proc'):
    try:
        names = os.listdir(proc_root)
    except OSError:
        raise Halt('SYNC_CLIENT_PROBE_FAILED') from None
    entries = []
    for pid_str in names:
        if not pid_str.isdigit():
            continue
        try:
            with open(os.path.join(proc_root, pid_str, 'comm'), 'rb') as fh:
                comm = fh.read(256).decode('utf-8', 'replace').strip()
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        except OSError:
            raise Halt('SYNC_CLIENT_PROBE_FAILED') from None
        entries.append((int(pid_str), comm))
    return tuple(entries)


def list_running_process_entries():
    return _list_windows_process_entries() if os.name == 'nt' else _list_posix_process_entries()


_PROCESS_PROBE = None


def check_sync_client_stopped(probe=None, *, self_pid=None):
    fn = (_PROCESS_PROBE or list_running_process_entries) if probe is None else probe
    try:
        entries = fn()
    except Halt:
        raise
    except Exception:
        raise Halt('SYNC_CLIENT_PROBE_FAILED') from None
    if not isinstance(entries, (list, tuple)):
        raise Halt('SYNC_CLIENT_PROBE_FAILED')
    expected_pid = os.getpid() if self_pid is None else self_pid
    saw_self = False
    running = False
    for item in entries:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise Halt('SYNC_CLIENT_PROBE_FAILED')
        pid, name = item
        if type(pid) is not int or pid < 0 or not isinstance(name, str) or not name.strip():
            raise Halt('SYNC_CLIENT_PROBE_FAILED')
        if pid == expected_pid:
            saw_self = True
        if name.strip().lower().removesuffix('.exe').startswith(SYNC_CLIENT_PREFIXES):
            running = True
    if not saw_self:
        raise Halt('SYNC_CLIENT_PROBE_FAILED')
    if running:
        raise Halt('SYNC_CLIENT_RUNNING')


def _is_reparse_or_link(st):
    attrs = getattr(st, 'st_file_attributes', None)
    return (
        stat.S_ISLNK(st.st_mode)
        or getattr(st, 'st_reparse_tag', 0) != 0
        or (attrs is not None and bool(attrs & _REPARSE_ATTR))
    )


def _verify_regular_unlinked_file(path, code='ARTIFACT_POSTWRITE_TAMPERED'):
    try:
        st = os.lstat(path)
    except OSError:
        raise Halt(code) from None
    if _is_reparse_or_link(st) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise Halt(code)


def check_worktree_sync_hygiene(root, *, budget_sec=HYGIENE_BUDGET_SECONDS, fsck_timeout=GIT_FSCK_TIMEOUT_SECONDS):
    start = time.monotonic()
    try:
        root_st = os.lstat(root)
    except OSError:
        raise Halt('W2_HYGIENE_READ_FAILED') from None
    if _is_reparse_or_link(root_st):
        raise Halt('W2_REPARSE_FOUND')
    if not stat.S_ISDIR(root_st.st_mode):
        raise Halt('W2_HYGIENE_READ_FAILED')
    walk_errors = []
    files_checked = 0
    for cur, dnames, fnames in os.walk(root, topdown=True, onerror=walk_errors.append, followlinks=False):
        if walk_errors:
            raise Halt('W2_HYGIENE_READ_FAILED')
        keep = []
        for d in sorted(dnames):
            if d in HYGIENE_SKIP_DIRS:
                continue
            try:
                dst = os.lstat(os.path.join(cur, d))
            except OSError:
                raise Halt('W2_HYGIENE_READ_FAILED') from None
            if _is_reparse_or_link(dst):
                raise Halt('W2_REPARSE_FOUND')
            keep.append(d)
        dnames[:] = keep
        rel = os.path.relpath(cur, root).replace(chr(92), '/')
        in_obj = (rel == '.git/objects' or rel.startswith('.git/objects/'))
        for f in sorted(fnames):
            if f.lower() == 'desktop.ini':
                raise Halt('W2_DESKTOP_INI_FOUND')
            try:
                fst = os.lstat(os.path.join(cur, f))
            except OSError:
                raise Halt('W2_HYGIENE_READ_FAILED') from None
            if _is_reparse_or_link(fst):
                raise Halt('W2_REPARSE_FOUND')
            if stat.S_ISREG(fst.st_mode) and not in_obj and fst.st_nlink != 1:
                raise Halt('W2_HARDLINK_FOUND')
            files_checked += 1
    if walk_errors:
        raise Halt('W2_HYGIENE_READ_FAILED')
    try:
        cp = subprocess.run(
            ['git', '--no-optional-locks', 'fsck', '--connectivity-only', '--no-dangling'],
            cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=fsck_timeout, env=child_env(),
        )
    except subprocess.TimeoutExpired:
        raise Halt('W2_GIT_FSCK_TIMEOUT') from None
    except OSError:
        raise Halt('W2_GIT_FSCK_FAILED') from None
    if cp.returncode != 0:
        raise Halt('W2_GIT_FSCK_FAILED')
    elapsed = round(time.monotonic() - start, 3)
    return {
        'files_checked': files_checked,
        'elapsed_sec': elapsed,
        'budget_sec': float(budget_sec),
        'budget_exceeded': elapsed > budget_sec,
    }


class Batch:
    def __init__(self, root, task_id):
        self.root = root
        self.task_id = task_id
        self.prompt_rel = '.git/' + task_id + '-prompt.txt'
        self.control_rel = '.git/' + task_id + '-control.json'
        self.prompt_bytes = (Path(root) / self.prompt_rel).read_bytes()
        self.lines = prompt_lines(self.prompt_bytes)
        self.spec = load_spec(self.lines, task_id)
        self.ci_jobs = None  # jobs object of the last ci-status payload that did not prove PASS (alpha 1, D2)
        if self.spec['kind'] == 'production':
            verify_preview_binding(root, self.spec)
            verify_w2_focused_binding(root, self.spec)
            verify_prompt_brief_binding(root, self.spec)

    def artifact(self, suffix):
        rel = '.git/' + self.task_id + '-' + suffix
        run([PY, 'scripts/governance_preflight.py', '--task-id', self.task_id, '--check-task-artifact', rel],
            'ARTIFACT_PATH_GUARD_FAILED', self.root, ARTIFACT_GUARD_TIMEOUT)
        return rel

    def write_new_artifact(self, suffix, text):
        rel = self.artifact(suffix)
        target = Path(self.root) / rel
        try:
            with open(target, 'x', encoding='utf-8', newline='') as f:
                f.write(text)
        except FileExistsError:
            raise Halt('ARTIFACT_ALREADY_EXISTS')
        _verify_regular_unlinked_file(target)
        return rel

    def bounded(self, stage, args, limit, *, gate_timeout=False):
        rel = self.artifact('bounded-' + stage.lower() + '.txt')
        path = Path(self.root) / rel
        if os.path.lexists(path):
            raise Halt(stage + '_ALREADY_RUN')
        # run_bounded atomically creates the task-local file before spawn and
        # fsyncs the child's raw output during execution, including S1 crashes.
        res = run_bounded([PY] + args, cwd=self.root, timeout=limit, env=child_env(),
                          merge_stderr=True, capture_path=str(path))
        if res.launch_error is not None:
            raise Halt(stage + '_LAUNCH_FAILED')
        if res.timed_out:
            print('BOUNDED_TIMEOUT ' + stage + ' limit=' + str(limit) + 's kill=' + res.kill_status)
            if gate_timeout:
                for line in gate_report.gate_lines(self.root, self.task_id, stage, True):
                    print(line)
            raise Halt(stage + '_TIMEOUT')
        code = res.returncode
        tail = [l for l in res.stdout.decode('utf-8', 'replace').splitlines() if l.strip()]
        if gate_timeout:
            for warning in checked_budget_warnings(res.stdout.decode('utf-8', 'replace'), stage):
                print(warning)
        print('BOUNDED_EXIT ' + stage + ' code=' + str(code) + ' | ' + bounded_summary(tail))
        if gate_timeout:
            # Alpha 1: fixed-shape lines from the gate's own records (grouped gate 4 result, timeout progress).
            for line in gate_report.gate_lines(self.root, self.task_id, stage, code == GATE_TIMEOUT_EXIT_CODE):
                print(line)
        if code != 0:
            if gate_timeout and code == GATE_TIMEOUT_EXIT_CODE:
                raise Halt(stage + '_GATE_TIMEOUT')
            raise Halt(stage + '_NONZERO')

    def gate(self, stage):
        if not validate_gate_limits():
            raise Halt(stage + '_GATE_BUDGET_INVALID')
        self.bounded(stage, ['scripts/gate_runner.py', 'run', '--task-id', self.task_id, '--stage', stage],
                     GATE_LIMITS[stage], gate_timeout=True)
        run([PY, 'scripts/gate_runner.py', 'verify', '--task-id', self.task_id, '--stage', stage],
            stage + '_COMPLETION_UNPROVEN', self.root)

    def remote_sha(self, ref, timeout=REMOTE_PROBE_TIMEOUT):
        out = git(self.root, 'ls-remote', 'origin', ref, timeout=timeout).split()
        return out[0] if out else ''

    def _probe_remote_sha_after_push_timeout(self, ref):
        """Read-only probe after push timeout; '' means unconfirmed at probe time (never 'not pushed')."""
        try:
            return self.remote_sha(ref, timeout=REMOTE_PROBE_TIMEOUT)
        except Halt:
            return ''

    def _format_ci_rate_limit_lines(self, payload, phase):
        stats_keys = ('rate_limit_waits', 'min_rate_limit_remaining', 'rate_limit_wait_events')
        present = [k for k in stats_keys if k in payload]
        if not present:
            return []
        if len(present) != len(stats_keys):
            raise Halt('CI_STATUS_STATS_INVALID')
        waits = payload['rate_limit_waits']
        min_rem = payload['min_rate_limit_remaining']
        events = payload['rate_limit_wait_events']
        if (type(waits) is not int
                or not (min_rem is None or (type(min_rem) is int and min_rem >= 0))
                or not isinstance(events, list) or len(events) != waits):
            raise Halt('CI_STATUS_STATS_INVALID')
        for ev in events:
            if (not isinstance(ev, dict) or set(ev) != {'until', 'phase'}
                    or ev['phase'] != phase or not isinstance(ev['until'], str)
                    or CI_RATE_LIMIT_UNTIL_RE.match(ev['until']) is None):
                raise Halt('CI_STATUS_STATS_INVALID')
            try:
                datetime.fromisoformat(ev['until'])
            except ValueError:
                raise Halt('CI_STATUS_STATS_INVALID') from None
        lines = ['CI_RATE_LIMIT_WAIT until=' + ev['until'] + ' phase=' + phase
                 for ev in events[:MAX_RATE_LIMIT_WAITS_DISPLAY]]
        rem_text = 'unknown' if min_rem is None else str(min_rem)
        lines.append('CI_RATE_LIMIT_SUMMARY phase=' + phase + ' waits=' + str(waits) + ' min_remaining=' + rem_text)
        return lines

    def ci_status(self, sha, branch, attempts, interval, phase, initial_delay=0, rate_limit_wait_budget=0):
        """Return (exit code, validated PASS payload); all ambiguous success evidence fails closed.

        A run-id printed here is only a locator for independent GitHub verification, never a Macro PASS.
        In particular the same contract applies to promotion verify, candidate push and postmain.
        """
        if phase not in ('candidate', 'postmain'):
            raise Halt('CI_PHASE_INVALID')
        args = [PY, 'scripts/verification_primitives.py', 'ci-status', '--repo', REPO,
                '--head-sha', sha, '--branch', branch, '--require-job', 'verify',
                '--require-job', 'gateway-windows', '--event', 'push', '--workflow-name', 'Verify',
                '--max-attempts', str(attempts), '--interval-seconds', str(interval),
                '--phase', phase,
                '--diagnostic-file', '.git/' + self.task_id + '-' + phase + '-ci-diagnostic.json']
        if initial_delay > 0:
            args.extend(['--initial-delay-seconds', str(initial_delay)])
        if rate_limit_wait_budget > 0:
            args.extend(['--rate-limit-wait-budget', str(rate_limit_wait_budget)])
        timeout = ci_status_timeout(attempts, interval, initial_delay, rate_limit_wait_budget)
        try:
            cp = subprocess.run(args, cwd=self.root, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=timeout, env=child_env())
        except subprocess.TimeoutExpired:
            raise Halt('CI_STATUS_TIMEOUT')
        except OSError:
            raise Halt('CI_STATUS_LAUNCH_FAILED')
        if cp.returncode not in (0, 1, 2) or not cp.stdout or len(cp.stdout) > 65536:
            raise Halt('CI_STATUS_UNTRUSTED')
        try:
            payload = json.loads(cp.stdout.decode('utf-8', errors='strict'),
                                 object_pairs_hook=reject_duplicate_json_keys)
        except (UnicodeDecodeError, ValueError):
            raise Halt('CI_STATUS_JSON_INVALID') from None
        if not isinstance(payload, dict) or payload.get('tool') != 'verification_primitives' or payload.get('command') != 'ci-status':
            raise Halt('CI_STATUS_SCHEMA_INVALID')
        if payload.get('head_sha') != sha or payload.get('branch') != branch or payload.get('event') != 'push' or payload.get('repo') != REPO or payload.get('workflow_name') != 'Verify':
            raise Halt('CI_STATUS_IDENTITY_DRIFT')
        if payload.get('required_jobs') != ['verify', 'gateway-windows']:
            raise Halt('CI_STATUS_JOBS_INVALID')
        # Alpha 1 (D2): the jobs object of a payload that did not prove PASS names the failed jobs; the S1 failed list
        # reads it (scripts/gate_report.py validates job names and conclusions before anything is printed).
        self.ci_jobs = payload.get('jobs')
        if cp.returncode != 0:
            # PENDING/UNABLE (2) must never be elevated to PASS; invalid success content (1) cannot pass.
            if payload.get('status') == 'PASS':
                raise Halt('CI_STATUS_CONTRADICTION')
            for line in self._format_ci_rate_limit_lines(payload, phase):
                print(line)
            return cp.returncode, None
        if payload.get('status') != 'PASS' or payload.get('run_status') != 'completed' or payload.get('run_conclusion') != 'success':
            raise Halt('CI_STATUS_NOT_PASS')
        run_id, attempt = payload.get('run_id'), payload.get('run_attempt')
        if type(run_id) is not int or run_id <= 0 or type(attempt) is not int or attempt <= 0:
            raise Halt('CI_STATUS_RUN_ID_INVALID')
        jobs = payload.get('jobs')
        if not isinstance(jobs, dict) or set(jobs) != {'verify', 'gateway-windows'}:
            raise Halt('CI_STATUS_JOBS_INVALID')
        if any(not isinstance(v, dict) or v.get('status') != 'completed' or v.get('conclusion') != 'success'
               for v in jobs.values()):
            raise Halt('CI_STATUS_JOBS_NOT_PASS')
        rate_limit_lines = self._format_ci_rate_limit_lines(payload, phase)
        # Task-local evidence is never tracked or replayed across tasks.
        self.write_new_artifact(phase + '-ci.json', json.dumps(payload, sort_keys=True, ensure_ascii=True) + '\n')
        for line in rate_limit_lines:
            print(line)
        print('CI_RUN phase=' + phase + ' run_id=' + str(run_id) + ' attempt=' + str(attempt)
              + ' event=push branch=' + branch + ' head_sha=' + sha
              + ' verify=success gateway-windows=success')
        return 0, payload

    # -- shared -------------------------------------------------------------

    def step_preflight(self):
        check_sync_client_stopped()
        head_blob = git(self.root, 'rev-parse', 'HEAD:' + RUNNER_REL, label='RUNNER_NOT_COMMITTED')
        if git_blob_sha1((Path(self.root) / RUNNER_REL).read_bytes()) != head_blob:
            raise Halt('RUNNER_MODIFIED')
        manifest_cmd = [PY, 'scripts/validate_prompt_manifest.py', '--file', self.prompt_rel, '--require-contract']
        if self.spec.get('kind') == 'production':
            manifest_cmd.extend(['--check-selfcheck', '--repo', '.'])
        run(manifest_cmd, 'PROMPT_MANIFEST_FAILED', self.root)
        run([PY, 'scripts/governance_preflight.py', '--task-id', self.task_id, '--prompt-file', self.prompt_rel], 'GOVERNANCE_PREFLIGHT_FAILED', self.root)
        run([PY, 'scripts/install_git_hooks.py', '--check'], 'HOOKS_CHECK_FAILED', self.root)
        check_must_read(self.root, self.spec, self.lines)
        check_must_read_worktree(self.root, derive_must_read(self.root, self.spec))
        if self.spec.get('kind') == 'production':
            brief_path = Path(self.root) / '.git' / (self.task_id + '-brief.txt')
            if self.spec.get('prompt_brief') is True:
                if not os.path.lexists(brief_path):
                    raise Halt('PROMPT_BRIEF_MISSING')
                _verify_regular_unlinked_file(brief_path, 'PROMPT_BRIEF_INVALID')
                try:
                    got_brief = brief_path.read_bytes()
                except OSError:
                    raise Halt('PROMPT_BRIEF_INVALID') from None
                if got_brief != derive_prompt_brief(self.prompt_bytes, self.task_id):
                    raise Halt('PROMPT_BRIEF_MISMATCH')
            elif self.spec.get('prompt_brief') is False and os.path.lexists(brief_path):
                raise Halt('PROMPT_BRIEF_UNEXPECTED')
        # F5: reject incompatible remote branch names before setup/apply/commit.
        # This is read-only; post-push bundle revalidates the actual ref set.
        if self.spec['kind'] == 'production' and self.spec.get('bundle_output') is True:
            try:
                preflight_remote_refs(self.root)
            except BundleFailure as exc:
                raise Halt('BUNDLE_REF_PREFLIGHT_' + exc.code) from None
        self.check_native_preview_cache()

    def check_native_preview_cache(self):
        """A native_preview batch needs the approved offline uv cache; stop here, not mid-rehearsal."""
        if self.spec['kind'] != 'production' or self.spec.get('native_preview') is not True:
            return
        import native_preview
        try:
            if not native_preview.simulated_worktree(self.root, self.spec['base_oid']):
                native_preview.require_uv_version(self.root, self.spec['base_oid'])
                native_preview.require_uv_cache(self.root, self.spec['base_oid'])
        except native_preview.PreviewError as exc:
            raise Halt(preview_stop_code(exc)) from None

    # -- production -----------------------------------------------------------

    def step_native_preview(self):
        import native_preview
        from validate_prompt_manifest import parse_execution_contract_block
        ok, _, contract = parse_execution_contract_block(self.prompt_bytes.decode('utf-8'))
        _require(ok and contract.get('native_preview_external_write') == 'TEMP_ISOLATED_NATIVE_PREVIEW',
                 'NATIVE_PREVIEW_CONTRACT_MISMATCH')
        try:
            native_preview.run(self)
        except native_preview.PreviewError as exc:
            area = getattr(self, 'native_preview_evidence_dir', None)
            detail = 'NATIVE_PREVIEW_EVIDENCE_DIR=' + area if area is not None else None
            raise Halt(preview_stop_code(exc), detail) from None

    def step_setup(self):
        spec, root = self.spec, self.root
        base, branch = spec['base_oid'], spec['branch']
        if spec.get('native_preview'):
            import native_preview
            try:
                native_preview.require_receipt(self)
            except native_preview.PreviewError:
                raise Halt('NATIVE_PREVIEW_RECEIPT_INVALID') from None
        run(['git', 'fetch', 'origin', 'main'], 'FETCH_FAILED', root, FETCH_TIMEOUT)
        if git(root, 'rev-parse', '--is-shallow-repository') != 'false':
            raise Halt('SHALLOW_CLONE')
        if git(root, 'rev-parse', 'origin/main') != base:
            raise Halt('ORIGIN_MAIN_DRIFT')
        start = spec['start']
        if start['mode'] == 'clean':
            expect_head_clean(root, base, 'SETUP')
        else:
            if git(root, 'rev-parse', 'HEAD') != base:
                raise Halt('START_BASE_DRIFT')
            if git(root, 'branch', '--show-current') != start['start_branch']:
                raise Halt('START_BRANCH_MISMATCH')
            if staged_paths(root):
                raise Halt('START_INDEX_NOT_EMPTY')
            expect_adopt_scope(root, spec, 'START')
            verify_hashes(root, start['adopt_hashes'], 'ADOPT_HASH_MISMATCH')
        if returncode(['git', 'ls-remote', '--exit-code', 'origin', 'refs/heads/' + branch], root) != 2:
            raise Halt('REMOTE_BRANCH_EXISTS_OR_UNKNOWN')
        if returncode(['git', 'rev-parse', '--verify', '--quiet', 'refs/heads/' + branch], root, 60) == 0:
            raise Halt('LOCAL_BRANCH_EXISTS')
        run(['git', 'switch', '-c', branch], 'BRANCH_CREATE_FAILED', root)
        if git(root, 'branch', '--show-current') != branch or git(root, 'rev-parse', 'HEAD') != base:
            raise Halt('BRANCH_DRIFT')
        if start['mode'] == 'clean':
            expect_head_clean(root, base, 'SETUP')
        else:
            if staged_paths(root):
                raise Halt('INDEX_NOT_EMPTY')
            expect_adopt_scope(root, spec, 'SETUP')

    def step_e24(self):
        spec = self.spec
        expect_scope(self.root, spec, 'E24', exact=False)
        if spec['start']['mode'] == 'adopt':
            expect_adopt_scope(self.root, spec, 'E24')
        elif status_lines(self.root):
            raise Halt('E24_DIRTY')
        ev = self.write_new_artifact('e24-disposition.json', extract_block(self.lines, 'E24_EVIDENCE_JSON') + chr(10))
        sc = self.write_new_artifact('allowed-scope.json', extract_block(self.lines, 'ALLOWED_SCOPE_JSON') + chr(10))
        run([PY, 'scripts/impact_scan.py', 'check', '--evidence-file', ev, '--allowed-scope-file', sc], 'E24_CHECK_FAILED', self.root)

    def step_apply(self):
        spec, root = self.spec, self.root
        if spec['start']['mode'] == 'adopt':
            expect_scope(root, spec, 'APPLY', exact=False)
            expect_adopt_scope(root, spec, 'APPLY')
            verify_hashes(root, spec['start']['adopt_hashes'], 'APPLY_START_HASH_MISMATCH')
        else:
            expect_head_clean(root, spec['base_oid'], 'APPLY')
            actual_branch = git(root, 'branch', '--show-current')
            if actual_branch != spec['branch']:
                raise Halt('APPLY_HEAD_DRIFT', _head_drift_detail(
                    root, spec['base_oid'], spec['branch'], actual_oid=spec['base_oid'], actual_branch=actual_branch))
        texts = build_authors(root, spec, self.lines)
        self.write_new_artifact('plan.json', extract_block(self.lines, 'PLAN_JSON') + chr(10))
        # Every target is checked before the first write, so a bad path leaves the work tree untouched.
        targets = {path: author_target(root, path) for path in sorted(texts)
                   if spec['authors'][path]['source']['kind'] != 'keep'}
        for path, target in targets.items():
            with open(target, 'wb') as f:
                f.write(texts[path].encode('utf-8'))
        verify_hashes(root, final_hashes(spec), 'AUTHOR_HASH_MISMATCH')
        expect_scope(root, spec, 'APPLY', exact=False)

    def step_focused(self):
        spec = self.spec
        expect_scope(self.root, spec, 'FOCUSED', exact=False)
        verify_hashes(self.root, final_hashes(spec), 'FOCUSED_AUTHOR_DRIFT')
        # One output form whatever CI, BUILD_NUMBER, -vv, PY_COLORS or FORCE_COLOR say: scripts/gate_report.py reads
        # this record (OUTPUT_FORM, scripts/gate4_groups.py).
        pytest_args = spec['focused']['pytest_args']
        self.bounded('FOCUSED', ['-m', 'pytest'] + gate4_groups.output_form_args(pytest_args) + pytest_args,
                     spec['focused']['limit_sec'])
        expect_scope(self.root, spec, 'FOCUSED', exact=False)
        verify_hashes(self.root, final_hashes(spec), 'FOCUSED_AUTHOR_DRIFT')

    def step_generate(self):
        spec = self.spec
        expect_scope(self.root, spec, 'GENERATE', exact=False)
        # Authors are checked before any generator runs: no generator ever reads drifted author content.
        verify_hashes(self.root, final_hashes(spec), 'GENERATE_AUTHOR_DRIFT')
        run([PY, 'scripts/fingerprint.py', '--write'], 'FINGERPRINT_WRITE_FAILED', self.root)
        run([PY, 'scripts/execution_record.py', 'write', '--plan-file', '.git/' + self.task_id + '-plan.json'],
            'EXECUTION_RECORD_WRITE_FAILED', self.root)
        expect_scope(self.root, spec, 'GENERATE', exact=True)
        verify_hashes(self.root, final_hashes(spec), 'GENERATE_AUTHOR_DRIFT')

    def step_precommit(self):
        expect_scope(self.root, self.spec, 'PRECOMMIT', exact=True)
        self.gate('PRECOMMIT')
        expect_scope(self.root, self.spec, 'PRECOMMIT', exact=True)
        verify_hashes(self.root, final_hashes(self.spec), 'PRECOMMIT_AUTHOR_DRIFT')

    def step_stage(self):
        root, paths = self.root, allowed_paths(self.spec)
        expect_scope(root, self.spec, 'STAGE', exact=True)
        verify_hashes(root, final_hashes(self.spec), 'STAGE_AUTHOR_DRIFT')
        run(['git', 'add', '--', *paths], 'STAGE_FAILED', root)
        if staged_paths(root) != paths:
            raise Halt('STAGED_SET_MISMATCH')
        for line in status_lines(root):
            if not (line.startswith('M  ') or line.startswith('A  ')):
                raise Halt('UNSTAGED_OR_UNTRACKED_PRESENT')
        verify_blob_hashes(root, final_hashes(self.spec), '', 'STAGED_AUTHOR_MISMATCH')
        self.gate('STAGED')
        if staged_paths(root) != paths:
            raise Halt('STAGED_SET_DRIFT')
        verify_blob_hashes(root, final_hashes(self.spec), '', 'STAGED_AUTHOR_DRIFT')

    def step_commit(self):
        root, spec = self.root, self.spec
        _expect_head_branch(root, spec, 'COMMIT')
        # Nothing is committed unless the index still holds exactly the declared paths and author content.
        if staged_paths(root) != allowed_paths(spec):
            raise Halt('COMMIT_INDEX_DRIFT')
        for line in status_lines(root):
            if not (line.startswith('M  ') or line.startswith('A  ')):
                raise Halt('COMMIT_INDEX_DRIFT')
        verify_blob_hashes(root, final_hashes(spec), '', 'COMMIT_INDEX_DRIFT')
        run(['git', 'commit', '-m', spec['commit_message']], 'COMMIT_FAILED', root, COMMIT_TIMEOUT)
        if git(root, 'rev-parse', 'HEAD~1') != spec['base_oid']:
            raise Halt('PARENT_DRIFT')
        if status_lines(root):
            raise Halt('DIRTY_AFTER_COMMIT')
        if sorted(set(git_paths(root, 'diff', '--name-only', '-z', spec['base_oid'], 'HEAD'))) != allowed_paths(spec):
            raise Halt('COMMITTED_SCOPE_MISMATCH')
        verify_blob_hashes(root, final_hashes(spec), 'HEAD', 'COMMITTED_AUTHOR_MISMATCH')

    def step_postcommit(self):
        root, spec = self.root, self.spec
        head = git(root, 'rev-parse', 'HEAD')
        if git(root, 'rev-parse', 'HEAD~1') != spec['base_oid'] or git(root, 'branch', '--show-current') != spec['branch']:
            raise Halt('POSTCOMMIT_PARENT_DRIFT')
        self.gate('POSTCOMMIT')
        expect_head_clean(root, head, 'POSTCOMMIT')

    def step_push(self):
        root, spec = self.root, self.spec
        head = git(root, 'rev-parse', 'HEAD')
        expect_head_clean(root, head, 'PUSH')
        if git(root, 'rev-parse', 'HEAD~1') != spec['base_oid'] or git(root, 'branch', '--show-current') != spec['branch']:
            raise Halt('PUSH_BASE_DRIFT')
        run(['git', 'fetch', 'origin', 'main'], 'FETCH_FAILED', root, FETCH_TIMEOUT)
        if git(root, 'rev-parse', 'origin/main') != spec['base_oid']:
            raise Halt('PUSH_BASE_DRIFT')
        # Conservative halt on push timeout (C5): never auto re-push and never proceed to ci_status.
        # *_REMOTE_UNCONFIRMED means not observed at probe time; the remote may finish updating later.
        try:
            run(['git', 'push', 'origin', head + ':refs/heads/' + spec['branch']], 'PUSH_FAILED', root, PUSH_TIMEOUT)
        except Halt as exc:
            if str(exc) != 'PUSH_FAILED_TIMEOUT':
                raise
            landed = self._probe_remote_sha_after_push_timeout('refs/heads/' + spec['branch']) == head
            raise Halt('PUSH_TIMEOUT_REMOTE_LANDED' if landed else 'PUSH_TIMEOUT_REMOTE_UNCONFIRMED') from None
        if self.remote_sha('refs/heads/' + spec['branch']) != head:
            raise Halt('PUSH_SHA_DRIFT')
        code, _ = self.ci_status(head, spec['branch'], CI_POLL_ATTEMPTS, CI_POLL_INTERVAL_SECONDS,
                                 'candidate', initial_delay=CI_INITIAL_DELAY_SECONDS,
                                 rate_limit_wait_budget=CI_RATE_LIMIT_WAIT_BUDGET)
        if code == 2:
            print('COMMIT ' + head + ' | CI PENDING | S1 NONE')
            return
        if code != 0:
            raise Halt('CANDIDATE_CI_NOT_PASS')
        print('COMMIT ' + head + ' | CI PASS | S1 NONE')

    def step_bundle(self):
        """Optional, post-push convenience: never reattempt push or falsify CI."""
        root, spec = self.root, self.spec
        head = git(root, 'rev-parse', 'HEAD')
        try:
            if head == spec['base_oid'] or git(root, 'rev-parse', 'HEAD~1') != spec['base_oid']:
                raise BundleFailure('COMMIT_DRIFT')
            if git(root, 'branch', '--show-current') != spec['branch'] or status_lines(root):
                raise BundleFailure('LOCAL_STATE_DRIFT')
            if git(root, 'rev-parse', '--is-shallow-repository') != 'false':
                raise BundleFailure('SHALLOW_REPO')
            if self.remote_sha('refs/heads/main') != spec['base_oid']:
                raise BundleFailure('MAIN_DRIFT')
            if self.remote_sha('refs/heads/' + spec['branch']) != head:
                raise BundleFailure('REMOTE_SHA_DRIFT')
            result = create_bundle(root, spec['branch'], spec['base_oid'], head, task_id=self.task_id)
            # Q1-a first slice: a task-local, immutable candidate-phase handoff card.
            # A candidate CI marker is emitted only from a previously validated task-local
            # ci_status record; a missing record remains PENDING, never synthesized PASS.
            ci_rel = self.artifact('candidate-ci.json')
            ci_path = Path(root) / ci_rel
            candidate_ci = {'status': 'PENDING'}
            if ci_path.exists():
                try:
                    record = json.loads(ci_path.read_text(encoding='utf-8'),
                                        object_pairs_hook=reject_duplicate_json_keys)
                except (OSError, ValueError, UnicodeError):
                    raise BundleFailure('CI_EVIDENCE_INVALID') from None
                if (not isinstance(record, dict) or record.get('tool') != 'verification_primitives'
                    or record.get('command') != 'ci-status' or record.get('repo') != REPO
                    or record.get('workflow_name') != 'Verify'
                    or record.get('required_jobs') != ['verify', 'gateway-windows']
                    or record.get('status') != 'PASS'
                    or record.get('head_sha') != head or record.get('branch') != spec['branch']
                    or record.get('event') != 'push' or record.get('run_status') != 'completed'
                    or record.get('run_conclusion') != 'success'
                    or type(record.get('run_id')) is not int or record['run_id'] <= 0
                    or type(record.get('run_attempt')) is not int or record['run_attempt'] <= 0
                    or not isinstance(record.get('jobs'), dict) or set(record['jobs']) != {'verify', 'gateway-windows'}
                    or any(not isinstance(record['jobs'][k], dict)
                           or record['jobs'][k].get('status') != 'completed'
                           or record['jobs'][k].get('conclusion') != 'success'
                           for k in ('verify', 'gateway-windows'))):
                    raise BundleFailure('CI_EVIDENCE_MISMATCH')
                candidate_ci = {'status': 'PASS', 'run_id': record['run_id'],
                                'attempt': record['run_attempt'], 'head_sha': head}
            # The handoff carries only the exact bounded, known-shape budget
            # lines already recorded by the precommit/staged/postcommit steps.
            warning_lines = []
            for step_name, stage_name in (('precommit', 'PRECOMMIT'), ('stage', 'STAGED'), ('postcommit', 'POSTCOMMIT')):
                step_path = Path(root) / self.artifact('step-' + step_name + '.out')
                try:
                    raw = step_path.read_bytes()
                    if not raw or len(raw) > 1048576 or b'\r' in raw or b'\x00' in raw:
                        raise BundleFailure('GATE_WARN_EVIDENCE_INVALID')
                    lines = raw.decode('utf-8').splitlines()
                    if not lines or lines[-1] != 'STEP_OUTPUT_COMPLETE step=' + step_name + ' result=0':
                        raise BundleFailure('GATE_WARN_EVIDENCE_INVALID')
                    warning_lines += checked_budget_warnings('\n'.join(lines[:-1]), stage_name)
                except (OSError, UnicodeDecodeError, Halt):
                    # Missing/unreadable record or a malformed WARN line is evidence
                    # failure, never GIT_PROBE/UNEXPECTED and never a READY card.
                    raise BundleFailure('GATE_WARN_EVIDENCE_INVALID') from None
            # No post-main claim can exist in a production candidate card.
            handoff = {'schema_version': 1, 'phase': 'candidate', 'task_id': self.task_id,
                       'base_oid': spec['base_oid'], 'candidate_oid': head,
                       'branch': spec['branch'], 'candidate_ci': candidate_ci,
                       'postmain': 'NOT_RUN', 'bundle_status': 'READY',
                       'bundle_file': result,
                       'next_step': 'USER_FORWARD_BUNDLE_AND_HANDOFF_CARD_TO_ACTIVE_AUDITOR_FOR_INDEPENDENT_REVIEW'}
            if warning_lines:
                handoff['gate_budget_warnings'] = warning_lines
            # Canonical transport: ASCII-safe, single-line JSON + full SHA256, printed
            # in the runner's stdout and therefore relayable without access to .git.
            # A .git artifact remains task-local; it is NOT inside a Git bundle.
            portable = json.dumps(handoff, sort_keys=True, ensure_ascii=True, separators=(',', ':'))
            card_sha = sha256_bytes(portable.encode('ascii'))
            handoff_rel = self.write_new_artifact('handoff.json', portable + '\n')
            print('BUNDLE_FILE=' + result)
            print('ORIGIN_MAIN=' + spec['base_oid'])
            print('HANDOFF_TO_AUDITOR=' + handoff_rel)
            print('HANDOFF_CARD_SHA256=' + card_sha)
            print('HANDOFF_CARD_JSON=' + portable)
            return 'READY'
        except BundleFailure as exc:
            print('BUNDLE FAILED ' + exc.code)
            return 'FAILED_' + exc.code
        except Halt:
            print('BUNDLE FAILED GIT_PROBE')
            return 'FAILED_GIT_PROBE'
        except Exception:
            print('BUNDLE FAILED UNEXPECTED')
            return 'FAILED_UNEXPECTED'

    # -- promotion -------------------------------------------------------------

    def step_verify(self):
        root, spec = self.root, self.spec
        base, cand, branch = spec['base_oid'], spec['candidate_oid'], spec['candidate_branch']
        run(['git', 'fetch', 'origin', 'main', branch], 'FETCH_FAILED', root, FETCH_TIMEOUT)
        if git(root, 'rev-parse', '--is-shallow-repository') != 'false':
            raise Halt('SHALLOW_CLONE')
        if git(root, 'rev-parse', 'HEAD') != cand or git(root, 'branch', '--show-current') != branch:
            raise Halt('LOCAL_HEAD_NOT_CANDIDATE')
        if status_lines(root):
            raise Halt('DIRTY_WORKTREE')
        if git(root, 'rev-parse', 'origin/main') != base or self.remote_sha('refs/heads/main') != base:
            raise Halt('MAIN_DRIFT')
        if self.remote_sha('refs/heads/' + branch) != cand:
            raise Halt('REMOTE_CANDIDATE_DRIFT')
        if git(root, 'rev-parse', cand + '~1') != base:
            raise Halt('CANDIDATE_PARENT_DRIFT')
        if returncode(['git', 'merge-base', '--is-ancestor', base, cand], root, 120) != 0:
            raise Halt('NOT_FAST_FORWARD')
        if os.path.lexists(Path(root) / AUTH_REL):
            raise Halt('STALE_AUTH_PRESENT')
        if self.ci_status(cand, branch, 3, 10, 'candidate', initial_delay=0,
                          rate_limit_wait_budget=CI_RATE_LIMIT_WAIT_BUDGET)[0] != 0:
            raise Halt('CANDIDATE_CI_NOT_PROVEN')

    def step_promote(self):
        root, spec = self.root, self.spec
        base, cand = spec['base_oid'], spec['candidate_oid']
        if git(root, 'rev-parse', 'HEAD') != cand or status_lines(root):
            raise Halt('LOCAL_STATE_DRIFT')
        if self.remote_sha('refs/heads/main') != base:
            raise Halt('MAIN_DRIFT')
        auth = Path(root) / AUTH_REL
        if os.path.lexists(auth):
            raise Halt('STALE_AUTH_PRESENT')
        run([PY, 'scripts/governance_preflight.py', '--create-main-auth', self.task_id, cand, base], 'MAIN_AUTH_CREATE_FAILED', root)
        # Exactly one transport: native pinned full-SHA refspec; the pre-push hook verifies and consumes the authorization.
        # Conservative halt on push timeout (C5): returncode() raises COMMAND_TIMEOUT (not MAIN_PUSH_FAILED_*).
        # *_REMOTE_UNCONFIRMED means not observed at probe time; the remote may finish updating later.
        try:
            push_rc = returncode(['git', 'push', 'origin', cand + ':refs/heads/main'], root, PUSH_TIMEOUT)
        except Halt as exc:
            if str(exc) != 'COMMAND_TIMEOUT':
                raise
            auth_suffix = 'AUTH_FILE_PRESENT' if os.path.lexists(auth) else 'AUTH_FILE_ABSENT'
            landed = self._probe_remote_sha_after_push_timeout('refs/heads/main') == cand
            prefix = 'MAIN_PUSH_TIMEOUT_REMOTE_LANDED_' if landed else 'MAIN_PUSH_TIMEOUT_REMOTE_UNCONFIRMED_'
            raise Halt(prefix + auth_suffix) from None
        if push_rc != 0:
            raise Halt('MAIN_PUSH_FAILED_' + ('AUTH_FILE_PRESENT' if os.path.lexists(auth) else 'AUTH_FILE_ABSENT'))
        if os.path.lexists(auth):
            raise Halt('MAIN_AUTH_NOT_CONSUMED')
        if self.remote_sha('refs/heads/main') != cand:
            raise Halt('MAIN_SHA_MISMATCH')
        print('MAIN_PROMOTED ' + cand)

    def step_postmain(self):
        cand = self.spec['candidate_oid']
        if self.remote_sha('refs/heads/main') != cand:
            raise Halt('MAIN_SHA_MISMATCH')
        code, _ = self.ci_status(cand, 'main', CI_POLL_ATTEMPTS, CI_POLL_INTERVAL_SECONDS,
                                 'postmain', initial_delay=CI_INITIAL_DELAY_SECONDS,
                                 rate_limit_wait_budget=CI_RATE_LIMIT_WAIT_BUDGET)
        if code == 2:
            print('MAIN ' + cand + ' | POST-MAIN CI PENDING | S1 NONE')
            return
        if code != 0:
            raise Halt('POST_MAIN_CI_NOT_PASS')
        print('MAIN ' + cand + ' | POST-MAIN CI PASS | S1 NONE')


def precontrol_start_guard(batch):
    """Read-only production admission, before first control artifact or fetch.

    The later setup check remains authoritative after fetch (TOCTOU protection).
    A pre-control rejection deliberately leaves no new control/S1 capture artifacts.
    """
    spec, root = batch.spec, batch.root
    check_sync_client_stopped()
    hyg = check_worktree_sync_hygiene(root)
    print(('SYNC_HYGIENE_SLOW' if hyg['budget_exceeded'] else 'SYNC_HYGIENE_OK')
          + ' files=' + str(hyg['files_checked']) + ' elapsed_sec=' + str(hyg['elapsed_sec'])
          + ' budget_sec=' + str(hyg['budget_sec']), flush=True)
    if spec['kind'] != 'production':
        return
    if git(root, 'rev-parse', '--is-shallow-repository') != 'false':
        raise Halt('SHALLOW_CLONE')
    if git(root, 'rev-parse', 'HEAD') != spec['base_oid']:
        raise Halt('START_STATE_MISMATCH')
    start = spec['start']
    if start['mode'] == 'clean':
        if status_lines(root):
            raise Halt('START_STATE_MISMATCH')
    else:
        if git(root, 'branch', '--show-current') != start['start_branch'] or staged_paths(root):
            raise Halt('START_STATE_MISMATCH')
        try:
            expect_adopt_scope(root, spec, 'PRECONTROL')
            verify_hashes(root, start['adopt_hashes'], 'PRECONTROL_ADOPT_HASH_MISMATCH')
        except Halt as exc:
            if str(exc) in ('PRECONTROL_SCOPE_DRIFT', 'PRECONTROL_SCOPE_MISMATCH',
                            'PRECONTROL_ADOPT_HASH_MISMATCH'):
                raise Halt('START_STATE_MISMATCH') from None
            raise
    # ls-remote is read-only. No fetch, ref update, checkout, branch, or control
    # file is permitted on an ambiguous, malformed, or stale remote main.
    stdout = git(root, 'ls-remote', 'origin', 'refs/heads/main',
                 label='START_REMOTE_QUERY_FAILED', timeout=REMOTE_PROBE_TIMEOUT)
    fields = stdout.splitlines()
    if len(fields) != 1:
        raise Halt('START_REMOTE_QUERY_INVALID')
    parts = fields[0].split('\t')
    if len(parts) != 2 or not OID_RE.fullmatch(parts[0]) or parts[1] != 'refs/heads/main':
        raise Halt('START_REMOTE_QUERY_INVALID')
    if parts[0] != spec['base_oid']:
        raise Halt('ORIGIN_MAIN_DRIFT')
    # G5: production-only admission before creating the task control, fetching,
    # switching branches, generating author files, or touching tracked paths.
    # The running Python itself must have the locked pytest; Node is PATH-selected
    # and must satisfy the repo's .nvmrc baseline plus gateway engines range.
    runtime_readiness_check(root)

def runtime_readiness_check(root):
    # Use the interpreter which is actually running this runner, not a reselected
    # `python` command. Fixed child and bounded execution; failure is fail-closed.
    run([PY, 'scripts/runtime_readiness.py'], 'RUNTIME_MISMATCH', root, timeout=RUNTIME_READINESS_TIMEOUT)


# ---------------------------------------------------------------------------
# Control record and entry point
# ---------------------------------------------------------------------------

def load_control(batch):
    path = Path(batch.root) / batch.control_rel
    if not os.path.lexists(path):
        return None
    batch.artifact('control.json')
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except ValueError:
        raise Halt('CONTROL_INVALID')


# Windows: os.replace needs DELETE access on both files; antivirus/indexer handles can deny it briefly.
# Retry only that PermissionError, bounded (about 1.55 s total); any other failure is not retried.
CONTROL_REPLACE_RETRY_DELAYS = (0.05, 0.1, 0.2, 0.4, 0.8)


def save_control(batch, control):
    """Replace a task's control atomically; a failed write must not truncate the previous record.

    Only one runner may own a worktree. An unlinked, task-prefixed temp is created in
    the same .git directory; no cross-volume rename is permitted. Only os.replace
    PermissionError gets bounded retries; a failure
    may prevent persistence of the halted state, so the caller must emit S1 and stop.
    """
    check_sync_client_stopped()
    rel = batch.artifact('control.json')
    target = Path(batch.root) / rel
    temp = None
    primary_error = None
    try:
        encoded = (json.dumps(control, indent=2) + chr(10)).encode('utf-8')
        fd, temp = tempfile.mkstemp(prefix=batch.task_id + '-control-tmp-',
                                    suffix='.json', dir=str(target.parent))
        with os.fdopen(fd, 'wb') as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        # Repeat the exact task-artifact guard just before replacing a target.
        # This catches pre-existing hard links, symlinks and type violations;
        # the single-writer assumption excludes adversarial concurrent swaps.
        batch.artifact('control.json')
        for delay in CONTROL_REPLACE_RETRY_DELAYS + (None,):
            try:
                os.replace(temp, target)
                break
            except PermissionError:
                if delay is None:
                    raise
                time.sleep(delay)
        temp = None
    except (OSError, ValueError, TypeError):
        primary_error = Halt('CONTROL_SAVE_FAILED')
    except BaseException as exc:
        # In the exceptional path, cleanup is secondary; retain the primary code.
        primary_error = exc
    finally:
        if temp is not None:
            try:
                os.unlink(temp)
            except FileNotFoundError:
                pass
            except OSError:
                # A failed cleanup must never replace a prior write failure.
                if primary_error is None:
                    primary_error = Halt('CONTROL_TEMP_CLEANUP_FAILED')
    if primary_error is not None:
        raise primary_error from None
    _verify_regular_unlinked_file(target)


def save_control_or_s1(batch, control, step):
    """Emit a bounded S1 when the control write cannot be persisted."""
    try:
        save_control(batch, control)
        return True
    except Halt as exc:
        report_halt(exc, step)
        return False


def accepted_runner_sha(root, spec, control, runner_sha):
    """Runner hash to check against the control record.

    Equal hashes pass unchanged. A different running file is accepted as the declared successor only
    when the spec declares a runner update, apply has completed, the running file hashes to the declared
    author value and the Base blob of the runner hashes to the bound value; then the bound value is
    returned. Any other case returns runner_sha unchanged, so check_control reports the drift.
    """
    bound = control.get('runner_sha256')
    if runner_sha == bound or spec.get('kind') != 'production' or not spec.get('runner_update'):
        return runner_sha
    if 'apply' not in (control.get('done') or []):
        return runner_sha
    if spec['authors'][RUNNER_REL]['sha256'] != runner_sha:
        return runner_sha
    base_blob = git_bytes(root, 'cat-file', 'blob', spec['base_oid'] + ':' + RUNNER_REL)
    if sha256_bytes(base_blob) != bound:
        return runner_sha
    return bound


def check_control(control, task_id, prompt_sha, runner_sha, steps, step):
    """Return 'OK' when step may run now, 'HALTED' when the task is locked; raise Halt otherwise."""
    if (control.get('task_id') != task_id or control.get('prompt_sha256') != prompt_sha
            or control.get('runner_sha256') != runner_sha):
        raise Halt('CONTROL_BINDING_DRIFT')
    if control.get('halted'):
        return 'HALTED'
    if step not in steps or control.get('done') != steps[:steps.index(step)]:
        raise Halt('STEP_ORDER_VIOLATION')
    return 'OK'


def step_record_complete(raw, step):
    """True when a step record ends with its own completion marker on a finished line (any result)."""
    lines = raw.split(b'\n')
    return (len(lines) >= 2 and lines[-1] == b''
            and lines[-2].startswith(b'STEP_OUTPUT_COMPLETE step=' + step.encode('ascii') + b' result='))


def step_in_progress(batch, steps, control):
    """True when the next step's task-local record exists but has no completion marker.

    A record is created exclusively before the step body runs and is completed only when the step returns,
    so an incomplete record means the step is still running or was interrupted. Control is not consulted
    beyond the next-step position; an unreadable record is not decided (False), so the caller keeps its own code.
    """
    done = control.get('done')
    if control.get('halted') or not isinstance(done, list) or done != steps[:len(done)] or len(done) >= len(steps):
        return False
    return step_record_open(batch, steps[len(done)])


def step_record_open(batch, step):
    """True when the step's task-local record exists, is readable and has no completion marker (unreadable: False)."""
    path = Path(batch.root) / batch.artifact('step-' + step + '.out')
    if not os.path.lexists(path):
        return False
    try:
        raw = path.read_bytes()
    except OSError:
        return False
    return not step_record_complete(raw, step)


class _StepRecord:
    """Durable stdout tee for a single post-admission runner step (one task-local x file).

    The real stdout is always primary. An I/O error in the audit copy is recorded,
    never thrown in the middle of reporting an earlier S1. Timing rejects incomplete
    or truncated records: only a normal return can write the completion marker.
    """
    def __init__(self, batch, step):
        self.step = step
        rel = batch.artifact('step-' + step + '.out')
        try:
            self.file = open(Path(batch.root) / rel, 'x', encoding='utf-8', newline='')
        except FileExistsError:
            raise Halt('STEP_OUTPUT_ALREADY_EXISTS') from None
        except OSError:
            raise Halt('STEP_OUTPUT_OPEN_FAILED') from None
        self.primary_stdout = sys.stdout
        self.failed = False

    def write(self, value):
        self.primary_stdout.write(value)
        if not self.failed:
            try:
                self.file.write(value)
                self.file.flush()
                os.fsync(self.file.fileno())
            except (OSError, ValueError):
                self.failed = True
        return len(value)

    def flush(self):
        self.primary_stdout.flush()
        if not self.failed:
            try:
                self.file.flush()
                os.fsync(self.file.fileno())
            except (OSError, ValueError):
                self.failed = True

    def finish(self, result):
        try:
            if not self.failed:
                self.file.write('STEP_OUTPUT_COMPLETE step=' + self.step + ' result=' + str(result) + '\n')
                self.file.flush()
                os.fsync(self.file.fileno())
        except (OSError, ValueError):
            self.failed = True
        finally:
            try:
                self.file.close()
            except OSError:
                self.failed = True
        return not self.failed

    def abort(self):
        # On KeyboardInterrupt or process termination there is no completion marker.
        self.file.close()


def _timing_lines(root, task_id):
    prompt = Path(root) / ('.git/' + task_id + '-prompt.txt')
    control = Path(root) / ('.git/' + task_id + '-control.json')
    start = datetime.fromtimestamp(os.path.getmtime(prompt)).astimezone()
    end = datetime.now().astimezone()
    sec = (end - start).total_seconds()
    c = {}
    if control.is_file():
        try:
            c = json.loads(control.read_text(encoding='utf-8'), object_pairs_hook=reject_duplicate_json_keys)
        except (ValueError, OSError, UnicodeError):
            c = {}
    tim = ('TIMING start=' + start.isoformat() + ' end=' + end.isoformat() + ' elapsed_sec=' + str(round(sec, 1))
           + ' elapsed_min=' + str(int(sec // 60)))
    state = ('STATE done=' + ','.join(c.get('done', [])) + ' halted=' + str(c.get('halted'))
             + (' bundle=' + str(c['bundle_outcome']) if 'bundle_outcome' in c else ''))
    return tim, state, c


def _legacy_preapply_record_allowed(batch, control, step, steps):
    """The first runner-update production's old runner cannot record pre-apply steps.

    A missing record can be substituted only for a completed pre-apply step if the
    current runner is the exact authored successor and the bound runner equals the
    Base blob. No S1 may be synthesized from a missing record.
    """
    spec = batch.spec
    if (spec.get('kind') != 'production' or spec.get('runner_update') is not True or
            'apply' not in control.get('done', []) or step not in steps[:steps.index('apply')+1]):
        return False
    try:
        current = sha256_bytes((Path(batch.root) / RUNNER_REL).read_bytes())
        base_blob = git_bytes(batch.root, 'cat-file', 'blob', spec['base_oid'] + ':' + RUNNER_REL)
        if runner_declares_native_preview(base_blob):
            return False
        base = sha256_bytes(base_blob)
    except (Halt, OSError):
        return False
    return (current == spec['authors'][RUNNER_REL]['sha256'] and
            base == control.get('runner_sha256') and current != base)


def _step_output_lines(batch, steps, control):
    """Reconstruct only complete, single-execution task artifacts in step order."""
    done = control.get('done')
    halted = control.get('halted')
    if not isinstance(done, list) or done != steps[:len(done)] or not isinstance(halted, (str, type(None))):
        raise Halt('REPLY_CONTROL_INVALID')
    if halted:
        stopped = halted.split(':', 1)[0]
        if len(done) >= len(steps) or stopped != steps[len(done)]:
            raise Halt('REPLY_CONTROL_INVALID')
        included = done + [stopped]
    else:
        if done == steps:
            included = done
        elif len(done) < len(steps):
            # The halted-control write may itself fail. The previous control still
            # has halted=None, but the next step's complete result=1 record can
            # carry the secondary S1 plus the original S1_PRIMARY. No synthetic
            # PASS is allowed for that attempted step. The checker binds both.
            included = done + [steps[len(done)]]
        else:
            raise Halt('REPLY_CONTROL_INCOMPLETE')
    collected = []
    for step in included:
        rel = batch.artifact('step-' + step + '.out')
        path = Path(batch.root) / rel
        if not path.is_file():
            if step in done and _legacy_preapply_record_allowed(batch, control, step, steps):
                collected.append('STEP_PASS ' + step)
                continue
            raise Halt('REPLY_STEP_OUTPUT_MISSING')
        try:
            raw = path.read_bytes()
        except OSError:
            raise Halt('REPLY_STEP_OUTPUT_UNREADABLE') from None
        if not halted and step not in done and not step_record_complete(raw, step):
            # The attempted next step has no completion marker yet: it is still running or was interrupted.
            raise Halt('REPLY_STEP_IN_PROGRESS')
        if not halted and step not in done and raw.endswith(
                ('STEP_OUTPUT_COMPLETE step=' + step + ' result=0\n').encode('ascii')):
            # RC-2: the attempted step passed after control was read. The control snapshot is stale;
            # this is never a truncated record and never a PASS. timing() re-reads control to tell a
            # step that just finished (REPLY_STEP_IN_PROGRESS) from a lost control write.
            raise Halt('REPLY_CONTROL_STALE')
        if not raw or len(raw) > 1048576 or b'\r' in raw or b'\x00' in raw:
            raise Halt('REPLY_STEP_OUTPUT_INVALID')
        try:
            lines = raw.decode('utf-8', errors='strict').splitlines()
        except UnicodeDecodeError:
            raise Halt('REPLY_STEP_OUTPUT_INVALID') from None
        ending = 'STEP_OUTPUT_COMPLETE step=' + step + ' result=' + ('0' if step in done else '1')
        if not lines or lines[-1] != ending:
            raise Halt('REPLY_STEP_OUTPUT_TRUNCATED')
        if sum(x.startswith('STEP_OUTPUT_COMPLETE ') for x in lines) != 1:
            raise Halt('REPLY_STEP_OUTPUT_INVALID')
        lines = lines[:-1]
        if (step in done and lines.count('STEP_PASS ' + step) != 1) or (step not in done and
                any(x == 'STEP_PASS ' + step for x in lines)):
            raise Halt('REPLY_STEP_OUTPUT_INVALID')
        collected.extend(lines)
    return collected


def _self_check_reply(batch, reply_text):
    """Invoke the checker through CLI: never import reply_check into batch_runner."""
    rel = batch.write_new_artifact('executor-reply.txt', reply_text)
    try:
        cp = subprocess.run([PY, 'scripts/reply_check.py', '--prompt', batch.prompt_rel, '--reply', rel],
                            cwd=batch.root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=REPLY_SELF_CHECK_TIMEOUT, env=child_env())
    except (OSError, subprocess.TimeoutExpired):
        raise Halt('REPLY_SELF_CHECK_UNAVAILABLE') from None
    if cp.returncode not in (0, 2) or len(cp.stdout) > 16384:
        raise Halt('REPLY_SELF_CHECK_FAILED')
    try:
        lines = cp.stdout.decode('utf-8', errors='strict').splitlines()
    except UnicodeDecodeError:
        raise Halt('REPLY_SELF_CHECK_INVALID') from None
    if 'REPLY_CHECK FIELDS=PASS' not in lines:
        raise Halt('REPLY_SELF_CHECK_FAILED')
    # The checker's RESULT=PASS also covers a well-formed S1 whose evidence is N/A
    # (e.g. a non-bounded step). CLASS must never present such a halt as PASS.
    heads = [line for line in lines if line.startswith('REPLY_CHECK TASK=')]
    if len(heads) != 1 or not heads[0].startswith('REPLY_CHECK TASK=' + batch.task_id + ' '):
        raise Halt('REPLY_SELF_CHECK_INVALID')
    halted_reply = ' OUTCOME=S1=' in heads[0]
    result = [line.removeprefix('REPLY_CHECK RESULT=') for line in lines
              if line.startswith('REPLY_CHECK RESULT=')]
    if len(result) != 1 or result[0] not in ('PASS', 'CI_PENDING', 'NOT_VERIFIED'):
        raise Halt('REPLY_SELF_CHECK_INVALID')
    if cp.returncode != (0 if result[0] == 'PASS' else 2):
        raise Halt('REPLY_SELF_CHECK_CONTRADICTION')
    if halted_reply and result[0] == 'CI_PENDING':
        raise Halt('REPLY_SELF_CHECK_CONTRADICTION')
    return 'S1' if halted_reply else result[0]


def _require_control_unchanged(root, task_id, control):
    """RC-2: control must not change while the reply is assembled from step records.

    A step that ends during assembly rewrites control after its record is complete; the reply is then
    reported as still running, never as a truncated or stale record. Any re-read failure propagates and
    degrades to the manual fallback.
    """
    if _timing_lines(root, task_id)[2] != control:
        raise Halt('REPLY_STEP_IN_PROGRESS')


def timing(root, task_id):
    """One-shot, task-bound response; missing old-runner evidence is never guessed."""
    try:
        tim, state, control = _timing_lines(root, task_id)
    except (OSError, ValueError, KeyError, TypeError):
        print('EXECUTOR_REPLY_UNAVAILABLE TIMING_UNAVAILABLE')
        return 1
    try:
        if not control or not control.get('task_id') == task_id:
            raise Halt('REPLY_CONTROL_MISSING')
        batch = Batch(root, task_id)
        steps = derive_steps(batch.spec)
        if control.get('prompt_sha256') != sha256_bytes(batch.prompt_bytes):
            raise Halt('REPLY_CONTROL_BINDING_DRIFT')
        try:
            output = _step_output_lines(batch, steps, control)
        except Halt:
            _require_control_unchanged(root, task_id, control)
            raise
        _require_control_unchanged(root, task_id, control)
        body_lines = output + [tim, state]
        block_sha = canonical_reply_block_sha256(body_lines)
        reply_text = '\n'.join(body_lines + ['REPLY_BLOCK_SHA256=' + block_sha]) + '\n'
        status = _self_check_reply(batch, reply_text)
    except Exception as exc:  # noqa: BLE001 - any reply failure degrades to the manual fallback
        code = str(exc) if isinstance(exc, Halt) else 'REPLY_UNAVAILABLE'
        # Fallback keeps the legacy contract: TIMING and STATE remain the last two lines.
        # timing stays a read-only reporter with rc 0; the fixed UNAVAILABLE line, not the
        # exit code, selects the template's manual fallback.
        print('EXECUTOR_REPLY_UNAVAILABLE ' + code)
        print(tim)
        print(state)
        return 0
    # Success: TIMING/STATE appear once, inside the block, so a whole-output copy cannot repeat them.
    print('EXECUTOR_REPLY_BEGIN')
    print(reply_text, end='')
    print('EXECUTOR_REPLY_END')
    print('REPLY_SELF_CHECK=PASS CLASS=' + status)
    print('EXECUTOR_REPLY_FILE=.git/' + task_id + '-executor-reply.txt sha256=' + sha256_bytes(reply_text.encode('utf-8')))
    return 0


def report_halt(h, step):
    """Print the fixed S1 line and, for a failed child command, one fixed-vocabulary S1_DETAIL line."""
    print('S1 ' + str(h) + ' | step ' + step)
    if h.detail:
        print('S1_DETAIL ' + h.detail)


def report_failed_list(batch, step, code):
    """D2: the one S1 failed list of a persisted S1 inside a step (GATE_FAILED, CI_FAILED or FAILED_LIST_UNAVAILABLE).

    Diagnostics only: any problem prints the fixed unavailable form, never replaces or hides the S1 line.
    """
    try:
        lines = gate_report.failed_list_lines(batch.root, batch.task_id, step, code, getattr(batch, 'ci_jobs', None))
    except Exception:  # noqa: BLE001
        lines = ['S1_FAILED_LIST kind=FAILED_LIST_UNAVAILABLE reason=LIST_ERROR']
    for line in lines:
        print(line)


def report_s1_metadata(batch, step, h):
    """Best-effort metadata after persisted halted control; never overrides original S1."""
    if batch is None:
        return
    try:
        prefix = '.git/' + batch.task_id + '-'
        def validate_current_artifact(rel):
            if not rel.startswith(prefix) or batch.artifact(rel[len(prefix):]) != rel:
                raise EvidenceError('S1_EVIDENCE_ARTIFACT_BINDING_MISMATCH')
        for line in create_metadata(batch.root, batch.task_id, step, str(h),
                                    validate_artifact=validate_current_artifact):
            print(line)
    except Exception:  # noqa: BLE001 - S1 already persisted; diagnostics cannot override it
        print('S1_EVIDENCE_STATUS=UNAVAILABLE')



def report_s1_full_capture(batch, step, h):
    """Best-effort portable capture after original S1; failure never overrides S1."""
    if batch is None:
        return
    try:
        prefix = '.git/' + batch.task_id + '-'
        def validate_current_artifact(rel):
            if not rel.startswith(prefix) or batch.artifact(rel[len(prefix):]) != rel:
                raise FullCaptureError('S1_CAPTURE_ARTIFACT_BINDING_MISMATCH')
        for line in create_full_capture(batch.root, batch.task_id, batch.spec['base_oid'],
                                        batch.spec['branch'], step, str(h), validate_artifact=validate_current_artifact):
            print(line)
    except Exception:  # noqa: BLE001 - original S1 already persisted and printed
        print('S1_FULL_CAPTURE_STATUS=UNAVAILABLE')


def report_s1_draft(batch, step, h):
    """Best-effort schema-2 candidate draft under .git/; failure never overrides S1."""
    if batch is None:
        return
    try:
        prefix = '.git/' + batch.task_id + '-'
        def validate_current_artifact(rel):
            if not rel.startswith(prefix) or batch.artifact(rel[len(prefix):]) != rel:
                raise DraftError('S1_DRAFT_ARTIFACT_BINDING_MISMATCH')
        for line in create_s1_draft(batch.root, batch.task_id, step, str(h),
                                    validate_artifact=validate_current_artifact):
            print(line)
    except Exception:  # noqa: BLE001 - original S1 already persisted; diagnostics cannot override it
        print('S1_DRAFT_STATUS=UNAVAILABLE')


def _report_persisted_s1_diagnostics(batch, step, h):
    """Emit all best-effort S1 diagnostics after control halt persistence succeeds."""
    report_failed_list(batch, step, str(h))
    report_s1_metadata(batch, step, h)
    if step == 'native_preview':
        print('S1_FULL_CAPTURE_STATUS=INCOMPLETE_NO_UNPUBLISHED_COMMIT')
    else:
        report_s1_full_capture(batch, step, h)
    report_s1_draft(batch, step, h)


def _halt_with_timing(root, task_id):
    """S1 terminal reporter in this invocation; no duplicate/manual timing.

    Incomplete precontrol evidence safely produces the existing
    EXECUTOR_REPLY_UNAVAILABLE fallback; it never grants PASS.
    """
    timing(root, task_id)
    return 1


# ---------------------------------------------------------------------------
# G5-b: one command that runs every remaining step, and a read-only position check
# ---------------------------------------------------------------------------

RUN_LOCK = 'run.lock'
# One byte far beyond any real end of file is locked, so a reader of the lock file is never blocked by it.
RUN_LOCK_OFFSET = 1 << 20
_IS_WINDOWS = os.name == 'nt'
RUN_REFUSED_EXIT = 2
RUN_ACTIVE_EXIT = 3
RUN_UNRESOLVED_EXIT = 4
RUN_RUNNER_UPDATED_EXIT = 5
RUN_IDLE_EXIT = 6
RUN_STEP_TIMEOUT_EXIT = 7
RUN_TOTAL_TIMEOUT_EXIT = 8
# The work tree must show no file change for this long before a native_preview batch may start (formerly the
# hand-run PRESTART block C): an IDE or another tool that still writes into the tree makes the run unsafe.
IDLE_SECONDS = 210


def _lock_region(handle, lock):
    """Take (lock=True) or drop an exclusive, non-blocking operating-system lock; False when it is not granted.

    The operating system drops the lock when the owning process ends for any reason, so a crashed run never
    leaves a stale lock behind and no process id or timestamp is ever trusted.
    """
    try:
        if _IS_WINDOWS:
            import msvcrt
            handle.seek(RUN_LOCK_OFFSET)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK if lock else msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), (fcntl.LOCK_EX | fcntl.LOCK_NB) if lock else fcntl.LOCK_UN)
    except OSError:
        return False
    return True


def _open_run_lock(batch):
    rel = batch.artifact(RUN_LOCK)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    try:
        return os.fdopen(os.open(Path(batch.root) / rel, flags, 0o600), 'r+b')
    except OSError:
        raise Halt('RUN_LOCK_OPEN_FAILED') from None


def _probe_run_lock(batch):
    """Read-only: 'FREE' (no lock file, or the lock is obtainable), 'HELD' by a running process, or 'UNKNOWN'."""
    path = Path(batch.root) / batch.artifact(RUN_LOCK)
    if not os.path.lexists(path):
        return 'FREE'
    try:
        handle = open(path, 'r+b')
    except OSError:
        return 'UNKNOWN'
    try:
        if not _lock_region(handle, True):
            return 'HELD'
        _lock_region(handle, False)
        return 'FREE'
    finally:
        handle.close()


def _record_state(batch, step):
    """'ABSENT', 'OPEN' (started, no completion marker) or 'COMPLETE' for a step's task-local record."""
    path = Path(batch.root) / batch.artifact('step-' + step + '.out')
    if not os.path.lexists(path):
        return 'ABSENT'
    try:
        raw = path.read_bytes()
    except OSError:
        return 'OPEN'
    return 'COMPLETE' if step_record_complete(raw, step) else 'OPEN'


def _record_passed(batch, step):
    """True only when a step's task-local record ends with its own result=0 completion marker."""
    path = Path(batch.root) / batch.artifact('step-' + step + '.out')
    try:
        raw = path.read_bytes()
    except OSError:
        return False
    return step_record_complete(raw, step) and raw.endswith(
        b'STEP_OUTPUT_COMPLETE step=' + step.encode('ascii') + b' result=0\n')


def _run_position(batch, steps, control):
    """Read-only classification of where a task stands: (state, next_step).

    NOT_STARTED and RESUMABLE are the only states from which a run may continue. INTERRUPTED means the next
    step began and never finished, so it may have changed the work tree or the remote: it is never repeated
    automatically. Every other state needs a person.
    """
    if control is None:
        return 'NOT_STARTED', steps[0]
    if (control.get('task_id') != batch.task_id
            or control.get('prompt_sha256') != sha256_bytes(batch.prompt_bytes)):
        return 'BINDING_DRIFT', None
    if control.get('halted'):
        return 'HALTED', None
    done = control.get('done')
    if not isinstance(done, list) or done != steps[:len(done)]:
        return 'CONTROL_INCONSISTENT', None
    if done and not _record_passed(batch, done[-1]):
        # The last step in control has no result=0 completion marker: it ended in an S1 that did not lock the
        # task (for example STEP_OUTPUT_WRITE_FAILED) or was stopped after control was written. Never continue.
        return 'PREVIOUS_STEP_UNCONFIRMED', done[-1]
    if len(done) == len(steps):
        return 'COMPLETE', None
    step = steps[len(done)]
    record = _record_state(batch, step)
    if record == 'OPEN':
        return 'INTERRUPTED', step
    if record == 'COMPLETE':
        return 'CONTROL_INCONSISTENT', step
    return 'RESUMABLE', step


def resume_check(root, task_id):
    """Print one fixed line that says whether and where a task can continue. Reads only; changes nothing."""
    try:
        batch = Batch(root, task_id)
        steps = derive_steps(batch.spec)
        if not steps:
            raise Halt('UNKNOWN_STEP')
        control = load_control(batch)
        state, step = _run_position(batch, steps, control)
        lock = _probe_run_lock(batch)
    except Halt as h:
        print('RESUME_CHECK STATE=UNAVAILABLE CODE=' + str(h))
        return 1
    except (OSError, UnicodeDecodeError):
        print('RESUME_CHECK STATE=UNAVAILABLE CODE=PROMPT_UNREADABLE')
        return 1
    if lock != 'FREE':
        state = 'RUNNING' if lock == 'HELD' else 'UNKNOWN_LOCK'
    done = ','.join(control.get('done', [])) if isinstance(control, dict) and isinstance(control.get('done'), list) else ''
    halted = control.get('halted') if isinstance(control, dict) else None
    print('RESUME_CHECK STATE=' + state + ' NEXT=' + (step or 'none') + ' DONE=' + (done or 'none')
          + ' HALTED=' + str(halted) + ' LOCK=' + lock)
    return 0


class StepTimeoutError(Exception):
    """Raised when a spawned step or resumed run exceeds its outer bounded limit (C4)."""

    def __init__(self, step, limit, kill_status):
        super().__init__(step + ':' + str(kill_status))
        self.step = step
        self.limit = limit
        self.kill_status = kill_status


def _write_stream_bytes(stream, chunk, decoder=None):
    buf = getattr(stream, 'buffer', None)
    if buf is not None:
        buf.write(chunk)
        buf.flush()
    else:
        text = decoder.decode(chunk) if decoder is not None else chunk.decode('utf-8', errors='replace')
        if text:
            stream.write(text)
            stream.flush()


def _drain_capture_file(path, offset, stream, decoder):
    """Read new bytes written to capture_path from offset and emit them to stream."""
    try:
        with open(path, 'rb') as fh:
            fh.seek(offset)
            chunk = fh.read()
    except OSError:
        return offset
    if chunk:
        _write_stream_bytes(stream, chunk, decoder)
    return offset + len(chunk)


def _relay_stream_file(path, stop_event, stream, decoder, poll_interval, relayed_out):
    """Tail capture_path live to stream while child runs (C1)."""
    while not stop_event.wait(poll_interval):
        relayed_out[0] = _drain_capture_file(path, relayed_out[0], stream, decoder)
    relayed_out[0] = _drain_capture_file(path, relayed_out[0], stream, decoder)


def _run_streaming_bounded(cmd, cwd, timeout, *, stream=None, poll_interval=0.05):
    """Run cmd through bounded_process.run_bounded with live capture_path tailing (C1)."""
    out_stream = sys.stdout if stream is None else stream
    decoder = None if getattr(out_stream, 'buffer', None) is not None else codecs.getincrementaldecoder('utf-8')('replace')
    with tempfile.TemporaryDirectory(prefix='hhai-step-stream-') as td:
        capture_path = os.path.join(td, 'step.out')
        stop_event = threading.Event()
        relayed = [0]
        relay = threading.Thread(
            target=_relay_stream_file,
            args=(capture_path, stop_event, out_stream, decoder, poll_interval, relayed),
        )
        relay.start()
        try:
            res = run_bounded(
                cmd, cwd=cwd, timeout=timeout, env=child_env(),
                merge_stderr=True, capture_path=capture_path,
            )
        finally:
            stop_event.set()
            relay.join()
        if res.launch_error is None and len(res.stdout) > relayed[0]:
            _write_stream_bytes(out_stream, res.stdout[relayed[0]:], decoder)
        if decoder is not None:
            rem_txt = decoder.decode(b'', final=True)
            if rem_txt:
                out_stream.write(rem_txt)
                out_stream.flush()
        return res


def _spawn_step(root, task_id, step, timeout=None, *, stream=None, poll_interval=0.05):
    """Run one step in a bounded process tree with live streamed output (C1/C2/C4)."""
    limit = step_timeout_limit(step, Batch(root, task_id).spec if step == 'focused' else None) if timeout is None else timeout
    res = _run_streaming_bounded(
        [PY, str(Path(root) / RUNNER_REL), '--task-id', task_id, step],
        root, limit, stream=stream, poll_interval=poll_interval,
    )
    if res.launch_error is not None:
        return 127
    if res.timed_out:
        raise StepTimeoutError(step, limit, res.kill_status)
    return int(res.returncode)


def _spawn_resumed_run(root, task_id, remaining_sec, outer_timeout, *, stream=None, poll_interval=0.05):
    """Spawn the single resumed run with explicit CLI args (no env var, C7)."""
    res = _run_streaming_bounded(
        [PY, str(Path(root) / RUNNER_REL), '--task-id', task_id, 'run',
         '--runner-resumed', '--run-budget-sec', f'{remaining_sec:.3f}'],
        root, outer_timeout, stream=stream, poll_interval=poll_interval,
    )
    if res.launch_error is not None:
        raise Halt('RUNNER_RESUME_LAUNCH_FAILED')
    if res.timed_out:
        raise StepTimeoutError('run', outer_timeout, res.kill_status)
    return int(res.returncode)


def _call_spawn(spawn, root, task_id, step, timeout):
    """Pass timeout when spawn accepts it; stay compatible with legacy 3-arg test doubles."""
    params = inspect.signature(spawn).parameters
    if 'timeout' in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return spawn(root, task_id, step, timeout=timeout)
    return spawn(root, task_id, step)


def _idle_snapshot(batch):
    """Metadata of every file and directory of the work tree, except this task's own artifacts under .git."""
    import batch_sim
    root = Path(batch.root)
    own = '.git/' + batch.task_id + '-'
    entries = []
    for path in batch_sim._source_paths(root):
        rel = path.relative_to(root).as_posix()
        if not rel.startswith(own):
            st = os.lstat(path)
            entries.append((rel, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
    return tuple(entries)


def _idle_check_required(batch):
    """Only a real native_preview production waits: a simulation has no IDE and must not sleep."""
    spec = batch.spec
    if spec.get('kind') != 'production' or spec.get('native_preview') is not True:
        return False
    import native_preview
    try:
        return not native_preview.simulated_worktree(batch.root, spec['base_oid'])
    except native_preview.PreviewError:
        return True


def _git_idle_check(batch, sleep=time.sleep, snapshot=_idle_snapshot, seconds=IDLE_SECONDS):
    """One fixed line: GIT_IDLE_OK, GIT_IDLE_CHANGED or GIT_IDLE_CHECK_FAILED (the tokens of the old block C)."""
    try:
        before = snapshot(batch)
        sleep(seconds)
        after = snapshot(batch)
    except (OSError, ImportError):
        return 'GIT_IDLE_CHECK_FAILED'
    return 'GIT_IDLE_OK' if before == after else 'GIT_IDLE_CHANGED'


def _runner_digest(root):
    return sha256_bytes((Path(root) / RUNNER_REL).read_bytes())


def _is_valid_budget_sec(value):
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and 0 < value <= RUN_TOTAL_TIMEOUT_SECONDS)


def _validate_resume_preconditions(batch, root):
    """C7: --runner-resumed requires runner_update production, completed apply, and changed runner digest."""
    spec = batch.spec
    if spec.get('kind') != 'production' or spec.get('runner_update') is not True:
        raise Halt('RUNNER_RESUME_INVALID')
    control = load_control(batch)
    if not isinstance(control, dict) or 'apply' not in (control.get('done') or []):
        raise Halt('RUNNER_RESUME_INVALID')
    bound = control.get('runner_sha256')
    if not isinstance(bound, str) or not bound:
        raise Halt('RUNNER_RESUME_INVALID')
    try:
        if _runner_digest(root) == bound:
            raise Halt('RUNNER_RESUME_INVALID')
    except OSError:
        raise Halt('RUNNER_RESUME_INVALID') from None


def _run_loop(batch, steps, spawn, idle=_git_idle_check, runner_resumed=False,
              total_timeout=RUN_TOTAL_TIMEOUT_SECONDS, clock=time.monotonic):
    root, task_id = batch.root, batch.task_id
    started = False
    spawned = set()
    deadline = clock() + total_timeout
    # A batch that updates this file hands off once to the new runner after releasing run.lock (TD-228 / C6 / C7).
    watch = batch.spec.get('kind') == 'production' and batch.spec.get('runner_update') is True
    try:
        runner_before = _runner_digest(root) if watch else None
    except OSError:
        print('RUN_STOPPED CODE=RUNNER_UNREADABLE', flush=True)
        return RUN_UNRESOLVED_EXIT
    while True:
        try:
            control = load_control(batch)
            state, step = _run_position(batch, steps, control)
        except Halt as h:
            print('RUN_STOPPED CODE=' + str(h))
            return RUN_UNRESOLVED_EXIT
        if not started:
            print('RUN_START task=' + task_id + ' state=' + state + ' next=' + (step or 'none'), flush=True)
            started = True
        if state in ('COMPLETE', 'HALTED') and not spawned:
            # timing is one-shot (its reply artifact is created exclusively) and the protocol forbids a second
            # timing once TIMING or EXECUTOR_REPLY_UNAVAILABLE has appeared: a run that starts here only reports.
            print('RUN_STOPPED STATE=' + state + ' HALTED=' + str(control.get('halted')) + ' CODE=REPLY_NOT_REPEATED',
                  flush=True)
            return RUN_UNRESOLVED_EXIT if state == 'COMPLETE' else 1
        if state == 'COMPLETE':
            try:
                rc = _call_spawn(spawn, root, task_id, 'timing', step_timeout_limit('timing', batch.spec))
            except StepTimeoutError as exc:
                print('RUN_STOPPED STEP=timing CODE=STEP_TIMEOUT kill=' + exc.kill_status, flush=True)
                return RUN_STEP_TIMEOUT_EXIT
            # timing exits 0 also for its EXECUTOR_REPLY_UNAVAILABLE fallback, so this line never claims PASS.
            print('RUN_END STATE=COMPLETE TIMING_RC=' + str(rc), flush=True)
            return rc
        if state not in ('NOT_STARTED', 'RESUMABLE'):
            print('RUN_STOPPED STATE=' + state + ' NEXT=' + (step or 'none'), flush=True)
            return RUN_UNRESOLVED_EXIT
        if state == 'NOT_STARTED' and not spawned and _idle_check_required(batch):
            print('RUN_IDLE_CHECK seconds=' + str(IDLE_SECONDS), flush=True)
            verdict = idle(batch)
            print(verdict, flush=True)
            if verdict != 'GIT_IDLE_OK':
                print('RUN_STOPPED CODE=' + verdict, flush=True)
                return RUN_IDLE_EXIT
        # C3: outer wall budget only decides whether to start the next step; never truncates an active step.
        remaining = deadline - clock()
        if remaining <= 0:
            print('RUN_STOPPED CODE=RUN_TOTAL_TIMEOUT NEXT=' + step, flush=True)
            return RUN_TOTAL_TIMEOUT_EXIT
        if step in spawned:
            # Whatever control says, one run never starts the same step twice.
            print('RUN_STOPPED STEP=' + step + ' CODE=STEP_REPEATED', flush=True)
            return RUN_UNRESOLVED_EXIT
        spawned.add(step)
        limit = step_timeout_limit(step, batch.spec)
        try:
            rc = _call_spawn(spawn, root, task_id, step, limit)
        except StepTimeoutError as exc:
            # C4: leave control untouched so resume-check sees INTERRUPTED; emit timing once and stop.
            print('RUN_STOPPED STEP=' + step + ' CODE=STEP_TIMEOUT kill=' + exc.kill_status, flush=True)
            try:
                _call_spawn(spawn, root, task_id, 'timing', step_timeout_limit('timing', batch.spec))
            except StepTimeoutError:
                pass
            return RUN_STEP_TIMEOUT_EXIT
        if rc != 0:
            # The step already printed its own S1 and, through the existing halt path, the reply or its fallback.
            print('RUN_STOPPED STEP=' + step + ' RC=' + str(rc), flush=True)
            return rc
        try:
            moved = load_control(batch)
        except Halt:
            moved = None
        if not isinstance(moved, dict) or step not in (moved.get('done') or []):
            print('RUN_STOPPED STEP=' + step + ' CODE=CONTROL_NOT_ADVANCED', flush=True)
            try:
                _call_spawn(spawn, root, task_id, 'timing', step_timeout_limit('timing', batch.spec))
            except StepTimeoutError:
                pass
            return 1
        print('RUN_STEP_DONE step=' + step, flush=True)
        if watch:
            try:
                changed = _runner_digest(root) != runner_before
            except OSError:
                print('RUN_STOPPED CODE=RUNNER_UNREADABLE', flush=True)
                return RUN_UNRESOLVED_EXIT
            if changed:
                after = steps.index(step) + 1
                next_step = steps[after] if after < len(steps) else 'none'
                if runner_resumed:
                    print('RUN_STOPPED CODE=RUNNER_CHANGED_AGAIN NEXT=' + next_step, flush=True)
                    return RUN_UNRESOLVED_EXIT
                rem_after = deadline - clock()
                if rem_after <= 0:
                    print('RUN_STOPPED CODE=RUN_TOTAL_TIMEOUT NEXT=' + next_step, flush=True)
                    return RUN_TOTAL_TIMEOUT_EXIT
                print('RUN_RUNNER_RESUMING NEXT=' + next_step, flush=True)
                return ('_RESUME_RUNNER', next_step, rem_after)


def run_all(root, task_id, spawn=_spawn_step, idle=_git_idle_check, *, runner_resumed=False,
            total_timeout=RUN_TOTAL_TIMEOUT_SECONDS, resume_spawn=_spawn_resumed_run, clock=time.monotonic):
    """Run every remaining step in order under an exclusive lock; hand off once after runner update (TD-228/TD-230)."""
    lock = None
    try:
        if not _is_valid_budget_sec(total_timeout):
            raise Halt('RUN_BUDGET_INVALID')
        batch = Batch(root, task_id)
        steps = derive_steps(batch.spec)
        if not steps:
            raise Halt('UNKNOWN_STEP')
        for s in list(steps) + ['timing']:
            step_timeout_limit(s, batch.spec)
        check_sync_client_stopped()
        if load_control(batch) is None:
            check_worktree_sync_hygiene(batch.root)
        if runner_resumed:
            _validate_resume_preconditions(batch, root)
        lock = _open_run_lock(batch)
    except Halt as h:
        print('RUN_REFUSED CODE=' + str(h))
        return RUN_REFUSED_EXIT
    except (OSError, UnicodeDecodeError):
        print('RUN_REFUSED CODE=PROMPT_UNREADABLE')
        return RUN_REFUSED_EXIT

    prev_sigterm = None
    install_sigterm = (threading.current_thread() is threading.main_thread() and hasattr(signal, 'SIGTERM'))

    def _on_sigterm(_signum, _frame):
        raise KeyboardInterrupt

    outcome = None
    try:
        try:
            if not _lock_region(lock, True):
                print('RUN_REFUSED CODE=RUN_ALREADY_ACTIVE')
                return RUN_ACTIVE_EXIT
            if install_sigterm:
                prev_sigterm = signal.getsignal(signal.SIGTERM)
                signal.signal(signal.SIGTERM, _on_sigterm)
            try:
                outcome = _run_loop(batch, steps, spawn, idle, runner_resumed, total_timeout, clock)
            except KeyboardInterrupt:
                print('RUN_INTERRUPTED', flush=True)
                return 130
            finally:
                _lock_region(lock, False)
        finally:
            lock.close()

        if isinstance(outcome, tuple) and outcome[0] == '_RESUME_RUNNER':
            _, next_step, remaining = outcome
            rem_steps = (steps[steps.index(next_step):] + ['timing']) if next_step != 'none' else ['timing']
            outer_timeout = remaining + max(step_timeout_limit(s, batch.spec) for s in rem_steps)
            try:
                return resume_spawn(root, task_id, remaining, outer_timeout)
            except Halt as h:
                print('RUN_STOPPED CODE=' + str(h), flush=True)
                return RUN_UNRESOLVED_EXIT
            except StepTimeoutError as exc:
                print('RUN_STOPPED STEP=run CODE=RUNNER_RESUME_TIMEOUT kill=' + exc.kill_status, flush=True)
                return RUN_STEP_TIMEOUT_EXIT
            except KeyboardInterrupt:
                print('RUN_INTERRUPTED', flush=True)
                return 130
        return outcome
    finally:
        if prev_sigterm is not None:
            signal.signal(signal.SIGTERM, prev_sigterm)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Canonical fixed-step batch runner (B-107).')
    parser.add_argument('--task-id', required=True)
    parser.add_argument('--runner-resumed', action='store_true')
    parser.add_argument('--run-budget-sec', default=None)
    parser.add_argument('step')
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        print('S1 USAGE')
        return 2
    task_id, step = args.task_id, args.step
    root = str(Path(__file__).resolve().parent.parent)
    if TASK_RE.fullmatch(task_id) is None:
        print('S1 TASK_ID_INVALID')
        return 2
    if args.runner_resumed and step != 'run':
        print('S1 USAGE')
        return 2
    if args.run_budget_sec is not None and not args.runner_resumed:
        print('S1 USAGE')
        return 2
    budget_sec = None
    if args.run_budget_sec is not None:
        try:
            budget_sec = float(args.run_budget_sec)
        except ValueError:
            print('S1 USAGE')
            return 2
        if not _is_valid_budget_sec(budget_sec):
            print('S1 USAGE')
            return 2
    try:
        if Path.cwd().resolve() != Path(root):
            raise Halt('WORKING_DIRECTORY_MISMATCH')
        if step == 'timing':
            return timing(root, task_id)
        if step == 'run':
            if not args.runner_resumed:
                return run_all(root, task_id)
            return run_all(root, task_id, runner_resumed=True,
                           total_timeout=RUN_TOTAL_TIMEOUT_SECONDS if budget_sec is None else budget_sec)
        if step == 'resume-check':
            return resume_check(root, task_id)
        batch = Batch(root, task_id)
        steps = derive_steps(batch.spec)
        if step not in steps:
            raise Halt('UNKNOWN_STEP')
        prompt_sha = sha256_bytes(batch.prompt_bytes)
        runner_sha = sha256_bytes((Path(root) / RUNNER_REL).read_bytes())
        control = load_control(batch)
        if control is None:
            if step != 'preflight':
                raise Halt('CONTROL_MISSING')
            try:
                precontrol_start_guard(batch)
            except Halt as pre_exc:
                if str(pre_exc) in PRECONTROL_SYNC_CODES:
                    print('PRECONDITION_REFUSED CODE=' + str(pre_exc) + ' | step preflight')
                    return RUN_REFUSED_EXIT
                raise
            control = {'task_id': task_id, 'prompt_sha256': prompt_sha, 'runner_sha256': runner_sha, 'done': [], 'halted': None}
            batch.write_new_artifact('control.json', json.dumps(control, indent=2) + chr(10))
        runner_sha = accepted_runner_sha(root, batch.spec, control, runner_sha)
        try:
            admitted = check_control(control, task_id, prompt_sha, runner_sha, steps, step)
        except Halt as order:
            # A step is still running (or was interrupted): say so instead of a bare order violation.
            # Control is deliberately not written: the running step owns it and rewrites it when it ends.
            if str(order) == 'STEP_ORDER_VIOLATION' and step_in_progress(batch, steps, control):
                raise Halt('STEP_IN_PROGRESS') from None
            raise
        if admitted == 'HALTED':
            print('S1 TASK_ALREADY_HALTED ' + str(control['halted']))
            return 1
    except Halt as h:
        report_halt(h, step)
        return _halt_with_timing(root, task_id)
    except (OSError, UnicodeDecodeError):
        print('S1 PROMPT_UNREADABLE | step ' + step)
        return _halt_with_timing(root, task_id)
    try:
        record = _StepRecord(batch, step)
    except Halt as error:
        if str(error) == 'STEP_OUTPUT_ALREADY_EXISTS' and step_record_open(batch, step):
            # The same step is still running (or was interrupted): its open record already blocks every later
            # step, and writing control here would race with the running step, which rewrites control when it ends.
            report_halt(Halt('STEP_IN_PROGRESS'), step)
            return _halt_with_timing(root, task_id)
        # No step may run without its durable record. This is not a prior step S1.
        control['halted'] = step + ':' + str(error)
        if save_control_or_s1(batch, control, step):
            report_halt(error, step)
        return _halt_with_timing(root, task_id)
    try:
        with contextlib.redirect_stdout(record):
            result = _execute_step(batch, step, control)
    except BaseException:
        record.abort()  # no terminal marker after an interrupted or crashed step
        raise
    completed = record.finish(result)
    if not completed:
        if result == 0:
            print('S1 STEP_OUTPUT_WRITE_FAILED | step ' + step)
        else:
            print('STEP_OUTPUT_STATUS=UNAVAILABLE')  # secondary error never overwrites S1
        return _halt_with_timing(root, task_id)
    return _halt_with_timing(root, task_id) if result != 0 else 0


def _execute_step(batch, step, control):
    try:
        outcome = getattr(batch, 'step_' + step)()
        if step == 'bundle':
            control['bundle_outcome'] = outcome
    except Halt as h:
        control['halted'] = step + ':' + str(h)
        if not save_control_or_s1(batch, control, step):
            # The secondary control-save S1 has already been printed; retain
            # the original step S1 as a separate, unambiguous bounded line.
            # Do not attempt metadata/full capture without persisted control.
            print('S1_PRIMARY ' + str(h) + ' | step ' + step)
            return 1
        report_halt(h, step)
        _report_persisted_s1_diagnostics(batch, step, h)
        return 1
    except Exception as ex:  # noqa: BLE001 - any unexpected failure locks the task with a fixed code
        control['halted'] = step + ':UNEXPECTED_' + type(ex).__name__
        if not save_control_or_s1(batch, control, step):
            print('S1_PRIMARY UNEXPECTED_' + type(ex).__name__ + ' | step ' + step)
            return 1
        print('S1 UNEXPECTED_' + type(ex).__name__ + ' | step ' + step)
        failure = Halt('UNEXPECTED_' + type(ex).__name__)
        _report_persisted_s1_diagnostics(batch, step, failure)
        return 1
    control['done'].append(step)
    if not save_control_or_s1(batch, control, step):
        return 1
    print('STEP_PASS ' + step)
    return 0



if __name__ == '__main__':
    sys.exit(main())

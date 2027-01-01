#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B-115 Q2 auditor-only five-stage, resumable draft preflight.

The user worktree and remote are NEVER written. Takes a clean local full Base clone,
reviewed author patch, and exact PLAN_JSON. All writes go under a new isolated --workdir.
Stages are ordered generate, as_if, base_diff_verify_all, traceability, check20.
No Git commit/push, no post-push bundle, no Windows-native claim. A separate canonical
batch_sim MINISIM remains mandatory before Executor author-prompt issue.
"""
import argparse
import ast
import base64
import binascii
import concurrent.futures
import difflib
import importlib.metadata
import locale
import math
import shlex
import tempfile
import time
import xml.etree.ElementTree as ET
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys

# Canonical tree-bounded runner; a timeout never leaves live pytest descendants by design.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bounded_process
import batch_sim
import batch_runner
import affected_tests
import gate4_groups
import production_template

STAGES = ('generate', 'as_if', 'base_diff_verify_all', 'traceability', 'check20', 'winemu_base_diff')
FAST_STAGES = ('generate', 'as_if', 'traceability', 'check20', 'fast_validate')
FAST_SKIPPED_FULL_STAGES = ('base_diff_verify_all', 'winemu_base_diff')
CACHE_SCHEMA = 1
PASS_RC = 0
MIN_GROUPS = 2
FAST_TIMEOUT = 1800
BASE_TIMEOUT = FAST_TIMEOUT * MIN_GROUPS
MAX_TIMEOUT = BASE_TIMEOUT * MIN_GROUPS
CLI_MAX_TIMEOUT = MAX_TIMEOUT * MIN_GROUPS
MAX_BASE_CACHE_BYTES = 33554432
MAX_BASE_CACHE_LOG_BYTES = MAX_BASE_CACHE_BYTES // MIN_GROUPS
MAX_BASE_CACHE_ENTRIES = 32
BASE_CACHE_LOCK_POLL_SEC = 0.25
DEFAULT_PRECHECK_LOCK_WAIT_SEC = FAST_TIMEOUT
DEFAULT_WARM_LOCK_WAIT_SEC = PASS_RC
REPLACE_RETRY_ATTEMPTS = 5
REPLACE_RETRY_DELAY_SEC = 0.05
_NO_EXTRA_OPEN_FLAGS = 0
_LOCK_OPEN_FLAGS = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', _NO_EXTRA_OPEN_FLAGS)
SEQ_MODE = ('sequential', CACHE_SCHEMA)
BASE_CACHE_ENTRY_RX = re.compile(r'^[0-9a-f]{64}\.json$')
GROUPED_MARKER_RX = re.compile(r'(?m)^(?:GATE4_GROUPS_RESULT status=PASS\b|GATE4_GROUPS mode=SEQUENTIAL reason=)')
LOCKFILE_NAMES = ('uv.lock', 'pyproject.toml', 'requirements.txt', '.nvmrc', '.node-lts-version')
CACHE_ENV_VARS = (
    'CI', 'GITHUB_ACTIONS', 'BUILD_NUMBER', 'FORCE_COLOR', 'PY_COLORS',
    'NO_COLOR', 'TERM', 'COLUMNS', 'LANG', 'LC_ALL', 'TZ',
)
CACHE_GIT_CONFIG_KEYS = ('core.autocrlf', 'core.eol', 'core.symlinks')
RUNTIME_ENV_SAFE_DIFF_KEYS = (
    'os', 'sys_platform', 'python_version', 'python_executable',
    'git_version', 'node_version', 'encoding_env', 'env_vars', 'clone_git_config',
)
_WIN_DRIVE_RX = re.compile(r'^([a-z]):')
FINGERPRINT_TOOLS = (
    'draft_precheck.py', 'check_consistency.py', 'execution_record.py', 'fingerprint.py',
    'verify_all.py', 'generate_rule_traceability.py', 'impact_scan.py', 'history_guard.py',
    'batch_sim.py', 'production_template.py', 'prompt_builder.py', 'taskboard_archive.py',
    's1_registry.py', 's1_draft.py', 'cap_count.py', 'diff_ast_mutate.py', 'dso_verify.py',
    'aud_pipeline.py',
)
GENERATED = ('docs/fingerprints/exec-latest.json', 'docs/governance/execution-record.json')
STATUS = ('docs/AUDIT-LOG.md', 'docs/EXEC-LOG.md', 'docs/TASKBOARD.md', 'docs/refactor-backlog.md')
HEX40 = re.compile(r'^[0-9a-f]{40}$')
HEX64 = re.compile(r'^[0-9a-f]{64}$')
SHA_LABEL = re.compile(r"(?i)(?<![A-Za-z0-9_])(?:[A-Za-z0-9_]*SHA[-_ ]?256)(?:\s*[:=：]\s*|\s+|\s*[（(]\s*)[`\"']?([0-9a-fA-F]{8,}(?:…|\.{3}|[0-9A-Za-z_]*))")
OID_LABEL = re.compile(r"(?i)\b(?:BASE_OID|CANDIDATE_OID|COMMIT_OID|MAIN_OID|main|parent)(?:\s*[:=：]\s*|\s+)[`\"']?([0-9a-fA-F]{8,}(?:…|\.{3}|[0-9A-Za-z_]*))")
GATE_FAIL = re.compile(r'FAILED gates \(\d+\): ([a-z_, ]+)', re.MULTILINE)
FAIL_ID = re.compile(r'^(?:FAILED|ERROR)\s+([A-Za-z0-9_./-]+\.py::[^\s]+)', re.MULTILINE)

class DraftError(Exception):
    pass

def require(ok, code):
    if not ok:
        raise DraftError(code)

def sha(data):
    return hashlib.sha256(data).hexdigest()

def sha_file(path):
    return sha(Path(path).read_bytes())

def cmd(args, cwd, *, timeout=240, log=None, env=None):
    # Never print captured stdout (it may contain test secrets). Only isolated logs hold it.
    r = bounded_process.run_bounded(list(args), str(cwd), timeout, env=env, merge_stderr=True)
    data = r.stdout
    if log:
        Path(log).write_bytes(data)
    if r.launch_error is not None:
        return 127, data
    if r.timed_out:
        return (124 if r.kill_status == bounded_process.KILL_TREE_SIGNALLED else 125), data
    return (r.returncode if r.returncode is not None else 125), data


def git(repo, *args, timeout=120):
    rc, output = cmd(['git', '-C', str(repo), *args], repo, timeout=timeout)
    require(rc == 0, 'GIT_NONZERO')
    return output.decode('utf-8', 'strict').strip()

def validate_plan(data, base):
    require(isinstance(data, dict) and data.get('base_oid') == base, 'PLAN_BASE_MISMATCH')
    require(isinstance(data.get('task_id'), str) and re.fullmatch(r'[A-Za-z0-9_-]+', data['task_id']), 'TASK_INVALID')
    allowed, needed = data.get('allowed_paths'), data.get('required_paths')
    require(isinstance(allowed, list) and isinstance(needed, list) and all(isinstance(x, str) for x in allowed+needed), 'PLAN_PATHS_INVALID')
    require(len(allowed) == len(set(allowed)) and set(needed).issubset(allowed), 'PLAN_PATHS_INVALID')
    for path in allowed:
        parts = path.split('/')
        require(not path.startswith('/') and len(parts)>0 and all(x not in ('', '.', '..') for x in parts)
                and '.git' not in parts and '\\' not in path and ':' not in path, 'PLAN_PATHS_UNSAFE')
    require(set(GENERATED).issubset(allowed), 'PLAN_MISSING_GENERATED')
    return set(allowed)

def validate_author_targets(root, plan, *, prompt=None, synthetic=False):
    """C3: before applying any patch, use the production runner's exact target guard.

    PLAN required paths must be exactly the prompt's author keys plus the two
    generated files. Never substitute a Git-apply success for this guard.
    Synthetic unit fixtures can omit a production prompt; they still use the
    same runner target guard on their plan's author paths.
    """
    required = set(plan['required_paths']) - set(GENERATED)
    require(bool(required), 'AUTHOR_TARGET_SCOPE_MISMATCH')
    if synthetic:
        targets = sorted(required)
    else:
        require(prompt is not None and prompt.is_file(), 'AUTHOR_TARGET_PROMPT_MISSING')
        try:
            lines = prompt.read_text(encoding='utf-8').splitlines()
            spec = batch_runner.load_spec(lines, plan['task_id'])
        except (batch_runner.Halt, UnicodeError, ValueError):
            raise DraftError('AUTHOR_TARGET_PROMPT_INVALID') from None
        require(spec.get('kind') == 'production' and spec['base_oid'] == plan['base_oid'],
                'AUTHOR_TARGET_SPEC_DRIFT')
        require(set(spec['authors']) == required, 'AUTHOR_TARGET_SCOPE_MISMATCH')
        targets = sorted(spec['authors'])  # Keep authors are read via runner.author_target too.
    for path in targets:
        require(batch_runner.safe_author_path(path), 'AUTHOR_TARGET_UNSAFE_PATH')
        try:
            batch_runner.author_target(str(root), path)
        except batch_runner.Halt as exc:
            raise DraftError('AUTHOR_TARGET_' + str(exc)) from None
    return targets


def lint_added_sha_labels(diff, paths=STATUS):
    """Check new state-document lines only, not immutable historical rows or negative fixtures.
    `SHA256=...` => 64 hex; `main=...`/`BASE_OID=...` => 40 hex.
    """
    bad=[]
    file=None
    for line in diff.decode('utf-8','strict').splitlines():
        if line.startswith('+++ b/'):
            file=line[6:]
        elif line.startswith('+') and not line.startswith('+++') and file in paths:
            text=line[1:]
            for rx, length in ((SHA_LABEL, 64),(OID_LABEL,40)):
                for m in rx.finditer(text):
                    value=m.group(1)
                    if len(value)!=length or not re.fullmatch('[0-9a-fA-F]+',value):
                        bad.append({'file':file,'field':m.group(0).split(value)[0],'actual_length':len(value)})
    return bad

def fail_ids(log_bytes):
    text=log_bytes.decode('utf-8','replace')
    return sorted(set(FAIL_ID.findall(text)))

def fingerprint(source, patch, plan, scripts_dir, workspace, *, definition=None, prompt=None):
    tools = [scripts_dir / name for name in FINGERPRINT_TOOLS]
    tool_h=sha(json.dumps({p.name:sha_file(p) for p in tools},sort_keys=True).encode('utf8'))
    env_data={'os':platform.platform(),'python':sys.version, 'python_executable':_normalize_python_executable(sys.executable),
              'uid':getattr(os,'getuid',lambda:None)(), 'cwd_path_bytes':len(str(workspace).encode()),
              'git': cmd(['git','--version'],source)[1].decode('utf-8','replace').strip(),
              'node': cmd(['node','--version'],source)[1].decode('utf-8','replace').strip()}
    env_h=sha(json.dumps(env_data,sort_keys=True).encode('utf8'))
    hashes={'BASE_OID':git(source,'rev-parse','HEAD'), 'AUTHOR_SHA256':sha_file(patch),
            'PLAN_SHA256':sha_file(plan),'TOOL_SHA256':tool_h,'ENV_SHA256':env_h}
    hashes['DEFINITION_SHA256']=sha_file(definition) if definition else 'NONE'
    hashes['PROMPT_SHA256']=sha_file(prompt) if prompt else 'NONE'
    hashes['CACHE_KEY_SHA256']=sha(json.dumps(hashes,sort_keys=True).encode('utf8'))
    return hashes


def assert_baseclone(baseclone, base_oid, expected_tree=None):
    # Verify the source of the baseline on every resume and immediately before Base tests.
    def probe(*args):
        rc, output = cmd(['git', '-C', str(baseclone), *args], baseclone)
        require(rc == 0, 'RESUME_BASECLONE_DRIFT')
        return output.decode('utf-8', 'strict').strip()
    require((baseclone/'.git').exists() and
            probe('rev-parse', 'HEAD') == base_oid and
            not probe('status', '--porcelain=v1', '--untracked-files=all'),
            'RESUME_BASECLONE_DRIFT')
    tree = probe('rev-parse', 'HEAD^{tree}')
    require(HEX40.fullmatch(tree) is not None and
            (expected_tree is None or tree == expected_tree), 'RESUME_BASECLONE_DRIFT')
    return tree

def candidate_digest(work):
    # Tracked diff alone omits new (untracked) author files; bind their bytes as well.
    repo=work/'candclone'
    h=hashlib.sha256(cmd(['git','-C',str(repo),'diff','--binary','HEAD'],work)[1])
    for rel in sorted(git(repo,'ls-files','--others','--exclude-standard').splitlines()):
        h.update(b'\0'+rel.encode('utf-8')+b'\0'+bytes.fromhex(sha_file(repo/rel)))
    return h.hexdigest()

def atomic_json(path, data):
    path=Path(path)
    tmp=path.with_suffix('.writing')
    require(not tmp.exists(), 'STATE_TEMP_EXISTS')
    with open(tmp,'xb') as f:
        f.write((json.dumps(data,indent=2,ensure_ascii=False,sort_keys=True)+'\n').encode('utf-8'))
        f.flush();os.fsync(f.fileno())
    os.replace(tmp,path)

SCRUB_GATE_DURATIONS_RX = re.compile(r'(?:^|\s)-p(?:\s+|=)?scripts\.gate_durations(?=\s|$)')


def _canonical_sha256(obj):
    return sha(json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8'))


def _lf_sha_file(path):
    return sha(Path(path).read_bytes().replace(b'\r\n', b'\n'))


def validate_base_cache_dir(cache_dir, *, source, work, extra_forbidden=()):
    """Reject symlink, non-dir, .git, or any realpath+casefold overlap with source, work, or packs."""
    s = str(cache_dir).strip() if isinstance(cache_dir, (str, Path)) else ''
    p = Path(s)
    real_str = os.path.realpath(s)
    real_cache = os.path.normcase(real_str)
    require(all((s, not p.is_symlink(), p.is_dir() == p.exists(), '.git' not in Path(real_cache).parts)),
            'BASE_CACHE_UNSAFE_PATH')
    for item in (source, work, Path(source) / '.git', *extra_forbidden):
        real_item = os.path.normcase(os.path.realpath(str(item)))
        try:
            require(os.path.commonpath([real_cache, real_item]) not in (real_cache, real_item), 'BASE_CACHE_UNSAFE_PATH')
        except ValueError:
            pass
    return Path(real_str)


def resolve_gate4_mode(requested_mode, *, env=None, cpu_count=None):
    """Resolve Gate 4 execution mode and group count; CI always stays sequential."""
    e = os.environ if env is None else env
    if any(map(e.get, ('CI', 'GITHUB_ACTIONS'))):
        require(requested_mode != 'grouped', 'GATE4_MODE_FORBIDDEN_IN_CI')
        return SEQ_MODE
    n = gate4_groups.group_count(os.cpu_count() if cpu_count is None else cpu_count)
    auto = (SEQ_MODE, ('grouped', n))[n >= MIN_GROUPS]
    return {'sequential': SEQ_MODE, 'grouped': ('grouped', n)}.get(requested_mode, auto)


def resolve_effective_timeout(cli_timeout, *, source, gate4_mode, groups_n, fast=False):
    """Resolve stage timeout from CLI override, gate4_timings.json, or fallback."""
    if cli_timeout is not None:
        require(type(cli_timeout) is int, 'INVALID_TIMEOUT')
        require(PASS_RC < cli_timeout <= CLI_MAX_TIMEOUT, 'INVALID_TIMEOUT')
        return (cli_timeout, 'CLI_EXPLICIT')
    timings, _ = ({}, '') if fast else gate4_groups.load_timings(str(Path(source) / 'scripts' / 'gate4_timings.json'))
    if not timings:
        return ((BASE_TIMEOUT, FAST_TIMEOUT)[fast], 'AUTO_FALLBACK')
    phase1, _, loads = gate4_groups.plan_groups(sorted(timings), timings, groups_n)
    if {'grouped': groups_n >= MIN_GROUPS}.get(gate4_mode):
        base_pred, floor = sum((*(timings[f] for f in phase1), max(loads, default=0.0))), BASE_TIMEOUT
    else:
        base_pred, floor = sum(timings.values()), FAST_TIMEOUT
    return (max(floor, min(MAX_TIMEOUT, math.ceil(sum((base_pred, 300.0)) * 2.5))), 'AUTO_TIMINGS')


def _build_verify_all_env(base_env, *, work, clone_name, gate4_mode):
    cleaned = ' '.join(SCRUB_GATE_DURATIONS_RX.sub('', base_env.get('PYTEST_ADDOPTS', '')).split())
    env = {k: v for k, v in base_env.items()
           if k not in ('HHAI_BATCH_SIM_ROOT', 'HHAI_GATE_DURATIONS_PREFIX', 'PYTEST_ADDOPTS')}
    if cleaned:
        env['PYTEST_ADDOPTS'] = cleaned
    if gate4_mode == 'grouped':
        env['HHAI_GATE_DURATIONS_PREFIX'] = str(Path(work) / f'base_diff_verify_all-{clone_name}.gate4')
    return env


def _normalize_python_executable(path_str, *, is_windows=None):
    """Normalize Windows ASCII drive prefix C:/c: without calling Path.resolve()."""
    win = sys.platform.startswith('win') if is_windows is None else bool(is_windows)
    if win and isinstance(path_str, str):
        return _WIN_DRIVE_RX.sub(lambda m: m.group(1).upper() + ':', path_str)
    return path_str


def _extract_runtime_env_summary(runtime_env):
    if not isinstance(runtime_env, dict):
        return {}
    return {k: runtime_env[k] for k in RUNTIME_ENV_SAFE_DIFF_KEYS if k in runtime_env}


def _base_cache_key_parts(*, base_oid, base_tree_oid, baseclone, gate4_mode, groups_n, effective_timeout, verify_env):
    """Build Unified Cache Contract v1 key structure for base_verify_all."""
    self_path = Path(__file__).resolve()
    tool_shas = {
        'draft_precheck.py': _lf_sha_file(self_path),
        'bounded_process.py': _lf_sha_file(self_path.parent / 'bounded_process.py'),
    }
    bc = Path(baseclone)
    lockfiles_sha256 = {n: _lf_sha_file(bc / n) for n in LOCKFILE_NAMES if (bc / n).is_file()}
    pkgs = sorted(
        f"{d.metadata.get('Name', '').strip().lower()}=={d.version}"
        for d in importlib.metadata.distributions()
        if d.metadata.get('Name')
    )
    rc_node, out_node = cmd(['node', '--version'], bc)
    git_cfg = {}
    for k in CACHE_GIT_CONFIG_KEYS:
        rc_g, out_g = cmd(['git', '-C', str(bc), 'config', '--get', k], bc)
        git_cfg[k] = (None, out_g.decode('utf-8', 'replace').strip())[rc_g == PASS_RC]
    runtime_env = {
        'os': platform.platform(),
        'sys_platform': sys.platform,
        'python_version': platform.python_version(),
        'python_executable': _normalize_python_executable(sys.executable),
        'git_version': cmd(['git', '--version'], bc)[1].decode('utf-8', 'replace').strip(),
        'node_version': (None, out_node.decode('utf-8', 'replace').strip())[rc_node == PASS_RC],
        'encoding_env': {
            'PYTHONUTF8': verify_env.get('PYTHONUTF8'),
            'PYTHONIOENCODING': verify_env.get('PYTHONIOENCODING'),
            'PYTHONHASHSEED': verify_env.get('PYTHONHASHSEED'),
            'PYTEST_ADDOPTS': verify_env.get('PYTEST_ADDOPTS'),
            'preferred_encoding': locale.getpreferredencoding(False),
            'filesystem_encoding': sys.getfilesystemencoding(),
        },
        'env_vars': {
            **{k: verify_env.get(k) for k in CACHE_ENV_VARS},
            'has_TEMP': bool(verify_env.get('TEMP')),
            'has_TMP': bool(verify_env.get('TMP')),
            'has_TMPDIR': bool(verify_env.get('TMPDIR')),
        },
        'clone_git_config': git_cfg,
    }
    return {
        'schema_version': CACHE_SCHEMA,
        'cache_kind': 'base_verify_all',
        'base_oid': base_oid,
        'tool_shas': tool_shas,
        'lockfiles_sha256': lockfiles_sha256,
        'installed_packages_sha256': _canonical_sha256(pkgs),
        'runtime_env': runtime_env,
        'kind_specific': {
            'base_tree_oid': base_tree_oid,
            'gate4_mode': gate4_mode,
            'gate4_groups_n': groups_n,
            'effective_timeout_sec': effective_timeout,
        },
    }


def _key_component_shas(parts):
    return {
        k: _canonical_sha256(parts[k])
        for k in ('base_oid', 'tool_shas', 'lockfiles_sha256', 'installed_packages_sha256', 'runtime_env', 'kind_specific')
    }


def compute_base_cache_key(*, base_oid, base_tree_oid, baseclone, gate4_mode, groups_n, effective_timeout, verify_env):
    """Compute Unified Cache Contract v1 SHA-256 key for base_verify_all."""
    return _canonical_sha256(_base_cache_key_parts(
        base_oid=base_oid, base_tree_oid=base_tree_oid, baseclone=baseclone,
        gate4_mode=gate4_mode, groups_n=groups_n, effective_timeout=effective_timeout, verify_env=verify_env,
    ))


def _parse_gate_bytes(raw):
    text = raw.decode('utf-8', 'replace')
    m_fail = GATE_FAIL.search(text)
    return {
        'EXIT_REASON': ['NONZERO', 'ALL_5_PASS'][bool(re.search(r'(?m)^ALL 5 GATES PASSED\s*$', text))],
        'FAIL_IDS': fail_ids(raw),
        'FAILED_GATES': sorted(m_fail.group(1).split(', ')) if m_fail else [],
        'GROUPED_MARKER': bool(GROUPED_MARKER_RX.search(text)),
        'LOG_SHA256': sha(raw),
    }


def parse_gate(log):
    return _parse_gate_bytes(Path(log).read_bytes())


def _is_pass_gate(gate, gate4_mode):
    marker_ok = {'grouped': bool(gate.get('GROUPED_MARKER'))}.get(gate4_mode, True)
    return (gate.get('EXIT_REASON'), gate.get('FAILED_GATES'), gate.get('FAIL_IDS'), marker_ok) == ('ALL_5_PASS', [], [], True)


def try_load_base_cache(cache_dir, cache_key, *, gate4_mode):
    """Load and strictly verify cached base_verify_all entry; return None on any mismatch or corruption."""
    p = Path(cache_dir) / f'{cache_key}.json'
    try:
        require(all((p.is_file(follow_symlinks=False), p.stat().st_size <= MAX_BASE_CACHE_BYTES)), 'C')
        doc = json.loads(p.read_bytes().decode('utf-8'))
        payload = doc['payload']
        bg = payload['base_gate']
        log_bytes = base64.b64decode(payload['base_log_b64'], validate=True)
        log_sha = sha(log_bytes)
        reparsed = _parse_gate_bytes(log_bytes)
        expected = (CACHE_SCHEMA, 'base_verify_all', cache_key, _canonical_sha256(payload),
                    PASS_RC, gate4_mode, payload.get('base_log_sha256'), bg.get('LOG_SHA256'))
        actual = (doc.get('schema_version'), doc.get('cache_kind'), doc.get('cache_key'),
                  doc.get('source_payload_sha256'), payload.get('base_rc'), payload.get('gate4_mode'),
                  log_sha, log_sha)
        require(all((actual == expected, _is_pass_gate(bg, gate4_mode),
                     len(log_bytes) <= MAX_BASE_CACHE_LOG_BYTES, _is_pass_gate(reparsed, gate4_mode))), 'C')
        return {
            'payload': payload,
            'log_bytes': log_bytes,
            'base_gate': reparsed,
            'source_payload_sha256': doc['source_payload_sha256'],
        }
    except (DraftError, OSError, UnicodeDecodeError, ValueError, TypeError, KeyError, AttributeError, binascii.Error):
        return None


def _replace_with_retry(src, dst, *, attempts=REPLACE_RETRY_ATTEMPTS, delay_sec=REPLACE_RETRY_DELAY_SEC):
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt + 1 >= attempts:
                raise
            time.sleep(delay_sec)


def _lock_fd_op(fd, *, lock):
    if os.name == 'nt':
        import msvcrt
        os.lseek(fd, PASS_RC, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK if lock else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, (fcntl.LOCK_EX | fcntl.LOCK_NB) if lock else fcntl.LOCK_UN)


def _try_lock_fd(fd):
    _lock_fd_op(fd, lock=True)


def _unlock_fd(fd):
    _lock_fd_op(fd, lock=False)


def _validate_lock_wait(raw, *, default):
    if raw is None:
        return default
    require(type(raw) is int and PASS_RC <= raw <= CLI_MAX_TIMEOUT, 'INVALID_LOCK_WAIT')
    return raw


def acquire_base_cache_lock(cache_dir, cache_key, *, gate4_mode=None, wait_sec=PASS_RC, poll_sec=BASE_CACHE_LOCK_POLL_SEC):
    """Acquire non-blocking OS-level per-key lock (for deduplication only); auto-released by OS on process exit."""
    require(HEX64.fullmatch(str(cache_key)) is not None, 'BASE_CACHE_KEY_INVALID')
    cdir = Path(cache_dir)
    lock_path = cdir / f'{cache_key}.lock'
    os.makedirs(cdir, exist_ok=True)
    require(not lock_path.is_symlink(), 'BASE_CACHE_UNSAFE_PATH')
    started = time.monotonic()
    deadline = started + max(0.0, float(wait_sec))
    fd = os.open(str(lock_path), _LOCK_OPEN_FLAGS, 0o644)
    try:
        while True:
            try:
                _try_lock_fd(fd)
            except OSError:
                if gate4_mode is not None:
                    cached = try_load_base_cache(cdir, cache_key, gate4_mode=gate4_mode)
                    if cached is not None:
                        return {
                            'acquired': False, 'lock_fd': None, 'lock_path': lock_path,
                            'outcome': 'WAITED_CACHE_HIT', 'cached': cached,
                            'waited_sec': round(time.monotonic() - started, 3),
                        }
                now_m = time.monotonic()
                if now_m >= deadline:
                    return {
                        'acquired': False, 'lock_fd': None, 'lock_path': lock_path,
                        'outcome': 'LOCK_BUSY', 'cached': None,
                        'waited_sec': round(now_m - started, 3),
                    }
                time.sleep(min(float(poll_sec), deadline - now_m))
            else:
                taken_fd = fd
                fd = None
                return {
                    'acquired': True, 'lock_fd': taken_fd, 'lock_path': lock_path,
                    'outcome': 'ACQUIRED', 'cached': None,
                    'waited_sec': round(time.monotonic() - started, 3),
                }
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def release_base_cache_lock(lock_fd):
    """Unlock and close OS-level lock descriptor without unlinking the lock file."""
    if lock_fd is None:
        return False
    try:
        _unlock_fd(lock_fd)
    except OSError:
        pass
    finally:
        try:
            os.close(lock_fd)
        except OSError:
            pass
    return True


def _diagnose_base_cache_miss(cache_dir, base_tree_oid, key_component_shas):
    cdir = Path(cache_dir)
    if not cdir.is_dir():
        return 'CACHE_EMPTY'
    candidates = sorted(
        (p for p in cdir.iterdir() if p.is_file(follow_symlinks=False) and BASE_CACHE_ENTRY_RX.fullmatch(p.name)),
        key=lambda p: (p.stat().st_mtime_ns, p.name),
        reverse=True,
    )
    if not candidates:
        return 'CACHE_EMPTY'
    for p in candidates:
        try:
            require(p.stat().st_size <= MAX_BASE_CACHE_BYTES, 'C')
            doc = json.loads(p.read_bytes().decode('utf-8'))
            payload = doc['payload']
            other_shas = payload.get('key_component_shas')
            if payload.get('base_tree_oid') == base_tree_oid and isinstance(other_shas, dict):
                diffs = sorted(k for k in (set(key_component_shas) | set(other_shas))
                               if key_component_shas.get(k) != other_shas.get(k))
                return ('DIFF_COMPONENTS:' + ','.join(diffs)) if diffs else 'CORRUPT_OR_MODE_MISMATCH'
        except (DraftError, OSError, UnicodeDecodeError, ValueError, TypeError, KeyError, AttributeError):
            return 'CORRUPT_OR_MODE_MISMATCH'
    return 'NO_MATCHING_BASE_TREE'


def _diagnose_runtime_env_diffs(cache_dir, base_tree_oid, current_runtime_env):
    cdir = Path(cache_dir)
    if not cdir.is_dir():
        return []
    curr_summary = _extract_runtime_env_summary(current_runtime_env)
    for p in sorted(
        (x for x in cdir.iterdir() if x.is_file(follow_symlinks=False) and BASE_CACHE_ENTRY_RX.fullmatch(x.name)),
        key=lambda x: (x.stat().st_mtime_ns, x.name),
        reverse=True,
    ):
        try:
            require(p.stat().st_size <= MAX_BASE_CACHE_BYTES, 'C')
            payload = json.loads(p.read_bytes().decode('utf-8'))['payload']
            other_summary = payload.get('runtime_env_summary')
            if payload.get('base_tree_oid') == base_tree_oid and isinstance(other_summary, dict):
                return [
                    {'key': k, 'cached': other_summary.get(k), 'current': curr_summary.get(k)}
                    for k in RUNTIME_ENV_SAFE_DIFF_KEYS
                    if other_summary.get(k) != curr_summary.get(k)
                ]
        except (DraftError, OSError, UnicodeDecodeError, ValueError, TypeError, KeyError, AttributeError):
            return []
    return []


def _format_runtime_env_diff_lines(diffs):
    def _d(v):
        return json.dumps(v, sort_keys=True, separators=(',', ':'), ensure_ascii=False)

    return [f'BASE_CACHE_RUNTIME_ENV_DIFF key={it["key"]} cached={_d(it.get("cached"))} current={_d(it.get("current"))}' for it in (diffs or ())]


def _base_cache_miss_hint(miss_reason):
    return 'NO_WARM_CACHE_FOR_BASE_TREE' if miss_reason == 'NO_MATCHING_BASE_TREE' else None


def store_base_cache(cache_dir, cache_key, *, payload):
    """Atomically store base_verify_all cache entry and evict oldest entries > 32; never raises."""
    cdir = Path(cache_dir)
    src_sha = _canonical_sha256(payload)
    envelope = {
        'schema_version': CACHE_SCHEMA,
        'cache_kind': 'base_verify_all',
        'cache_key': cache_key,
        'source_payload_sha256': src_sha,
        'created_at_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'payload': payload,
    }
    raw = (json.dumps(envelope, sort_keys=True, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    if len(raw) > MAX_BASE_CACHE_BYTES:
        return None, 'BASE_CACHE_OVERSIZED'
    tmp_name = None
    try:
        os.makedirs(cdir, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix='tmp-', suffix='.tmp', dir=str(cdir))
        with os.fdopen(fd, 'wb') as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        _replace_with_retry(tmp_name, cdir / f'{cache_key}.json')
        tmp_name = None
    except (OSError, ValueError) as exc:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        return None, f'BASE_CACHE_WRITE_WARN:{type(exc).__name__}'
    try:
        entries = [
            p for p in cdir.iterdir()
            if all((p.is_file(follow_symlinks=False), BASE_CACHE_ENTRY_RX.fullmatch(p.name)))
        ]
        victims = sorted((p for p in entries if p.name != f'{cache_key}.json'),
                         key=lambda p: (p.stat().st_mtime_ns, p.name))
        for old in victims[:max(PASS_RC, len(entries) - MAX_BASE_CACHE_ENTRIES)]:
            old.unlink()
    except (OSError, ValueError) as exc:
        return src_sha, f'BASE_CACHE_EVICT_WARN:{type(exc).__name__}'
    return src_sha, None


def classify_base_candidate(base_rc, candidate_rc, base_gate, candidate_gate, *, gate4_mode='sequential'):
    """Never turn two matching nonzero gate outcomes into a green verify_all."""
    require(base_rc == candidate_rc, 'VERIFY_EXIT_DIFFERENT')
    require(base_rc not in (124, 125, 127), 'VERIFY_TIMEOUT_OR_LAUNCH_FAILED')
    require(base_gate['FAILED_GATES'] == candidate_gate['FAILED_GATES'], 'VERIFY_FAILED_GATES_DIFFERENT')
    if candidate_rc == 0:
        require(base_gate.get('EXIT_REASON') == 'ALL_5_PASS' and
                candidate_gate.get('EXIT_REASON') == 'ALL_5_PASS', 'VERIFY_PASS_MARKER_MISSING')
        require(not base_gate['FAILED_GATES'] and not candidate_gate['FAIL_IDS'] and
                not base_gate['FAIL_IDS'], 'VERIFY_ZERO_WITH_FAILURE_DATA')
        if gate4_mode == 'grouped':
            require(all((base_gate.get('GROUPED_MARKER'), candidate_gate.get('GROUPED_MARKER'))),
                    'VERIFY_GATE4_GROUPED_MARKER_MISSING')
        return 'VERIFY_ALL_PASS'
    # No non-pytest gate has verifiable pytest node evidence; comparing names is not enough.
    permitted = {'unit_tests', 'webapp_tests'}
    failed = set(base_gate['FAILED_GATES'])
    require(failed and failed.issubset(permitted), 'VERIFY_NON_PYTEST_GATE_FAILED')
    # Combined pytest output cannot attribute node IDs to two failed gates safely.
    require(len(failed) == 1, 'VERIFY_NONZERO_WITHOUT_FAIL_IDS')
    # The strict parser intentionally excludes "FAILED gates (N): ..." summary lines.
    require(base_gate['FAIL_IDS'] and candidate_gate['FAIL_IDS'], 'VERIFY_NONZERO_WITHOUT_FAIL_IDS')
    for gate in failed:
        # Each failing pytest-backed gate needs at least one real pytest node ID.
        # Both named pytest gates emit identical pytest node syntax.
        require(any('.py::' in x for x in base_gate['FAIL_IDS']) and
                any('.py::' in x for x in candidate_gate['FAIL_IDS']),
                'VERIFY_NONZERO_WITHOUT_FAIL_IDS')
    extra = sorted(set(candidate_gate['FAIL_IDS']) - set(base_gate['FAIL_IDS']))
    require(not extra, 'VERIFY_NEW_FAILURE_IDS')
    return 'BASE_EQUIVALENT_NONZERO'


def verify_stage(repo, stage, result_dir, *, timeout):
    scripts='scripts/'
    def run(args, name, limit=timeout):
        rc,_=cmd([sys.executable,*args],repo,timeout=limit,log=result_dir/(stage+'-'+name+'.log'))
        return rc
    if stage=='generate':
        rc1=run([scripts+'fingerprint.py','--write'],'fingerprint')
        require(rc1==0,'GENERATE_FINGERPRINT_NONZERO')
        rc2=run([scripts+'execution_record.py','write','--repo-root',str(repo),'--plan-file',str(result_dir/'plan.json')],'execution_record')
        require(rc2==0,'GENERATE_RECORD_NONZERO')
        return {'GENERATED_SHA256':{p:sha_file(repo/p) for p in GENERATED}}
    if stage=='as_if':
        rc1=run([scripts+'check_consistency.py','--as-if-committed'],'consistency')
        rc2=run([scripts+'execution_record.py','verify','--as-if-committed'],'record_verify')
        require(rc1==0 and rc2==0,'AS_IF_NONZERO')
        return {'CHECKS':'PASS','EXECUTION_RECORD':'PASS'}
    if stage=='traceability':
        rc=run([scripts+'generate_rule_traceability.py','--check'],'traceability')
        require(rc==0,'TRACEABILITY_STALE')
        return {'TRACEABILITY':'PASS'}
    if stage=='check20':
        py=('import sys; sys.path.insert(0,"scripts"); import check_consistency as c; '
            'fails,infos=c._c20_column_failures("."); '
            'print(" ".join(infos)); sys.exit(1 if fails else 0)')
        rc=run(['-c',py],'check20')
        require(rc==0,'CHECK20_NONZERO')
        return {'CHECK20':'PASS'}
    raise DraftError('UNKNOWN_STAGE')


def _python_added_lines(base, candidate):
    """Actual added/replaced line numbers only; no historical unchanged-line lint."""
    before = base.splitlines(keepends=True)
    after = candidate.splitlines(keepends=True)
    changed = set()
    for tag, _, _, j1, j2 in difflib.SequenceMatcher(a=before, b=after, autojunk=False).get_opcodes():
        if tag in ('insert', 'replace'):
            changed.update(range(j1 + 1, j2 + 1))
    return changed


def lint_python_newlines(base_repo, candidate_repo, changed_paths):
    """AST-bound new/changed Python writes; dynamic newline/mode fail closed."""
    issues = []
    for rel in sorted(changed_paths):
        if not rel.endswith('.py'):
            continue
        target = candidate_repo / rel
        require(target.is_file(), 'NEWLINE_TARGET_MISSING')
        try:
            cand = target.read_text('utf-8')
            proc = subprocess.run(['git', '-C', str(base_repo), 'show', 'HEAD:' + rel],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
            if proc.returncode == 0:
                base = proc.stdout.decode('utf-8')
            else:
                require(not (base_repo / rel).exists(), 'NEWLINE_BASE_UNREADABLE')
                base = ''
            tree = ast.parse(cand, filename=rel)
        except (OSError, ValueError, UnicodeError, SyntaxError, subprocess.TimeoutExpired):
            raise DraftError('NEWLINE_AST_UNREADABLE') from None
        additions = _python_added_lines(base, cand)
        for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
            if not any(i in additions for i in range(call.lineno, call.end_lineno + 1)):
                continue
            name = call.func.id if isinstance(call.func, ast.Name) else (
                call.func.attr if isinstance(call.func, ast.Attribute) else None)
            if name not in ('write_text', 'open'):
                continue
            kws = {kw.arg: kw.value for kw in call.keywords}
            newline = kws.get('newline')
            valid_newline = (isinstance(newline, ast.Constant) and newline.value in ('', '\n'))
            if name == 'write_text':
                if not valid_newline:
                    issues.append({'path': rel, 'line': call.lineno, 'kind': 'WRITE_TEXT_NEWLINE'})
                continue
            owner = call.func.value.id if (isinstance(call.func, ast.Attribute)
                                           and isinstance(call.func.value, ast.Name)) else None
            if owner == 'os':
                continue  # os.open(path, flags): file-descriptor API, no text mode or newline translation
            # builtins.open / io.open take mode SECOND; Path.open takes mode FIRST.
            offset = 1 if (isinstance(call.func, ast.Name) or owner == 'io') else 0
            mode = kws.get('mode', call.args[offset] if len(call.args) > offset else ast.Constant('r'))
            if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
                m = mode.value
                if 'b' in m or not any(ch in m for ch in 'wax+'):
                    continue
            elif mode is None:
                continue
            else:
                issues.append({'path': rel, 'line': call.lineno, 'kind': 'DYNAMIC_TEXT_MODE'})
                continue
            if not valid_newline:
                issues.append({'path': rel, 'line': call.lineno, 'kind': 'TEXT_OPEN_NEWLINE'})
    return issues


def parse_junit_xml(path, rc, expected_paths):
    """Strict per-side pytest classification; ID = requested source path + class + parameterized test name."""
    require(rc in (0, 1) and path.is_file(), 'WINEMU_PYTEST_NONTEST_EXIT')
    try:
        root = ET.fromstring(path.read_bytes())
        suites = [root] if root.tag == 'testsuite' else (list(root) if root.tag == 'testsuites' else [])
        require(suites and all(x.tag == 'testsuite' for x in suites), 'WINEMU_XML_INVALID')
        counts = {'tests': 0, 'failures': 0, 'errors': 0, 'skipped': 0}
        cases = {}
        for suite in suites:
            for key in counts:
                v = int(suite.attrib[key])
                require(v >= 0, 'WINEMU_XML_INVALID')
                counts[key] += v
            for tc in suite:
                require(tc.tag == 'testcase', 'WINEMU_XML_INVALID')
                cname, name = tc.attrib['classname'], tc.attrib['name']
                matches = [p for p in expected_paths if cname == p[:-3].replace('/', '.') or
                           cname.startswith(p[:-3].replace('/', '.') + '.')]
                require(len(matches) == 1 and name, 'WINEMU_NODE_ID_UNMAPPED')
                pathrel = matches[0]
                prefix = pathrel[:-3].replace('/', '.')
                rest = cname[len(prefix):].lstrip('.')
                node_id = pathrel + ('::' + rest.replace('.', '::') if rest else '') + '::' + name
                require(node_id not in cases, 'WINEMU_NODE_ID_COLLISION')
                children = [x.tag for x in tc]
                require(all(t in ('failure','error','skipped','system-out','system-err') for t in children),
                        'WINEMU_XML_INVALID')
                status = next((x for x in ('failure', 'error', 'skipped') if x in children), 'passed')
                require(sum(x in children for x in ('failure', 'error', 'skipped')) <= 1,
                        'WINEMU_XML_INVALID')
                cases[node_id] = status
        require(counts['tests'] == len(cases) and counts['tests'] > 0 and
                counts['failures'] == list(cases.values()).count('failure') and
                counts['errors'] == list(cases.values()).count('error') and
                counts['skipped'] == list(cases.values()).count('skipped'), 'WINEMU_XML_COUNTS')
        failed = sorted(k for k, status in cases.items() if status in ('failure', 'error'))
        require((rc == 0 and not failed) or (rc == 1 and failed), 'WINEMU_XML_EXIT_MISMATCH')
        require(len(cases) > counts['skipped'], 'WINEMU_ALL_SKIPPED')
        return {'rc': rc, **counts, 'fail_ids': failed,
                'skipped_ids': sorted(k for k, v in cases.items() if v == 'skipped'),
                'executed_ids': sorted(k for k, v in cases.items() if v != 'skipped'),
                'junit_sha256': sha_file(path)}
    except (ET.ParseError, KeyError, TypeError, ValueError, UnicodeError, OSError):
        raise DraftError('WINEMU_XML_INVALID') from None


def focused_test_paths(args):
    """Reject selective pytest switches; no unknown options that could silently deselect tests."""
    paths = []
    for arg in args:
        require(isinstance(arg, str) and arg, 'WINEMU_FOCUSED_INVALID')
        if arg in ('-q', '-rs', '-ra', '-v', '-vv', '--tb=short'):
            continue
        require(not arg.startswith('-') and not arg.startswith('/') and not '\\' in arg,
                'WINEMU_FOCUSED_UNSAFE')
        rel = arg.split('::', 1)[0]
        require(rel.startswith('scripts/tests/') and rel.endswith('.py') and
                all(part not in ('', '.', '..') for part in rel.split('/')),
                'WINEMU_FOCUSED_UNSAFE')
        paths.append(rel)
    require(paths and len(paths) == len(set(paths)), 'WINEMU_FOCUSED_DUPLICATE')
    return paths


# Allowlist (fail closed): only state documents under docs/ may go without a focused test set; any other path,
# e.g. shared/*.js, .githooks/*, .gitattributes, pyproject.toml, uv.lock, .nvmrc or skills/**, may run as code.
PURE_STATE_PREFIX = 'docs/'
PURE_STATE_SUFFIXES = ('.md', '.json', '.txt')


def _is_code_or_runtime_path(path):
    return not (path.startswith(PURE_STATE_PREFIX) and path.endswith(PURE_STATE_SUFFIXES))


def validate_focused_binding(work, definition, prompt, plan, base):
    """Bind definition, prompt spec, and plan for Stage 6 winemu and --fast collect.

    Returns None for pure-state/docs batches (every allowed_paths entry starts with PURE_STATE_PREFIX 'docs/'
    and ends with PURE_STATE_SUFFIXES ('.md', '.json', '.txt'), and canonical_focused is None).
    Fails closed (WINEMU_FOCUSED_REQUIRED_FOR_CODE) when any non-allowlisted path omits focused.
    """
    d = json.loads(definition.read_bytes())
    pj = json.loads(plan.read_bytes())
    require(d.get('task_id') == pj.get('task_id') and d.get('base_oid') == base and
            d.get('kind') == 'production', 'WINEMU_DEFINITION_MISMATCH')
    lines = batch_runner.prompt_lines(prompt.read_bytes())
    spec = batch_runner.load_spec(lines, pj['task_id'])
    require(spec['kind'] == 'production' and spec['base_oid'] == base and
            spec['task_id'] == pj['task_id'], 'WINEMU_PROMPT_MISMATCH')
    expected = production_template.canonical_focused(d)
    if expected is None:
        require(spec.get('focused') is None, 'WINEMU_FOCUSED_DRIFT')
        require(not any(_is_code_or_runtime_path(p) for p in pj['allowed_paths']),
                'WINEMU_FOCUSED_REQUIRED_FOR_CODE')
        return None
    require(expected == spec.get('focused') and isinstance(expected, dict), 'WINEMU_FOCUSED_DRIFT')
    args = expected['pytest_args']
    paths = focused_test_paths(args)
    changed_tests = {p for p in pj['allowed_paths'] if p.startswith('scripts/tests/') and p.endswith('.py')}
    require(changed_tests.issubset(paths), 'WINEMU_FOCUSED_INCOMPLETE')
    for rel in paths:
        require((work / 'candclone' / rel).is_file(), 'WINEMU_CAND_TARGET_MISSING')
    return {'d': d, 'pj': pj, 'spec': spec, 'expected': expected,
            'args': args, 'paths': paths, 'changed_tests': changed_tests}


_JUNIT_ERR_MAP = {
    'JUNIT_MISSING': 'WINEMU_GROUP_JUNIT_MISSING',
    'JUNIT_UNREADABLE': 'WINEMU_XML_INVALID',
    'JUNIT_NO_SUITE': 'WINEMU_XML_INVALID',
    'JUNIT_DUPLICATE_OR_INVALID_CASE': 'WINEMU_NODE_ID_COLLISION',
}


def _merge_winemu_junit_strict(group_entries, merged_path, expected_paths):
    """Strictly merge grouped winemu JUnit XMLs (B4); delegates per-group checks to affected_tests."""
    merged_root = ET.Element('testsuites')
    seen_keys, covered_files = set(), set()
    for _gname, xml_path, g_files, g_rc in group_entries:
        require(g_rc in (0, 1), 'WINEMU_PYTEST_NONTEST_EXIT')
        try:
            parsed = affected_tests.parse_and_check_junit_strict(xml_path, g_files)
        except affected_tests.AffectedSelectError as exc:
            raise DraftError(_JUNIT_ERR_MAP.get(exc.code, 'WINEMU_MERGED_FILE_MISSING')) from None
        require(seen_keys.isdisjoint(parsed['case_keys']), 'WINEMU_NODE_ID_COLLISION')
        seen_keys.update(parsed['case_keys'])
        covered_files.update(parsed['file_counts'])
        root = ET.fromstring(xml_path.read_bytes())
        for s in root.iter('testsuite'):
            merged_root.append(s)
    require(set(expected_paths).issubset(covered_files), 'WINEMU_MERGED_FILE_MISSING')
    merged_path.write_bytes(ET.tostring(merged_root, encoding='utf-8', xml_declaration=True))


def _run_winemu_grouped(clone, node_args, junit_path, log_path, expected_paths, *, timeout, label):
    """Run winemu via gate4_groups.plan_groups (sequential first, then parallel) with STEP_TIMEOUT clamp."""
    flags = [a for a in node_args if a.startswith('-')]
    by_file = {}
    for t in (a for a in node_args if not a.startswith('-')):
        by_file.setdefault(t.split('::', 1)[0], []).append(t)
    timings, _ = gate4_groups.load_timings(str(clone / 'scripts' / 'gate4_timings.json'))
    n_groups = gate4_groups.group_count(os.cpu_count() or 2)
    phase1, groups, _ = gate4_groups.plan_groups(sorted(by_file), timings, max(1, n_groups), sequential=gate4_groups.SEQUENTIAL_FILES)
    seq_jobs = [('seq', phase1)] if phase1 else []
    par_jobs = [(f'g{i}', g) for i, g in enumerate(groups, 1) if g]
    all_jobs, started, group_out = seq_jobs + par_jobs, time.monotonic(), {}

    def _run_one(gname, g_files):
        rem = timeout - (time.monotonic() - started)
        require(rem >= 1, 'WINEMU_TIMEOUT')
        g_xml = junit_path.parent / f'winemu-{label.lower()}-{gname}.xml'
        g_xml.unlink(missing_ok=True)
        try:
            g_rc, g_raw = batch_sim.winemu_collect(str(clone), list(flags) + [t for f in g_files for t in by_file[f]], str(g_xml), timeout=min(batch_sim.STEP_TIMEOUT, int(rem)))
        except batch_sim.SimError:
            raise DraftError('WINEMU_PROFILE_FAILED') from None
        (junit_path.parent / f'winemu_base_diff-{label.lower()}-{gname}.log').write_bytes(g_raw)
        return gname, (gname, g_xml, g_files, g_rc, g_raw)

    for gname, g_files in seq_jobs:
        k, val = _run_one(gname, g_files)
        group_out[k] = val
    if par_jobs:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(len(par_jobs), n_groups))) as pool:
            for fut in concurrent.futures.as_completed([pool.submit(_run_one, g, f) for g, f in par_jobs]):
                k, val = fut.result()
                group_out[k] = val

    ordered = [group_out[g] for g, _ in all_jobs]
    log_path.write_bytes(b''.join(f'\n=== WINEMU {label} {g} rc={rc} ===\n'.encode('utf-8') + raw for g, _, _, rc, raw in ordered))
    _merge_winemu_junit_strict([(g, x, f, rc) for g, x, f, rc, _ in ordered], junit_path, expected_paths)
    final_rc = 0 if all(rc == 0 for _, _, _, rc, _ in ordered) else 1
    parsed = parse_junit_xml(junit_path, final_rc, expected_paths)
    parsed.update({'elapsed_sec': round(time.monotonic() - started, 3), 'log_sha256': sha_file(log_path), 'groups': [{'name': g, 'files': len(f), 'rc': rc} for g, _, f, rc, _ in ordered]})
    return parsed


def winemu_stage(work, definition, prompt, plan, base, *, timeout):
    """Sixth stage: one canonical source, two isolated Windows-profile grouped pytest runs + candidate receipt."""
    binding = validate_focused_binding(work, definition, prompt, plan, base)
    if binding is None:
        return {
            'STATUS': 'NOT_APPLICABLE_NO_FOCUSED',
            'REASON': 'PURE_STATE_OR_DOCS_NO_CODE_TESTS',
            'DEFINITION_SHA256': sha_file(definition),
            'PROMPT_SHA256': sha_file(prompt),
            'PYTEST_ARGS': [],
            'EXTRA_FAIL_IDS': [],
        }
    d, pj, spec = binding['d'], binding['pj'], binding['spec']
    args, paths, changed_tests = binding['args'], binding['paths'], binding['changed_tests']
    base_args = []
    excluded = []
    for arg in args:
        if arg.startswith('-'):
            base_args.append(arg)
            continue
        rel = arg.split('::', 1)[0]
        in_base = (work/'baseclone'/rel).is_file()
        in_cand = (work/'candclone'/rel).is_file()
        require(in_cand, 'WINEMU_CAND_TARGET_MISSING')
        if in_base:
            base_args.append(arg)
            continue
        # Plan has no new-path field: compare three independent facts.
        new_spec = d.get('new_files') or {}
        require(rel in new_spec and rel in changed_tests and
                spec['authors'].get(rel,{}).get('source',{}).get('kind') == 'block' and
                rel in pj['required_paths'], 'WINEMU_UNAUTHORIZED_NEW_PATH')
        excluded.append(rel)
    require(set(paths) and set(paths) == set(focused_test_paths(args)), 'WINEMU_TARGET_DRIFT')
    details = {'GIT_PROFILE': 'windows', 'EMULATION_SCOPE':
        'Path.write_text CRLF; builtins.open text-write CRLF; Path.symlink_to winerror 1314; '
        'NOT os.symlink/os.mkfifo/os.name; NOT Windows native D-10',
        'DEFINITION_SHA256': sha_file(definition), 'PROMPT_SHA256': sha_file(prompt),
        'PYTEST_ARGS': args, 'BASE_ARGS': base_args, 'BASE_EXCLUDED_NEW_FILES': sorted(set(excluded))}
    for label, node_args in (('BASE', base_args), ('CANDIDATE', args)):
        if label == 'BASE' and not any(not a.startswith('-') for a in node_args):
            require(excluded and set(excluded) == set(paths), 'WINEMU_UNAUTHORIZED_EMPTY_BASE')
            details['BASE_SELECTION'] = 'AUTHORIZED_EMPTY_NEW_FILES_ONLY'
            details['BASE'] = {'rc': None, 'tests': 0, 'fail_ids': [], 'junit_sha256': None}
            continue
        clone = work / ('baseclone' if label == 'BASE' else 'candclone')
        junit = work / ('winemu-' + label.lower() + '.xml')
        log = work / ('winemu_base_diff-' + label.lower() + '.log')
        expected_paths = sorted(set(paths) - set(excluded) if label == 'BASE' else paths)
        details[label] = _run_winemu_grouped(
            clone, node_args, junit, log, expected_paths, timeout=timeout, label=label,
        )
    executed = details['CANDIDATE']['executed_ids']
    require(all(any(node.startswith(rel + '::') for node in executed) for rel in changed_tests),
            'WINEMU_CHANGED_FILE_NOT_EXECUTED')
    base_fail = set(details['BASE']['fail_ids'])
    cand_fail = set(details['CANDIDATE']['fail_ids'])
    details['EXTRA_FAIL_IDS'] = sorted(cand_fail-base_fail)
    require(not details['EXTRA_FAIL_IDS'], 'WINEMU_EXTRA_FAILURE_IDS')
    cand_parsed = details['CANDIDATE']
    if cand_parsed['rc'] == 0 and cand_parsed['failures'] == 0 and cand_parsed['errors'] == 0 and cand_parsed['tests'] > 0:
        author_paths = affected_tests.normalize_author_paths(pj['allowed_paths'])
        try:
            author_tree_oid = affected_tests.compute_author_tree_oid(
                work / 'baseclone', base, author_paths, worktree_root=work / 'candclone',
            )
            receipt = affected_tests.build_winemu_receipt(
                base_oid=base,
                author_tree_oid=author_tree_oid,
                author_paths=author_paths,
                pytest_args=args,
                parsed_candidate=cand_parsed,
                git_profile='windows',
            )
            rp = affected_tests.write_winemu_receipt(work / affected_tests.WINEMU_RECEIPT_FILENAME, receipt)
            details['WINEMU_CANDIDATE_RECEIPT'] = {
                'path': rp.name,
                'sha256': sha_file(rp),
                'author_tree_oid': author_tree_oid,
            }
        except affected_tests.AffectedSelectError as exc:
            raise DraftError(exc.code) from None
    return {'STATUS': 'PASS', **details}


def _collected_by_file(stdout_bytes, expected_paths):
    counts = {p: 0 for p in expected_paths}
    total = 0
    for raw_line in stdout_bytes.decode('utf-8', 'replace').splitlines():
        line = raw_line.strip()
        if '::' not in line:
            continue
        rel = line.split('::', 1)[0].replace('\\', '/')
        if rel in counts:
            counts[rel] += 1
            total += 1
    return total, counts


def _collect_s1_registry_summary(cand_repo):
    """Read-only S1 registry class summary and non-blocking >7d reminders when registry exists."""
    reg_path = cand_repo / 'docs' / 'governance' / 's1-registry.json'
    if not reg_path.is_file():
        return None
    cand_script = cand_repo / 'scripts' / 's1_registry.py'
    tool_script = cand_script if cand_script.is_file() else (Path(__file__).resolve().parent / 's1_registry.py')
    if not tool_script.is_file():
        return {'status': 'UNAVAILABLE', 'reason': 'TOOL_MISSING'}, ['S1_REGISTRY_SUMMARY status=UNAVAILABLE']
    rc, out = cmd([sys.executable, str(tool_script), 'summary', '--repo', str(cand_repo), '--json'], cand_repo, timeout=60)
    if rc != 0:
        return {'status': 'UNAVAILABLE', 'rc': rc}, ['S1_REGISTRY_SUMMARY status=UNAVAILABLE']
    try:
        data = json.loads(out.decode('utf-8'))
        classes = data['by_class']
        cls_str = ','.join(f'{k}:{classes[k]["causes"]}' for k in ('A', 'B', 'C', 'D', 'E', 'F'))
        rec_str = ','.join(data.get('recurring_classes') or []) or 'NONE'
        lines = [
            f'S1_REGISTRY_SUMMARY total={data["total"]} confirmed={data["confirmed_true"]}/{data["total"]} '
            f'classes={cls_str} unclassified={data["unclassified"]["count"]} recurring={rec_str} '
            f'class_changes={len(data.get("class_changes") or [])} stale_7d={len(data.get("stale_unfixed_7d") or [])}'
        ]
        for item in data.get('class_changes') or []:
            lines.append(f'S1_CLASS_CHANGE id={item["id"]} from={item["from"]} to={item["to"]}')
        for item in data.get('stale_unfixed_7d') or []:
            lines.append(
                f'S1_STALE_7D id={item["id"]} status={item["status"]} '
                f'verified={item["verified_date"]} age_days={item["age_days"]}'
            )
        return data, lines
    except (KeyError, TypeError, ValueError, UnicodeDecodeError):
        return {'status': 'UNAVAILABLE', 'reason': 'PARSE_ERROR'}, ['S1_REGISTRY_SUMMARY status=UNAVAILABLE']


def _collect_cap_count_summary(cand_repo):
    """Read-only TD-008 D6 & cap condition (2) counter summary when docs and tool exist."""
    if not (cand_repo / 'docs' / 'TASKBOARD.md').is_file() or not (cand_repo / 'docs' / 'AUDIT-LOG.md').is_file():
        return None
    cand_script = cand_repo / 'scripts' / 'cap_count.py'
    tool_script = cand_script if cand_script.is_file() else (Path(__file__).resolve().parent / 'cap_count.py')
    if not tool_script.is_file():
        return None
    rc, out = cmd([sys.executable, str(tool_script), '--repo', str(cand_repo), '--json'], cand_repo, timeout=60)
    if rc != 0:
        return {'status': 'UNAVAILABLE', 'rc': rc}, ['CAP_COUNT_SUMMARY status=UNAVAILABLE']
    try:
        data = json.loads(out.decode('utf-8'))
        d6 = data['d6']
        cap2 = data['cap2']
        lines = [
            f'CAP_COUNT_D6 source={d6["source"]} count={d6["count"]} target={d6["target"]} '
            f'declared={d6["declared"]} match={"YES" if d6["match"] else "NO"} '
            f'last_reset={d6["last_reset"]} start_after={d6["start_after"]}',
            f'CAP_COUNT_CAP2 source={cap2["source"]} count={cap2["count"]} target={cap2["target"]} '
            f'anchor={cap2["anchor_oid"]} product_batches={cap2["product_batches_total"]} '
            f'resets={len(cap2["resets_applied"])}',
        ]
        return data, lines
    except (KeyError, TypeError, ValueError, UnicodeDecodeError):
        return {'status': 'UNAVAILABLE', 'reason': 'PARSE_ERROR'}, ['CAP_COUNT_SUMMARY status=UNAVAILABLE']


def _collect_todo_ledger_review(cand_repo):
    """Read-only TD-107 TODO-LEDGER open-row review-date reminder (never blocks PASS)."""
    if not (cand_repo / 'docs' / 'TODO-LEDGER.md').is_file():
        return None
    cand_script = cand_repo / 'scripts' / 'taskboard_archive.py'
    tool_script = cand_script if cand_script.is_file() else (Path(__file__).resolve().parent / 'taskboard_archive.py')
    if not tool_script.is_file():
        return None
    rc, out = cmd(
        [sys.executable, str(tool_script), 'ledger-review', '--repo', str(cand_repo), '--json'],
        cand_repo,
        timeout=60,
    )
    if rc != 0:
        return {'status': 'UNAVAILABLE', 'rc': rc}, ['TODO_LEDGER_REVIEW status=UNAVAILABLE']
    try:
        data = json.loads(out.decode('utf-8'))
        lines = [
            f'TODO_LEDGER_REVIEW as_of={data["as_of"]} open={data["open_total"]} '
            f'overdue={len(data["overdue"])} due_soon={len(data["due_soon"])} '
            f'missing={len(data["missing_review_date"])}'
        ]
        for item in data['overdue']:
            lines.append(
                f'TODO_LEDGER_OVERDUE id={item["id"]} review_date={item["review_date"]} '
                f'days_overdue={item["days_overdue"]}'
            )
        for item in data['due_soon']:
            lines.append(
                f'TODO_LEDGER_DUE_SOON id={item["id"]} review_date={item["review_date"]} '
                f'days_until={item["days_until"]}'
            )
        for item in data['missing_review_date']:
            lines.append(f'TODO_LEDGER_MISSING_DATE id={item["id"]}')
        return data, lines
    except (KeyError, TypeError, ValueError, UnicodeDecodeError):
        return {'status': 'UNAVAILABLE', 'reason': 'PARSE_ERROR'}, ['TODO_LEDGER_REVIEW status=UNAVAILABLE']


def fast_validate_stage(work, definition, prompt, plan, base, *, synthetic, timeout):
    """Fast-mode check: skills + focused binding + pytest collection (never replaces verify_all)."""
    if synthetic:
        return {'STATUS': 'SYNTHETIC_MINI_REPO_ONLY'}
    cand = work / 'candclone'
    rc, _ = cmd([sys.executable, 'scripts/validate_skills.py'], cand,
                timeout=timeout, log=work / 'fast_validate-skills.log')
    require(rc == 0, 'FAST_VALIDATE_SKILLS_NONZERO')
    binding = validate_focused_binding(work, definition, prompt, plan, base)
    if binding is None:
        return {
            'STATUS': 'NOT_APPLICABLE_NO_FOCUSED',
            'SKILLS': 'PASS',
            'COLLECT': 'NOT_APPLICABLE_NO_FOCUSED',
            'DEFINITION_SHA256': sha_file(definition),
            'PROMPT_SHA256': sha_file(prompt),
            'PYTEST_ARGS': [],
            'COLLECTED_BY_FILE': {},
        }
    paths = binding['paths']
    env = {k: v for k, v in os.environ.items() if k != 'PYTEST_ADDOPTS'}
    rc, out = cmd([sys.executable, '-m', 'pytest', '-p', 'no:cacheprovider', '--color=no',
                   '--collect-only', '-q', *paths],
                  cand, timeout=timeout, log=work / 'fast_validate-collect.log', env=env)
    require(rc == 0, 'FAST_COLLECT_NONZERO')
    total, counts = _collected_by_file(out, paths)
    require(total > 0 and all(counts[p] > 0 for p in paths), 'FAST_COLLECT_EMPTY')
    return {
        'STATUS': 'PASS',
        'SKILLS': 'PASS',
        'COLLECT': 'PASS',
        'COLLECTED_TOTAL': total,
        'COLLECTED_BY_FILE': counts,
        'DEFINITION_SHA256': sha_file(definition),
        'PROMPT_SHA256': sha_file(prompt),
        'PYTEST_ARGS': binding['args'],
    }


def _validate_source_and_work(source, work):
    require((source / '.git').exists(), 'INPUT_MISSING')
    require(not (work == source or work in source.parents or source in work.parents), 'WORKDIR_OVERLAP')
    base = git(source, 'rev-parse', 'HEAD')
    require(HEX40.fullmatch(base) is not None, 'BASE_OID_INVALID')
    require(git(source, 'rev-parse', '--is-shallow-repository') == 'false', 'SHALLOW_BASE')
    require(not git(source, 'status', '--porcelain=v1', '--untracked-files=all'), 'BASE_DIRTY')
    return base


def _validate_inputs(ns):
    source = Path(ns.source).resolve()
    patch = Path(ns.patch).resolve()
    plan = Path(ns.plan).resolve()
    work = Path(ns.workdir).resolve()
    definition = Path(ns.definition).resolve() if ns.definition else None
    prompt = Path(ns.prompt).resolve() if ns.prompt else None
    require(source.is_dir() and (source / '.git').exists() and patch.is_file() and plan.is_file(),
            'INPUT_MISSING')
    # Production sources must supply both bound canonical files. Minimal unit fixtures are isolated below.
    synthetic = not (source / 'scripts' / 'batch_sim.py').is_file()
    require(synthetic or (definition is not None and prompt is not None and
                          definition.is_file() and prompt.is_file()), 'WINEMU_BINDING_REQUIRED')
    require(not any(source == p or source in p.parents for p in (patch, plan, work)), 'SOURCE_OVERLAP')
    base = _validate_source_and_work(source, work)
    pj = json.loads(plan.read_bytes())
    allowed = validate_plan(pj, base)
    require(patch.stat().st_size <= 20 * 1024 * 1024, 'PATCH_OVERSIZED')
    hashes = fingerprint(source, patch, plan, Path(__file__).resolve().parent, work,
                         definition=definition, prompt=prompt)
    return source, patch, plan, work, definition, prompt, synthetic, base, pj, allowed, hashes


def _run_verify_clone(work, name, *, eff_timeout, env, gate4_mode):
    logfile = work / f'base_diff_verify_all-{name}.log'
    rc, _ = cmd([sys.executable, 'scripts/verify_all.py'], work / name,
                timeout=eff_timeout, log=logfile, env=env)
    gate = parse_gate(logfile)
    rec_path = work / f'base_diff_verify_all-{name}.gate4.gate4-groups.json'
    seq_fallback = bool(re.search(rb'(?m)^GATE4_GROUPS mode=SEQUENTIAL reason=', logfile.read_bytes()))
    if all((rc == PASS_RC, gate4_mode == 'grouped', not seq_fallback)):
        try:
            rec = json.loads(rec_path.read_bytes().decode('utf-8'))
            require((rec.get('schema_version'), rec.get('status')) == (CACHE_SCHEMA, 'PASS'),
                    'VERIFY_GATE4_GROUPED_MARKER_MISSING')
        except (OSError, UnicodeDecodeError, ValueError, AttributeError):
            raise DraftError('VERIFY_GATE4_GROUPED_MARKER_MISSING') from None
    return rc, gate, logfile


def _run_or_load_base_verify(work, base, base_tree_oid, base_env, *, gate4_mode, groups_n,
                             eff_timeout, cache_dir, lock_wait_sec, caller):
    def _use_cached_entry(entry):
        (work / 'base_diff_verify_all-baseclone.log').write_bytes(entry['log_bytes'])
        return PASS_RC, entry['base_gate'], entry['source_payload_sha256']

    parts = _base_cache_key_parts(
        base_oid=base, base_tree_oid=base_tree_oid, baseclone=work / 'baseclone',
        gate4_mode=gate4_mode, groups_n=groups_n, effective_timeout=eff_timeout, verify_env=base_env,
    )
    cache_key = _canonical_sha256(parts)
    comp_shas = _key_component_shas(parts)
    stored_sha, warn, miss_reason, miss_hint, waited_sec = None, None, None, None, 0.0
    runtime_env_diffs = []
    cached = try_load_base_cache(cache_dir, cache_key, gate4_mode=gate4_mode) if cache_dir else None
    if cached is not None:
        lock_outcome = 'CACHE_HIT_NO_LOCK'
        base_rc, base_gate, src_sha = _use_cached_entry(cached)
    elif cache_dir is None:
        lock_outcome = 'CACHE_DISABLED'
        base_rc, base_gate, _ = _run_verify_clone(
            work, 'baseclone', eff_timeout=eff_timeout, env=base_env, gate4_mode=gate4_mode
        )
        src_sha = None
    else:
        miss_reason = _diagnose_base_cache_miss(cache_dir, base_tree_oid, comp_shas)
        miss_hint = _base_cache_miss_hint(miss_reason)
        if 'runtime_env' in miss_reason:
            runtime_env_diffs = _diagnose_runtime_env_diffs(cache_dir, base_tree_oid, parts.get('runtime_env'))
        lock_res = acquire_base_cache_lock(
            cache_dir, cache_key, gate4_mode=gate4_mode, wait_sec=lock_wait_sec
        )
        waited_sec = lock_res['waited_sec']
        lock_outcome = lock_res['outcome']
        if lock_outcome == 'WAITED_CACHE_HIT':
            cached = lock_res['cached']
            base_rc, base_gate, src_sha = _use_cached_entry(cached)
        elif lock_outcome == 'LOCK_BUSY':
            require(caller != 'warm', 'BASE_CACHE_LOCKED')
            warn = f'BASE_CACHE_LOCK_BUSY waited_sec={waited_sec:.1f}'
            base_rc, base_gate, _ = _run_verify_clone(
                work, 'baseclone', eff_timeout=eff_timeout, env=base_env, gate4_mode=gate4_mode
            )
            src_sha = None
        else:
            try:
                cached = try_load_base_cache(cache_dir, cache_key, gate4_mode=gate4_mode)
                if cached is not None:
                    lock_outcome = 'ACQUIRED_CACHE_HIT'
                    base_rc, base_gate, src_sha = _use_cached_entry(cached)
                else:
                    base_rc, base_gate, base_log = _run_verify_clone(
                        work, 'baseclone', eff_timeout=eff_timeout, env=base_env, gate4_mode=gate4_mode
                    )
                    src_sha = None
                    base_passed = base_rc == PASS_RC and _is_pass_gate(base_gate, gate4_mode)
                    if caller == 'warm':
                        require(base_passed, 'BASE_WARM_VERIFY_FAILED')
                    if base_passed:
                        stored_sha, warn = store_base_cache(cache_dir, cache_key, payload={
                            'base_oid': base, 'base_tree_oid': base_tree_oid,
                            'gate4_mode': gate4_mode, 'gate4_groups_n': groups_n,
                            'key_component_shas': comp_shas,
                            'runtime_env_summary': _extract_runtime_env_summary(parts.get('runtime_env')),
                            'base_rc': PASS_RC, 'base_gate': base_gate,
                            'base_log_sha256': base_gate['LOG_SHA256'],
                            'base_log_b64': base64.b64encode(base_log.read_bytes()).decode('ascii'),
                        })
                        src_sha = stored_sha
                        if caller == 'warm':
                            require(stored_sha is not None, warn or 'BASE_WARM_STORE_FAILED')
            finally:
                release_base_cache_lock(lock_res['lock_fd'])
    cache_info = {
        'enabled': bool(cache_dir), 'hit': bool(cached), 'stored': bool(stored_sha),
        'cache_key': cache_key, 'warning': warn, 'source_payload_sha256': src_sha,
        'lock_outcome': lock_outcome, 'waited_sec': waited_sec, 'miss_reason': miss_reason,
        'miss_hint': miss_hint, 'runtime_env_diffs': runtime_env_diffs,
    }
    return base_rc, base_gate, cache_info


def _stage_entry(state, stage_name):
    for entry in state['completed']:
        if entry.get('stage') == stage_name:
            return entry
    raise DraftError('STAGE_MISSING')


def _run_base_diff_verify_all(work, base, state, *, gate4_mode, groups_n, eff_timeout, cache_dir, lock_wait_sec=None, changed_paths=None, affected_timeout=None, affected_receipt=None, mutate_gate_receipt=None, synthetic=False):
    cand = work / 'candclone'
    af_started_at = None
    if (cand / 'scripts' / 'tests').is_dir():
        plan_p = work / 'plan.json'
        cp = changed_paths if changed_paths is not None else (json.loads(plan_p.read_text(encoding='utf-8')).get('allowed_paths', []) if plan_p.is_file() else [])
        author_paths = affected_tests.normalize_author_paths(cp)
        import aud_pipeline as _ap
        patch_f = work / 'author.patch'
        mutatable = _ap.extract_mutatable_py_from_patch(patch_f if patch_f.is_file() else None, cp)
        mg_p = Path(mutate_gate_receipt) if mutate_gate_receipt is not None else None
        if mg_p is None and not synthetic and mutatable:
            for cand_mg in (work / _ap.MUTATE_GATE_RECEIPT_FILENAME, *( [Path(affected_receipt).parent / _ap.MUTATE_GATE_RECEIPT_FILENAME] if affected_receipt is not None else [] )):
                if cand_mg.is_file():
                    mg_p = cand_mg
                    break
        need_mg = (mg_p is not None) or (not synthetic and bool(mutatable))
        author_tree_oid = affected_tests.compute_author_tree_oid(
            work / 'baseclone', base, author_paths, worktree_root=cand,
        ) if (affected_receipt is not None or need_mg) else None
        if affected_receipt is not None:
            try:
                rec = affected_tests.verify_affected_receipt(
                    affected_receipt,
                    expected_base_oid=base,
                    expected_author_tree_oid=author_tree_oid,
                    expected_author_paths=author_paths,
                    repo_root=cand,
                )
            except affected_tests.AffectedSelectError as exc:
                raise DraftError(exc.code) from None
            af_started_at = rec.get('started_at_utc')
            af = {
                'status': rec['status'],
                'reason_code': 'REUSED_RECEIPT',
                'scope': rec['scope'],
                'selected_files': list(rec.get('selected_files', [])),
                'receipt_sha256': sha_file(affected_receipt),
            }
            print(f"DRAFT_PRECHECK AFFECTED_FAST status=REUSED_RECEIPT scope={rec['scope']} selected={len(af['selected_files'])}", flush=True)
        else:
            # NB5: draft_precheck runs full verify_all immediately next; avoid duplicate affected run.
            af = {
                'status': 'PASS',
                'reason_code': 'COVERED_BY_FULL_VERIFY_ALL',
                'scope': 'FULL',
                'selected_files': [],
            }
            print('DRAFT_PRECHECK AFFECTED_FAST status=COVERED_BY_FULL_VERIFY_ALL', flush=True)
        require(af['status'] == 'PASS', af['reason_code'])
        if need_mg:
            require(mg_p is not None and mg_p.is_file(), 'MUTATE_GATE_RECEIPT_MISSING')
            try:
                _ap.verify_mutate_gate_receipt(
                    mg_p,
                    repo_p=work / 'baseclone',
                    base_oid=base,
                    author_tree_oid=author_tree_oid,
                    patch_path=patch_f if patch_f.is_file() else None,
                    changed_paths=cp,
                    affected_started_at_utc=af_started_at,
                )
            except _ap.PipelineError as exc:
                raise DraftError(exc.reason_code) from None
    else:
        af = {'status': 'PASS', 'reason_code': 'COVERED_BY_FULL_VERIFY_ALL', 'scope': 'NO_EFFECT', 'selected_files': []}
    base_tree_oid = assert_baseclone(work / 'baseclone', base, state.get('BASECLONE_TREE_OID'))
    base_env = _build_verify_all_env(os.environ, work=work, clone_name='baseclone', gate4_mode=gate4_mode)
    cand_env = _build_verify_all_env(os.environ, work=work, clone_name='candclone', gate4_mode=gate4_mode)
    effective_wait = min(eff_timeout, DEFAULT_PRECHECK_LOCK_WAIT_SEC) if lock_wait_sec is None else lock_wait_sec
    base_rc, base_gate, cache_info = _run_or_load_base_verify(
        work, base, base_tree_oid, base_env,
        gate4_mode=gate4_mode, groups_n=groups_n, eff_timeout=eff_timeout,
        cache_dir=cache_dir, lock_wait_sec=effective_wait, caller='precheck',
    )
    cand_rc, cand_gate, _ = _run_verify_clone(
        work, 'candclone', eff_timeout=eff_timeout, env=cand_env, gate4_mode=gate4_mode
    )
    outcome = classify_base_candidate(base_rc, cand_rc, base_gate, cand_gate, gate4_mode=gate4_mode)
    extra = sorted(set(cand_gate['FAIL_IDS']) - set(base_gate['FAIL_IDS']))
    details = {
        'STATUS': outcome, 'BASE_RC': base_rc, 'CAND_RC': cand_rc,
        'BASE_FAIL_IDS': base_gate['FAIL_IDS'],
        'CANDIDATE_FAIL_IDS': cand_gate['FAIL_IDS'],
        'EXTRA_FAIL_IDS': extra,
        'BASE_FAILED_GATES': base_gate['FAILED_GATES'],
        'CANDIDATE_FAILED_GATES': cand_gate['FAILED_GATES'],
        'BASE_LOG_SHA256': base_gate['LOG_SHA256'],
        'CANDIDATE_LOG_SHA256': cand_gate['LOG_SHA256'],
        'BASE_CACHE': cache_info,
        'AFFECTED_FAST': af,
    }
    return details, cache_info


def _clone_isolated_clones(source, work, base, clone_names):
    require(not work.exists() or (work.is_dir() and not any(work.iterdir())), 'WORKDIR_NOT_EMPTY')
    work.mkdir(parents=True, exist_ok=True)
    # Clone names have identical length (9 chars) to preserve long-path test parity.
    # --no-local ensures objects are not shared; --template= avoids external hooks.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
    env['GIT_CONFIG_NOSYSTEM'] = '1'
    (work / 'gitconfig').write_bytes(b'')
    env['GIT_CONFIG_GLOBAL'] = str(work / 'gitconfig')
    for name in clone_names:
        rc, _ = cmd(['git', 'clone', '-q', '--no-local', '--template=', str(source), str(work / name)],
                    work, timeout=300, env=env)
        require(rc == 0, 'CLONE_NONZERO')
        require(git(work / name, 'rev-parse', 'HEAD') == base, 'CLONE_HEAD_DRIFT')
    return env


ALLOWED_PATCH_MODES = frozenset({'100644', '100755'})
_PATCH_MODE_HEADERS = ('new file mode', 'new mode')


def validate_patch_modes(patch_bytes):
    """Reject unsafe git diff target file modes (e.g. 120000 symlink, 160000 gitlink) before git apply."""
    in_header = False
    for raw_line in patch_bytes.decode('utf-8', errors='replace').split('\n'):
        line = raw_line.rstrip('\r')
        if line.startswith('diff --git '):
            in_header = True
            continue
        if not in_header:
            continue
        if line.startswith('@@') or line == 'GIT binary patch':
            in_header = False
            continue
        for kw in _PATCH_MODE_HEADERS:
            if line.startswith(kw) and (len(line) == len(kw) or line[len(kw)] in (' ', '\t')):
                mode = line[len(kw):].strip()
                require(mode in ALLOWED_PATCH_MODES, 'PATCH_UNSAFE_FILE_MODE')
        if line.startswith('index ') or line.startswith('index\t'):
            parts = line.split()
            require(len(parts) <= 3 and (len(parts) < 3 or parts[2] in ALLOWED_PATCH_MODES), 'PATCH_UNSAFE_FILE_MODE')


def _prepare_clones(source, patch, plan, work, definition, prompt, *, base, pj, allowed,
                    synthetic, clone_names):
    env = _clone_isolated_clones(source, work, base, clone_names)
    (work / 'plan.json').write_bytes(plan.read_bytes())
    if 'baseclone' in clone_names:
        assert_baseclone(work / 'baseclone', base)
    cand = work / 'candclone'
    # C3: the runner's path guard precedes git apply and every generator.
    validate_author_targets(cand, pj, prompt=prompt, synthetic=synthetic)
    validate_patch_modes(Path(patch).read_bytes())
    rc, _ = cmd(['git', '-C', str(cand), 'apply', '--check', str(patch)], work)
    require(rc == 0, 'PATCH_INVALID')
    # Same whitespace rules as gate_runner's `git diff --check`, and it also sees new files
    # (a plain diff --check cannot). Catch it here, not in the batch.
    rc, _ = cmd(['git', '-C', str(cand), 'apply', '--check', '--whitespace=error', str(patch)], work, env=env)
    require(rc == 0, 'PATCH_WHITESPACE')
    rc, _ = cmd(['git', '-C', str(cand), 'apply', str(patch)], work)
    require(rc == 0, 'PATCH_NONZERO')
    # A patch can introduce a link even when the pre-apply target was safe.
    # Recheck the exact runner targets before generators read the result.
    validate_author_targets(cand, pj, prompt=prompt, synthetic=synthetic)
    bad = lint_added_sha_labels(patch.read_bytes())
    require(not bad, 'SHA_FORMAT_LINT_FAILED')
    changes = set(git(cand, 'diff', '--name-only').splitlines())
    changes.update(git(cand, 'ls-files', '--others', '--exclude-standard').splitlines())
    require(changes.issubset(allowed) and changes and set(pj['required_paths']) - set(GENERATED) <= changes,
            'AUTHOR_SCOPE_MISMATCH')
    newline_base = (work / 'baseclone') if 'baseclone' in clone_names else source
    require(not lint_python_newlines(newline_base, cand, changes), 'NEWLINE_DIFF_LINT_FAILED')


def execute_fast(ns):
    started = time.monotonic()
    require(not ns.resume, 'FAST_RESUME_NOT_ALLOWED')
    source, patch, plan, work, definition, prompt, synthetic, base, pj, allowed, hashes = _validate_inputs(ns)
    gate4_mode, groups_n = resolve_gate4_mode(getattr(ns, 'gate4_mode', None))
    eff_timeout, timeout_source = resolve_effective_timeout(
        getattr(ns, 'timeout', None), source=source, gate4_mode=gate4_mode, groups_n=groups_n, fast=True
    )
    _prepare_clones(source, patch, plan, work, definition, prompt,
                    base=base, pj=pj, allowed=allowed, synthetic=synthetic, clone_names=('candclone',))
    completed = []
    generated_sha = {}
    for stage in FAST_STAGES:
        if stage == 'fast_validate':
            details = fast_validate_stage(work, definition, prompt, plan, base,
                                          synthetic=synthetic, timeout=eff_timeout)
        else:
            details = verify_stage(work / 'candclone', stage, work, timeout=eff_timeout)
        if stage == 'generate':
            generated_sha = details['GENERATED_SHA256']
        written = {p.name: sha_file(p) for p in sorted(work.glob(stage + '-*.log'))}
        completed.append({'stage': stage, 'details': details, 'LOGS': written})
        print('FAST_PRECHECK STEP ' + stage + ' ' + details.get('STATUS', 'PASS'), flush=True)
    fast_status = completed[-1]['details']['STATUS']
    require(fast_status in ('PASS', 'SYNTHETIC_MINI_REPO_ONLY', 'NOT_APPLICABLE_NO_FOCUSED'),
            'FAST_VALIDATE_NOT_PASS')
    require(git(source, 'rev-parse', 'HEAD') == base and
            not git(source, 'status', '--porcelain=v1', '--untracked-files=all'), 'SOURCE_MODIFIED')
    elapsed_sec = round(time.monotonic() - started, 3)
    fast_result = {
        'schema_version': 1,
        'mode': 'FAST_ONLY_NOT_FULL_PRECHECK',
        'replaces_full_precheck': False,
        'overall': 'FAST_PRECHECK_PASS',
        'skipped_full_stages': list(FAST_SKIPPED_FULL_STAGES),
        'FAST_VALIDATE': ('SYNTHETIC' if synthetic else
                          ('NOT_APPLICABLE' if fast_status == 'NOT_APPLICABLE_NO_FOCUSED' else 'REAL')),
        'EFFECTIVE_TIMEOUT_SEC': eff_timeout,
        'TIMEOUT_SOURCE': timeout_source,
        'GATE4_MODE': gate4_mode,
        'HASHES': hashes,
        'GENERATED_SHA256': generated_sha,
        'CANDIDATE_DIFF_SHA256': candidate_digest(work),
        'elapsed_sec': elapsed_sec,
        'completed': completed,
    }
    s1_info = _collect_s1_registry_summary(work / 'candclone')
    if s1_info is not None:
        fast_result['S1_REGISTRY_SUMMARY'] = s1_info[0]
    cap_info = _collect_cap_count_summary(work / 'candclone')
    if cap_info is not None:
        fast_result['CAP_COUNT_SUMMARY'] = cap_info[0]
    ledger_rev = _collect_todo_ledger_review(work / 'candclone')
    if ledger_rev is not None:
        fast_result['TODO_LEDGER_REVIEW'] = ledger_rev[0]
    final = work / 'fast-result.json'
    atomic_json(final, fast_result)
    print('FAST_PRECHECK PASS')
    if s1_info is not None:
        for s1_line in s1_info[1]:
            print(s1_line)
    if cap_info is not None:
        for cap_line in cap_info[1]:
            print(cap_line)
    if ledger_rev is not None:
        for rev_line in ledger_rev[1]:
            print(rev_line)
    print('EFFECTIVE_TIMEOUT_SEC=' + str(eff_timeout))
    print('TIMEOUT_SOURCE=' + timeout_source)
    print('GATE4_MODE=' + gate4_mode)
    for key in ('BASE_OID', 'AUTHOR_SHA256', 'PLAN_SHA256', 'TOOL_SHA256', 'ENV_SHA256', 'CACHE_KEY_SHA256'):
        print(key + '=' + hashes[key])
    print('FAST_RESULT_JSON_SHA256=' + sha_file(final))
    print('FAST_ELAPSED_SEC=' + f'{elapsed_sec:.3f}')
    return 0


def execute_warm_base_cache(ns):
    """TD-162 Base-only warm-up mode; never relaxes or substitutes for the 6-step precheck."""
    started = time.monotonic()
    require(not any((
        getattr(ns, 'fast', False), getattr(ns, 'resume', False), getattr(ns, 'no_cache', False),
        getattr(ns, 'patch', None) is not None, getattr(ns, 'plan', None) is not None,
        getattr(ns, 'definition', None) is not None, getattr(ns, 'prompt', None) is not None,
    )), 'WARM_MODE_CONFLICT')
    raw_cache = getattr(ns, 'base_cache_dir', None)
    require(isinstance(raw_cache, str) and bool(raw_cache.strip()), 'WARM_CACHE_DIR_REQUIRED')
    lock_wait = _validate_lock_wait(getattr(ns, 'lock_wait', None), default=DEFAULT_WARM_LOCK_WAIT_SEC)
    source = Path(ns.source).resolve()
    work = Path(ns.workdir).resolve()
    base = _validate_source_and_work(source, work)
    cache_dir = validate_base_cache_dir(raw_cache, source=source, work=work)
    gate4_mode, groups_n = resolve_gate4_mode(getattr(ns, 'gate4_mode', None))
    eff_timeout, timeout_source = resolve_effective_timeout(
        getattr(ns, 'timeout', None), source=source, gate4_mode=gate4_mode, groups_n=groups_n, fast=False
    )
    _clone_isolated_clones(source, work, base, ('baseclone',))
    base_tree_oid = assert_baseclone(work / 'baseclone', base)
    base_env = _build_verify_all_env(os.environ, work=work, clone_name='baseclone', gate4_mode=gate4_mode)
    base_rc, base_gate, cache_info = _run_or_load_base_verify(
        work, base, base_tree_oid, base_env,
        gate4_mode=gate4_mode, groups_n=groups_n, eff_timeout=eff_timeout,
        cache_dir=cache_dir, lock_wait_sec=lock_wait, caller='warm',
    )
    require(git(source, 'rev-parse', 'HEAD') == base and
            not git(source, 'status', '--porcelain=v1', '--untracked-files=all'), 'SOURCE_MODIFIED')
    elapsed_sec = round(time.monotonic() - started, 3)
    warm_result = {
        'schema_version': CACHE_SCHEMA,
        'mode': 'BASE_WARM_ONLY_NOT_PRECHECK',
        'replaces_full_precheck': False,
        'overall': 'BASE_WARM_PASS',
        'BASE_OID': base,
        'BASECLONE_TREE_OID': base_tree_oid,
        'GATE4_MODE': gate4_mode,
        'GATE4_GROUPS_N': groups_n,
        'EFFECTIVE_TIMEOUT_SEC': eff_timeout,
        'TIMEOUT_SOURCE': timeout_source,
        'BASE_RC': base_rc,
        'BASE_GATE': base_gate,
        'BASE_CACHE': cache_info,
        'elapsed_sec': elapsed_sec,
    }
    final = work / 'base-warm-result.json'
    atomic_json(final, warm_result)
    print('BASE_WARM RESULT PASS')
    print('BASE_OID=' + base)
    print('BASECLONE_TREE_OID=' + base_tree_oid)
    print('GATE4_MODE=' + gate4_mode)
    print('EFFECTIVE_TIMEOUT_SEC=' + str(eff_timeout))
    print('TIMEOUT_SOURCE=' + timeout_source)
    print(f'BASE_CACHE=enabled:true hit:{str(bool(cache_info.get("hit"))).lower()} '
          f'stored:{str(bool(cache_info.get("stored"))).lower()}')
    print('BASE_CACHE_KEY=' + cache_info['cache_key'])
    print('BASE_WARM_LOCK=' + str(cache_info['lock_outcome']))
    if cache_info.get('miss_reason'):
        print('BASE_WARM_MISS_REASON=' + str(cache_info['miss_reason']))
    if cache_info.get('miss_hint'):
        print('BASE_CACHE_HINT=' + str(cache_info['miss_hint']))
    for diff_line in _format_runtime_env_diff_lines(cache_info.get('runtime_env_diffs')):
        print(diff_line)
    print('BASE_WARM_RESULT_JSON_SHA256=' + sha_file(final))
    print('BASE_WARM_ELAPSED_SEC=' + f'{elapsed_sec:.3f}')
    return PASS_RC


def execute(ns):
    if getattr(ns, 'warm_base_cache', False):
        return execute_warm_base_cache(ns)
    if getattr(ns, 'fast', False):
        return execute_fast(ns)
    source, patch, plan, work, definition, prompt, synthetic, base, pj, allowed, hashes = _validate_inputs(ns)
    gate4_mode, groups_n = resolve_gate4_mode(getattr(ns, 'gate4_mode', None))
    raw_af_to = getattr(ns, 'affected_timeout', None)
    if raw_af_to is not None:
        require(not isinstance(raw_af_to, bool) and 0 < raw_af_to < float('inf'), 'INVALID_AFFECTED_TIMEOUT')
    eff_timeout, timeout_source = resolve_effective_timeout(
        getattr(ns, 'timeout', None), source=source, gate4_mode=gate4_mode, groups_n=groups_n
    )
    lock_wait = _validate_lock_wait(
        getattr(ns, 'lock_wait', None), default=min(eff_timeout, DEFAULT_PRECHECK_LOCK_WAIT_SEC)
    )
    raw_cache = None if getattr(ns, 'no_cache', None) else getattr(ns, 'base_cache_dir', None)
    pack_dirs = [
        p.parent for p in filter(None, (plan, definition, prompt))
        if any((p.parent / fn).exists() for fn in ('authors.json', 'author.patch'))
    ]
    cache_dir = validate_base_cache_dir(raw_cache, source=source, work=work, extra_forbidden=pack_dirs) if raw_cache is not None else None
    journal = work / 'draft-state.json'
    if ns.resume:
        require(journal.is_file(), 'RESUME_STATE_MISSING')
        state = json.loads(journal.read_bytes())
        require(state.get('HASHES') == hashes, 'RESUME_FINGERPRINT_CHANGED_NEW_WORKDIR_REQUIRED')
        require(state.get('GATE4_MODE') == gate4_mode, 'RESUME_GATE4_MODE_DRIFT')
        require([e['stage'] for e in state['completed']] == list(STAGES[:len(state['completed'])]),
                'RESUME_STATE_ORDER')
        require((work / 'candclone' / '.git').exists(), 'RESUME_CLONE_MISSING')
        assert_baseclone(work / 'baseclone', base, state.get('BASECLONE_TREE_OID'))
        require(candidate_digest(work) == state.get('CANDIDATE_DIFF_SHA256'), 'RESUME_CANDIDATE_DRIFT')
        require(sha_file(work / 'plan.json') == hashes['PLAN_SHA256'], 'RESUME_PLAN_DRIFT')
        for p, digest in state.get('GENERATED_SHA256', {}).items():
            require(sha_file(work / 'candclone' / p) == digest, 'RESUME_GENERATED_DRIFT')
        for info in state['completed']:
            for log_name, digest in info.get('LOGS', {}).items():
                require(sha_file(work / log_name) == digest, 'RESUME_LOG_DRIFT')
        state['EFFECTIVE_TIMEOUT_SEC'] = eff_timeout
        state['TIMEOUT_SOURCE'] = timeout_source
    else:
        _prepare_clones(source, patch, plan, work, definition, prompt,
                        base=base, pj=pj, allowed=allowed, synthetic=synthetic,
                        clone_names=('baseclone','candclone'))
        state = {'schema_version': 1, 'HASHES': hashes, 'completed': [], 'GENERATED_SHA256': {},
                 'CANDIDATE_DIFF_SHA256': candidate_digest(work),
                 'BASECLONE_TREE_OID': git(work / 'baseclone', 'rev-parse', 'HEAD^{tree}'),
                 'GATE4_MODE': gate4_mode, 'GATE4_GROUPS_N': groups_n,
                 'EFFECTIVE_TIMEOUT_SEC': eff_timeout, 'TIMEOUT_SOURCE': timeout_source}
        atomic_json(journal, state)
    result_dir = work
    for stage in STAGES[len(state['completed']):]:
        if stage == 'base_diff_verify_all':
            details, cache_info = _run_base_diff_verify_all(
                work, base, state, gate4_mode=gate4_mode, groups_n=groups_n,
                eff_timeout=eff_timeout, cache_dir=cache_dir, lock_wait_sec=lock_wait,
                affected_timeout=raw_af_to,
                affected_receipt=getattr(ns, 'affected_receipt', None),
                mutate_gate_receipt=getattr(ns, 'mutate_gate_receipt', None),
                synthetic=synthetic,
            )
            state['BASE_CACHE'] = cache_info
        elif stage == 'winemu_base_diff':
            if synthetic:
                details = {'STATUS': 'SYNTHETIC_MINI_REPO_ONLY'}  # Unit fixture, never a production clone.
            else:
                details = winemu_stage(work, definition, prompt, plan, base, timeout=eff_timeout)
        else:
            details = verify_stage(work / 'candclone', stage, result_dir, timeout=eff_timeout)
        if stage == 'generate':
            state['GENERATED_SHA256'] = details['GENERATED_SHA256']
        state['CANDIDATE_DIFF_SHA256'] = candidate_digest(work)
        written = {p.name: sha_file(p) for p in sorted(work.glob(stage + '-*.log'))}
        state['completed'].append({'stage': stage, 'details': details, 'LOGS': written})
        atomic_json(journal, state)
        print('DRAFT_PRECHECK STEP ' + stage + ' ' + details.get('STATUS', 'PASS'), flush=True)
    stage6_status = state['completed'][-1]['details']['STATUS']
    require(stage6_status in ('PASS', 'SYNTHETIC_MINI_REPO_ONLY', 'NOT_APPLICABLE_NO_FOCUSED'),
            'WINEMU_STAGE_NOT_PASS')
    if synthetic:
        state['STAGE6'] = 'SYNTHETIC'
    elif stage6_status == 'NOT_APPLICABLE_NO_FOCUSED':
        state['STAGE6'] = 'NOT_APPLICABLE'
    else:
        state['STAGE6'] = 'REAL'
    state['overall'] = ('SIX_STEPS_PASS' if _stage_entry(state, 'base_diff_verify_all')['details']['STATUS'] == 'VERIFY_ALL_PASS'
                        else 'BASE_EQUIVALENT_NONZERO')
    atomic_json(journal, state)
    require(git(source, 'rev-parse', 'HEAD') == base and
            not git(source, 'status', '--porcelain=v1', '--untracked-files=all'), 'SOURCE_MODIFIED')
    s1_info = _collect_s1_registry_summary(work / 'candclone')
    if s1_info is not None:
        state['S1_REGISTRY_SUMMARY'] = s1_info[0]
    cap_info = _collect_cap_count_summary(work / 'candclone')
    if cap_info is not None:
        state['CAP_COUNT_SUMMARY'] = cap_info[0]
    ledger_rev = _collect_todo_ledger_review(work / 'candclone')
    if ledger_rev is not None:
        state['TODO_LEDGER_REVIEW'] = ledger_rev[0]
    final = work / 'draft-result.json'
    atomic_json(final, state)
    print('DRAFT_PRECHECK RESULT ' + state['overall'])
    if s1_info is not None:
        for s1_line in s1_info[1]:
            print(s1_line)
    if cap_info is not None:
        for cap_line in cap_info[1]:
            print(cap_line)
    if ledger_rev is not None:
        for rev_line in ledger_rev[1]:
            print(rev_line)
    bc_info = state.get('BASE_CACHE', {})
    print('EFFECTIVE_TIMEOUT_SEC=' + str(eff_timeout))
    print('TIMEOUT_SOURCE=' + timeout_source)
    print('GATE4_MODE=' + gate4_mode)
    print(f'BASE_CACHE=enabled:{str(bool(bc_info.get("enabled"))).lower()} '
          f'hit:{str(bool(bc_info.get("hit"))).lower()} '
          f'stored:{str(bool(bc_info.get("stored"))).lower()}')
    if bc_info.get('miss_reason'):
        print('BASE_CACHE_MISS_REASON=' + str(bc_info['miss_reason']))
    if bc_info.get('miss_hint'):
        print('BASE_CACHE_HINT=' + str(bc_info['miss_hint']))
    for diff_line in _format_runtime_env_diff_lines(bc_info.get('runtime_env_diffs')):
        print(diff_line)
    if bc_info.get('warning'):
        print('BASE_CACHE_WARNING=' + str(bc_info['warning']))
    for key in ('BASE_OID', 'AUTHOR_SHA256', 'PLAN_SHA256', 'TOOL_SHA256', 'ENV_SHA256', 'CACHE_KEY_SHA256'):
        print(key + '=' + hashes[key])
    print('RESULT_JSON_SHA256=' + sha_file(final))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description='Q2 auditor-only draft precheck; never commits or pushes')
    p.add_argument('--source', required=True)
    p.add_argument('--patch')
    p.add_argument('--plan')
    p.add_argument('--workdir', required=True)
    p.add_argument('--resume', action='store_true')
    p.add_argument('--fast', action='store_true')
    p.add_argument('--definition')
    p.add_argument('--prompt')
    for opts, kw in (
        (('--warm-base-cache',), {'action': 'store_true'}),
        (('--base-cache-dir',), {}),
        (('--no-cache',), {'action': 'store_true'}),
        (('--gate4-mode',), {'choices': ('grouped', 'sequential')}),
        (('--timeout',), {'type': int}),
        (('--lock-wait',), {'type': int}),
        (('--affected-timeout',), {'type': float}),
        (('--affected-receipt',), {}),
        (('--mutate-gate-receipt',), {}),
    ):
        p.add_argument(*opts, **kw)
    args = p.parse_args(argv)
    if not args.warm_base_cache and (args.patch is None or args.plan is None):
        p.error('the following arguments are required: --patch, --plan')
    try:
        return execute(args)
    except (DraftError, OSError, ValueError, UnicodeError, json.JSONDecodeError) as e:
        prefix = 'BASE_WARM FAIL ' if args.warm_base_cache else ('FAST_PRECHECK FAIL ' if args.fast else 'DRAFT_PRECHECK FAIL ')
        print(prefix + (str(e) if isinstance(e, DraftError) else type(e).__name__))
        return 1


if __name__ == '__main__':
    sys.exit(main())

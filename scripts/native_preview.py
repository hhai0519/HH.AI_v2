#!/usr/bin/env python3
"""G5 native Windows rehearsal and exact-Base isolation checks."""
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
import tempfile
import sys
import tomllib

sys.dont_write_bytecode = True
import batch_runner as br
import batch_sim as sim
from bounded_process import run_bounded

SIM_ROOT = 'HHAI_BATCH_SIM_ROOT'
# The approved offline uv package cache for the disposable simulation: the one place the repo records it (USER
# S4 `--cache-dir`, see TASKBOARD). Neither the host's default uv cache nor an environment variable is a
# source: Antigravity is not started through a launcher that could set one, and the default cache may lack a
# locked wheel, which makes offline uv fail. A different machine needs a reviewed batch that changes this line.
APPROVED_UV_CACHE_DIR = r'C:\Users\HH.AI_260806\hhai-toolchain\uv-cache'
# Per-stage limits inside batch_sim still apply. This also bounds the entire tree.
PREVIEW_TIMEOUT = 7200
# `uv sync --dry-run` only reads the cache; it still bounds an unexpectedly slow uv.
UV_CHECK_TIMEOUT = 300
UV_PROJECT_FILES = ('pyproject.toml', 'uv.lock', '.python-version')
# The simulator next to this module: W2's own copy for the runner; the authored copy for the
# one-time activation bootstrap, whose W2 still holds a Base simulator without these options.
SIMULATOR = Path(__file__).resolve().parent / 'batch_sim.py'


class PreviewError(Exception):
    """Fixed exit vocabulary; does not carry subprocess output."""


def approved_uv_cache(workspace):
    """The recorded, absolute, existing cache directory, outside the production workspace."""
    value = APPROVED_UV_CACHE_DIR
    if not value or not os.path.isabs(value):
        raise PreviewError('NATIVE_PREVIEW_UV_CACHE_INVALID')
    try:
        cache = Path(value)
        if not cache.is_dir():
            raise PreviewError('NATIVE_PREVIEW_UV_CACHE_INVALID')
        cache = cache.resolve()
        root = Path(workspace).resolve()
    except (OSError, RuntimeError, ValueError):
        raise PreviewError('NATIVE_PREVIEW_UV_CACHE_INVALID') from None
    if cache == root or root in cache.parents or cache in root.parents:
        raise PreviewError('NATIVE_PREVIEW_UV_CACHE_INVALID')
    return cache


def cache_satisfies_lock(workspace, base, cache):
    """Dry-run the exact Base lock against the approved cache, offline, from a throwaway copy of the three
    project files; the workspace is only read (git blobs), never handed to uv. `uv sync --dry-run` exits 0
    even when packages are missing, so the output decides: any 'Would download' line means the cache is
    incomplete and the offline simulation would fail inside uv."""
    uv = shutil.which('uv')
    if uv is None:
        raise PreviewError('NATIVE_PREVIEW_UV_CACHE_INCOMPLETE')
    try:
        files = {name: br.git_bytes(str(workspace), '--no-optional-locks', 'cat-file', 'blob', base + ':' + name)
                 for name in UV_PROJECT_FILES}
        pin = files['.python-version'].decode('utf-8').strip()
    except (br.Halt, UnicodeDecodeError):
        raise PreviewError('NATIVE_PREVIEW_UV_CACHE_INCOMPLETE') from None
    if re.fullmatch(r'\d+\.\d+', pin) is None:
        raise PreviewError('NATIVE_PREVIEW_UV_CACHE_INCOMPLETE')
    env = {key: value for key, value in br.child_env().items()
           if not key.startswith('UV_') and key not in ('VIRTUAL_ENV', 'PYTHONHOME')}
    env.update(UV_OFFLINE='1', UV_PYTHON_DOWNLOADS='never', UV_NO_PROGRESS='1', UV_CACHE_DIR=str(cache))
    with tempfile.TemporaryDirectory(prefix='hhai-uvcheck-') as scratch:
        for name, data in files.items():
            (Path(scratch) / name).write_bytes(data)
        result = run_bounded([uv, '--no-config', 'sync', '--locked', '--offline', '--no-python-downloads',
                              '--python', pin, '--dry-run', '--project', scratch],
                             scratch, UV_CHECK_TIMEOUT, env=env, merge_stderr=True)
    if (result.launch_error or result.timed_out or result.returncode != 0
            or re.search(rb'(?m)^Would download\b', result.stdout)):
        raise PreviewError('NATIVE_PREVIEW_UV_CACHE_INCOMPLETE')


def require_uv_version(workspace, base):
    """N-2: the uv that will run the rehearsal is exactly the version the Base pyproject pins
    (`tool.uv.required-version`, read from the Base blob; any spelling other than `==` plus the reported version
    is a mismatch). Checked before the cache dry-run so a wrong uv stops here with its own code instead of
    surfacing later as an unexplained sync or cache failure."""
    uv = shutil.which('uv')
    if uv is None:
        raise PreviewError('NATIVE_PREVIEW_UV_VERSION_MISMATCH')
    try:
        blob = br.git_bytes(str(workspace), '--no-optional-locks', 'cat-file', 'blob', base + ':pyproject.toml')
        required = tomllib.loads(blob.decode('utf-8'))['tool']['uv']['required-version']
    except (br.Halt, UnicodeDecodeError, KeyError, TypeError, ValueError):
        raise PreviewError('NATIVE_PREVIEW_UV_VERSION_MISMATCH') from None
    env = {key: value for key, value in br.child_env().items()
           if not key.startswith('UV_') and key not in ('VIRTUAL_ENV', 'PYTHONHOME')}
    result = run_bounded([uv, '--version'], str(workspace), UV_CHECK_TIMEOUT, env=env, merge_stderr=True)
    if result.launch_error or result.timed_out or result.returncode != 0:
        raise PreviewError('NATIVE_PREVIEW_UV_VERSION_MISMATCH')
    match = re.fullmatch(rb'uv (\d+\.\d+\.\d+)(?:\+\S+)?(?: \([^()\r\n]{1,80}\))?\r?\n?', result.stdout)
    if match is None or '==' + match.group(1).decode('ascii') != required:
        raise PreviewError('NATIVE_PREVIEW_UV_VERSION_MISMATCH')


def require_uv_cache(workspace, base):
    """Approved cache present, valid and sufficient for the Base lock. This code writes nothing there; uv itself adds
    its own metadata to the cache during a dry-run or sync, which is the only write the contract allows there (N-1,
    D-UVCACHE 甲). The simulated sync installs with UV_LINK_MODE=copy so no hardlink into the cache is created."""
    cache = approved_uv_cache(workspace)
    cache_satisfies_lock(workspace, base, cache)
    return cache


def simulated_worktree(root, base):
    """A hint alone cannot bypass native preview in the production workspace."""
    hint = os.environ.get(SIM_ROOT)
    if not hint:
        return False
    workspace = Path(root).resolve()
    area = Path(hint).resolve()
    bare = area / 'origin.git'
    if (os.environ.get('GIT_CONFIG_GLOBAL') != str(area / 'isolated-gitconfig')
            or workspace != area / 'work' or bare.resolve() != bare
            or not bare.is_dir() or not (workspace / '.git').is_dir()
            or (workspace / '.git').resolve() != workspace / '.git'):
        raise PreviewError('NATIVE_PREVIEW_SIM_IDENTITY')
    try:
        checks = (
            (workspace, ('rev-parse', '--show-toplevel'), str(workspace)),
            (workspace, ('rev-parse', '--absolute-git-dir'), str(workspace / '.git')),
            (workspace, ('rev-parse', '--path-format=absolute', '--git-common-dir'), str(workspace / '.git')),
            (workspace, ('remote', 'get-url', '--all', 'origin'), str(bare)),
            (workspace, ('remote', 'get-url', '--push', '--all', 'origin'), str(bare)),
            (bare, ('rev-parse', '--is-bare-repository'), 'true'),
            (bare, ('rev-parse', '--verify', 'refs/heads/main'), base),
        )
        for directory, args, expected in checks:
            actual = br.git(str(directory), '--no-optional-locks', *args)
            matched = sim._same_path(actual, expected) if os.path.isabs(expected) else actual == expected
            if '\n' in actual or not matched:
                raise PreviewError('NATIVE_PREVIEW_SIM_IDENTITY')
    except br.Halt:
        raise PreviewError('NATIVE_PREVIEW_SIM_IDENTITY') from None
    return True


# The rehearsal is the quick mode: PRECOMMIT gate 4 only collects the tests; the full gate 4 runs once, in the real
# precommit step (X batch, USER 2026-11-17). The terminal marker names the mode, so a full-mode log is not accepted.
PASS_MARKER = 'BATCH_SIM PASS production locale=utf8 git_profile=windows quick_gate4=collect_only'
PREVIEW_MODE = 'quick_gate4'


def checked_simulation_output(stdout, returncode, spec, via_run=False, *, base_auto_resume=False):
    """Require the complete canonical trace with exactly one successful terminal marker."""
    try:
        lines = stdout.decode('utf-8').splitlines()
    except UnicodeDecodeError:
        raise PreviewError('NATIVE_PREVIEW_LOG_INVALID') from None
    if returncode != 0:
        if lines[-1:] == ['BATCH_SIM FAIL BASE_NOT_IN_SOURCE']:
            raise PreviewError('BASE_NOT_IN_SOURCE')
        if lines[-1:] == ['BATCH_SIM FAIL SOURCE_MODIFIED']:
            raise PreviewError('NATIVE_PREVIEW_SOURCE_MODIFIED')
        raise PreviewError('NATIVE_PREVIEW_NONZERO')
    expected = sim.expected_production_log(spec, via_run, base_auto_resume=base_auto_resume)
    expected.append(PASS_MARKER)
    if lines != expected:
        raise PreviewError('NATIVE_PREVIEW_LOG_INVALID')


def run(batch):
    spec = batch.spec
    if simulated_worktree(batch.root, spec['base_oid']):
        print('NATIVE_PREVIEW SIMULATED_WORKTREE')
        return
    if os.name != 'nt':
        raise PreviewError('NATIVE_PREVIEW_WINDOWS_REQUIRED')
    temp = Path(tempfile.gettempdir()).resolve()
    workspace = Path(batch.root).resolve()
    if temp == workspace or workspace in temp.parents:
        raise PreviewError('NATIVE_PREVIEW_TEMP_OVERLAP')
    require_uv_version(workspace, spec['base_oid'])
    cache = require_uv_cache(workspace, spec['base_oid'])
    area = Path(tempfile.mkdtemp(prefix='hhai-g5-', dir=temp))
    batch.native_preview_evidence_dir = str(area)
    prompt = area / (batch.task_id + '-prompt.txt')
    prompt.write_bytes(batch.prompt_bytes)
    log = area / 'batch-sim.log'
    try:
        source_check = sim.Sim(workspace, area / 'source-check', verify_source_bytes=True)
        before = source_check.source_refs()
        try:
            result = run_bounded(
                [sys.executable, '-B', str(SIMULATOR), 'production', '--source', str(workspace),
                 '--workdir', str(area / 'sim'), '--prompt', str(prompt), '--git-profile', 'windows',
                 '--uv-cache-dir', str(cache), '--quick-gate4', '--verify-source-bytes', *(['--adopt-source'] if spec['start']['mode'] == 'adopt' else [])],
                str(workspace), PREVIEW_TIMEOUT, env=br.child_env(), merge_stderr=False, capture_path=str(log))
        finally:
            after = source_check.source_refs()
            if after != before:
                for line in sim.source_changed_lines(before, after):
                    print('NATIVE_PREVIEW ' + line[len('BATCH_SIM '):])
                raise PreviewError('NATIVE_PREVIEW_SOURCE_MODIFIED')
    except sim.SimError:
        raise PreviewError('NATIVE_PREVIEW_SOURCE_UNREADABLE') from None
    if result.launch_error:
        raise PreviewError('NATIVE_PREVIEW_LAUNCH_FAILED')
    if result.timed_out:
        raise PreviewError('NATIVE_PREVIEW_TIMEOUT')
    if not log.is_file() or log.read_bytes() != result.stdout:
        raise PreviewError('NATIVE_PREVIEW_LOG_INVALID')
    checked_simulation_output(
        result.stdout, result.returncode, spec, sim.prompt_uses_run(batch.task_id, batch.prompt_bytes),
        base_auto_resume=(spec.get('runner_update') is True and br.base_supports_auto_resume(workspace, spec['base_oid'])),
    )
    batch.write_new_artifact('native-preview.json', json.dumps({
        'base_oid': spec['base_oid'],
        'prompt_sha256': hashlib.sha256(batch.prompt_bytes).hexdigest(),
        'log_sha256': hashlib.sha256(result.stdout).hexdigest(),
        'temp_name': area.name,
        'task_id': batch.task_id,
        'mode': PREVIEW_MODE,
        'source_snapshot_sha256': hashlib.sha256(repr(before).encode('utf-8')).hexdigest(),
        'status': 'PASS',
    }, sort_keys=True) + '\n')
    print('NATIVE_PREVIEW PASS')


def require_receipt(batch):
    if simulated_worktree(batch.root, batch.spec['base_oid']):
        return
    try:
        artifact = Path(batch.root) / batch.artifact('native-preview.json')
        receipt = json.loads(artifact.read_bytes(), object_pairs_hook=br.reject_duplicate_json_keys)
        if (receipt['base_oid'] == batch.spec['base_oid']
                and receipt['task_id'] == batch.task_id
                and receipt['prompt_sha256'] == br.sha256_bytes(batch.prompt_bytes)
                and receipt['status'] == 'PASS'
                and receipt['mode'] == PREVIEW_MODE
                and br.SHA256_RE.fullmatch(receipt['log_sha256'])
                and br.SHA256_RE.fullmatch(receipt['source_snapshot_sha256'])
                and re.fullmatch(r'hhai-g5-[a-z0-9_]{8}', receipt['temp_name'])):
            directory = Path(tempfile.gettempdir()).resolve() / receipt['temp_name']
            log = directory / 'batch-sim.log'
            if directory.resolve() == directory and log.resolve() == log and log.is_file():
                output = log.read_bytes()
                if br.sha256_bytes(output) == receipt['log_sha256']:
                    checked_simulation_output(
                        output, 0, batch.spec, sim.prompt_uses_run(batch.task_id, batch.prompt_bytes),
                        base_auto_resume=(batch.spec.get('runner_update') is True
                                          and br.base_supports_auto_resume(batch.root, batch.spec['base_oid'])),
                    )
                    return
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise PreviewError('NATIVE_PREVIEW_RECEIPT_INVALID')

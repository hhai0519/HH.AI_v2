"""G5 source and rehearsal controls, using real Git and synthetic runner results."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import batch_runner as br
import batch_sim as sim
import native_preview as preview


_REAL_REQUIRE_UV_VERSION = preview.require_uv_version


@pytest.fixture(autouse=True)
def _uv_version_has_its_own_tests(monkeypatch):
    """The lifecycle tests below stand in for uv; the uv version check (N-2) is exercised by its own tests."""
    monkeypatch.setattr(preview, 'require_uv_version', lambda workspace, base: None)


def git(repo, *args):
    cmd = ['git', '--no-optional-locks', '-C', str(repo), *args]
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith('GIT_')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
    result = subprocess.run(cmd, capture_output=True, check=True, env=env, timeout=60)
    return result.stdout.decode('utf-8').strip()


@pytest.fixture
def source(tmp_path):
    repo = tmp_path / 'w2'
    repo.mkdir()
    git(repo, 'init', '-q', '--template=', '-b', 'main')
    git(repo, 'config', 'user.name', 'Fixture')
    git(repo, 'config', 'user.email', 'fixture@example.invalid')
    git(repo, 'config', 'core.autocrlf', 'false')
    (repo / '.gitignore').write_bytes(b'__pycache__/\n')
    (repo / 'module.py').write_bytes(b'VALUE = 1\n')
    git(repo, 'add', '.')
    git(repo, 'commit', '-qm', 'fixture')
    return repo


@pytest.mark.parametrize('paths,expected', [
    (['docs/TASKBOARD.md'], False),
    (['README.md'], False),
    (['scripts/build.py'], True),
    (['Scripts/build.py'], True),
    (['docs/taskboard.md'], True),
    (['docs/fingerprints/spoof.json'], True),
    (['docs/governance/Execution-record.json'], True),
    (['scripts/exec-latest.json'], True),
    (['docs/archive/docs/governance/execution-record.json'], True),
])
def test_plan_trigger_is_exact_and_independent_of_e24_and_focused(paths, expected):
    assert br.native_preview_required(paths + list(br.GENERATED)) is expected
    spec = {'kind': 'production', 'e24': False, 'focused': None, 'native_preview': expected}
    assert br.derive_steps(spec)[:2] == ['preflight', 'native_preview' if expected else 'setup']
    if expected:
        assert br.derive_steps(spec)[2] == 'setup'


def test_base_runner_support_is_a_committed_feature():
    assert br.runner_declares_native_preview(b"PRODUCTION_STEPS = ('preflight', 'setup')\n") is False
    assert br.runner_declares_native_preview(
        b"PRODUCTION_STEPS = ('preflight', 'native_preview', 'setup')\n"
    ) is True
    with pytest.raises(br.Halt, match='NATIVE_PREVIEW_BASE_STEPS_INVALID'):
        br.runner_declares_native_preview(b"PRODUCTION_STEPS = get_steps()\n")


def test_comparator_does_not_refresh_stale_index_and_sees_ignored_output(tmp_path, source):
    index = source / '.git/index'
    before = index.read_bytes()
    # A same-content rewrite invalidates the cached stat data without changing its contents.
    module = source / 'module.py'
    st = module.stat()
    os.utime(module, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    rehearsal = sim.Sim(source, tmp_path / 'sim', verify_source_bytes=True)
    snapshot = rehearsal.source_refs()
    assert index.read_bytes() == before
    assert rehearsal.source_refs() == snapshot
    assert index.read_bytes() == before
    (source / '__pycache__').mkdir()
    (source / '__pycache__/unexpected.pyc').write_bytes(b'ignored fixture')
    assert rehearsal.source_refs() != snapshot


def test_comparator_includes_actual_index_bytes(tmp_path, source):
    rehearsal = sim.Sim(source, tmp_path / 'sim', verify_source_bytes=True)
    snapshot = rehearsal.source_refs()
    git(source, 'update-index', '--assume-unchanged', 'module.py')
    assert dict(rehearsal.source_refs()[1])['.git/index'] != dict(snapshot[1])['.git/index']


def test_missing_base_stops_without_source_mutation(tmp_path, source):
    rehearsal = sim.Sim(source, tmp_path / 'sim', verify_source_bytes=True)
    snapshot = rehearsal.source_refs()
    with pytest.raises(sim.SimError, match='^BASE_NOT_IN_SOURCE$'):
        rehearsal.make_origin('9' * 40)
    assert rehearsal.source_refs() == snapshot
    assert not (source / '.git/FETCH_HEAD').exists()
    assert not Path(rehearsal.work).exists()


def test_environment_flag_alone_cannot_skip_preview(tmp_path, source, monkeypatch):
    monkeypatch.setenv(preview.SIM_ROOT, str(tmp_path))
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', str(tmp_path / 'isolated-gitconfig'))
    with pytest.raises(preview.PreviewError, match='NATIVE_PREVIEW_SIM_IDENTITY'):
        preview.simulated_worktree(source, git(source, 'rev-parse', 'HEAD'))


def test_local_simulation_topology_then_changed_push_url(tmp_path, source, monkeypatch):
    base = git(source, 'rev-parse', 'HEAD')
    rehearsal = sim.Sim(source, tmp_path / 'sim', verify_source_bytes=True)
    rehearsal.make_origin(base)
    monkeypatch.setenv(preview.SIM_ROOT, str(rehearsal.workdir))
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', str(rehearsal.gitconfig))
    assert preview.simulated_worktree(rehearsal.work, base)
    git(rehearsal.work, 'config', 'remote.origin.pushurl', 'https://example.invalid/other')
    with pytest.raises(preview.PreviewError, match='NATIVE_PREVIEW_SIM_IDENTITY'):
        preview.simulated_worktree(rehearsal.work, base)


def test_source_python_uses_no_bytecode(tmp_path, source):
    before = sim.Sim(source, tmp_path / 'sim', verify_source_bytes=True).source_refs()
    subprocess.run([sys.executable, '-B', '-c', 'import module'], cwd=source, env=br.child_env(),
                   check=True, capture_output=True, timeout=30)
    assert not (source / '__pycache__').exists()
    assert sim.Sim(source, tmp_path / 'sim2', verify_source_bytes=True).source_refs() == before


def test_preview_rejects_forged_pass_missing_step_and_nonzero():
    spec = {'kind': 'production', 'native_preview': True, 'e24': False, 'focused': None}
    marker = b'BATCH_SIM PASS production locale=utf8 git_profile=windows quick_gate4=collect_only\n'
    output = b''.join(f'BATCH_SIM STEP {step} rc=0\n'.encode('ascii')
                      for step in (*sim.production_steps(spec), 'push')) + marker
    preview.checked_simulation_output(output, 0, spec)
    for invalid in (marker, output + marker, output.replace(b'BATCH_SIM STEP native_preview rc=0\n', b'')):
        with pytest.raises(preview.PreviewError, match='NATIVE_PREVIEW_LOG_INVALID'):
            preview.checked_simulation_output(invalid, 0, spec)
    with pytest.raises(preview.PreviewError, match='NATIVE_PREVIEW_NONZERO'):
        preview.checked_simulation_output(output, 1, spec)
    with pytest.raises(preview.PreviewError, match='^BASE_NOT_IN_SOURCE$'):
        preview.checked_simulation_output(b'BATCH_SIM FAIL BASE_NOT_IN_SOURCE\n', 1, spec)


def test_setup_needs_existing_bound_simulator_log(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    monkeypatch.delenv(preview.SIM_ROOT, raising=False)
    monkeypatch.setattr(preview.tempfile, 'gettempdir', lambda: str(tmp_path))
    spec = {'kind': 'production', 'native_preview': True, 'e24': False, 'focused': None, 'base_oid': 'a' * 40}
    output = ''.join(f'BATCH_SIM STEP {step} rc=0\n' for step in (*sim.production_steps(spec), 'push'))
    output += 'BATCH_SIM PASS production locale=utf8 git_profile=windows quick_gate4=collect_only\n'
    directory = tmp_path / 'hhai-g5-abcdefgh'
    directory.mkdir()
    log = directory / 'batch-sim.log'
    log.write_bytes(output.encode('ascii'))
    batch = SimpleNamespace(root=str(tmp_path), task_id='FIXTURE', spec=spec, prompt_bytes=b'fixture',
                            artifact=lambda suffix: suffix)
    (tmp_path / 'native-preview.json').write_bytes(json.dumps({
        'base_oid': spec['base_oid'], 'task_id': batch.task_id, 'prompt_sha256': br.sha256_bytes(batch.prompt_bytes),
        'status': 'PASS', 'log_sha256': br.sha256_bytes(log.read_bytes()),
        'source_snapshot_sha256': 'b' * 64, 'temp_name': directory.name, 'mode': preview.PREVIEW_MODE,
    }).encode('ascii'))
    preview.require_receipt(batch)
    other = SimpleNamespace(**{**vars(batch), 'prompt_bytes': b'other prompt'})
    with pytest.raises(preview.PreviewError, match='NATIVE_PREVIEW_RECEIPT_INVALID'):
        preview.require_receipt(other)
    receipt_path = tmp_path / 'native-preview.json'
    good_receipt, good_log = receipt_path.read_bytes(), log.read_bytes()
    forged = good_log.replace(b'BATCH_SIM STEP push rc=0\n', b'')
    log.write_bytes(forged)
    receipt_path.write_bytes(good_receipt.replace(br.sha256_bytes(good_log).encode(), br.sha256_bytes(forged).encode()))
    with pytest.raises(preview.PreviewError, match='^NATIVE_PREVIEW_(RECEIPT|LOG)_INVALID$'):
        preview.require_receipt(batch)
    log.write_bytes(good_log)
    receipt_path.write_bytes(good_receipt)
    log.unlink()
    with pytest.raises(preview.PreviewError, match='NATIVE_PREVIEW_RECEIPT_INVALID'):
        preview.require_receipt(batch)


@pytest.mark.parametrize('failure,code', [
    ('success', None),
    ('timeout', 'NATIVE_PREVIEW_TIMEOUT'),
    ('launch', 'NATIVE_PREVIEW_LAUNCH_FAILED'),
    ('missing_log', 'NATIVE_PREVIEW_LOG_INVALID'),
    ('source_change', 'NATIVE_PREVIEW_SOURCE_MODIFIED'),
    ('file_time_change', 'NATIVE_PREVIEW_SOURCE_MODIFIED'),
    ('directory_metadata_only', None),
])
def test_preview_lifecycle_checks_source_on_every_exit(tmp_path, source, monkeypatch, capsys, failure, code):
    from types import SimpleNamespace
    from bounded_process import BoundedResult, KILL_NOT_NEEDED

    monkeypatch.delenv(preview.SIM_ROOT, raising=False)
    monkeypatch.setattr(preview, 'os', SimpleNamespace(name='nt', environ=os.environ, path=os.path))
    monkeypatch.setattr(preview.tempfile, 'gettempdir', lambda: str(tmp_path))
    cache = tmp_path / 'approved-uv-cache'
    cache.mkdir()
    monkeypatch.setattr(preview, 'APPROVED_UV_CACHE_DIR', str(cache))
    monkeypatch.setattr(preview, 'cache_satisfies_lock', lambda *args: None)
    spec = {'kind': 'production', 'native_preview': True, 'e24': False, 'focused': None,
            'base_oid': git(source, 'rev-parse', 'HEAD'), 'start': {'mode': 'clean'}}
    output = ''.join(f'BATCH_SIM STEP {step} rc=0\n' for step in (*sim.production_steps(spec), 'push'))
    output += 'BATCH_SIM PASS production locale=utf8 git_profile=windows quick_gate4=collect_only\n'
    receipts = {}
    batch = SimpleNamespace(root=str(source), task_id='FIXTURE', spec=spec, prompt_bytes=b'fixture',
                            write_new_artifact=lambda name, content: receipts.update({name: content}))

    old_mtime = []

    def simulate(command, cwd, limit, **kwargs):
        assert command[1] == '-B' and kwargs['env']['PYTHONDONTWRITEBYTECODE'] == '1'
        # Absolute, module-adjacent simulator: never the cwd-relative copy in the source workspace.
        assert command[2] == str(Path(preview.__file__).resolve().parent / 'batch_sim.py')
        assert Path(command[2]).is_absolute()
        # The approved cache reaches the simulator explicitly; its own default is never the source.
        assert command.count('--uv-cache-dir') == 1
        assert command.count('--quick-gate4') == 1 and command.index('--quick-gate4') > command.index('production')
        assert command[command.index('--uv-cache-dir') + 1] == str(cache.resolve())
        if failure == 'source_change':
            (source / '__pycache__').mkdir()
        if failure == 'file_time_change':
            old_mtime.append(os.lstat(source / 'module.py').st_mtime_ns)
            os.utime(source / 'module.py', ns=(1_000_000_000, 1_000_000_000))
        if failure == 'directory_metadata_only':
            # native_preview S1 of 2026-11-15: a plain directory's own lstat values are not a source change.
            for directory in (source, source / '.git', source / '.git' / 'objects'):
                os.utime(directory, ns=(1_000_000_000, 1_000_000_000))
        if failure != 'missing_log':
            Path(kwargs['capture_path']).write_bytes(output.encode('ascii'))
        return BoundedResult(0, failure == 'timeout', 'OSError' if failure == 'launch' else None,
                             output.encode('ascii'), b'', KILL_NOT_NEEDED)

    monkeypatch.setattr(preview, 'run_bounded', simulate)
    if code:
        with pytest.raises(preview.PreviewError, match='^' + code + '$'):
            preview.run(batch)
        assert not receipts
        assert Path(batch.native_preview_evidence_dir).is_dir()
        printed = capsys.readouterr().out.splitlines()
        if failure == 'source_change':
            assert printed == ['NATIVE_PREVIEW SOURCE_CHANGED __pycache__']
        if failure == 'file_time_change':
            assert printed[0] == 'NATIVE_PREVIEW SOURCE_CHANGED module.py'
            assert printed[1].startswith('NATIVE_PREVIEW SOURCE_CHANGED_FIELDS ') and printed[1].endswith(' module.py')
            # The direction is fixed: the value before the change, then the value after it.
            assert ' mtime_ns=' + str(old_mtime[0]) + '->1000000000 ' in printed[1]
            assert len(printed) == 2
    else:
        preview.run(batch)
        assert 'native-preview.json' in receipts
        assert json.loads(receipts['native-preview.json'])['mode'] == 'quick_gate4'
        assert Path(batch.native_preview_evidence_dir).is_dir()


def test_macro_declaration_requires_every_current_check():
    import prompt_builder as builder

    declaration = {k: f'PASS — {t}：verified fixture' for k, t in builder.SELFCHECK_ITEMS}
    builder.validate_auditor_selfcheck(declaration)
    declaration.pop('E14')
    with pytest.raises(builder.BuildError, match='AUDITOR_SELFCHECK_INCOMPLETE'):
        builder.validate_auditor_selfcheck(declaration)
    declaration['E14'] = 'NOT_ESTABLISHED — fixture'
    with pytest.raises(builder.BuildError, match='AUDITOR_SELFCHECK_INVALID'):
        builder.validate_auditor_selfcheck(declaration)


def test_adopt_preview_copies_only_current_hash_bound_files(tmp_path, source):
    base = git(source, 'rev-parse', 'HEAD')
    rehearsal = sim.Sim(source, tmp_path / 'sim', verify_source_bytes=True)
    rehearsal.make_origin(base)
    rehearsal.git('switch', '-q', '-c', sim.START_BRANCH)
    content = b'VALUE = 2\n'
    (source / 'module.py').write_bytes(content)
    before = rehearsal.source_refs()
    spec = {'start': {'start_branch': 'batch/adopt-fixture', 'adopt_hashes': {
        'module.py': br.sha256_bytes(content)}}}
    rehearsal.adopt_source(spec)
    assert (Path(rehearsal.work) / 'module.py').read_bytes() == content
    assert git(rehearsal.work, 'branch', '--show-current') == 'batch/adopt-fixture'
    assert rehearsal.source_refs() == before


def test_adopt_preview_rejects_input_hash_drift(tmp_path, source):
    base = git(source, 'rev-parse', 'HEAD')
    rehearsal = sim.Sim(source, tmp_path / 'sim', verify_source_bytes=True)
    rehearsal.make_origin(base)
    spec = {'start': {'start_branch': 'batch/adopt-fixture', 'adopt_hashes': {
        'module.py': '0' * 64}}}
    with pytest.raises(sim.SimError, match='^ADOPT_SOURCE_HASH_MISMATCH$'):
        rehearsal.adopt_source(spec)


def test_real_batch_constructor_rejects_missing_preview_flag(tmp_path, source, monkeypatch):
    (source / '.git/FIXTURE-prompt.txt').write_bytes(b'fixture')
    spec = {'kind': 'production', 'base_oid': 'a' * 40, 'authors': {'scripts/tool.py': {}}}
    monkeypatch.setattr(br, 'load_spec', lambda *args: spec)
    monkeypatch.setattr(br, 'base_supports_native_preview', lambda *args: True)
    monkeypatch.setattr(br, 'base_supports_prompt_brief', lambda *args: False)
    with pytest.raises(br.Halt, match='^NATIVE_PREVIEW_SPEC_MISMATCH$'):
        br.Batch(str(source), 'FIXTURE')
    spec['native_preview'] = True
    assert br.Batch(str(source), 'FIXTURE').spec['native_preview'] is True


def test_setup_checks_receipt_before_any_fetch(tmp_path, monkeypatch):
    from types import SimpleNamespace

    def no_command(*args, **kwargs):
        raise AssertionError('setup ran a command before the receipt check')

    def invalid(batch):
        raise preview.PreviewError('NATIVE_PREVIEW_RECEIPT_INVALID')

    monkeypatch.setattr(br, 'run', no_command)
    monkeypatch.setattr(br, 'git', no_command)
    monkeypatch.setattr(preview, 'require_receipt', invalid)
    batch = SimpleNamespace(root=str(tmp_path), spec={'native_preview': True, 'base_oid': 'a' * 40, 'branch': 'batch/x'})
    with pytest.raises(br.Halt, match='^NATIVE_PREVIEW_RECEIPT_INVALID$'):
        br.Batch.step_setup(batch)


def test_legacy_preapply_exception_expires_once_base_declares_preview(tmp_path, monkeypatch):
    from types import SimpleNamespace

    (tmp_path / 'scripts').mkdir()
    (tmp_path / 'scripts' / 'batch_runner.py').write_bytes(b'new runner\n')
    steps = ['preflight', 'setup', 'e24', 'apply', 'generate']
    spec = {'kind': 'production', 'runner_update': True, 'base_oid': 'a' * 40,
            'authors': {br.RUNNER_REL: {'sha256': br.sha256_bytes(b'new runner\n')}}}
    batch = SimpleNamespace(root=str(tmp_path), spec=spec)
    for base, allowed in ((b"PRODUCTION_STEPS = ('preflight', 'setup', 'e24', 'apply', 'generate')\n", True),
                          (b"PRODUCTION_STEPS = ('preflight', 'native_preview', 'setup', 'e24', 'apply', 'generate')\n", False)):
        monkeypatch.setattr(br, 'git_bytes', lambda root, *args, blob=base: blob)
        control = {'done': steps, 'halted': None, 'runner_sha256': br.sha256_bytes(base)}
        assert br._legacy_preapply_record_allowed(batch, control, 'apply', steps) is allowed


@pytest.mark.parametrize('kind', ['empty', 'relative', 'missing', 'file', 'inside_workspace', 'workspace_itself',
                                  'workspace_parent'])
def test_invalid_uv_cache_stops_before_any_simulation_or_temp_area(tmp_path, source, monkeypatch, kind):
    from types import SimpleNamespace

    monkeypatch.delenv(preview.SIM_ROOT, raising=False)
    monkeypatch.setattr(preview, 'os', SimpleNamespace(name='nt', environ=os.environ, path=os.path))
    temp = tmp_path / 'temp'
    temp.mkdir()
    monkeypatch.setattr(preview.tempfile, 'gettempdir', lambda: str(temp))
    (tmp_path / 'a-file').write_bytes(b'not a directory')
    (source / 'cache-inside').mkdir()
    # The working directory is a valid directory unrelated to the workspace: an empty value (which a path
    # object would turn into '.') and a relative spelling must still be refused for being unrecorded.
    elsewhere = tmp_path / 'elsewhere'
    (elsewhere / 'uv-cache').mkdir(parents=True)
    monkeypatch.chdir(elsewhere)
    values = {'empty': '', 'relative': 'uv-cache', 'missing': str(tmp_path / 'absent'),
              'file': str(tmp_path / 'a-file'), 'inside_workspace': str(source / 'cache-inside'),
              'workspace_itself': str(source), 'workspace_parent': str(tmp_path)}
    monkeypatch.setattr(preview, 'APPROVED_UV_CACHE_DIR', values[kind])

    def no_simulation(*args, **kwargs):
        raise AssertionError('the simulator ran without an approved uv cache')

    monkeypatch.setattr(preview, 'run_bounded', no_simulation)
    spec = {'kind': 'production', 'native_preview': True, 'e24': False, 'focused': None,
            'base_oid': git(source, 'rev-parse', 'HEAD'), 'start': {'mode': 'clean'}}
    batch = SimpleNamespace(root=str(source), task_id='FIXTURE', spec=spec, prompt_bytes=b'fixture',
                            write_new_artifact=lambda name, content: None)
    with pytest.raises(preview.PreviewError, match='^NATIVE_PREVIEW_UV_CACHE_INVALID$'):
        preview.run(batch)
    assert not list(temp.iterdir())
    assert not hasattr(batch, 'native_preview_evidence_dir')


def test_simulated_worktree_needs_no_uv_cache(tmp_path, source, monkeypatch):
    from types import SimpleNamespace

    base = git(source, 'rev-parse', 'HEAD')
    rehearsal = sim.Sim(source, tmp_path / 'sim', verify_source_bytes=True)
    rehearsal.make_origin(base)
    monkeypatch.setenv(preview.SIM_ROOT, str(rehearsal.workdir))
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', str(rehearsal.gitconfig))
    monkeypatch.setattr(preview, 'APPROVED_UV_CACHE_DIR', str(tmp_path / 'absent'))
    batch = SimpleNamespace(root=str(rehearsal.work), spec={'base_oid': base})
    preview.run(batch)


@pytest.mark.parametrize('code', ['NATIVE_PREVIEW_UV_CACHE_INVALID', 'NATIVE_PREVIEW_UV_CACHE_INCOMPLETE',
                                  'NATIVE_PREVIEW_NONZERO', 'BASE_NOT_IN_SOURCE'])
def test_runner_reports_preview_stop_codes_unchanged(monkeypatch, code):
    from types import SimpleNamespace
    import validate_prompt_manifest as manifest

    contract = {'native_preview_external_write': 'TEMP_ISOLATED_NATIVE_PREVIEW'}
    monkeypatch.setattr(manifest, 'parse_execution_contract_block', lambda text: (True, None, contract))

    def stop(batch):
        raise preview.PreviewError(code)

    monkeypatch.setattr(preview, 'run', stop)
    batch = SimpleNamespace(prompt_bytes=b'fixture')
    with pytest.raises(br.Halt) as info:
        br.Batch.step_native_preview(batch)
    assert str(info.value) == code


def _bootstrap_module():
    import native_preview_bootstrap as bootstrap
    return bootstrap


def test_approved_uv_cache_is_the_one_recorded_hhai_toolchain_directory():
    assert preview.APPROVED_UV_CACHE_DIR == 'C:\\Users\\HH.AI_260806\\hhai-toolchain\\uv-cache'
    assert not hasattr(preview, 'UV_CACHE_ENV')


def test_bootstrap_script_bakes_in_the_recorded_cache_and_takes_no_cache_input():
    bootstrap = _bootstrap_module()
    text = bootstrap.render_script('a' * 40, 'task-prompt.txt', 'b' * 64, 'author.patch', 'c' * 64)
    assert "$uvCache = 'C:\\Users\\HH.AI_260806\\hhai-toolchain\\uv-cache'" in text
    assert "if (!(Test-Path -LiteralPath $uvCache -PathType Container)) { throw 'BOOTSTRAP_UV_CACHE_MISSING' }" in text
    assert 'UvCacheDir' not in text and '--uv-cache-dir' not in text
    assert text.index('BOOTSTRAP_UV_CACHE_MISSING') < text.index('$area = ')
    for hostile in ("C:\\x'; calc; '", 'C:\\x$env:TEMP', 'relative\\cache', 'C:\\x\nC:\\y', ''):
        with pytest.raises(preview.PreviewError, match='^BOOTSTRAP_UV_CACHE_PATH_INVALID$'):
            bootstrap.render_script('a' * 40, 'task-prompt.txt', 'b' * 64, 'author.patch', 'c' * 64, hostile)


def test_bootstrap_run_takes_no_cache_argument(monkeypatch, capsys):
    bootstrap = _bootstrap_module()
    monkeypatch.setattr(sys, 'argv', ['native_preview_bootstrap.py', 'run', '--source', 's', '--prompt', 'p',
                                      '--patch', 'q', '--workdir', 'w', '--prompt-sha256', 'a', '--patch-sha256', 'b',
                                      '--uv-cache-dir', 'C:\\elsewhere'])
    with pytest.raises(SystemExit) as info:
        bootstrap.main()
    assert info.value.code == 2


@pytest.fixture
def locked_source(source):
    (source / 'pyproject.toml').write_bytes(b'[project]\nname = "fixture"\nversion = "0"\n')
    (source / 'uv.lock').write_bytes(b'version = 1\n')
    (source / '.python-version').write_bytes(b'3.13\n')
    git(source, 'add', '.')
    git(source, 'commit', '-qm', 'locked fixture')
    return source


def _fake_uv(monkeypatch, stdout=b'Would create project environment at x\nWould install 3 packages\n', returncode=0,
             timed_out=False, launch_error=None, seen=None):
    from bounded_process import BoundedResult, KILL_NOT_NEEDED

    monkeypatch.setattr(preview.shutil, 'which', lambda name: '/fixture/uv')

    def run(command, cwd, limit, **kwargs):
        if seen is not None:
            seen.update(command=command, cwd=cwd, limit=limit, env=kwargs['env'], merge=kwargs['merge_stderr'],
                        files=sorted(p.name for p in Path(command[-1]).iterdir()),
                        pin=(Path(command[-1]) / '.python-version').read_bytes())
        return BoundedResult(returncode, timed_out, launch_error, stdout, b'', KILL_NOT_NEEDED)

    monkeypatch.setattr(preview, 'run_bounded', run)


def test_cache_check_dry_runs_the_base_lock_offline_from_a_throwaway_copy(tmp_path, locked_source, monkeypatch):
    base = git(locked_source, 'rev-parse', 'HEAD')
    cache = tmp_path / 'approved-uv-cache'
    cache.mkdir()
    monkeypatch.setenv('UV_CACHE_DIR', str(tmp_path / 'hostile'))
    monkeypatch.setenv('UV_INDEX_URL', 'https://example.invalid/simple')
    seen = {}
    _fake_uv(monkeypatch, seen=seen)
    before = sim.Sim(locked_source, tmp_path / 'sim', verify_source_bytes=True).source_refs()
    preview.cache_satisfies_lock(locked_source, base, cache)
    command = seen['command']
    assert command[:2] == ['/fixture/uv', '--no-config']
    for flag in ('--locked', '--offline', '--no-python-downloads', '--dry-run'):
        assert flag in command
    assert command[command.index('--python') + 1] == '3.13'
    project = Path(command[command.index('--project') + 1])
    assert project != locked_source and not project.exists()
    assert seen['cwd'] == str(project) and seen['merge'] is True and seen['limit'] == preview.UV_CHECK_TIMEOUT
    assert seen['files'] == ['.python-version', 'pyproject.toml', 'uv.lock']
    assert seen['pin'] == b'3.13\n'
    env = seen['env']
    assert env['UV_CACHE_DIR'] == str(cache) and env['UV_OFFLINE'] == '1' and env['UV_PYTHON_DOWNLOADS'] == 'never'
    assert 'UV_INDEX_URL' not in env
    assert sim.Sim(locked_source, tmp_path / 'sim2', verify_source_bytes=True).source_refs() == before


@pytest.mark.parametrize('case', ['download', 'nonzero', 'timeout', 'launch'])
def test_cache_check_refuses_incomplete_cache_even_when_uv_exits_zero(tmp_path, locked_source, monkeypatch, case):
    base = git(locked_source, 'rev-parse', 'HEAD')
    cache = tmp_path / 'approved-uv-cache'
    cache.mkdir()
    options = {
        'download': dict(stdout=b'Resolved 11 packages in 3ms\nWould download 7 packages\nWould install 10 packages\n'),
        'nonzero': dict(returncode=2),
        'timeout': dict(returncode=0, timed_out=True),
        'launch': dict(returncode=0, launch_error='OSError'),
    }[case]
    _fake_uv(monkeypatch, **options)
    with pytest.raises(preview.PreviewError, match='^NATIVE_PREVIEW_UV_CACHE_INCOMPLETE$'):
        preview.cache_satisfies_lock(locked_source, base, cache)


def test_cache_check_needs_uv_and_a_committed_lock_and_pin(tmp_path, locked_source, monkeypatch):
    base = git(locked_source, 'rev-parse', 'HEAD')
    cache = tmp_path / 'approved-uv-cache'
    cache.mkdir()
    _fake_uv(monkeypatch)  # a runner that would succeed: without uv on PATH the check must still refuse
    monkeypatch.setattr(preview.shutil, 'which', lambda name: None)
    with pytest.raises(preview.PreviewError, match='^NATIVE_PREVIEW_UV_CACHE_INCOMPLETE$'):
        preview.cache_satisfies_lock(locked_source, base, cache)
    _fake_uv(monkeypatch)
    preview.cache_satisfies_lock(locked_source, base, cache)
    (locked_source / '.python-version').write_bytes(b'latest\n')
    git(locked_source, 'commit', '-qam', 'bad pin')
    with pytest.raises(preview.PreviewError, match='^NATIVE_PREVIEW_UV_CACHE_INCOMPLETE$'):
        preview.cache_satisfies_lock(locked_source, git(locked_source, 'rev-parse', 'HEAD'), cache)
    with pytest.raises(preview.PreviewError, match='^NATIVE_PREVIEW_UV_CACHE_INCOMPLETE$'):
        preview.cache_satisfies_lock(source_without_lock(tmp_path), git(source_without_lock(tmp_path), 'rev-parse', 'HEAD'), cache)


def source_without_lock(tmp_path):
    repo = tmp_path / 'no-lock'
    if not repo.exists():
        repo.mkdir()
        git(repo, 'init', '-q', '--template=', '-b', 'main')
        git(repo, 'config', 'user.name', 'Fixture')
        git(repo, 'config', 'user.email', 'fixture@example.invalid')
        (repo / 'module.py').write_bytes(b'VALUE = 1\n')
        git(repo, 'add', '.')
        git(repo, 'commit', '-qm', 'fixture')
    return repo


def test_incomplete_cache_stops_before_any_temp_area_or_simulation(tmp_path, source, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.delenv(preview.SIM_ROOT, raising=False)
    monkeypatch.setattr(preview, 'os', SimpleNamespace(name='nt', environ=os.environ, path=os.path))
    temp = tmp_path / 'temp'
    temp.mkdir()
    monkeypatch.setattr(preview.tempfile, 'gettempdir', lambda: str(temp))
    cache = tmp_path / 'approved-uv-cache'
    cache.mkdir()
    monkeypatch.setattr(preview, 'APPROVED_UV_CACHE_DIR', str(cache))
    base = git(source, 'rev-parse', 'HEAD')
    calls = []

    def incomplete(workspace, oid, approved):
        calls.append((Path(workspace), oid, approved))
        raise preview.PreviewError('NATIVE_PREVIEW_UV_CACHE_INCOMPLETE')

    monkeypatch.setattr(preview, 'cache_satisfies_lock', incomplete)
    monkeypatch.setattr(preview, 'run_bounded', lambda *a, **k: pytest.fail('simulator ran'))
    batch = SimpleNamespace(root=str(source), task_id='FIXTURE', prompt_bytes=b'fixture',
                            spec={'kind': 'production', 'native_preview': True, 'base_oid': base,
                                  'start': {'mode': 'clean'}},
                            write_new_artifact=lambda name, content: None)
    with pytest.raises(preview.PreviewError, match='^NATIVE_PREVIEW_UV_CACHE_INCOMPLETE$'):
        preview.run(batch)
    assert calls == [(source.resolve(), base, cache.resolve())]
    assert not list(temp.iterdir())
    assert not hasattr(batch, 'native_preview_evidence_dir')


def _preflight_batch(tmp_path, monkeypatch, spec):
    from types import SimpleNamespace

    (tmp_path / 'scripts').mkdir(exist_ok=True)
    (tmp_path / 'scripts' / 'batch_runner.py').write_bytes(b'runner\n')
    monkeypatch.setattr(br, 'git', lambda *args, **kwargs: 'blob')
    monkeypatch.setattr(br, 'git_blob_sha1', lambda data: 'blob')
    monkeypatch.setattr(br, 'run', lambda *args, **kwargs: '')
    monkeypatch.setattr(br, 'check_must_read', lambda *args: None)
    monkeypatch.setattr(br, 'derive_must_read', lambda *args: [])
    monkeypatch.setattr(br, 'check_must_read_worktree', lambda *args: None)
    batch = SimpleNamespace(root=str(tmp_path), spec=spec, prompt_rel='p', task_id='FIXTURE', lines=[])
    batch.check_native_preview_cache = lambda: br.Batch.check_native_preview_cache(batch)
    return batch


@pytest.mark.parametrize('code', ['NATIVE_PREVIEW_UV_CACHE_INVALID', 'NATIVE_PREVIEW_UV_CACHE_INCOMPLETE'])
def test_runner_preflight_stops_on_missing_or_incomplete_cache_before_preview(tmp_path, monkeypatch, code):
    batch = _preflight_batch(tmp_path, monkeypatch, {'kind': 'production', 'native_preview': True, 'base_oid': 'a' * 40})
    monkeypatch.setattr(preview, 'simulated_worktree', lambda root, base: False)

    def refuse(workspace, base):
        raise preview.PreviewError(code)

    monkeypatch.setattr(preview, 'require_uv_cache', refuse)
    with pytest.raises(br.Halt) as info:
        br.Batch.step_preflight(batch)
    assert str(info.value) == code


def test_runner_preflight_checks_cache_only_for_real_native_preview_batches(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(preview, 'require_uv_cache', lambda workspace, base: seen.append(base))
    for spec, simulated, expected in (
            ({'kind': 'production', 'native_preview': True, 'base_oid': 'a' * 40}, False, ['a' * 40]),
            ({'kind': 'production', 'native_preview': True, 'base_oid': 'a' * 40}, True, []),
            ({'kind': 'production', 'native_preview': False, 'base_oid': 'a' * 40}, False, []),
            ({'kind': 'production', 'base_oid': 'a' * 40}, False, []),
            ({'kind': 'promotion', 'native_preview': True, 'base_oid': 'a' * 40}, False, [])):
        seen.clear()
        monkeypatch.setattr(preview, 'simulated_worktree', lambda root, base, flag=simulated: flag)
        br.Batch.step_preflight(_preflight_batch(tmp_path, monkeypatch, spec))
        assert seen == expected


def test_bootstrap_reports_the_python_the_simulation_venv_uses(tmp_path):
    bootstrap = _bootstrap_module()
    cfg = tmp_path / 'sim' / 'work' / '.venv' / 'pyvenv.cfg'
    cfg.parent.mkdir(parents=True)
    cfg.write_text('home = C:\\Users\\x\\AppData\\Local\\Python\\pythoncore-3.14-64\nuv = 0.11.32\n'
                   'version_info = 3.14.7\n', encoding='utf-8', newline='\n')
    assert bootstrap.sim_python_info(tmp_path) == ('C:\\Users\\x\\AppData\\Local\\Python\\pythoncore-3.14-64', '3.14.7')
    for text in ('uv = 0.11.32\n', 'home = x\n', 'home = \nversion_info = 3.14.7\n', 'home = x\nversion_info = latest\n'):
        cfg.write_text(text, encoding='utf-8', newline='\n')
        with pytest.raises(preview.PreviewError, match='^BOOTSTRAP_SIM_PYTHON_UNREADABLE$'):
            bootstrap.sim_python_info(tmp_path)
    cfg.unlink()
    with pytest.raises(preview.PreviewError, match='^BOOTSTRAP_SIM_PYTHON_UNREADABLE$'):
        bootstrap.sim_python_info(tmp_path)


def test_bootstrap_run_reports_and_records_the_simulation_python(tmp_path, monkeypatch, capsys):
    import json
    import zipfile
    from types import SimpleNamespace

    from bounded_process import BoundedResult, KILL_NOT_NEEDED

    bootstrap = _bootstrap_module()
    work = tmp_path / 'work'
    repo = work / 'author'
    (repo / 'scripts').mkdir(parents=True)
    (repo / 'module.py').write_bytes(b'VALUE = 1\n')
    source = tmp_path / 'w2'
    source.mkdir()
    prompt = tmp_path / 'task-prompt.txt'
    prompt.write_bytes(b'prompt\n')
    patch = tmp_path / 'author.patch'
    patch.write_bytes(b'patch\n')
    base = 'a' * 40
    spec = {'base_oid': base, 'task_id': 'FIXTURE', 'authors': {'module.py': {'sha256': bootstrap.digest(b'VALUE = 1\n')}}}
    temp = tmp_path / 'temp'
    temp.mkdir()
    area = temp / 'hhai-g5-fixture'
    cfg = area / 'sim' / 'work' / '.venv' / 'pyvenv.cfg'
    cfg.parent.mkdir(parents=True)
    cfg_text = 'home = C:\\Python314\nversion_info = 3.14.7\n'
    cfg.write_text(cfg_text, encoding='utf-8', newline='\n')
    log = b'BATCH_SIM PASS fixture\n'
    (area / 'batch-sim.log').write_bytes(log)

    class FakeSim:
        def __init__(self, *args, **kwargs):
            self.source = str(source)
            self.env = {}

        def git(self, *args, **kwargs):
            return base

        def source_refs(self):
            return {'refs': 'same'}

    def fake_preview_run(activation):
        activation.write_new_artifact('native-preview.json', json.dumps(
            {'temp_name': area.name, 'log_sha256': bootstrap.digest(log)}))

    def fake_bounded(command, cwd, limit, **kwargs):
        stdout = b'55 passed in 3.00s\n'
        Path(kwargs['capture_path']).write_bytes(stdout)
        return BoundedResult(0, False, None, stdout, b'', KILL_NOT_NEEDED)

    monkeypatch.setattr(bootstrap, 'os', SimpleNamespace(name='nt'))
    monkeypatch.setattr(bootstrap, '__file__', str(repo / 'scripts' / 'native_preview_bootstrap.py'))
    monkeypatch.setattr(bootstrap, 'activation_inputs', lambda repo_dir, prompt_path: (prompt.read_bytes(), spec))
    monkeypatch.setattr(bootstrap.br, 'git', lambda *args, **kwargs: base)
    monkeypatch.setattr(bootstrap.br, 'changed_paths', lambda *args, **kwargs: ['module.py'])
    monkeypatch.setattr(bootstrap.sim, 'Sim', FakeSim)
    monkeypatch.setattr(bootstrap.preview, 'run', fake_preview_run)
    monkeypatch.setattr(bootstrap.preview, 'checked_simulation_output', lambda *args, **kwargs: None)
    monkeypatch.setattr(bootstrap.tempfile, 'gettempdir', lambda: str(temp))
    monkeypatch.setattr(bootstrap, 'run_bounded', fake_bounded)
    args = SimpleNamespace(source=source, prompt=prompt, patch=patch, workdir=work,
                           prompt_sha256=bootstrap.digest(prompt.read_bytes()),
                           patch_sha256=bootstrap.digest(patch.read_bytes()))
    bootstrap.run(args)
    out = capsys.readouterr().out
    assert 'BOOTSTRAP_SIM_PYTHON home=C:\\Python314 version_info=3.14.7\n' in out
    assert (work / 'sim-pyvenv.cfg').read_text(encoding='utf-8') == cfg_text
    receipt = json.loads((work / 'bootstrap-receipt.json').read_bytes())
    assert receipt['sim_python_home'] == 'C:\\Python314' and receipt['sim_python_version_info'] == '3.14.7'
    with zipfile.ZipFile(work / 'bootstrap-evidence.zip') as archive:
        assert 'sim-pyvenv.cfg' in archive.namelist()


# --- N-2: the uv that runs the rehearsal is exactly the version the Base pyproject pins -------------------------

@pytest.fixture
def pinned_source(source):
    (source / 'pyproject.toml').write_bytes(b'[project]\nname = "fixture"\n[tool.uv]\nrequired-version = "==0.11.32"\n')
    git(source, 'add', '.')
    git(source, 'commit', '-qm', 'uv pin fixture')
    return source


def _fake_uv_version(monkeypatch, stdout=b'uv 0.11.32 (a1b2c3d4e 2026-11-01 x86_64-pc-windows-msvc)\r\n',
                     returncode=0, timed_out=False, launch_error=None, seen=None, found=True):
    from bounded_process import BoundedResult, KILL_NOT_NEEDED

    monkeypatch.setattr(preview.shutil, 'which', lambda name: '/fixture/uv' if found else None)

    def run(command, cwd, limit, **kwargs):
        if seen is not None:
            seen.update(command=command, cwd=cwd, limit=limit, env=kwargs['env'], merge=kwargs['merge_stderr'])
        return BoundedResult(returncode, timed_out, launch_error, stdout, b'', KILL_NOT_NEEDED)

    monkeypatch.setattr(preview, 'run_bounded', run)


def test_uv_version_matching_the_base_pin_passes_and_runs_only_uv_version(pinned_source, monkeypatch):
    seen = {}
    monkeypatch.setenv('UV_CACHE_DIR', 'hostile')
    monkeypatch.setenv('UV_INDEX_URL', 'https://example.invalid/simple')
    _fake_uv_version(monkeypatch, seen=seen)
    _REAL_REQUIRE_UV_VERSION(pinned_source, git(pinned_source, 'rev-parse', 'HEAD'))
    assert seen['command'] == ['/fixture/uv', '--version']
    assert seen['limit'] == preview.UV_CHECK_TIMEOUT and seen['merge'] is True
    assert not any(key.startswith('UV_') for key in seen['env'])


@pytest.mark.parametrize('stdout', [
    b'uv 0.11.31 (x86_64-pc-windows-msvc)\n',
    b'uv 0.11.33\n',
    b'uv 0.12.32\n',
    b'uv 1.11.32\n',
    b'uv 0.11.32.1\n',
    b'uv 0.11\n',
    b'uv 0.11.32\nuv 0.11.32\n',
    b'warning: something\nuv 0.11.32\n',
    b'uvx 0.11.32\n',
    b'',
    b'\xff\xfe',
])
def test_uv_version_other_than_the_pin_or_unreadable_output_stops(pinned_source, monkeypatch, stdout):
    _fake_uv_version(monkeypatch, stdout=stdout)
    with pytest.raises(preview.PreviewError, match='^NATIVE_PREVIEW_UV_VERSION_MISMATCH$'):
        _REAL_REQUIRE_UV_VERSION(pinned_source, git(pinned_source, 'rev-parse', 'HEAD'))


@pytest.mark.parametrize('case', ['nonzero', 'timeout', 'launch', 'absent'])
def test_uv_version_check_refuses_a_failed_or_missing_uv(pinned_source, monkeypatch, case):
    _fake_uv_version(monkeypatch, returncode=2 if case == 'nonzero' else 0, timed_out=case == 'timeout',
                     launch_error='OSError' if case == 'launch' else None, found=case != 'absent')
    with pytest.raises(preview.PreviewError, match='^NATIVE_PREVIEW_UV_VERSION_MISMATCH$'):
        _REAL_REQUIRE_UV_VERSION(pinned_source, git(pinned_source, 'rev-parse', 'HEAD'))


@pytest.mark.parametrize('pyproject', [
    None,
    b'[project]\nname = "fixture"\n',
    b'[tool.uv]\npackage = false\n',
    b'[tool.uv]\nrequired-version = ">=0.11"\n',
    b'[tool.uv]\nrequired-version = "0.11.32"\n',
    b'[tool.uv]\nrequired-version = "==0.11"\n',
    b'[tool.uv]\nrequired-version = 11\n',
    b'[tool.uv\n',
    b'\xff\xfe',
])
def test_uv_version_check_needs_an_exact_pin_in_the_base_pyproject(source, monkeypatch, pyproject):
    if pyproject is not None:
        (source / 'pyproject.toml').write_bytes(pyproject)
        git(source, 'add', '.')
        git(source, 'commit', '-qm', 'pyproject fixture')
    _fake_uv_version(monkeypatch)
    with pytest.raises(preview.PreviewError, match='^NATIVE_PREVIEW_UV_VERSION_MISMATCH$'):
        _REAL_REQUIRE_UV_VERSION(source, git(source, 'rev-parse', 'HEAD'))


def test_uv_version_is_read_from_the_base_blob_not_the_working_tree(pinned_source, monkeypatch):
    base = git(pinned_source, 'rev-parse', 'HEAD')
    (pinned_source / 'pyproject.toml').write_bytes(b'[tool.uv]\nrequired-version = "==9.9.9"\n')
    _fake_uv_version(monkeypatch)
    _REAL_REQUIRE_UV_VERSION(pinned_source, base)


def test_preview_checks_uv_version_before_cache_and_before_any_temp_area(tmp_path, source, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.delenv(preview.SIM_ROOT, raising=False)
    monkeypatch.setattr(preview, 'os', SimpleNamespace(name='nt', environ=os.environ, path=os.path))
    temp = tmp_path / 'temp'
    temp.mkdir()
    monkeypatch.setattr(preview.tempfile, 'gettempdir', lambda: str(temp))
    order = []

    def wrong_uv(workspace, base):
        order.append('version')
        raise preview.PreviewError('NATIVE_PREVIEW_UV_VERSION_MISMATCH')

    monkeypatch.setattr(preview, 'require_uv_version', wrong_uv)
    monkeypatch.setattr(preview, 'require_uv_cache', lambda *a: order.append('cache'))
    monkeypatch.setattr(preview, 'run_bounded', lambda *a, **k: pytest.fail('simulator ran'))
    batch = SimpleNamespace(root=str(source), task_id='FIXTURE', prompt_bytes=b'fixture',
                            spec={'kind': 'production', 'native_preview': True,
                                  'base_oid': git(source, 'rev-parse', 'HEAD'), 'start': {'mode': 'clean'}},
                            write_new_artifact=lambda name, content: None)
    with pytest.raises(preview.PreviewError, match='^NATIVE_PREVIEW_UV_VERSION_MISMATCH$'):
        preview.run(batch)
    assert order == ['version'] and not list(temp.iterdir())
    assert not hasattr(batch, 'native_preview_evidence_dir')


def test_runner_preflight_checks_uv_version_then_cache_and_reports_the_stop_code(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(preview, 'simulated_worktree', lambda root, base: False)
    monkeypatch.setattr(preview, 'require_uv_version', lambda workspace, base: seen.append('version'))
    monkeypatch.setattr(preview, 'require_uv_cache', lambda workspace, base: seen.append('cache'))
    spec = {'kind': 'production', 'native_preview': True, 'base_oid': 'a' * 40}
    br.Batch.step_preflight(_preflight_batch(tmp_path, monkeypatch, spec))
    assert seen == ['version', 'cache']

    def wrong(workspace, base):
        raise preview.PreviewError('NATIVE_PREVIEW_UV_VERSION_MISMATCH')

    seen.clear()
    monkeypatch.setattr(preview, 'require_uv_version', wrong)
    with pytest.raises(br.Halt) as info:
        br.Batch.step_preflight(_preflight_batch(tmp_path, monkeypatch, spec))
    assert str(info.value) == 'NATIVE_PREVIEW_UV_VERSION_MISMATCH' and seen == []


def test_uv_version_mismatch_is_a_named_stop_code():
    assert 'NATIVE_PREVIEW_UV_VERSION_MISMATCH' in br.PREVIEW_STOP_CODES
    assert br.preview_stop_code(preview.PreviewError('NATIVE_PREVIEW_UV_VERSION_MISMATCH')) == 'NATIVE_PREVIEW_UV_VERSION_MISMATCH'


def test_simulated_uv_sync_installs_by_copy_not_hardlink(tmp_path, monkeypatch):
    """N-1: the approved cache's package files must not gain hardlinks from the disposable venv."""
    monkeypatch.setenv('UV_LINK_MODE', 'hardlink')
    rehearsal = sim.Sim(str(tmp_path / 'source'), str(tmp_path / 'wd'), out=lambda line: None)
    work = Path(rehearsal.work)
    bin_dir = work / '.venv' / ('Scripts' if os.name == 'nt' else 'bin')
    bin_dir.mkdir(parents=True)
    (bin_dir / ('python.exe' if os.name == 'nt' else 'python')).write_bytes(b'test')
    (work / '.python-version').write_bytes(b'3.14\n')
    monkeypatch.setattr(sim.shutil, 'which', lambda name: '/test/uv' if name == 'uv' else None)
    seen = []
    rehearsal.env['HHAI_SIM_UV_CACHE_DIR'] = str(tmp_path / 'approved')
    rehearsal.run_cmd = lambda args, cwd, env, timeout, merge=True: (seen.append(env.copy()), (0, b''))[1]
    rehearsal.prepare_uv_simulation()
    assert seen[0]['UV_LINK_MODE'] == 'copy' and seen[0]['UV_CACHE_DIR'] == str(tmp_path / 'approved')


def test_macro_declaration_rejects_hash_that_is_not_the_base():
    import prompt_builder as builder

    base = '004bf2fd1310fd89ae58c8b9434db290e73e6511'
    declaration = {k: f'PASS — {t}：verified fixture' for k, t in builder.SELFCHECK_ITEMS}
    declaration['E2'] = f'PASS — {builder.SELFCHECK_TITLES["E2"]}：Base ' + base[:8] + ' matches; full ' + base
    builder.validate_auditor_selfcheck(declaration, base)
    declaration['E2'] = f'PASS — {builder.SELFCHECK_TITLES["E2"]}：Base 051a8e16 matches'
    with pytest.raises(builder.BuildError, match='^AUDITOR_SELFCHECK_STALE_HASH$'):
        builder.validate_auditor_selfcheck(declaration, base)
    builder.validate_auditor_selfcheck(declaration)  # no base: the structural check only


def test_macro_declaration_hash_check_ignores_words_dates_and_counts():
    import prompt_builder as builder

    base = '004bf2fd1310fd89ae58c8b9434db290e73e6511'
    declaration = {k: f'PASS — {t}：verified fixture' for k, t in builder.SELFCHECK_ITEMS}
    declaration['E3'] = f'PASS — {builder.SELFCHECK_TITLES["E3"]}：defaced decade 2026-11-13 2603 passed e24-evidence ' + base[:6]
    builder.validate_auditor_selfcheck(declaration, base)
    declaration['E3'] = f'PASS — {builder.SELFCHECK_TITLES["E3"]}：1234567 is not the base'
    with pytest.raises(builder.BuildError, match='^AUDITOR_SELFCHECK_STALE_HASH$'):
        builder.validate_auditor_selfcheck(declaration, base)


def test_macro_declaration_hash_check_pins_prefix_and_length():
    import prompt_builder as builder

    base = '004bf2fd1310fd89ae58c8b9434db290e73e6511'
    declaration = {k: f'PASS — {t}：verified fixture' for k, t in builder.SELFCHECK_ITEMS}
    for stale in (base[8:16], 'a' * 63 + '1'):  # inside the Base but not a prefix; a 64-digit SHA-256
        declaration['E2'] = f'PASS — {builder.SELFCHECK_TITLES["E2"]}：' + stale
        with pytest.raises(builder.BuildError, match='^AUDITOR_SELFCHECK_STALE_HASH$'):
            builder.validate_auditor_selfcheck(declaration, base)


def test_prompt_check_applies_hash_rule_with_the_spec_base(monkeypatch):
    import json
    import prompt_builder as builder

    base = '004bf2fd1310fd89ae58c8b9434db290e73e6511'
    declaration = {k: f'PASS — {t}：verified fixture' for k, t in builder.SELFCHECK_ITEMS}
    declaration['E2'] = f'PASS — {builder.SELFCHECK_TITLES["E2"]}：Base 051a8e16 matches'
    lines = ['<<<BEGIN AUDITOR_SELFCHECK_JSON>>>', json.dumps(declaration), '<<<END AUDITOR_SELFCHECK_JSON>>>']
    monkeypatch.setattr(builder.batch_runner, 'base_supports_native_preview', lambda repo, oid: True)
    with pytest.raises(builder.BuildError, match='^AUDITOR_SELFCHECK_STALE_HASH$'):
        builder.check_auditor_selfcheck('unused', {'base_oid': base, 'authors': {}}, lines)


def test_auto_production_applies_hash_rule_with_the_definition_base(tmp_path, source, monkeypatch):
    import json
    import production_template
    import prompt_builder as builder

    base = git(source, 'rev-parse', 'HEAD')
    git(source, 'update-ref', 'refs/remotes/origin/main', base)
    monkeypatch.setattr(builder.batch_runner, 'base_supports_native_preview', lambda repo, oid: False)
    declaration = {k: f'PASS — {t}：verified fixture' for k, t in builder.SELFCHECK_ITEMS}
    declaration['E2'] = f'PASS — {builder.SELFCHECK_TITLES["E2"]}：Base 051a8e16 matches'
    (tmp_path / 'final.py').write_bytes(b'VALUE = 2\n')
    definition = {
        'schema_version': 1, 'task_id': 'UNIT-PRODUCTION-261113', 'kind': 'production', 'base_oid': base,
        'branch': 'batch/b115-production-s2-r1-261014', 'commit_message': 'unit', 'one_liner': '預覽測試用的一句話說明文字', 'e24': False,
        'bundle_output': False, 'code_files': {'scripts/tool.py': 'final.py'}, 'new_files': {}, 'text_ops': [],
        'focused': None, 'auditor_selfcheck': declaration,
        'production_prose': {'goal': '測試。', 'scope': ['測試。'], 'invariants': ['測試。'], 'stops': ['測試。'],
                             'e27': 'APPLICABLE_PRE_EXEC_REVIEW', 'finding_disposition': 'EXISTING B-115',
                             'backlog_disposition': 'UPDATE', 'taskboard_disposition': 'UPDATE',
                             'audit_log_disposition': 'UPDATE'},
    }
    (tmp_path / 'def.json').write_bytes(json.dumps(definition, ensure_ascii=False).encode('utf-8'))
    with pytest.raises(builder.BuildError, match='^AUDITOR_SELFCHECK_STALE_HASH$'):
        production_template.auto_production(source, tmp_path / 'def.json', tmp_path / 'out')
    assert not (tmp_path / 'out').exists()


def test_g5b2_the_preview_log_of_a_run_prompt_is_the_run_trace_and_never_the_stepwise_one():
    spec = {'kind': 'production', 'native_preview': True, 'e24': False, 'focused': None}
    marker = b'BATCH_SIM PASS production locale=utf8 git_profile=windows quick_gate4=collect_only\n'
    steps = (*sim.production_steps(spec), 'push')
    stepwise = b''.join(f'BATCH_SIM STEP {step} rc=0\n'.encode('ascii') for step in steps) + marker
    via_run = b''.join(f'BATCH_SIM STEP {step} rc=0\n'.encode('ascii') for step in steps) \
        + b'BATCH_SIM RUN rc=0 stop=END\n' + marker
    preview.checked_simulation_output(via_run, 0, spec, True)
    preview.checked_simulation_output(stepwise, 0, spec)
    for output, flag in ((stepwise, True), (via_run, False)):
        with pytest.raises(preview.PreviewError, match='NATIVE_PREVIEW_LOG_INVALID'):
            preview.checked_simulation_output(output, 0, spec, flag)
    update = dict(spec, runner_update=True)
    cut = steps.index('apply') + 1
    trace = [f'BATCH_SIM STEP {step} rc=0' for step in steps]
    trace = trace[:cut] + ['BATCH_SIM RUN rc=5 stop=RUNNER_UPDATED'] + trace[cut:] + ['BATCH_SIM RUN rc=0 stop=END']
    preview.checked_simulation_output(('\n'.join(trace) + '\n').encode('ascii') + marker, 0, update, True)
    with pytest.raises(preview.PreviewError, match='NATIVE_PREVIEW_LOG_INVALID'):
        preview.checked_simulation_output(via_run, 0, update, True)


def test_x_preview_accepts_only_the_quick_mode_trace_and_receipt(tmp_path, monkeypatch):
    """承諾：預演只接受 quick_gate4 軌跡；完整模式的結尾行、缺 mode 或 mode 不同的收據一律無效。"""
    from types import SimpleNamespace

    monkeypatch.delenv(preview.SIM_ROOT, raising=False)
    monkeypatch.setattr(preview.tempfile, 'gettempdir', lambda: str(tmp_path))
    spec = {'kind': 'production', 'native_preview': True, 'e24': False, 'focused': None, 'base_oid': 'a' * 40}
    body = ''.join(f'BATCH_SIM STEP {step} rc=0\n' for step in (*sim.production_steps(spec), 'push'))
    full_end = 'BATCH_SIM PASS production locale=utf8 git_profile=windows\n'
    for ending in (full_end, preview.PASS_MARKER.replace(' quick_gate4=collect_only', ' quick_gate4=full') + '\n'):
        with pytest.raises(preview.PreviewError, match='NATIVE_PREVIEW_LOG_INVALID'):
            preview.checked_simulation_output((body + ending).encode('ascii'), 0, spec)
    preview.checked_simulation_output((body + preview.PASS_MARKER + '\n').encode('ascii'), 0, spec)
    directory = tmp_path / 'hhai-g5-abcdefgh'
    directory.mkdir()
    log = directory / 'batch-sim.log'
    log.write_bytes((body + preview.PASS_MARKER + '\n').encode('ascii'))
    batch = SimpleNamespace(root=str(tmp_path), task_id='FIXTURE', spec=spec, prompt_bytes=b'fixture',
                            artifact=lambda suffix: suffix)
    receipt = {'base_oid': spec['base_oid'], 'task_id': batch.task_id,
               'prompt_sha256': br.sha256_bytes(batch.prompt_bytes), 'status': 'PASS',
               'log_sha256': br.sha256_bytes(log.read_bytes()), 'source_snapshot_sha256': 'b' * 64,
               'temp_name': directory.name, 'mode': 'quick_gate4'}
    path = tmp_path / 'native-preview.json'
    path.write_bytes(json.dumps(receipt).encode('ascii'))
    preview.require_receipt(batch)
    for bad in ({**receipt, 'mode': 'full'}, {k: v for k, v in receipt.items() if k != 'mode'}):
        path.write_bytes(json.dumps(bad).encode('ascii'))
        with pytest.raises(preview.PreviewError, match='NATIVE_PREVIEW_RECEIPT_INVALID'):
            preview.require_receipt(batch)


def test_x_the_simulator_marks_quick_mode_only_when_asked_and_binds_the_prompt(tmp_path):
    """承諾：batch_sim 只在 --quick-gate4 時寫標記檔，標記綁定 task 與提示詞 SHA-256；模式字樣只在該旗標出現。"""
    import gate_runner

    source = tmp_path / 'source'
    source.mkdir()
    full = sim.Sim(source, tmp_path / 'a')
    quick = sim.Sim(source, tmp_path / 'b', quick_gate4=True)
    assert full.quick_gate4 is False and quick.quick_gate4 is True
    quick.write_quick_marker('T-1', b'prompt bytes')
    data = json.loads((tmp_path / 'b' / gate_runner.PREVIEW_QUICK_MARKER).read_bytes())
    assert data == {'mode': 'quick_gate4', 'task_id': 'T-1', 'prompt_sha256': br.sha256_bytes(b'prompt bytes')}
    assert not (tmp_path / 'a' / gate_runner.PREVIEW_QUICK_MARKER).exists()
    source_text = Path(sim.__file__).read_text(encoding='utf-8')
    assert source_text.count("p.add_argument('--quick-gate4'") == 1
    assert "quick_gate4=args.cmd == 'production' and args.quick_gate4" in source_text


@pytest.mark.parametrize('quick, marker, gate4, error', [
    (True, True, 'quick', None),
    (True, False, 'quick', 'QUICK_GATE4_MARKER_MISSING'),
    (True, 'link', 'quick', 'QUICK_GATE4_MARKER_MISSING'),
    (True, True, 'quick_other_stage_full', None),
    (True, True, 'full', 'QUICK_GATE4_NOT_APPLIED'),
    (True, True, 'both', 'QUICK_GATE4_NOT_APPLIED'),
    (True, True, 'none', 'QUICK_GATE4_NOT_APPLIED'),
    (False, False, 'full', None),
    (False, False, 'quick', 'QUICK_GATE4_UNREQUESTED'),
])
def test_x_the_simulator_passes_only_when_the_gate_4_log_matches_the_mode_it_claims(tmp_path, monkeypatch, quick,
                                                                                     marker, gate4, error):
    """承諾：快速模式結尾前核對標記檔存在且 PRECOMMIT 第 4 關只以收集模式執行；完整模式不得出現收集模式之第 4 關。
    沒寫入標記檔時第 4 關會照完整執行，此核對使模擬 FAIL，而不是照樣宣稱 quick_gate4=collect_only。"""
    import gate_runner

    source = tmp_path / 'source'
    source.mkdir()
    s = sim.Sim(source, tmp_path / 'area', quick_gate4=quick)
    gitdir = Path(s.work) / '.git'
    gitdir.mkdir(parents=True)
    full = [gate_runner.PY, 'scripts/verify_all.py']
    cmds = {'quick': [full + [gate_runner.QUICK_GATE4_ARG]], 'full': [full],
            'both': [full + [gate_runner.QUICK_GATE4_ARG], full], 'none': [],
            'quick_other_stage_full': [full + [gate_runner.QUICK_GATE4_ARG]]}[gate4]
    lines = [gate_runner.run_header('PRECOMMIT', 1)]
    lines += [gate_runner.gate_header('PRECOMMIT', 1, 4, cmd) for cmd in cmds]
    lines.append(gate_runner.complete_marker('PRECOMMIT', 1))
    if gate4 == 'quick_other_stage_full':  # only PRECOMMIT gate headers decide the mode
        lines.append(gate_runner.gate_header('POSTCOMMIT', 1, 1, full))
    (gitdir / 'T-1-local-gates.txt').write_bytes(('\n'.join(lines) + '\n').encode('utf-8'))
    if marker:
        s.write_quick_marker('T-1', b'prompt bytes')
    if marker == 'link':  # a link that resolves to a regular file is still not the marker the simulator wrote
        link = s.workdir / gate_runner.PREVIEW_QUICK_MARKER
        real_is_symlink = Path.is_symlink
        monkeypatch.setattr(Path, 'is_symlink', lambda self: True if self == link else real_is_symlink(self))
    if error is None:
        s.verify_gate4_mode('T-1')
    else:
        with pytest.raises(sim.SimError, match='^' + error + '$'):
            s.verify_gate4_mode('T-1')
    source_text = Path(sim.__file__).read_text(encoding='utf-8')
    assert source_text.count('        self.verify_gate4_mode(task)\n        if spec.get(\'bundle_output\') is True:') == 1


def test_b2_native_preview_passes_base_auto_resume_capability(tmp_path, source, monkeypatch):
    """Q1 / b2: native_preview checks expected log against Base auto_resume capability in run & require_receipt."""
    from types import SimpleNamespace
    import bounded_process

    base = git(source, 'rev-parse', 'HEAD')
    spec = {
        'kind': 'production', 'native_preview': True, 'e24': False, 'focused': None,
        'runner_update': True, 'base_oid': base, 'start': {'mode': 'clean'},
    }
    auto_lines = sim.expected_production_log(spec, True, base_auto_resume=True) + [preview.PASS_MARKER]
    legacy_lines = sim.expected_production_log(spec, True, base_auto_resume=False) + [preview.PASS_MARKER]
    assert not any('RUNNER_UPDATED' in ln for ln in auto_lines)
    assert any('RUNNER_UPDATED' in ln for ln in legacy_lines)
    auto_bytes = ('\n'.join(auto_lines) + '\n').encode('utf-8')
    legacy_bytes = ('\n'.join(legacy_lines) + '\n').encode('utf-8')

    preview.checked_simulation_output(auto_bytes, 0, spec, True, base_auto_resume=True)
    with pytest.raises(preview.PreviewError, match='^NATIVE_PREVIEW_LOG_INVALID$'):
        preview.checked_simulation_output(legacy_bytes, 0, spec, True, base_auto_resume=True)
    preview.checked_simulation_output(legacy_bytes, 0, spec, True)
    preview.checked_simulation_output(legacy_bytes, 0, spec, True, base_auto_resume=False)
    with pytest.raises(preview.PreviewError, match='^NATIVE_PREVIEW_LOG_INVALID$'):
        preview.checked_simulation_output(auto_bytes, 0, spec, True, base_auto_resume=False)

    # Wire check for preview.run and preview.require_receipt forwarding br.base_supports_auto_resume
    temp = tmp_path / 't'
    temp.mkdir()
    cache = tmp_path / 'uv'
    cache.mkdir()
    monkeypatch.delenv(preview.SIM_ROOT, raising=False)
    monkeypatch.setattr(preview, 'os', SimpleNamespace(name='nt', environ=os.environ, path=os.path))
    monkeypatch.setattr(preview.tempfile, 'gettempdir', lambda: str(temp))
    monkeypatch.setattr(preview, 'require_uv_version', lambda *a: None)
    monkeypatch.setattr(preview, 'require_uv_cache', lambda *a: cache)
    monkeypatch.setattr(sim, 'prompt_uses_run', lambda *a: True)

    cap_calls = []
    monkeypatch.setattr(br, 'base_supports_auto_resume', lambda r, b: (cap_calls.append((Path(r).resolve(), b)) or True))

    def fake_bounded(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None):
        Path(capture_path).write_bytes(auto_bytes)
        return bounded_process.BoundedResult(0, False, None, auto_bytes, b'', bounded_process.KILL_NOT_NEEDED)

    monkeypatch.setattr(preview, 'run_bounded', fake_bounded)
    receipts = {}
    batch = SimpleNamespace(
        root=str(source), task_id='T-B2', spec=spec, prompt_bytes=b'prompt',
        write_new_artifact=lambda name, text: receipts.__setitem__(name, text),
        artifact=lambda name: '.git/' + name,
    )
    preview.run(batch)
    assert cap_calls == [(source.resolve(), base)]

    # require_receipt accepts auto_bytes when Base has auto_resume and rejects legacy_bytes
    receipt_path = source / '.git' / 'native-preview.json'
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text(receipts['native-preview.json'], encoding='utf-8', newline='\n')
    cap_calls.clear()
    preview.require_receipt(batch)
    assert cap_calls == [(source.resolve(), base)]

    rec_obj = json.loads(receipts['native-preview.json'])
    log_path = temp / rec_obj['temp_name'] / 'batch-sim.log'
    log_path.write_bytes(legacy_bytes)
    rec_obj['log_sha256'] = br.sha256_bytes(legacy_bytes)
    receipt_path.write_text(json.dumps(rec_obj, sort_keys=True) + '\n', encoding='utf-8', newline='\n')
    with pytest.raises(preview.PreviewError, match='^NATIVE_PREVIEW_LOG_INVALID$'):
        preview.require_receipt(batch)

    # runner_update=False never calls br.base_supports_auto_resume
    plain_spec = dict(spec, runner_update=False)
    plain_bytes = ('\n'.join(sim.expected_production_log(plain_spec, True) + [preview.PASS_MARKER]) + '\n').encode('utf-8')
    cap_calls.clear()
    monkeypatch.setattr(
        preview, 'run_bounded',
        lambda cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None: (
            Path(capture_path).write_bytes(plain_bytes),
            bounded_process.BoundedResult(0, False, None, plain_bytes, b'', bounded_process.KILL_NOT_NEEDED),
        )[1],
    )
    plain_batch = SimpleNamespace(
        root=str(source), task_id='T-B2P', spec=plain_spec, prompt_bytes=b'prompt2',
        write_new_artifact=lambda name, text: None,
        artifact=lambda name: '.git/' + name,
    )
    preview.run(plain_batch)
    assert cap_calls == []

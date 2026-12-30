#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/batch_sim.py
Auditor-side isolated simulation of a canonical runner batch before delivery (B-115).

It never touches the source repository or any real remote: it bare-clones the source into an empty work
directory, uses that bare clone as "origin", runs the delivered prompt with the canonical scripts/batch_runner.py
step by step, and checks the result mechanically. It never executes a batch for real and is not run by Executors.

Usage:
  python scripts/batch_sim.py production --source <repo> --prompt <file> --workdir <empty dir>
                              [--locale utf8|posix] [--resume-prompt <stopped batch prompt>]
                              [--negative runner|author|adopt] [--git-profile isolated|windows]
  python scripts/batch_sim.py promotion  --source <repo> --prompt <file> --workdir <empty dir>
                              [--locale utf8|posix] [--negative drift|dirty|runner|prompt|inprogress]
                              [--git-profile isolated|windows]
  python scripts/batch_sim.py winemu     --repo <repo> [--git-profile windows|isolated] -- <pytest arguments>

Production: origin main = the prompt's base_oid; the work clone starts on batch/sim-start (or, with
--resume-prompt, first runs preflight..apply of the stopped batch, rebuilding its stop state for an adopt start).
The steps are exactly the runner's own list for the spec (batch_runner.derive_steps: e24 only when the spec says
so, focused only when it is not null; a spec flag "w2_focused": false drops focused from the runner's list on the
workstation but not in this rehearsal, where the runner sees SIM_ROOT_ENV, see batch_runner.derive_steps), run in order up to postcommit; push runs with the GitHub CI query replaced by a fixed success stand-in
inside the work clone only (the simulation has no GitHub access). Result checks: parent = base, changed paths =
PLAN_JSON allowed paths, every author file at HEAD has the declared SHA-256 (LF), origin branch = HEAD,
check_consistency and execution_record verify exit 0, clean worktree.
Promotion: origin main = base_oid, origin candidate branch = candidate_oid; steps preflight, verify, promote,
postmain; result: origin main = candidate and the single-use authorization file is consumed.
Negatives inject one fault and require the documented S1 line at the documented step, with nothing committed
(production) or origin main exactly at its expected value (promotion: the injected parent for drift, Base otherwise).

Isolation: the work directory must be new or empty and outside the source; every git command runs without any
inherited GIT_* variable and with an empty global configuration (no system configuration), clones use an empty
template; HOME and XDG_CONFIG_HOME point at the simulation's own empty directories, so a tool or test that drops
GIT_CONFIG_GLOBAL still finds no host ~/.gitconfig or $XDG_CONFIG_HOME/git/config (B-123a); the work tree, git directory and both origin URLs are verified to be the simulation's own paths, and the
source must be unchanged at the end (refs and file metadata, see Trust boundary). Every command runs through bounded_process.run_bounded
(own process group, output to temporary files, whole tree terminated on timeout). S1 codes are printed only when
they belong to the runner's own constant vocabulary; anything else is printed as S1_UNLISTED.
winemu runs pytest with scripts/sim_windows_emulation.py loaded (an emulation, never native Windows evidence), in
the same environment isolation (own temporary HOME/XDG_CONFIG_HOME, no inherited GIT_* variable).

Git profiles (B-123a): "isolated" (production/promotion default) is the behaviour above: GIT_CONFIG_NOSYSTEM=1.
"windows" (winemu default) reproduces the configuration sources of the USER's Git for Windows: a simulation-owned
system file (GIT_CONFIG_SYSTEM, never the host's) with the installer defaults core.autocrlf=true and
core.symlinks=false, the empty isolated global file, and core.symlinks=false in the local config of the work clone
(what a Windows clone writes on a file system without symlink support). Before any step the effective values are
checked, with positive and negative expectations, for three kinds of Git subprocess:
  ambient   the simulation environment unchanged (runner, gates, tests that do not isolate) in the work clone,
            and for winemu in the --repo the tests actually run in (identity checked; its own local values and any
            include/includeIf must not change the profile or bring in a non-simulation file);
  isolated  a tool that sets GIT_CONFIG_NOSYSTEM=1 and GIT_CONFIG_GLOBAL=os.devnull (bundle_after_push,
            s1_full_capture, c9_s1_capture_guard): the system file must NOT apply, only the local config;
  fresh     a new repository created under the ambient environment (test fixtures, git init in a temporary dir).
Every configuration origin visible to the ambient and fresh kinds, including with GIT_CONFIG_GLOBAL removed, must be
a simulation-owned file or the repository's own .git/config (GIT_PROFILE_HOST_LEAK otherwise). The profile changes
configuration only: native Git behaviour (symlink capability probes, case-insensitive paths, file locking) is not
emulated, and a passing run is not native Windows evidence. Only HOME and XDG_CONFIG_HOME move: on a Windows host
USERPROFILE stays as it is (Git for Windows reads HOME), and the interpreter must not depend on a per-user
site-packages directory under the real home (use a virtual environment).

Trust boundary: a simulation runs the repository's own, reviewed code (runner, gates, tests) for a prompt the
auditor wrote; it is not a sandbox for untrusted code. What it does guarantee: Git isolation (above) and a source
integrity check: before and after, every ref (git for-each-ref) and the metadata (type, mode, size, modification
and change time) of every path under the source directory, .git included, read with Python lstat calls only. No git
command runs in the source's working tree, so the check starts no file-system monitor or filter driver configured in
the source; the git commands that read the source are for-each-ref and the --no-local bare clone (the source's
objects are never shared), and anything the source's own git configuration could start from those two is part of
the trusted source. The check detects changes; it does not prevent them. What it does not provide (accepted residual risk for trusted code):
environment isolation beyond GIT_* (other variables, including any credentials present in the auditor's
environment, are inherited by the runner and the tests), network isolation (only the CI query is answered locally;
any other network access by the code under test is not blocked), and file-system isolation outside the work
directory. For bundle_output=true, validates the runner's optional post-push step shape but does not run bundle; it prints
BATCH_SIM POST_PUSH_BUNDLE NOT_TESTED. Native Windows post-push artifact verification remains separate.

Limits (each fails closed): a step fails when it exits non-zero or prints any line that starts with "S1 ", the
stop rule given to the Executor ("S1 NONE" at the start of a line included; a result line such as
"COMMIT <sha> | CI PASS | S1 NONE" does not start with "S1 "). A negative shows that the documented step stops with the documented S1 code and nothing is committed; it does not
show that no code under test ran before the detection point. Resuming a stopped runner-update batch is not
supported (RESUME_RUNNER_UPDATE_UNSUPPORTED); the author negative needs an author file other than the runner
(NEGATIVE_AUTHOR_UNAVAILABLE).

Native preview quick mode (production --quick-gate4, started only by scripts/native_preview.py): the simulation writes
<workdir>/preview-quick.json (mode, task id, SHA-256 of the prompt) and ends with "BATCH_SIM PASS production ...
quick_gate4=collect_only". scripts/gate_runner.py then runs PRECOMMIT gate 4 as `verify_all.py --gate4-collect-only`
(the other four verify_all gates and every other step run in full) only when the work tree is <workdir>/work, the
isolated git configuration and bare origin match and the marker binds this task and prompt; a marker that fails
the check stops the gate (S1 PREVIEW_QUICK_INVALID). Without the flag nothing changes: the auditor's own
simulation always runs the full gate 4. Before PASS the simulation checks that the PRECOMMIT log agrees with the
mode it claims: with the flag the marker must exist and gate 4 must have run only as the collect-only command
(QUICK_GATE4_MARKER_MISSING, QUICK_GATE4_NOT_APPLIED); without it gate 4 must never have run collect-only
(QUICK_GATE4_UNREQUESTED).

Platform contract (B-115): the simulator and the tools it checks run on CPython 3.10+ on Linux (auditor) and Windows
(USER); every authored file and fixture is UTF-8 with LF only and is written as bytes; "posix" locale runs the runner
under LC_ALL=POSIX, PYTHONUTF8=0 as a non-UTF-8 proxy; a test may skip only for a documented capability gap (no
symlink privilege on Windows, no FIFO outside POSIX). Native Windows evidence is the USER's local run, not this tool.

Output: "BATCH_SIM STEP <name> rc=<n>" per step, the runner's S1 line when one appears (fixed vocabulary), then
exactly one "BATCH_SIM PASS <mode>" or "BATCH_SIM FAIL <CODE>"; exit status 0 only on PASS. File contents and
other runner output are never printed. Before "BATCH_SIM FAIL SOURCE_MODIFIED" the simulator lists what changed in
the source: "BATCH_SIM SOURCE_REFS_CHANGED" when a ref differs, then "BATCH_SIM SOURCE_CHANGED <path>" per changed
path (names only, ASCII-escaped, at most SOURCE_CHANGED_LIMIT, sorted) and "BATCH_SIM SOURCE_CHANGED_MORE <n>" for the rest.
For a path present in both snapshots with different lstat values it adds "BATCH_SIM SOURCE_CHANGED_FIELDS <field>=<before>-><after> ...
<path>" (numbers only, ASCII, at most SOURCE_CHANGED_LIMIT lines). The source snapshot records a plain directory only as
(path, 'DIR'): directory mode, size and times are not compared because on Windows they can read differently between two
snapshots without any change (native_preview S1 of 2026-11-15); creating, deleting or retyping a path, a file's
lstat values, every ref and (with --verify-source-bytes) the exact bytes are still compared.
A repeated check that finds the same changed snapshot (the --verify-source-bytes final check) does not list it again.
"""

import argparse
import ast
import contextlib
import hashlib
import json
import os
import re
import sys
import shutil
import stat
import tempfile
import threading
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import batch_runner  # noqa: E402 - the runner's own prompt parser is the reference
    import bounded_process  # noqa: E402 - shared bounded-execution primitive (kills the whole process tree)
    import gate_runner  # noqa: E402 - the one definition of the preview quick-mode marker
finally:
    sys.path.pop(0)

PROMOTION_STEPS = ('preflight', 'verify', 'promote', 'postmain')
STEP_TIMEOUT = 3600
RUN_TIMEOUT = 7200
# The simulated `run` is started through this small program so that the CI stand-in can be put in place exactly
# when the run is about to start push and not earlier (the gates before it test the real file): it pauses there
# until the simulation answers. Everything else is the runner's own `run`, with its own lock, order and control.
RUN_WRAPPER = '''import json
import os
import sys
import time
from pathlib import Path

root = Path.cwd()
sys.path.insert(0, str(root / 'scripts'))
import batch_runner as br

git = root / '.git'
rec_p = git / 'batch-sim-winemu-receipt.json'
saved_sim = os.environ.pop(br.SIM_ROOT_ENV, None) if rec_p.is_file() else None


def spawn(run_root, task, step, timeout=None):
    if step == 'push':
        (git / 'batch-sim-before-push').write_bytes(b'x')
        end = time.time() + 120
        while not (git / 'batch-sim-ci-ready').exists():
            if time.time() > end:
                return 125
            time.sleep(0.01)
    if step == 'native_preview' and saved_sim is not None:
        os.environ[br.SIM_ROOT_ENV] = saved_sim
        try:
            return br._spawn_step(run_root, task, step) if timeout is None else br._spawn_step(run_root, task, step, timeout=timeout)
        finally:
            os.environ.pop(br.SIM_ROOT_ENV, None)
    rc = br._spawn_step(run_root, task, step) if timeout is None else br._spawn_step(run_root, task, step, timeout=timeout)
    if step == 'apply' and rc == 0 and rec_p.is_file():
        rec = json.loads(rec_p.read_text(encoding='utf-8'))
        print('FOCUSED_REUSED_RECEIPT task=' + task + ' author_tree_oid=' + str(rec.get('author_tree_oid', '')), flush=True)
    return rc


idle_fn = (lambda _b: 'GIT_IDLE_OK') if rec_p.is_file() else br._git_idle_check
if 'auto_resume' in getattr(br, 'RUNNER_CAPABILITIES', ()):
    extra = sys.argv[2:]
    resumed = '--runner-resumed' in extra
    budget = float(extra[extra.index('--run-budget-sec') + 1]) if '--run-budget-sec' in extra else br.RUN_TOTAL_TIMEOUT_SECONDS

    def resume_spawn(run_root, task, rem, outer_timeout):
        res = br._run_streaming_bounded(
            [sys.executable, '.git/batch-sim-run.py', task, '--runner-resumed', '--run-budget-sec', f'{rem:.3f}'],
            run_root, outer_timeout,
        )
        if res.launch_error is not None:
            raise br.Halt('RUNNER_RESUME_LAUNCH_FAILED')
        if res.timed_out:
            raise br.StepTimeoutError('run', outer_timeout, res.kill_status)
        return int(res.returncode)

    sys.exit(br.run_all(str(root), sys.argv[1], spawn=spawn, idle=idle_fn,
                        runner_resumed=resumed, total_timeout=budget, resume_spawn=resume_spawn))
sys.exit(br.run_all(str(root), sys.argv[1], spawn=spawn, idle=idle_fn))
'''
GIT_TIMEOUT = 600
START_BRANCH = 'batch/sim-start'
SIM_IDENTITY = ('-c', 'user.name=HH.AI', '-c', 'user.email=sim@example.invalid')
LOCALES = {
    'utf8': {},
    'posix': {'LC_ALL': 'POSIX', 'LANG': 'POSIX', 'PYTHONCOERCECLOCALE': '0', 'PYTHONUTF8': '0'},
}
# Production negatives; the stop step and code depend on the batch's own step list (see production_negative).
PRODUCTION_NEGATIVES = ('adopt', 'author', 'runner')
PROMOTION_NEGATIVES = {
    'drift': ('verify', 'MAIN_DRIFT'),
    'dirty': ('verify', 'DIRTY_WORKTREE'),
    'runner': ('preflight', 'RUNNER_MODIFIED'),
    'prompt': ('verify', 'CONTROL_BINDING_DRIFT'),
    'inprogress': ('promote', 'STEP_IN_PROGRESS'),
}
CI_STUB = ('import json, runpy, sys\n'
           'if sys.argv[1:2] == ["ci-status"]:\n'
           '    def arg(key): return sys.argv[sys.argv.index(key)+1]\n'
           '    sha, branch, event = arg("--head-sha"), arg("--branch"), arg("--event")\n'
           '    jobs = {name: {"status": "completed", "conclusion": "success"} for name in ("verify", "gateway-windows")}\n'
           '    print(json.dumps({"attempts_used": 1, "branch": branch, "command": "ci-status",\n'
           '         "event": event, "head_sha": sha, "jobs": jobs, "repo": arg("--repo"),\n'
           '         "required_jobs": ["verify", "gateway-windows"], "run_attempt": 1,\n'
           '         "run_conclusion": "success", "run_id": 999001 if branch != "main" else 999002,\n'
           '         "run_status": "completed", "status": "PASS", "tool": "verification_primitives",\n'
           '         "version": 1, "workflow_name": arg("--workflow-name")}, sort_keys=True))\n'
           '    sys.exit(0)  # SIMULATION ONLY: synthetic run_id, no GitHub access\n'
           'runpy.run_path(".git/batch-sim-vp-real.py", run_name="__main__")\n')

AUTH_FILE = '.git/hhai-sensitive-push-auth.json'
GIT_PROFILES = ('isolated', 'windows')
# Git for Windows installer defaults at system scope on the USER machine (B-123a; see the TASKBOARD B-123 row).
WINDOWS_SYSTEM_CONFIG = b'[core]\n\tautocrlf = true\n\tsymlinks = false\n'
S1_UNLISTED = 'S1_UNLISTED'


def runner_codes(path=None):
    """Upper-case string constants of scripts/batch_runner.py (with or without a leading '_', which marks a suffix)
    plus its step names in upper case: the only vocabulary an S1 code may be built from."""
    tree = ast.parse(Path(path or batch_runner.__file__).read_bytes().decode('utf-8'))
    consts = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
              and re.match(r'^_?[A-Z][A-Z0-9_]{1,63}$', n.value)}
    steps = {n.value.upper() for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
             and re.fullmatch(r'[a-z][a-z0-9_]{1,15}', n.value) and n.value in batch_runner.PRODUCTION_STEPS
             + batch_runner.PROMOTION_STEPS}
    return frozenset(consts | steps)


KNOWN_CODES = runner_codes()


def known_s1(code, known=None):
    """A runner constant, or a constant followed by a constant (label + suffix, e.g. APPLY + _SCOPE_MISMATCH,
    MAIN_PUSH_FAILED_ + AUTH_FILE_PRESENT); anything else is reported only as S1_UNLISTED."""
    known = KNOWN_CODES if known is None else known
    if code in known:
        return code
    for head in known:
        rest = code[len(head):]
        if not head.startswith('_') and code.startswith(head) and rest and (rest in known or '_' + rest in known):
            return code
    return S1_UNLISTED
PYTEST_TOTALS = re.compile(r'^\d+ [a-z]+(, \d+ [a-z]+)* in [0-9.]+s( \([0-9:]+\))?$')


def prompt_uses_run(task, data):
    """True when the prompt's own command list (the text before its machine blocks) offers the single run command:
    the simulation then rehearses exactly that; an older, step-by-step prompt is rehearsed step by step."""
    head = data.split(b'<<<BEGIN BATCH_SPEC_JSON>>>', 1)[0].decode('utf-8', 'replace')
    return any(line.strip().endswith('scripts/batch_runner.py --task-id ' + task + ' run')
               for line in head.splitlines())


def expected_production_log(spec, via_run, *, base_auto_resume=False):
    """The exact lines of a passing production rehearsal before its PASS line (native_preview checks them)."""
    steps = list(production_steps(spec)) + ['push']
    lines = ['BATCH_SIM STEP ' + s + ' rc=0' for s in steps]
    if via_run and spec.get('bundle_output') is True:
        return lines + ['BATCH_SIM RUN NOT_TESTED', 'BATCH_SIM POST_PUSH_BUNDLE NOT_TESTED']
    if via_run:
        if spec.get('runner_update') is True and not base_auto_resume:
            cut = steps.index('apply') + 1
            lines = lines[:cut] + ['BATCH_SIM RUN rc=%d stop=RUNNER_UPDATED' % batch_runner.RUN_RUNNER_UPDATED_EXIT] + lines[cut:]
        lines.append('BATCH_SIM RUN rc=0 stop=END')
    if spec.get('bundle_output') is True:
        lines.append('BATCH_SIM POST_PUSH_BUNDLE NOT_TESTED')
    return lines


def production_steps(spec):
    """Runner's pre-push steps, excluding push and optional post-push bundle.

    A true batch may be rehearsed through its commit/CI stand-in without creating
    an artifact in the real Downloads directory. That post-push step is NOT TESTED.
    """
    steps = batch_runner.derive_steps(batch_runner.rehearsal_spec(spec))
    tail = ['push', 'bundle'] if spec.get('bundle_output') is True else ['push']
    expected_start = ['preflight', 'native_preview', 'setup'] if spec.get('native_preview') else ['preflight', 'setup']
    _require(steps[:len(expected_start)] == expected_start and 'apply' in steps
             and steps[-len(tail):] == tail and steps.count('push') == 1
             and steps.count('bundle') == (1 if spec.get('bundle_output') is True else 0),
             'STEP_LIST_UNEXPECTED')
    return tuple(steps[:-len(tail)])


def resume_steps(spec):
    """Steps of a stopped batch up to and including apply, as the runner derives them."""
    steps = production_steps(spec)
    return steps[:steps.index('apply') + 1]


def production_negative(spec, negative):
    """(stop step, expected S1 code) for a production fault; the first step after apply checks the injection."""
    if negative == 'adopt':
        return 'setup', 'ADOPT_HASH_MISMATCH'
    steps = production_steps(spec)
    after = steps[steps.index('apply') + 1]
    return after, ('CONTROL_BINDING_DRIFT' if negative == 'runner' else after.upper() + '_AUTHOR_DRIFT')


class SimError(Exception):
    """Fixed failure code; never carries file content."""


def _require(cond, code):
    if not cond:
        raise SimError(code)


def default_run(args, cwd, env, timeout, merge=True):
    """Run a command through bounded_process.run_bounded; return (exit code, output bytes). Never raises.

    The child gets its own process group, stdin is closed and output goes to temporary files, so a descendant
    holding an inherited handle cannot block the caller; on timeout the whole process tree is terminated.
    merge=True folds stderr into the output (step logs); merge=False drops stderr (exact blob bytes).
    A timeout returns 124 (125 if the tree kill was not confirmed), a launch failure 127.
    """
    r = bounded_process.run_bounded(list(args), cwd, timeout, env=env, merge_stderr=merge)
    if r.launch_error is not None:
        return 127, b''
    if r.timed_out:
        return (124 if r.kill_status == bounded_process.KILL_TREE_SIGNALLED else 125), b''
    return (r.returncode if r.returncode is not None else 125), r.stdout


def read_prompt(path):
    """Return (task_id, prompt bytes, spec, plan) using the runner's own parser."""
    name = Path(path).name
    _require(name.endswith('-prompt.txt'), 'PROMPT_NAME_INVALID')
    task = name[:-len('-prompt.txt')]
    _require(batch_runner.TASK_RE.match(task) is not None, 'PROMPT_NAME_INVALID')
    try:
        data = Path(path).read_bytes()
        lines = batch_runner.prompt_lines(data)
        spec = json.loads(batch_runner.extract_block(lines, 'BATCH_SPEC_JSON'))
        plan = json.loads(batch_runner.extract_block(lines, 'PLAN_JSON')) if spec.get('kind') == 'production' else None
    except (OSError, ValueError, batch_runner.Halt):
        raise SimError('PROMPT_UNREADABLE')
    _require(isinstance(spec, dict) and spec.get('task_id') == task, 'PROMPT_TASK_MISMATCH')
    return task, data, spec, plan


def check_workdir(workdir, source):
    """The work directory must be new or empty and must not overlap the source repository."""
    w = Path(workdir).resolve()
    s = Path(source).resolve()
    _require(w != s and s not in w.parents and w not in s.parents, 'WORKDIR_OVERLAPS_SOURCE')
    if w.exists():
        _require(w.is_dir() and not any(w.iterdir()), 'WORKDIR_NOT_EMPTY')
    else:
        w.mkdir(parents=True)
    return w


def isolated_env(root, extra=None, profile='isolated'):
    """Environment for every simulated command: no inherited GIT_* variable (GIT_DIR, GIT_WORK_TREE,
    GIT_CONFIG_*, ...), HOME and XDG_CONFIG_HOME in <root>/home (empty), the empty <root>/isolated-gitconfig as the
    only global configuration, and either no system configuration (isolated) or the simulation-owned Windows
    system file <root>/git-system-windows (windows). Host url rewrites, push URLs, hooksPath and templates never apply.
    """
    _require(profile in GIT_PROFILES, 'GIT_PROFILE_INVALID')
    root = Path(root)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
    env.update(extra or {})
    home = root / 'home'
    xdg = home / '.config'
    xdg.mkdir(parents=True, exist_ok=True)
    gitconfig = root / 'isolated-gitconfig'
    gitconfig.write_bytes(b'')
    env.update({'HOME': str(home), 'XDG_CONFIG_HOME': str(xdg), 'GIT_CONFIG_GLOBAL': str(gitconfig),
                'GIT_TERMINAL_PROMPT': '0'})
    if profile == 'windows':
        system = root / 'git-system-windows'
        system.write_bytes(WINDOWS_SYSTEM_CONFIG)
        env['GIT_CONFIG_SYSTEM'] = str(system)
    else:
        env['GIT_CONFIG_NOSYSTEM'] = '1'
    return env


def _effective(run, env, cwd, key):
    """(scope, value) of one key as Git resolves it for this environment, or None when unset."""
    rc, out = run(['git', 'config', '--show-scope', '--get', key], cwd, env, GIT_TIMEOUT, False)
    text = out.decode('utf-8', 'replace').strip()
    if rc == 1 or (rc == 0 and not text):
        return None
    parts = text.split('\t')
    _require(rc == 0 and len(parts) == 2, 'GIT_PROFILE_UNREADABLE')
    return parts[0], parts[1]


def _origin_key(origin):
    """Comparable form of a --show-origin value: the repository's own relative .git/config stays as is, any other
    file is resolved and case-normalised (Git for Windows prints forward slashes)."""
    if not origin.startswith('file:') or origin == 'file:.git/config':
        return origin
    return 'file:' + os.path.normcase(os.path.realpath(origin[len('file:'):]))


def _origins(run, env, cwd):
    rc, out = run(['git', 'config', '--show-origin', '--list'], cwd, env, GIT_TIMEOUT, False)
    _require(rc == 0, 'GIT_PROFILE_UNREADABLE')
    return {_origin_key(line.split('\t', 1)[0]) for line in out.decode('utf-8', 'replace').splitlines()
            if line.strip()}


def _same_path(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _check_repo_identity(run, env, repo):
    """The existing repository under test must be a top-level work tree whose git directory is its own .git."""
    for args, want in ((['rev-parse', '--show-toplevel'], repo), (['rev-parse', '--absolute-git-dir'],
                                                                   os.path.join(repo, '.git'))):
        rc, out = run(['git', *args], repo, env, GIT_TIMEOUT, False)
        _require(rc == 0 and _same_path(out.decode('utf-8', 'replace').strip(), want), 'GIT_PROFILE_REPO_IDENTITY')


def check_git_profile(run, env, root, profile, work=None, repo=None):
    """Positive and negative checks of the effective Git configuration for the three kinds of Git subprocess.

    work: the simulation's own work clone (production/promotion), which must also carry the local
          core.symlinks=false of a Windows clone; repo: an existing repository the tests run in (winemu --repo),
          checked read-only (identity, effective values, configuration origins) but never required to carry any
          particular local value. Neither: only the fresh probe. Every check runs before any step or test.
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    fresh = root / 'probe-fresh'
    rc, _ = run(['git', 'init', '-q', str(fresh)], str(root), env, GIT_TIMEOUT, False)
    _require(rc == 0, 'GIT_PROFILE_UNREADABLE')
    tool_env = dict(env, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
    no_global = {k: v for k, v in env.items() if k != 'GIT_CONFIG_GLOBAL'}
    windows = profile == 'windows'
    want_crlf = ('system', 'true') if windows else None
    if repo is not None:
        repo = str(Path(repo).resolve())
        _check_repo_identity(run, env, repo)
    places = ([('FRESH', str(fresh))] + ([('AMBIENT', work)] if work else [])
              + ([('REPO', repo)] if repo is not None else []))
    for kind, cwd in places:
        _require(_effective(run, env, cwd, 'core.autocrlf') == want_crlf, 'GIT_PROFILE_' + kind + '_MISMATCH')
        symlinks = _effective(run, env, cwd, 'core.symlinks')
        if windows:
            _require(symlinks is not None and symlinks[1] == 'false', 'GIT_PROFILE_' + kind + '_MISMATCH')
        else:
            _require(symlinks is None or symlinks[0] == 'local', 'GIT_PROFILE_' + kind + '_MISMATCH')
        # The isolated kind must never see the system file, whatever the profile (NOSYSTEM keeps precedence).
        _require(_effective(run, tool_env, cwd, 'core.autocrlf') is None, 'GIT_PROFILE_ISOLATED_MISMATCH')
        tool_symlinks = _effective(run, tool_env, cwd, 'core.symlinks')
        _require(tool_symlinks is None or tool_symlinks[0] == 'local', 'GIT_PROFILE_ISOLATED_MISMATCH')
        allowed = {'file:.git/config', _origin_key('file:' + env['GIT_CONFIG_GLOBAL'])}
        if windows:
            allowed.add(_origin_key('file:' + env['GIT_CONFIG_SYSTEM']))
        for e in (env, no_global):
            _require(_origins(run, e, cwd) <= allowed, 'GIT_PROFILE_HOST_LEAK')
    if work and windows:
        _require(_effective(run, env, work, 'core.symlinks') == ('local', 'false'), 'GIT_PROFILE_AMBIENT_MISMATCH')
        _require(_effective(run, tool_env, work, 'core.symlinks') == ('local', 'false'),
                 'GIT_PROFILE_ISOLATED_MISMATCH')


def _link_or_reparse(st):
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, 'st_file_attributes', 0)
                                          & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _source_paths(root):
    def unreadable(err):
        raise err
    if not root.is_dir():
        return
    for parent, dirs, files in os.walk(root, onerror=unreadable):
        for name in sorted(dirs + files):
            path = Path(parent) / name
            if name in dirs and _link_or_reparse(os.lstat(path)):
                dirs.remove(name)
            yield path
        dirs.sort()


SOURCE_CHANGED_LIMIT = 20


def _snapshot_parts(snapshot):
    """Flatten a source snapshot (metadata, or metadata plus exact bytes) into (refs, entries)."""
    refs, entries = snapshot
    if isinstance(refs, tuple):
        inner_refs, inner_entries = _snapshot_parts(refs)
        return inner_refs, inner_entries + tuple(entries)
    return refs, tuple(entries)


def source_changed_lines(before, after):
    """Fixed-vocabulary lines naming what differs between two source snapshots: paths only, never contents."""
    refs_before, entries_before = _snapshot_parts(before)
    refs_after, entries_after = _snapshot_parts(after)
    paths = sorted({entry[0] for entry in set(entries_before) ^ set(entries_after)})
    lines = ['BATCH_SIM SOURCE_REFS_CHANGED'] if refs_before != refs_after else []
    lines += ['BATCH_SIM SOURCE_CHANGED ' + path.encode('unicode_escape').decode('ascii')
              for path in paths[:SOURCE_CHANGED_LIMIT]]
    if len(paths) > SOURCE_CHANGED_LIMIT:
        lines.append('BATCH_SIM SOURCE_CHANGED_MORE ' + str(len(paths) - SOURCE_CHANGED_LIMIT))
    fields = _metadata_by_path(entries_before), _metadata_by_path(entries_after)
    both = sorted(path for path in fields[0].keys() & fields[1].keys() if fields[0][path] != fields[1][path])
    for path in both[:SOURCE_CHANGED_LIMIT]:
        lines.append('BATCH_SIM SOURCE_CHANGED_FIELDS ' + _field_changes(fields[0][path], fields[1][path]) + ' '
                     + path.encode('unicode_escape').decode('ascii'))
    return lines


_METADATA_FIELDS = ('mode', 'size', 'mtime_ns', 'ctime_ns')


def _metadata_by_path(entries):
    """Metadata entries of a snapshot by path: (path, 'DIR') or (path, mode, size, mtime_ns, ctime_ns)."""
    return {entry[0]: entry for entry in entries if len(entry) == 5 or (len(entry) == 2 and entry[1] == 'DIR')}


def _field_changes(before, after):
    """Names and numbers only: the differing lstat fields, or the type when a directory became a non-directory."""
    if len(before) == 5 and len(after) == 5:
        return ' '.join(name + '=' + str(old) + '->' + str(new)
                        for name, old, new in zip(_METADATA_FIELDS, before[1:], after[1:]) if old != new)
    return 'type=' + ('DIR' if len(before) == 2 else 'ENTRY') + '->' + ('DIR' if len(after) == 2 else 'ENTRY')


class Sim:
    def __init__(self, source, workdir, locale='utf8', run=default_run, out=print, git_profile='isolated',
                 verify_source_bytes=False, quick_gate4=False, winemu_receipt=None):
        _require(locale in LOCALES, 'LOCALE_INVALID')
        _require(git_profile in GIT_PROFILES, 'GIT_PROFILE_INVALID')
        self.source = str(Path(source).resolve())
        self.workdir = check_workdir(workdir, source)
        self.bare = str(self.workdir / 'origin.git')
        self.work = str(self.workdir / 'work')
        self.downloads = self.workdir / 'downloads'
        self.git_profile = git_profile
        self.verify_source_bytes = verify_source_bytes
        # Native preview quick mode: PRECOMMIT gate 4 only collects (see gate_runner.quick_gate4_active); production only.
        self.quick_gate4 = quick_gate4
        self.winemu_receipt = winemu_receipt
        self._verified_winemu_receipt = None
        # Git and home isolation; see isolated_env and the module documentation (Isolation, Git profiles).
        self.env = isolated_env(self.workdir, LOCALES[locale], git_profile)
        self.env[batch_runner.SIM_ROOT_ENV] = str(self.workdir)
        self.env['PYTHONDONTWRITEBYTECODE'] = '1'
        self.env.pop('HHAI_SIM_UV_CACHE_DIR', None)  # only explicit --uv-cache-dir is authoritative
        self.gitconfig = self.workdir / 'isolated-gitconfig'
        self.stubbed = False
        self.runner_python = sys.executable
        self.run_cmd = run
        self.out = out

    # -- primitives ---------------------------------------------------------------------------------
    def sh(self, args, cwd=None, timeout=GIT_TIMEOUT, merge=True):
        return self.run_cmd(args, cwd or self.work, self.env, timeout, merge)

    def git(self, *args, cwd=None, code='GIT_FAILED'):
        rc, out = self.sh(['git', *SIM_IDENTITY, *args], cwd=cwd, merge=False)
        _require(rc == 0, code)
        return out.decode('utf-8', 'replace').strip()

    def py(self, *args, timeout=GIT_TIMEOUT):
        return self.sh([self.runner_python, *args], timeout=timeout)

    # -- set-up -------------------------------------------------------------------------------------
    def source_refs(self):
        if self.verify_source_bytes:
            try:
                return self.source_bytes()
            except OSError:
                raise SimError('SOURCE_UNREADABLE') from None
        return self.source_metadata()

    def source_bytes(self):
        """Supplement lstat with exact Git/index/tracked bytes; ignored paths are inspected by metadata only."""
        source = Path(self.source)
        gitdir = source / '.git'
        for args, expected in ((('--show-toplevel',), source), (('--absolute-git-dir',), gitdir),
                               (('--path-format=absolute', '--git-common-dir'), gitdir)):
            found = self.git('--no-optional-locks', '-C', source, 'rev-parse', *args, cwd=str(self.workdir),
                             code='SOURCE_UNREADABLE')
            _require(_same_path(found, expected), 'SOURCE_UNREADABLE')
        _require(gitdir.is_dir() and not _link_or_reparse(os.lstat(gitdir)), 'SOURCE_UNREADABLE')
        metadata = self.source_metadata()
        rc, raw = self.sh(['git', '--no-optional-locks', '-c', 'core.fsmonitor=false', '-C', self.source, 'ls-files', '-z'],
                          cwd=str(self.workdir), merge=False)
        _require(rc == 0, 'SOURCE_UNREADABLE')
        tracked = {source / name for name in os.fsdecode(raw).split('\0') if name}
        exact = tracked | {gitdir / name for name in ('HEAD', 'index', 'FETCH_HEAD', 'packed-refs')}
        exact.update(_source_paths(gitdir / 'refs'))
        entries = []
        for path in sorted(exact):
            _require(all(not _link_or_reparse(os.lstat(parent)) for parent in path.parents
                         if parent != source and source in parent.parents and parent.exists()), 'SOURCE_UNREADABLE')
            try:
                st = os.lstat(path)
            except FileNotFoundError:
                entries.append((path.relative_to(source).as_posix(), 'ABSENT'))
                continue
            if _link_or_reparse(st):
                _require(path in tracked, 'SOURCE_UNREADABLE')
                value = 'LINK:' + os.readlink(path)
            elif stat.S_ISREG(st.st_mode):
                digest = hashlib.sha256()
                with path.open('rb') as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                        digest.update(chunk)
                value = digest.hexdigest()
            else:
                continue
            entries.append((path.relative_to(source).as_posix(), value))
        return metadata, tuple(entries)

    def source_metadata(self):
        """Snapshot of the source: every ref with its object, plus the metadata of every path under the source
        directory (.git included) from Python lstat calls, except that a plain directory is only (path, 'DIR');
        no git command runs in the source's working tree."""
        refs = self.git('--no-optional-locks', '-C', self.source, 'for-each-ref',
                        '--format=%(refname) %(objectname) %(symref)', cwd=str(self.workdir),
                        code='SOURCE_UNREADABLE')
        entries = []
        try:
            for path in _source_paths(Path(self.source)):
                st = os.lstat(path)
                relative = path.relative_to(self.source).as_posix()
                if stat.S_ISDIR(st.st_mode) and not _link_or_reparse(st):
                    # A plain directory is its path and type only: its mode, size and times can read differently
                    # between two snapshots on Windows with nothing changed (native_preview S1 of 2026-11-15).
                    entries.append((relative, 'DIR'))
                else:
                    entries.append((relative, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
        except OSError:
            raise SimError('SOURCE_UNREADABLE') from None
        return refs, tuple(entries)

    def check_locations(self):
        """The work clone, its git directory and both origin URLs must be exactly the simulation's own paths."""
        def same(a, b):
            return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
        _require(same(self.git('rev-parse', '--show-toplevel'), self.work), 'ISOLATION_WORKTREE')
        _require(same(self.git('rev-parse', '--absolute-git-dir'), os.path.join(self.work, '.git')), 'ISOLATION_GIT_DIR')
        _require(same(self.git('-C', self.bare, 'rev-parse', '--absolute-git-dir', cwd=str(self.workdir)), self.bare),
                 'ISOLATION_ORIGIN')
        for flag in ((), ('--push',)):
            _require(same(self.git('remote', 'get-url', *flag, 'origin'), self.bare), 'ISOLATION_REMOTE_URL')

    def make_origin(self, main_oid, extra_refs=()):
        self.source_before = self.source_refs()
        self.git('clone', '-q', '--bare', '--no-local', '--template=', self.source, self.bare, cwd=str(self.workdir),
                 code='ORIGIN_CLONE_FAILED')
        heads = self.git('-C', self.bare, 'for-each-ref', '--format=%(refname)', 'refs/heads', cwd=str(self.workdir))
        for ref in heads.split():
            self.git('-C', self.bare, 'update-ref', '-d', ref, cwd=str(self.workdir))
        if self.verify_source_bytes:
            kind = self.git('-C', self.bare, 'cat-file', '-t', main_oid, cwd=str(self.workdir),
                            code='BASE_NOT_IN_SOURCE')
            _require(kind == 'commit', 'BASE_NOT_IN_SOURCE')
        self.git('-C', self.bare, 'update-ref', 'refs/heads/main', main_oid, cwd=str(self.workdir),
                 code='SIM_BASE_REF_WRITE_FAILED')
        for ref, oid in extra_refs:
            self.git('-C', self.bare, 'update-ref', ref, oid, cwd=str(self.workdir), code='CANDIDATE_NOT_IN_SOURCE')
        self.git('-C', self.bare, 'symbolic-ref', 'HEAD', 'refs/heads/main', cwd=str(self.workdir))
        self.git('clone', '-q', '--template=', self.bare, self.work, cwd=str(self.workdir), code='WORK_CLONE_FAILED')
        self.git('config', 'user.name', 'HH.AI')
        self.git('config', 'user.email', 'sim@example.invalid')
        self.git('config', 'commit.gpgsign', 'false')
        if self.git_profile == 'windows':
            self.git('config', 'core.symlinks', 'false')      # what a Windows clone writes without symlink support
        self.check_locations()
        check_git_profile(self.run_cmd, self.env, self.workdir, self.git_profile, self.work)
        if (Path(self.work) / 'uv.lock').is_file():
            self.prepare_uv_simulation()

    def prepare_uv_simulation(self):
        """Set up ONLY the disposable simulator clone; never prepare a user's repo.

        Use a local reviewed package cache, no network or Python downloads. If uv
        cannot satisfy the exact lock, the simulation is not a PASS. Preserve
        the simulator's source snapshot and git isolation.
        """
        uv = shutil.which('uv')
        _require(uv is not None, 'UV_SIM_UNAVAILABLE')
        env = {k: v for k, v in self.env.items() if not k.startswith('UV_')
               and k not in ('VIRTUAL_ENV', 'PYTHONHOME')}
        env['UV_OFFLINE'] = '1'
        env['UV_PYTHON_DOWNLOADS'] = 'never'
        env['UV_NO_PROGRESS'] = '1'
        # N-1: copy, never hardlink, from the approved cache into the disposable venv, so the cache's package files
        # keep their link count; uv's own cache metadata is the only thing it may write there.
        env['UV_LINK_MODE'] = 'copy'
        cache = self.env.get('HHAI_SIM_UV_CACHE_DIR')
        if cache:
            env['UV_CACHE_DIR'] = cache
        # B5: `--no-config` also stops uv from reading .python-version, so pass the reviewed pin explicitly;
        # otherwise uv picks the first PATH interpreter that satisfies requires-python (e.g. 3.15 on a 3.14 pin).
        try:
            pinned = (Path(self.work) / '.python-version').read_text(encoding='utf-8').strip()
        except (OSError, UnicodeDecodeError):
            pinned = ''
        _require(re.fullmatch(r'\d+\.\d+', pinned) is not None, 'UV_SIM_PYTHON_PIN_INVALID')
        command = [uv, '--no-config', 'sync', '--locked', '--offline', '--no-python-downloads', '--python', pinned]
        rc, _ = self.run_cmd(command, self.work, env, STEP_TIMEOUT, True)
        _require(rc == 0, 'UV_SIM_SYNC_FAILED')
        bin_dir = Path(self.work) / '.venv' / ('Scripts' if os.name == 'nt' else 'bin')
        python = bin_dir / ('python.exe' if os.name == 'nt' else 'python')
        _require(python.is_file(), 'UV_SIM_PYTHON_MISSING')
        self.runner_python = str(python)
        self.env['PATH'] = str(bin_dir) + os.pathsep + self.env.get('PATH', '')
        self.env.pop('VIRTUAL_ENV', None)
        self.env['HHAI_SIM_UV_CACHE_DIR'] = env.get('UV_CACHE_DIR', '')

    def check_source_unchanged(self):
        after = self.source_refs()
        if after != self.source_before:
            if after != getattr(self, 'source_reported', None):
                for line in source_changed_lines(self.source_before, after):
                    self.out(line)
                self.source_reported = after
            raise SimError('SOURCE_MODIFIED')

    def install_hooks(self):
        rc, _ = self.py('scripts/install_git_hooks.py', '--install')
        _require(rc == 0, 'HOOK_INSTALL_FAILED')

    def intake(self, task, data):
        self.downloads.mkdir(exist_ok=True)
        src = self.downloads / (task + '-prompt.txt')
        src.write_bytes(data)
        try:
            spec = json.loads(batch_runner.extract_block(batch_runner.prompt_lines(data), 'BATCH_SPEC_JSON'))
        except (batch_runner.Halt, ValueError, TypeError):
            raise SimError('INTAKE_SPEC_INVALID') from None
        _require(isinstance(spec, dict), 'INTAKE_SPEC_INVALID')
        use_brief = (spec.get('kind') == 'production' and spec.get('prompt_brief') is True)
        args = ['scripts/prompt_intake.py', '--task-id', task, '--source', str(src),
                '--sha256', hashlib.sha256(data).hexdigest()]
        if use_brief:
            args.append('--brief')
        rc, _ = self.py(*args)
        _require(rc == 0, 'INTAKE_FAILED')
        brief_path = Path(self.work) / '.git' / (task + '-brief.txt')
        if use_brief:
            try:
                expected_brief = batch_runner.derive_prompt_brief(data, task)
            except batch_runner.Halt:
                raise SimError('BRIEF_SIM_MISMATCH') from None
            _require(brief_path.is_file() and brief_path.read_bytes() == expected_brief, 'BRIEF_SIM_MISMATCH')
        elif spec.get('kind') == 'production' and spec.get('prompt_brief') is False:
            _require(not os.path.lexists(brief_path), 'BRIEF_SIM_UNEXPECTED')

    @contextlib.contextmanager
    def ci_stand_in(self):
        """SIMULATION ONLY: answer the GitHub CI query with success inside the work clone; delegate the rest.

        The stand-in exists only inside this block; on every exit (success, S1 stop, exception) the real file and
        the index flag are restored, and the restoration itself is verified (CI_STAND_IN_NOT_RESTORED otherwise).
        """
        vp = Path(self.work) / 'scripts' / 'verification_primitives.py'
        real = vp.read_bytes()
        try:
            self.stubbed = True
            self.git('update-index', '--skip-worktree', 'scripts/verification_primitives.py')
            (Path(self.work) / '.git' / 'batch-sim-vp-real.py').write_bytes(real)
            vp.write_bytes(CI_STUB.encode('utf-8'))
            yield
        finally:
            restored = True
            for args in (('update-index', '--no-skip-worktree', 'scripts/verification_primitives.py'),
                         ('checkout', '-q', '--', 'scripts/verification_primitives.py')):
                rc, _ = self.sh(['git', *SIM_IDENTITY, *args], merge=False)
                restored = restored and rc == 0
            rc, flags = self.sh(['git', 'ls-files', '-v', '--', 'scripts/verification_primitives.py'], merge=False)
            restored = restored and rc == 0 and flags.startswith(b'H ') and vp.read_bytes() == real
            self.stubbed = False
            if not restored:
                raise SimError('CI_STAND_IN_NOT_RESTORED')

    def step(self, task, name):
        """Run one runner step; print its exit code and S1 line (fixed vocabulary); return (rc, S1 code or None)."""
        rc, out = self.py('scripts/batch_runner.py', '--task-id', task, name, timeout=STEP_TIMEOUT)
        self.out('BATCH_SIM STEP ' + name + ' rc=' + str(rc))
        s1 = None
        for line in out.decode('utf-8', 'replace').splitlines():
            if line.startswith('S1 '):
                s1 = known_s1((line.split(' | ')[0].split()[1:] or [''])[0])
                self.out('BATCH_SIM S1 ' + s1)
                break
        return rc, s1

    def run_command(self, task, handshake):
        """Start `run` as the Executor does and return (exit code, output). With handshake the CI stand-in is
        entered when the run pauses before push and left when the run ends, on every exit."""
        git_dir = Path(self.work) / '.git'
        if handshake:
            for name in ('batch-sim-before-push', 'batch-sim-ci-ready'):
                (git_dir / name).unlink(missing_ok=True)
            (git_dir / 'batch-sim-run.py').write_bytes(RUN_WRAPPER.encode('utf-8'))
            args = ('.git/batch-sim-run.py', task)
        else:
            args = ('scripts/batch_runner.py', '--task-id', task, 'run')
        result = {}

        def target():
            try:
                result['r'] = self.py(*args, timeout=RUN_TIMEOUT)
            except BaseException as exc:  # noqa: BLE001 - re-raised in the calling thread
                result['e'] = exc
        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        stack = contextlib.ExitStack()
        try:
            if handshake:
                while thread.is_alive() and not (git_dir / 'batch-sim-before-push').exists():
                    time.sleep(0.01)
                if (git_dir / 'batch-sim-before-push').exists():
                    stack.enter_context(self.ci_stand_in())
                    (git_dir / 'batch-sim-ci-ready').write_bytes(b'x')
        finally:
            thread.join()
            stack.close()
        if 'e' in result:
            raise result['e']
        return result['r']

    def report_run(self, task, rc, out):
        """Print what one `run` did in the stepwise vocabulary; return (stop, step, S1 code)."""
        lines = out.decode('utf-8', 'replace').splitlines()
        reused = next((ln for ln in lines if ln.startswith('FOCUSED_REUSED_RECEIPT ')), None)
        for line in lines:
            if line.startswith('RUN_STEP_DONE step='):
                step_name = line.split('=', 1)[1].strip()
                self.out('BATCH_SIM STEP ' + step_name + ' rc=0')
                if step_name == 'apply' and reused is not None:
                    self.out('BATCH_SIM ' + reused)
        stop, step = 'NONE', None
        if any(line.startswith('RUN_END STATE=COMPLETE') for line in lines):
            stop = 'END'
        for line in lines:
            m = re.match(r'RUN_STOPPED (?:STEP=([a-z_]+) )?(?:RC=\d+|CODE=([A-Z_]+))', line)
            if m and stop == 'NONE':
                stop, step = m.group(2) or 'STEP_FAILED', m.group(1)
        s1 = None
        for line in lines:
            if line.startswith('S1 '):
                s1 = known_s1((line.split(' | ')[0].split()[1:] or [''])[0])
                self.out('BATCH_SIM S1 ' + s1)
                break
        self.out('BATCH_SIM RUN rc=' + str(rc) + ' stop=' + stop)
        return stop, step, s1

    def _base_supports_auto_resume(self, base):
        """Inspect Base runner blob for RUNNER_CAPABILITIES auto_resume; unreadable defaults to False."""
        rc, blob = self.sh(['git', '--no-optional-locks', 'cat-file', 'blob', base + ':' + batch_runner.RUNNER_REL], merge=False)
        if rc != 0:
            return False
        return batch_runner.runner_declares_auto_resume(blob)

    def run_through(self, task, spec, handshake, *, base_auto_resume=False):
        """Run the single command until it ends; legacy Base runners stop once at RUNNER_UPDATED and are re-run."""
        allow_retry = spec.get('runner_update') is True and not base_auto_resume
        for attempt in (1, 2):
            rc, out = self.run_command(task, handshake)
            stop, step, s1 = self.report_run(task, rc, out)
            if rc == 0 and stop == 'END' and s1 is None:
                return
            if not (allow_retry and attempt == 1 and stop == 'RUNNER_UPDATED'
                    and rc == batch_runner.RUN_RUNNER_UPDATED_EXIT):
                raise SimError('STEP_FAILED_' + (step or 'RUN').upper() + ('_' + s1 if s1 else ''))
        raise SimError('STEP_FAILED_RUN')

    def _verify_and_stage_winemu_receipt(self, spec, data):
        """Q2 Option A: strictly verify winemu CANDIDATE receipt before omitting focused via w2_focused=False."""
        if not self.winemu_receipt:
            return None
        _require(not self.quick_gate4, 'WINEMU_RECEIPT_CONFLICT_QUICK_GATE4')
        _require(spec.get('focused') is not None, 'WINEMU_RECEIPT_NO_FOCUSED')
        _require(spec.get('w2_focused') is False, 'WINEMU_RECEIPT_REQUIRES_W2_FOCUSED')
        import affected_tests
        base = spec['base_oid']
        author_paths = affected_tests.normalize_author_paths(list(spec['authors']))
        with tempfile.TemporaryDirectory(prefix='batch-sim-tree-') as td:
            wt = Path(td)
            for rel, content in batch_runner.build_authors(self.source, spec, batch_runner.prompt_lines(data)).items():
                dst = wt / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(content.encode('utf-8'))
            expected_tree_oid = affected_tests.compute_author_tree_oid(self.source, base, author_paths, worktree_root=wt)
        try:
            doc = affected_tests.verify_winemu_receipt(
                self.winemu_receipt, expected_base_oid=base, expected_author_tree_oid=expected_tree_oid,
                expected_author_paths=author_paths, expected_pytest_args=spec['focused']['pytest_args'],
            )
        except affected_tests.AffectedSelectError as exc:
            raise SimError('WINEMU_RECEIPT_INVALID_' + exc.code) from None
        (Path(self.work) / '.git' / 'batch-sim-winemu-receipt.json').write_bytes(Path(self.winemu_receipt).read_bytes())
        return doc

    def run_steps(self, task, steps):
        for name in steps:
            if name == 'focused' and self._verified_winemu_receipt is not None:
                self.env.pop(batch_runner.SIM_ROOT_ENV, None)
                self.out('BATCH_SIM FOCUSED_REUSED_RECEIPT task=' + task + ' author_tree_oid=' + str(self._verified_winemu_receipt.get('author_tree_oid', '')))
                continue
            rc, s1 = self.step(task, name)
            if rc != 0 or s1 is not None:
                raise SimError('STEP_FAILED_' + name.upper() + ('_' + s1 if s1 else ''))

    def expect_stop(self, task, steps, stop_step, code):
        for name in steps:
            rc, s1 = self.step(task, name)
            if name == stop_step:
                _require(rc != 0 and s1 == code, 'NEGATIVE_NOT_STOPPED_' + code)
                return
            _require(rc == 0 and s1 is None, 'NEGATIVE_STOPPED_EARLY_' + name.upper())
        raise SimError('NEGATIVE_STEP_NOT_REACHED')

    # -- production ---------------------------------------------------------------------------------
    def production(self, prompt, resume_prompt=None, negative=None, adopt_source=False):
        task, data, spec, plan = read_prompt(prompt)
        _require(spec.get('kind') == 'production', 'PROMPT_KIND_MISMATCH')
        _require(negative in (None,) + PRODUCTION_NEGATIVES, 'NEGATIVE_INVALID')
        steps = production_steps(spec)
        adopt = spec['start']['mode'] == 'adopt'
        _require(adopt == (resume_prompt is not None or adopt_source)
                 and not (adopt_source and resume_prompt is not None), 'RESUME_MISMATCH')
        _require(not adopt_source or self.verify_source_bytes, 'ADOPT_SOURCE_NEEDS_SNAPSHOT')
        _require(negative != 'adopt' or adopt, 'NEGATIVE_NEEDS_ADOPT')
        base = spec['base_oid']
        self.make_origin(base)
        self.git('switch', '-q', '-c', START_BRANCH)
        self.install_hooks()
        if self.quick_gate4:
            self.write_quick_marker(task, data)
        if adopt_source:
            self.adopt_source(spec)
        elif adopt:
            r_task, r_data, r_spec, _ = read_prompt(resume_prompt)
            _require(r_spec.get('kind') == 'production' and r_spec['base_oid'] == base, 'RESUME_PROMPT_INVALID')
            _require(r_spec['branch'] == spec['start']['start_branch'], 'RESUME_BRANCH_MISMATCH')
            _require(not r_spec.get('runner_update'), 'RESUME_RUNNER_UPDATE_UNSUPPORTED')
            self.intake(r_task, r_data)
            self.run_steps(r_task, resume_steps(r_spec))
        if negative == 'adopt':
            path = sorted(spec['start']['adopt_hashes'])[0]
            with open(Path(self.work) / path, 'ab') as fh:
                fh.write(b'\n')
        self.intake(task, data)
        if negative == 'adopt':
            self.expect_stop(task, steps, *production_negative(spec, 'adopt'))
            return self.no_commit(base)
        if negative in ('runner', 'author'):
            self.run_steps(task, resume_steps(spec))
            if negative == 'runner':
                target = batch_runner.RUNNER_REL
            else:
                others = sorted(p for p in spec['authors'] if p != batch_runner.RUNNER_REL)
                _require(others, 'NEGATIVE_AUTHOR_UNAVAILABLE')
                target = others[0]
            with open(Path(self.work) / target, 'ab') as fh:
                fh.write(b'\n# injected by batch_sim\n')
            stop_step, code = production_negative(spec, negative)
            self.expect_stop(task, (stop_step,), stop_step, code)
            return self.no_commit(base)
        self._verified_winemu_receipt = self._verify_and_stage_winemu_receipt(spec, data)
        if prompt_uses_run(task, data) and spec.get('bundle_output') is not True:
            self.run_through(task, spec, True, base_auto_resume=self._base_supports_auto_resume(base))
        else:
            self.run_steps(task, steps)
            with self.ci_stand_in():
                self.run_steps(task, ('push',))
            if prompt_uses_run(task, data):
                # The run command would also write the bundle into the real Downloads directory: not rehearsed.
                self.out('BATCH_SIM RUN NOT_TESTED')
        self.verify_gate4_mode(task)
        if spec.get('bundle_output') is True:
            # Simulates only the pre-push/post-commit pipeline and local CI stand-in.
            # Never run the real bundle helper against host Downloads during rehearsal.
            self.out('BATCH_SIM POST_PUSH_BUNDLE NOT_TESTED')
        self.verify_production(spec, plan)
        self.check_source_unchanged()

    def write_quick_marker(self, task, data):
        """The prompt-bound statement that this simulation area may run PRECOMMIT gate 4 as collect-only."""
        marker = {'mode': gate_runner.PREVIEW_QUICK_MODE, 'prompt_sha256': hashlib.sha256(data).hexdigest(),
                  'task_id': task}
        (self.workdir / gate_runner.PREVIEW_QUICK_MARKER).write_bytes(
            (json.dumps(marker, sort_keys=True) + '\n').encode('utf-8'))

    def verify_gate4_mode(self, task):
        """The PASS line names the gate 4 mode, so the PRECOMMIT log must show that mode and no other: quick mode needs
        the marker and only collect-only gate 4 runs; a full simulation must never have run gate 4 collect-only."""
        lines = gate_runner.read_log_lines(str(Path(self.work) / '.git' / (task + '-local-gates.txt')))
        full = [gate_runner.PY, 'scripts/verify_all.py']
        heads = [line for line in lines if line.startswith('=== PRECOMMIT RUN ') and ' GATE ' in line]
        ran_full = any(line.endswith(': ' + gate_runner.display(full) + ' ===') for line in heads)
        ran_quick = any(line.endswith(': ' + gate_runner.display(full + [gate_runner.QUICK_GATE4_ARG]) + ' ===')
                        for line in heads)
        if self.quick_gate4:
            marker = self.workdir / gate_runner.PREVIEW_QUICK_MARKER
            _require(marker.is_file() and not marker.is_symlink(), 'QUICK_GATE4_MARKER_MISSING')
            _require(ran_quick and not ran_full, 'QUICK_GATE4_NOT_APPLIED')
        else:
            _require(not ran_quick, 'QUICK_GATE4_UNREQUESTED')

    def adopt_source(self, spec):
        """Copy only this prompt's hash-bound adopt inputs, never another task's artifacts."""
        branch = spec['start']['start_branch']
        if branch != START_BRANCH:
            self.git('switch', '-q', '-c', branch)
        for path, expected in sorted(spec['start']['adopt_hashes'].items()):
            try:
                source = Path(batch_runner.author_target(self.source, path))
                content = source.read_bytes()
                _require(hashlib.sha256(content.replace(b'\r\n', b'\n')).hexdigest() == expected,
                         'ADOPT_SOURCE_HASH_MISMATCH')
                target = Path(batch_runner.author_target(self.work, path))
                target.write_bytes(content)
            except (batch_runner.Halt, OSError):
                raise SimError('ADOPT_SOURCE_UNREADABLE') from None

    def no_commit(self, base):
        _require(self.git('rev-parse', 'HEAD') == base, 'NEGATIVE_COMMITTED')
        self.check_source_unchanged()

    def verify_production(self, spec, plan):
        base = spec['base_oid']
        head = self.git('rev-parse', 'HEAD')
        _require(self.git('rev-parse', 'HEAD^') == base, 'RESULT_PARENT_MISMATCH')
        changed = sorted(self.git('diff', '--name-only', base, 'HEAD').split())
        _require(changed == sorted(plan['allowed_paths']), 'RESULT_SCOPE_MISMATCH')
        for path, entry in sorted(spec['authors'].items()):
            rc, blob = self.sh(['git', 'cat-file', 'blob', 'HEAD:' + path], merge=False)
            _require(rc == 0, 'RESULT_AUTHOR_MISSING')
            _require(hashlib.sha256(blob).hexdigest() == entry['sha256'], 'RESULT_AUTHOR_HASH_MISMATCH')
        remote = self.git('ls-remote', 'origin', 'refs/heads/' + spec['branch']).split()
        _require(remote[:1] == [head], 'RESULT_REMOTE_MISMATCH')
        rc, _ = self.py('scripts/check_consistency.py')
        _require(rc == 0, 'RESULT_CONSISTENCY_FAILED')
        rc, _ = self.py('scripts/execution_record.py', 'verify')
        _require(rc == 0, 'RESULT_EXECUTION_RECORD_FAILED')
        _require(self.git('status', '--porcelain') == '', 'RESULT_WORKTREE_DIRTY')

    # -- promotion ----------------------------------------------------------------------------------
    def promotion(self, prompt, negative=None):
        task, data, spec, _ = read_prompt(prompt)
        _require(spec.get('kind') == 'promotion', 'PROMPT_KIND_MISMATCH')
        _require(negative in (None,) + tuple(PROMOTION_NEGATIVES), 'NEGATIVE_INVALID')
        base, cand, branch = spec['base_oid'], spec['candidate_oid'], spec['candidate_branch']
        self.make_origin(base, [('refs/heads/' + branch, cand)])
        self.git('switch', '-q', branch, code='CANDIDATE_BRANCH_MISSING')
        self.install_hooks()
        self.intake(task, data)
        expected_main = base
        if negative == 'drift':
            expected_main = self.git('rev-parse', base + '^', code='BASE_HAS_NO_PARENT')
            self.git('-C', self.bare, 'update-ref', 'refs/heads/main', expected_main, cwd=str(self.workdir))
        elif negative == 'dirty':
            (Path(self.work) / 'batch-sim-stray.txt').write_bytes(b'x\n')
        elif negative == 'runner':
            with open(Path(self.work) / batch_runner.RUNNER_REL, 'ab') as fh:
                fh.write(b'\n# injected by batch_sim\n')
        with self.ci_stand_in():
            if negative == 'prompt':
                self.run_steps(task, ('preflight',))
                with open(Path(self.work) / '.git' / (task + '-prompt.txt'), 'ab') as fh:
                    fh.write(b'\ninjected\n')
                self.expect_stop(task, ('verify',), *PROMOTION_NEGATIVES['prompt'])
            elif negative == 'inprogress':
                # verify still running: its record exists without a completion marker, so promote must be
                # refused as STEP_IN_PROGRESS and must leave control exactly as it was.
                self.run_steps(task, ('preflight',))
                control = Path(self.work) / '.git' / (task + '-control.json')
                before = control.read_bytes() if control.is_file() else None
                with open(Path(self.work) / '.git' / (task + '-step-verify.out'), 'x', encoding='utf-8',
                          newline='') as fh:
                    fh.write('BATCH_SIM running\n')
                self.expect_stop(task, ('promote',), *PROMOTION_NEGATIVES['inprogress'])
                _require((control.read_bytes() if control.is_file() else None) == before, 'NEGATIVE_CONTROL_CHANGED')
            elif negative:
                self.expect_stop(task, PROMOTION_STEPS, *PROMOTION_NEGATIVES[negative])
            elif prompt_uses_run(task, data):
                self.run_through(task, spec, False)
            else:
                self.run_steps(task, PROMOTION_STEPS)
        main = self.git('-C', self.bare, 'rev-parse', 'refs/heads/main', cwd=str(self.workdir))
        if negative:
            _require(main == expected_main, 'NEGATIVE_MAIN_CHANGED')
        else:
            _require(main == cand, 'RESULT_MAIN_MISMATCH')
            _require(not os.path.lexists(Path(self.work) / AUTH_FILE), 'RESULT_AUTH_NOT_CONSUMED')
        self.check_source_unchanged()



def winemu_collect(repo, pytest_args, junit_path, *, git_profile='windows', timeout=STEP_TIMEOUT,
                   run=default_run, probe_run=default_run):
    """Internal structured Windows emulation result for auditor comparisons.

    Uses the SAME HOME/Git-profile preparation as winemu, without relaxing the
    public winemu CLI's rc==0 contract. XML lives outside the test repository.
    """
    xml = Path(junit_path).resolve()
    _require(xml.parent.is_dir() and not xml.exists(), 'WINEMU_JUNIT_TARGET_INVALID')
    _require(not any(a == '--junitxml' or a.startswith('--junitxml=') or a == '--xml' for a in pytest_args),
             'WINEMU_JUNIT_DUPLICATE')
    _require(isinstance(timeout, int) and 1 <= timeout <= STEP_TIMEOUT, 'WINEMU_TIMEOUT_INVALID')
    with tempfile.TemporaryDirectory(prefix='batch-sim-winemu-') as root:
        env = isolated_env(root, None, git_profile)
        check_git_profile(probe_run, env, root, git_profile, repo=repo)
        scripts = str(Path(repo).resolve() / 'scripts')
        env['PYTHONPATH'] = scripts + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
        rc, out = run([sys.executable, '-m', 'pytest', '-p', 'sim_windows_emulation', '-p', 'no:cacheprovider',
                       *pytest_args, '--junitxml=' + str(xml)], repo, env, timeout, True)
    return rc, out


def winemu(repo, pytest_args, run=default_run, git_profile='windows', probe_run=default_run):
    """pytest with the Windows emulation plugin, in a temporary isolated HOME/XDG_CONFIG_HOME and Git profile;
    the profile is checked with probe_run (real git) before the tests run."""
    with tempfile.TemporaryDirectory(prefix='batch-sim-winemu-') as root:
        env = isolated_env(root, None, git_profile)
        check_git_profile(probe_run, env, root, git_profile, repo=repo)
        scripts = str(Path(repo).resolve() / 'scripts')
        env['PYTHONPATH'] = scripts + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
        rc, out = run([sys.executable, '-m', 'pytest', '-p', 'sim_windows_emulation', '-p', 'no:cacheprovider',
                       *pytest_args], repo, env, STEP_TIMEOUT, True)
    text = out.decode('utf-8', 'replace')
    tail = [l.strip('= ') for l in text.splitlines() if l.strip()][-1:]
    summary = tail[0] if tail and PYTEST_TOTALS.match(tail[0]) else '(summary withheld)'
    print('BATCH_SIM WINEMU ' + summary)
    _require(rc == 0, 'WINEMU_TESTS_FAILED')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Auditor-side isolated batch simulation (B-115).')
    sub = parser.add_subparsers(dest='cmd', required=True)
    for name, negatives in (('production', PRODUCTION_NEGATIVES), ('promotion', tuple(PROMOTION_NEGATIVES))):
        p = sub.add_parser(name)
        p.add_argument('--source', required=True)
        p.add_argument('--prompt', required=True)
        p.add_argument('--workdir', required=True)
        p.add_argument('--locale', default='utf8', choices=sorted(LOCALES))
        p.add_argument('--negative', choices=sorted(negatives))
        p.add_argument('--git-profile', default='isolated', choices=GIT_PROFILES)
        p.add_argument('--verify-source-bytes', action='store_true')
        p.add_argument('--uv-cache-dir', help='Explicit approved offline uv cache for disposable simulation only')
        if name == 'production':
            p.add_argument('--resume-prompt')
            p.add_argument('--adopt-source', action='store_true')
            p.add_argument('--quick-gate4', action='store_true',
                           help='native preview only: PRECOMMIT gate 4 collects the tests instead of running them')
            p.add_argument('--winemu-receipt',
                           help='Q2 Option A: verified winemu-candidate-receipt.json to reuse focused result')
    w = sub.add_parser('winemu')
    w.add_argument('--repo', required=True)
    w.add_argument('--git-profile', default='windows', choices=GIT_PROFILES)
    w.add_argument('pytest_args', nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        if args.cmd == 'winemu':
            winemu(args.repo, [a for a in args.pytest_args if a != '--'], git_profile=args.git_profile)
            mode = 'winemu git_profile=' + args.git_profile
        else:
            sim = Sim(args.source, args.workdir, args.locale, git_profile=args.git_profile,
                      verify_source_bytes=args.verify_source_bytes,
                      quick_gate4=args.cmd == 'production' and args.quick_gate4,
                      winemu_receipt=getattr(args, 'winemu_receipt', None))
            if args.uv_cache_dir:
                _require(Path(args.uv_cache_dir).is_dir(), 'UV_SIM_CACHE_UNAVAILABLE')
                sim.env['HHAI_SIM_UV_CACHE_DIR'] = str(Path(args.uv_cache_dir).resolve())
            try:
                if args.cmd == 'production':
                    sim.production(args.prompt, args.resume_prompt, args.negative, args.adopt_source)
                else:
                    sim.promotion(args.prompt, args.negative)
            finally:
                if args.verify_source_bytes and hasattr(sim, 'source_before'):
                    sim.check_source_unchanged()
            mode = (args.cmd + (' negative=' + args.negative if args.negative else '') + ' locale=' + args.locale
                    + (' git_profile=windows' if args.git_profile == 'windows' else '')
                    + (' quick_gate4=collect_only' if sim.quick_gate4 else ''))
        print('BATCH_SIM PASS ' + mode)
    except SimError as e:
        print('BATCH_SIM FAIL ' + str(e))
        return 1
    except (KeyError, TypeError, AttributeError, IndexError):
        print('BATCH_SIM FAIL PROMPT_SHAPE_INVALID')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

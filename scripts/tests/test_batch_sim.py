# -*- coding: utf-8 -*-
"""
scripts/tests/test_batch_sim.py

Controls for scripts/batch_sim.py and scripts/sim_windows_emulation.py (B-115 slice 2): isolation of the work
directory, step order, fail-closed result checks, negatives that must stop at the documented step, the CI
stand-in confined to push inside the work clone, fixed output, and the Windows behaviour emulation.
All fixtures are written as bytes (exact LF), never through text-mode writes.
"""

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.abspath(os.path.join(TESTS_DIR, ".."))
for _p in (TESTS_DIR, SCRIPTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import batch_runner as br  # noqa: E402
import batch_sim as bs  # noqa: E402
from test_child_pytest_helper import assert_child_returncode, run_child_pytest  # noqa: E402

BASE = "a" * 40
HEAD = "b" * 40
CAND = "c" * 40
TASK = "SIM-UNIT-R1-261010"
AUTHORED = {"docs/A.md": b"alpha\n", "scripts/tool.py": b"print(1)\n"}


def _w(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))


def _block(name, body):
    return "<<<BEGIN " + name + ">>>\n" + body + "\n<<<END " + name + ">>>\n"


FULL_STEPS = ["preflight", "setup", "e24", "apply", "focused", "generate", "precommit", "stage", "commit", "postcommit"]
LEAN_STEPS = [s for s in FULL_STEPS if s not in ("e24", "focused")]


RUN_LINE = "python scripts/batch_runner.py --task-id %s run\n"


def _prompt(tmp_path, task=TASK, kind="production", start=None, name=None, e24=True, focused=True, authored=None,
            runner_update=False, via_run=False, bundle=False):
    if kind == "production":
        authored = AUTHORED if authored is None else authored
        spec = {"schema_version": 1, "task_id": task, "kind": "production", "base_oid": BASE,
                "branch": "batch/sim-unit-261010", "start": start or {"mode": "clean"}, "e24": e24,
                "focused": {"pytest_args": ["-q"], "limit_sec": 60} if focused else None,
                "authors": {p: {"source": {"kind": "base"}, "sha256": hashlib.sha256(b).hexdigest()}
                            for p, b in authored.items()}, "ops": []}
        if runner_update:
            spec["runner_update"] = True
        if bundle:
            spec["bundle_output"] = True
        plan = {"task_id": task, "base_oid": BASE, "allowed_paths": sorted(list(authored) + list(br.GENERATED))}
        head = "head\n" + (RUN_LINE % task if via_run else "")
        text = head + _block("BATCH_SPEC_JSON", json.dumps(spec)) + _block("PLAN_JSON", json.dumps(plan))
    else:
        spec = {"schema_version": 1, "task_id": task, "kind": "promotion", "base_oid": BASE,
                "candidate_oid": CAND, "candidate_branch": "batch/sim-unit-261010"}
        text = "head\n" + (RUN_LINE % task if via_run else "") + _block("BATCH_SPEC_JSON", json.dumps(spec))
    path = tmp_path / "prompts" / ((name or task) + "-prompt.txt")
    _w(path, text)
    return str(path)


class Fake:
    """Scripted stand-in for every command the simulator runs; records calls and checks the CI stand-in."""

    def __init__(self, tmp_path, steps=None, **over):
        self.tmp = tmp_path
        self.steps = steps or {}
        self.calls = []
        self.stub_seen = {}
        self.state = dict(head=HEAD, parent=BASE, changed=sorted(list(AUTHORED) + list(br.GENERATED)),
                          blobs=dict(AUTHORED), remote=HEAD, cc=0, er=0, status="", main=None, auth=False,
                          main_after_step=None,
                          source_refs=["refs/heads/main " + BASE], wrong_location=None, skip_flag_stuck=False)
        self.source_reads = 0
        self.state.update(over)
        self.run_plan = []          # per `run` invocation: (steps to perform, how it ends: 'END' or a stop code)
        self.run_invocations = 0

    def __call__(self, args, cwd, env, timeout, merge=True):
        args = list(args)
        self.calls.append((args, cwd, dict(env)))
        if args[0] == "git":
            n = len(bs.SIM_IDENTITY)
            a = args[1 + n:] if tuple(args[1:1 + n]) == bs.SIM_IDENTITY else args[1:]
            return self.git(a, cwd)
        script = args[1]
        if script == ".git/batch-sim-run.py" or (script == "scripts/batch_runner.py" and args[4] == "run"):
            return self.run_all(args, cwd, env, timeout)
        if script == "scripts/batch_runner.py":
            task, step = args[3], args[4]
            vp = Path(cwd) / "scripts" / "verification_primitives.py"
            self.stub_seen[step] = vp.read_bytes() == bs.CI_STUB.encode("utf-8")
            rc, text = self.steps.get((task, step), (0, "STEP_PASS " + step))
            if step == "promote" and rc == 0:
                self.state["main"] = CAND
                if self.state["auth"]:
                    _w(Path(cwd) / bs.AUTH_FILE, b"{}")
            if self.state["main_after_step"] and self.state["main_after_step"][0] == step:
                self.state["main"] = self.state["main_after_step"][1]
            return rc, text.encode("utf-8")
        if script == "scripts/check_consistency.py":
            return self.state["cc"], b""
        if script == "scripts/execution_record.py":
            return self.state["er"], b""
        return 0, b""

    def run_all(self, args, cwd, env, timeout):
        """Stands in for one `run`: the planned steps through the ordinary step stand-in; through the wrapper it
        pauses before push until the simulation has put the CI stand-in in place, as the real wrapper does."""
        wrapper = args[1] == ".git/batch-sim-run.py"
        task = args[2] if wrapper else args[3]
        entry = self.run_plan[self.run_invocations]
        steps, stop = entry[0], entry[1]
        stop_rc = entry[2] if len(entry) > 2 else br.RUN_RUNNER_UPDATED_EXIT  # optional: a stop with another exit code
        self.run_invocations += 1
        out = ["RUN_START task=" + task]
        for step in steps:
            if wrapper and step == "push":
                _w(Path(cwd) / ".git" / "batch-sim-before-push", b"x")
                for _ in range(500):
                    if (Path(cwd) / ".git" / "batch-sim-ci-ready").exists():
                        break
                    time.sleep(0.01)
                else:
                    return 125, b""
            rc, text = self(["python", "scripts/batch_runner.py", "--task-id", task, step], cwd, env, timeout)
            out.append(text.decode("utf-8"))
            if rc != 0:
                return rc, "\n".join(out + ["RUN_STOPPED STEP=" + step + " RC=" + str(rc)]).encode("utf-8")
            out.append("RUN_STEP_DONE step=" + step)
        if stop == "END":
            return 0, "\n".join(out + ["RUN_END STATE=COMPLETE TIMING_RC=0"]).encode("utf-8")
        return stop_rc, "\n".join(out + ["RUN_STOPPED CODE=" + stop + " NEXT=none"]).encode("utf-8")

    def git(self, a, cwd):
        s = self.state
        wd = Path(cwd).parent if Path(cwd).name == "work" else Path(cwd)
        if a[0] == "--no-optional-locks":
            a = a[1:]
        if a[0] == "-C" and a[2] == "for-each-ref" and Path(a[1]).name == "src":
            refs = s["source_refs"]
            self.source_reads += 1
            text = refs[min(self.source_reads, len(refs)) - 1] if isinstance(refs, list) else refs
            return 0, text.encode()
        if a[:2] == ["rev-parse", "--show-toplevel"]:
            return 0, (str(wd / ("elsewhere" if s["wrong_location"] == "top" else "work")) + "\n").encode()
        if a[:2] == ["rev-parse", "--absolute-git-dir"]:
            return 0, (str(wd / "work" / (".git2" if s["wrong_location"] == "gitdir" else ".git")) + "\n").encode()
        if a[0] == "-C" and a[2:4] == ["rev-parse", "--absolute-git-dir"]:
            return 0, (a[1] + ("x" if s["wrong_location"] == "origin" else "") + "\n").encode()
        if a[:2] == ["remote", "get-url"]:
            push = "--push" in a
            bad = s["wrong_location"] == ("push" if push else "fetch")
            return 0, (str(wd / ("other.git" if bad else "origin.git")) + "\n").encode()
        if a[:2] == ["ls-files", "-v"]:
            return 0, (b"S " if s["skip_flag_stuck"] else b"H ") + a[-1].encode() + b"\n"
        if a[0] == "clone":
            target = Path(a[-1])
            target.mkdir(parents=True)
            if target.name == "work":
                _w(target / "scripts" / "verification_primitives.py", b"REAL\n")
                _w(target / "scripts" / "batch_runner.py", b"# runner\n")
                for p, b in AUTHORED.items():
                    _w(target / p, b)
                (target / ".git").mkdir()
            return 0, b""
        if a[0] == "-C" and "for-each-ref" in a:
            return 0, b"refs/heads/main\nrefs/heads/other\n"
        if a[0] == "-C" and a[2] == "rev-parse" and a[3] == "refs/heads/main":
            return 0, (s["main"] + "\n").encode()
        if a[0] == "-C" and a[2:4] == ["update-ref", "refs/heads/main"]:
            s["main"] = a[4]
            return 0, b""
        if a[:2] == ["rev-parse", "HEAD"]:
            return 0, (s["head"] + "\n").encode()
        if a[:2] == ["rev-parse", "HEAD^"]:
            return 0, (s["parent"] + "\n").encode()
        if a[0] == "rev-parse" and a[1].endswith("^"):
            return 0, ("d" * 40 + "\n").encode()
        if a[:2] == ["diff", "--name-only"]:
            return 0, "\n".join(s["changed"]).encode()
        if a[0] == "ls-remote":
            return 0, (s["remote"] + "\trefs/heads/x\n").encode()
        if a[:2] == ["status", "--porcelain"]:
            return 0, s["status"].encode()
        if a[:2] == ["cat-file", "blob"]:
            path = a[2].split(":", 1)[1]
            return (0, s["blobs"][path]) if path in s["blobs"] else (128, b"")
        if a[0] == "checkout":
            _w(Path(cwd) / "scripts" / "verification_primitives.py", b"REAL\n")
        return 0, b""

    def runner_steps(self):
        return [c[0][4] for c in self.calls if len(c[0]) > 4 and c[0][1] == "scripts/batch_runner.py"]


def _sim(tmp_path, fake, locale="utf8"):
    src = tmp_path / "src"
    src.mkdir(parents=True, exist_ok=True)
    lines = []
    return bs.Sim(str(src), str(tmp_path / "wd"), locale, run=fake, out=lines.append), lines


def _code(fn, *args, **kw):
    with pytest.raises(bs.SimError) as exc:
        fn(*args, **kw)
    return str(exc.value)


# --- isolation ---------------------------------------------------------------------------------

def test_workdir_must_be_new_or_empty_and_outside_the_source(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    assert _code(bs.check_workdir, str(src), str(src)) == "WORKDIR_OVERLAPS_SOURCE"
    assert _code(bs.check_workdir, str(src / "inner"), str(src)) == "WORKDIR_OVERLAPS_SOURCE"
    assert _code(bs.check_workdir, str(tmp_path), str(src)) == "WORKDIR_OVERLAPS_SOURCE"
    busy = tmp_path / "busy"
    _w(busy / "x", b"x")
    assert _code(bs.check_workdir, str(busy), str(src)) == "WORKDIR_NOT_EMPTY"
    assert bs.check_workdir(str(tmp_path / "new"), str(src)).is_dir()


def test_origin_keeps_only_main_at_base_and_never_touches_the_source(tmp_path):
    fake = Fake(tmp_path)
    sim, _ = _sim(tmp_path, fake)
    sim.production(_prompt(tmp_path))
    git_calls = [c[0] for c in fake.calls if c[0][0] == "git"]
    assert any("update-ref" in c and "-d" in c and "refs/heads/other" in c for c in git_calls)
    assert any(c[-2:] == ["refs/heads/main", BASE] for c in git_calls)
    src = str((tmp_path / "src").resolve())
    assert all(cwd != src for _, cwd, _ in fake.calls), "no command runs inside the source repository"


# --- production --------------------------------------------------------------------------------

def test_production_runs_steps_in_order_and_ci_stand_in_only_for_push(tmp_path):
    fake = Fake(tmp_path)
    sim, lines = _sim(tmp_path, fake)
    sim.production(_prompt(tmp_path))
    assert fake.runner_steps() == FULL_STEPS + ["push"]
    assert fake.stub_seen["push"] is True
    assert not any(v for k, v in fake.stub_seen.items() if k != "push")
    vp = tmp_path / "wd" / "work" / "scripts" / "verification_primitives.py"
    assert vp.read_bytes() == b"REAL\n", "the stand-in is removed after push"
    assert lines == ["BATCH_SIM STEP " + s + " rc=0" for s in FULL_STEPS + ["push"]]


def test_posix_locale_proxy_reaches_every_command(tmp_path):
    fake = Fake(tmp_path)
    sim, _ = _sim(tmp_path, fake, locale="posix")
    sim.production(_prompt(tmp_path))
    assert all(env.get("LC_ALL") == "POSIX" and env.get("PYTHONUTF8") == "0" for _, _, env in fake.calls)


def test_step_failure_stops_with_fixed_code_and_reports_only_the_s1_code(tmp_path):
    fake = Fake(tmp_path, steps={(TASK, "focused"): (1, "noise secret-looking text\nS1 FOCUSED_NONZERO | step focused\n")})
    sim, lines = _sim(tmp_path, fake)
    assert _code(sim.production, _prompt(tmp_path)) == "STEP_FAILED_FOCUSED_FOCUSED_NONZERO"
    assert fake.runner_steps()[-1] == "focused"
    assert lines[-1] == "BATCH_SIM S1 FOCUSED_NONZERO"
    assert not any("secret" in l for l in lines)


@pytest.mark.parametrize("over,code", [
    ({"parent": "e" * 40}, "RESULT_PARENT_MISMATCH"),
    ({"changed": ["docs/A.md"]}, "RESULT_SCOPE_MISMATCH"),
    ({"blobs": {"docs/A.md": b"alpha\r\n", "scripts/tool.py": b"print(1)\n"}}, "RESULT_AUTHOR_HASH_MISMATCH"),
    ({"blobs": {"docs/A.md": b"alpha\n"}}, "RESULT_AUTHOR_MISSING"),
    ({"remote": "f" * 40}, "RESULT_REMOTE_MISMATCH"),
    ({"cc": 1}, "RESULT_CONSISTENCY_FAILED"),
    ({"er": 2}, "RESULT_EXECUTION_RECORD_FAILED"),
    ({"status": " M docs/A.md"}, "RESULT_WORKTREE_DIRTY"),
])
def test_result_checks_fail_closed(tmp_path, over, code):
    sim, _ = _sim(tmp_path, Fake(tmp_path, **over))
    assert _code(sim.production, _prompt(tmp_path)) == code


def test_resume_rebuilds_the_stop_state_before_the_adopt_start(tmp_path):
    adopt = {"mode": "adopt", "start_branch": "batch/stopped-261010", "adopt_hashes": {"docs/A.md": "0" * 64}}
    prompt = _prompt(tmp_path, start=adopt)
    stopped = _prompt(tmp_path, task="STOPPED-261010")
    data = json.loads(br.extract_block(br.prompt_lines(Path(stopped).read_bytes()), "BATCH_SPEC_JSON"))
    data["branch"] = "batch/stopped-261010"
    _w(stopped, "head\n" + _block("BATCH_SPEC_JSON", json.dumps(data)) + _block("PLAN_JSON", "{}"))
    fake = Fake(tmp_path)
    sim, _ = _sim(tmp_path, fake)
    sim.production(prompt, resume_prompt=stopped)
    tasks = [c[0][3] for c in fake.calls if c[0][1] == "scripts/batch_runner.py"]
    assert tasks[:4] == ["STOPPED-261010"] * 4 and fake.runner_steps()[:4] == FULL_STEPS[:4]
    assert tasks[4:] == [TASK] * (len(FULL_STEPS) + 1)


def test_resume_must_match_the_adopt_start(tmp_path):
    sim, _ = _sim(tmp_path, Fake(tmp_path))
    assert _code(sim.production, _prompt(tmp_path), resume_prompt=_prompt(tmp_path, task="X-261010")) == "RESUME_MISMATCH"
    adopt = {"mode": "adopt", "start_branch": "batch/elsewhere-261010", "adopt_hashes": {"docs/A.md": "0" * 64}}
    sim2, _ = _sim(tmp_path / "two", Fake(tmp_path / "two"))
    assert _code(sim2.production, _prompt(tmp_path, start=adopt)) == "RESUME_MISMATCH"


# --- negatives ---------------------------------------------------------------------------------

def test_production_negative_passes_only_on_the_documented_stop(tmp_path):
    ok = Fake(tmp_path, steps={(TASK, "focused"): (1, "S1 CONTROL_BINDING_DRIFT | step focused")}, head=BASE)
    sim, _ = _sim(tmp_path, ok)
    sim.production(_prompt(tmp_path), negative="runner")
    runner = tmp_path / "wd" / "work" / "scripts" / "batch_runner.py"
    assert runner.read_bytes().endswith(b"# injected by batch_sim\n")
    assert fake_steps(ok) == FULL_STEPS[:4] + ["focused"]


def fake_steps(fake):
    return fake.runner_steps()


@pytest.mark.parametrize("steps,over,code", [
    ({}, {"head": BASE}, "NEGATIVE_NOT_STOPPED_FOCUSED_AUTHOR_DRIFT"),                       # fault not caught
    ({(TASK, "focused"): (1, "S1 OTHER | step focused")}, {"head": BASE}, "NEGATIVE_NOT_STOPPED_FOCUSED_AUTHOR_DRIFT"),
    ({(TASK, "focused"): (1, "S1 FOCUSED_AUTHOR_DRIFT | step focused")}, {}, "NEGATIVE_COMMITTED"),
])
def test_production_negative_fails_closed(tmp_path, steps, over, code):
    sim, _ = _sim(tmp_path, Fake(tmp_path, steps=steps, **over))
    assert _code(sim.production, _prompt(tmp_path), negative="author") == code


def test_negative_stopping_too_early_is_a_failure(tmp_path):
    adopt = {"mode": "adopt", "start_branch": "batch/sim-unit-261010", "adopt_hashes": {"docs/A.md": "0" * 64}}
    stopped = _prompt(tmp_path, task="STOPPED-261010")
    fake = Fake(tmp_path, steps={(TASK, "preflight"): (1, "S1 X | step preflight")}, head=BASE)
    sim, _ = _sim(tmp_path, fake)
    assert _code(sim.production, _prompt(tmp_path, start=adopt), resume_prompt=stopped,
                 negative="adopt") == "NEGATIVE_STOPPED_EARLY_PREFLIGHT"


# --- promotion ---------------------------------------------------------------------------------

def test_promotion_positive_requires_main_at_candidate_and_consumed_authorization(tmp_path):
    fake = Fake(tmp_path)
    sim, _ = _sim(tmp_path, fake)
    sim.promotion(_prompt(tmp_path, kind="promotion"))
    assert fake.runner_steps() == list(bs.PROMOTION_STEPS)
    assert all(fake.stub_seen.values()), "the CI stand-in covers every promotion step"
    vp = tmp_path / "wd" / "work" / "scripts" / "verification_primitives.py"
    assert vp.read_bytes() == b"REAL\n", "and is removed afterwards"
    sim2, _ = _sim(tmp_path / "b", Fake(tmp_path / "b", main_after_step=("postmain", BASE)))
    assert _code(sim2.promotion, _prompt(tmp_path, kind="promotion")) == "RESULT_MAIN_MISMATCH"
    sim3, _ = _sim(tmp_path / "c", Fake(tmp_path / "c", auth=True))
    assert _code(sim3.promotion, _prompt(tmp_path, kind="promotion")) == "RESULT_AUTH_NOT_CONSUMED"


@pytest.mark.parametrize("negative", sorted(bs.PROMOTION_NEGATIVES))
def test_promotion_negatives_require_main_exactly_unchanged(tmp_path, negative):
    step, code = bs.PROMOTION_NEGATIVES[negative]
    stop = {(TASK, step): (1, "S1 " + code + " | step " + step)}
    fake = Fake(tmp_path, steps=stop)
    sim, _ = _sim(tmp_path, fake)
    sim.promotion(_prompt(tmp_path, kind="promotion"), negative=negative)
    assert fake.runner_steps()[-1] == step
    assert fake.state["main"] == ("d" * 40 if negative == "drift" else BASE)
    vp = tmp_path / "wd" / "work" / "scripts" / "verification_primitives.py"
    assert vp.read_bytes() == b"REAL\n", "the CI stand-in is removed after a negative too"
    for other in (CAND, "e" * 40):                   # promoted, or moved to an unrelated third SHA
        moved = Fake(tmp_path / other[:1], steps=stop, main_after_step=(step, other))
        sim2, _ = _sim(tmp_path / other[:1], moved)
        assert _code(sim2.promotion, _prompt(tmp_path, kind="promotion"), negative=negative) == "NEGATIVE_MAIN_CHANGED"


def test_inprogress_negative_runs_only_preflight_and_leaves_a_partial_verify_record(tmp_path):
    stop = {(TASK, "promote"): (1, "S1 STEP_IN_PROGRESS | step promote")}
    fake = Fake(tmp_path, steps=stop)
    sim, _ = _sim(tmp_path, fake)
    sim.promotion(_prompt(tmp_path, kind="promotion"), negative="inprogress")
    assert fake.runner_steps() == ["preflight", "promote"]
    record = tmp_path / "wd" / "work" / ".git" / (TASK + "-step-verify.out")
    assert record.read_bytes() == b"BATCH_SIM running\n"


def test_inprogress_negative_fails_when_control_is_changed_by_the_refusal(tmp_path):
    class Writer(Fake):
        def __call__(self, args, cwd, env, timeout, merge=True):
            rc, out = super().__call__(args, cwd, env, timeout, merge)
            if len(args) > 4 and args[1] == "scripts/batch_runner.py" and args[4] == "promote":
                _w(Path(cwd) / ".git" / (TASK + "-control.json"), b"{}")
            return rc, out
    stop = {(TASK, "promote"): (1, "S1 STEP_IN_PROGRESS | step promote")}
    sim, _ = _sim(tmp_path, Writer(tmp_path, steps=stop))
    assert _code(sim.promotion, _prompt(tmp_path, kind="promotion"), negative="inprogress") == "NEGATIVE_CONTROL_CHANGED"


def test_prompt_kind_and_name_are_checked(tmp_path):
    sim, _ = _sim(tmp_path, Fake(tmp_path))
    assert _code(sim.promotion, _prompt(tmp_path)) == "PROMPT_KIND_MISMATCH"
    bad = tmp_path / "x.txt"
    _w(bad, "x")
    assert _code(bs.read_prompt, str(bad)) == "PROMPT_NAME_INVALID"
    assert _code(bs.read_prompt, _prompt(tmp_path, name="OTHER-261010")) == "PROMPT_TASK_MISMATCH"


# --- command execution and CLI -------------------------------------------------------------------

@pytest.mark.parametrize('kill_status, expected', [('TREE_SIGNALLED', 124), ('TREE_KILL_FAILED', 125)])
def test_default_run_maps_a_timeout_to_124_only_when_the_tree_kill_is_confirmed(monkeypatch, tmp_path, kill_status, expected):
    # Deterministic mapping; the real Windows process-tree timeout is test_default_run_timeout_terminates_descendants
    # (10 s, the same allowance as the G3 F R3 guard). A 0.5 s real timeout races the venv launcher on Windows.
    import bounded_process as bp
    fake = bp.BoundedResult(None, True, None, b"", b"", kill_status)
    monkeypatch.setattr(bs.bounded_process, "run_bounded", lambda *a, **k: fake)
    assert bs.default_run(["x"], str(tmp_path), {}, 10) == (expected, b"")


def test_default_run_never_raises_and_reports_launch_failure(tmp_path):
    rc, _ = bs.default_run([str(tmp_path / "missing-exe")], str(tmp_path), dict(os.environ), 10)
    assert rc == 127
    rc, out = bs.default_run([sys.executable, "-c", "import sys; sys.stderr.write('e'); print('o')"],
                             str(tmp_path), dict(os.environ), 30, False)
    assert rc == 0 and out.strip() == b"o", "merge=False keeps exact stdout bytes"


def test_cli_prints_only_fixed_result_lines(tmp_path, capsys):
    src = tmp_path / "src"
    src.mkdir()
    assert bs.main(["production", "--source", str(src), "--prompt", str(tmp_path / "x.txt"),
                    "--workdir", str(src / "w")]) == 1
    assert capsys.readouterr().out.strip() == "BATCH_SIM FAIL WORKDIR_OVERLAPS_SOURCE"


def test_winemu_prints_only_a_totals_line(tmp_path, capsys):
    _git_real(str(tmp_path), "init", "-q")                 # B-123a: --repo must be a real top-level repository

    def fake(args, cwd, env, timeout, merge):
        assert "sim_windows_emulation" in args and env["PYTHONPATH"].split(os.pathsep)[0].endswith("scripts")
        return 1, b"FAILED t.py::x - AssertionError: private text\n== 1 failed, 2 passed in 0.10s ==\n"
    with pytest.raises(bs.SimError):
        bs.winemu(str(tmp_path), ["t.py"], run=fake)
    assert capsys.readouterr().out.strip() == "BATCH_SIM WINEMU 1 failed, 2 passed in 0.10s"
    bs.winemu(str(tmp_path), ["t.py"], run=lambda *a: (0, b"FAILED secret 1 passed in 2s\n"))
    assert capsys.readouterr().out.strip() == "BATCH_SIM WINEMU (summary withheld)"


# --- Windows behaviour emulation -------------------------------------------------------------------

def test_windows_emulation_translates_newlines_and_denies_symlinks(tmp_path):
    probe = tmp_path / "test_probe.py"
    _w(probe, (
        "import pathlib, pytest\n"
        "def test_probe(tmp_path):\n"
        "    p = tmp_path / 'a.txt'\n"
        "    p.write" "_text('x\\ny\\n', encoding='utf-8')\n"
        "    assert p.read_bytes() == b'x\\r\\ny\\r\\n'\n"
        "    with open(tmp_path / 'b.txt', " "'w', encoding='utf-8') as fh:\n"
        "        fh.write('z\\n')\n"
        "    assert (tmp_path / 'b.txt').read_bytes() == b'z\\r\\n'\n"
        "    q = tmp_path / 'q.txt'\n"
        "    for nl, want in ((None, b'1\\r\\n'), ('', b'1\\n'), ('\\n', b'1\\n'), ('\\r\\n', b'1\\r\\n')):\n"
        "        q.write" "_text('1\\n', encoding='utf-8', newline=nl)\n"
        "        assert q.read_bytes() == want, nl\n"
        "        with open(q, " "'w', encoding='utf-8', newline=nl) as fh:\n"
        "            fh.write('1\\n')\n"
        "        assert q.read_bytes() == want, nl\n"
        "    (tmp_path / 'c.bin').write_bytes(b'k\\n')\n"
        "    assert (tmp_path / 'c.bin').read_bytes() == b'k\\n'\n"
        "    with pytest.raises(OSError) as exc:\n"
        "        (tmp_path / 'l').symlink_to(p)\n"
        "    assert exc.value.winerror == 1314\n"
    ))
    env = dict(os.environ)
    env["PYTHONPATH"] = SCRIPTS_DIR
    r = run_child_pytest(
        probe,
        tmp_path,
        env=env,
        extra=("-q", "-p", "sim_windows_emulation"),
        timeout=300,
        python_executable=sys.executable,
    )
    assert_child_returncode(r, 0, context="windows_emulation_probe")


def test_fixtures_never_rely_on_default_newline_translation():
    src = Path(__file__).read_bytes().decode("utf-8")
    assert ".write" + "_text(" not in src
    assert not re.search(r"open\([^)]*,\s*[\"'](w|a|x)t?[\"']", src)


# --- second-opinion fixes (B115-SIM-S2 round 1) ------------------------------------------------------

def _git_real(cwd, *args):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
    r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd, env=env,
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-300:]
    return r.stdout.decode().strip()


def test_real_git_isolation_survives_hostile_environment_and_global_config(tmp_path, monkeypatch):
    # Counterexample from the second opinion: GIT_DIR pointing at the source, and a global push URL / URL rewrite
    # that would send pushes elsewhere. The source must keep every branch and origin must be the simulation's own.
    src = tmp_path / "src"
    src.mkdir()
    _git_real(str(src), "init", "-q", "-b", "main")
    _w(src / "f.txt", b"x\n")
    _git_real(str(src), "add", "f.txt")
    _git_real(str(src), "commit", "-q", "-m", "base")
    _git_real(str(src), "branch", "extra")
    base = _git_real(str(src), "rev-parse", "HEAD")
    before = _git_real(str(src), "for-each-ref", "--format=%(refname) %(objectname)")
    hostile = tmp_path / "hostile-global"
    _w(hostile, "[remote \"origin\"]\n\tpushurl = " + str(tmp_path / "elsewhere.git").replace("\\", "/") + "\n"
       "[url \"" + str(tmp_path / "elsewhere2.git").replace("\\", "/") + "\"]\n\tinsteadOf = " + str(tmp_path).replace("\\", "/") + "\n")
    monkeypatch.setenv("GIT_DIR", str(src / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(src))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(hostile))
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lambda line: None)
    sim.make_origin(base)                          # includes check_locations
    sim.check_source_unchanged()
    monkeypatch.delenv("GIT_DIR")
    monkeypatch.delenv("GIT_WORK_TREE")
    monkeypatch.delenv("GIT_CONFIG_GLOBAL")
    assert _git_real(str(src), "for-each-ref", "--format=%(refname) %(objectname)") == before
    assert not (tmp_path / "elsewhere.git").exists() and not (tmp_path / "elsewhere2.git").exists()
    assert all(not k.upper().startswith("GIT_") or k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_TERMINAL_PROMPT")
               for k in sim.env)


@pytest.mark.parametrize("where,code", [("top", "ISOLATION_WORKTREE"), ("gitdir", "ISOLATION_GIT_DIR"),
                                        ("origin", "ISOLATION_ORIGIN"), ("fetch", "ISOLATION_REMOTE_URL"),
                                        ("push", "ISOLATION_REMOTE_URL")])
def test_isolation_checks_fail_closed(tmp_path, where, code):
    sim, _ = _sim(tmp_path, Fake(tmp_path, wrong_location=where))
    assert _code(sim.production, _prompt(tmp_path)) == code


def test_source_modification_is_detected(tmp_path):
    fake = Fake(tmp_path, source_refs=["refs/heads/main " + BASE, "refs/heads/main " + HEAD])
    sim, _ = _sim(tmp_path, fake)
    assert _code(sim.production, _prompt(tmp_path)) == "SOURCE_MODIFIED"
    fake2 = Fake(tmp_path / "n", source_refs=["refs/heads/main " + BASE, "refs/heads/main " + HEAD],
                 steps={(TASK, "focused"): (1, "S1 CONTROL_BINDING_DRIFT | step focused")}, head=BASE)
    sim2, _ = _sim(tmp_path / "n", fake2)
    assert _code(sim2.production, _prompt(tmp_path), negative="runner") == "SOURCE_MODIFIED"


def test_ci_stand_in_is_restored_when_push_fails_and_restoration_is_verified(tmp_path):
    fake = Fake(tmp_path, steps={(TASK, "push"): (1, "S1 CANDIDATE_CI_NOT_PASS | step push")})
    sim, _ = _sim(tmp_path, fake)
    assert _code(sim.production, _prompt(tmp_path)) == "STEP_FAILED_PUSH_CANDIDATE_CI_NOT_PASS"
    assert (tmp_path / "wd" / "work" / "scripts" / "verification_primitives.py").read_bytes() == b"REAL\n"
    assert any(c[0][-3:] == ["update-index", "--no-skip-worktree", "scripts/verification_primitives.py"]
               for c in fake.calls)
    stuck = Fake(tmp_path / "s", skip_flag_stuck=True)
    sim2, _ = _sim(tmp_path / "s", stuck)
    assert _code(sim2.production, _prompt(tmp_path)) == "CI_STAND_IN_NOT_RESTORED"


def test_unlisted_s1_text_is_never_echoed(tmp_path):
    fake = Fake(tmp_path, steps={(TASK, "focused"): (1, "S1 SYNTHETIC_PRIVATE_TEXT | step focused")})
    sim, lines = _sim(tmp_path, fake)
    assert _code(sim.production, _prompt(tmp_path)) == "STEP_FAILED_FOCUSED_S1_UNLISTED"
    assert lines[-1] == "BATCH_SIM S1 S1_UNLISTED"
    assert not any("SYNTHETIC" in line or "PRIVATE" in line for line in lines)


@pytest.mark.parametrize("code,expected", [
    ("CONTROL_BINDING_DRIFT", "CONTROL_BINDING_DRIFT"), ("APPLY_SCOPE_MISMATCH", "APPLY_SCOPE_MISMATCH"),
    ("FOCUSED_NONZERO", "FOCUSED_NONZERO"), ("MAIN_PUSH_FAILED_AUTH_FILE_PRESENT", "MAIN_PUSH_FAILED_AUTH_FILE_PRESENT"),
    ("SYNTHETIC_PRIVATE_TEXT", "S1_UNLISTED"), ("FOCUSED_PRIVATE", "S1_UNLISTED"), ("lower case", "S1_UNLISTED"),
    ("A" * 200, "S1_UNLISTED"), ("", "S1_UNLISTED"),
])
def test_s1_vocabulary_comes_only_from_runner_constants(code, expected):
    assert bs.known_s1(code) == expected


TREE_CHILD = (
    "import subprocess, sys, time\n"
    "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
    "open(sys.argv[1], 'wb').write(str(g.pid).encode())\n"
    "time.sleep(120)\n"
)


def test_default_run_timeout_terminates_descendants(tmp_path):
    import time
    import bounded_process as bp
    pid_file = tmp_path / "grandchild.pid"
    started = time.monotonic()
    rc, _ = bs.default_run([sys.executable, "-c", TREE_CHILD, str(pid_file)], str(tmp_path), dict(os.environ), 10)
    assert rc == 124 and time.monotonic() - started < 90
    assert pid_file.exists(), "the grandchild started before the timeout"
    pid = int(pid_file.read_bytes())
    deadline = time.monotonic() + 15
    while bp.process_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not bp.process_alive(pid), "the whole tree is terminated on timeout"


# --- step list follows the runner (B115-SIM-S3) ------------------------------------------------------

def test_step_list_is_the_runners_own_for_optional_steps(tmp_path):
    # Counterexample from the G3 endpoint attempt: a state-sync batch (e24 false, focused null) was simulated with
    # a fixed list and stopped with UNKNOWN_STEP at e24. The list now comes from batch_runner.derive_steps.
    fake = Fake(tmp_path)
    sim, _ = _sim(tmp_path, fake)
    sim.production(_prompt(tmp_path, e24=False, focused=False))
    assert fake.runner_steps() == LEAN_STEPS + ["push"]
    only_e24 = Fake(tmp_path / "e")
    sim2, _ = _sim(tmp_path / "e", only_e24)
    sim2.production(_prompt(tmp_path, focused=False))
    assert only_e24.runner_steps() == [s for s in FULL_STEPS if s != "focused"] + ["push"]


@pytest.mark.parametrize("negative,step,code", [("author", "generate", "GENERATE_AUTHOR_DRIFT"),
                                                ("runner", "generate", "CONTROL_BINDING_DRIFT")])
def test_negative_stop_step_follows_the_step_list(tmp_path, negative, step, code):
    fake = Fake(tmp_path, steps={(TASK, step): (1, "S1 " + code + " | step " + step)}, head=BASE)
    sim, _ = _sim(tmp_path, fake)
    sim.production(_prompt(tmp_path, e24=False, focused=False), negative=negative)
    assert fake.runner_steps() == ["preflight", "setup", "apply", step]
    wrong = Fake(tmp_path / "w", steps={(TASK, step): (1, "S1 FOCUSED_AUTHOR_DRIFT | step " + step)}, head=BASE)
    sim2, _ = _sim(tmp_path / "w", wrong)
    if code != "FOCUSED_AUTHOR_DRIFT":
        assert _code(sim2.production, _prompt(tmp_path, e24=False, focused=False), negative=negative).startswith(
            "NEGATIVE_NOT_STOPPED_")


def test_resume_uses_the_stopped_batchs_own_steps(tmp_path):
    adopt = {"mode": "adopt", "start_branch": "batch/sim-unit-261010", "adopt_hashes": {"docs/A.md": "0" * 64}}
    stopped = _prompt(tmp_path, task="STOPPED-261010", e24=False, focused=False)
    fake = Fake(tmp_path)
    sim, _ = _sim(tmp_path, fake)
    sim.production(_prompt(tmp_path, start=adopt), resume_prompt=stopped)
    assert fake.runner_steps()[:3] == ["preflight", "setup", "apply"]


def test_unexpected_runner_step_list_fails_closed(monkeypatch):
    monkeypatch.setattr(br, "derive_steps", lambda spec: ["preflight", "apply", "push"])
    with pytest.raises(bs.SimError) as exc:
        bs.production_steps({"kind": "production"})
    assert str(exc.value) == "STEP_LIST_UNEXPECTED"


# --- independent expectations for every e24 x focused combination (second opinion on S3) ----------

EXPECTED = {   # written out by hand: an independent baseline, not derived from batch_runner.derive_steps
    (True, True): ["preflight", "setup", "e24", "apply", "focused", "generate", "precommit", "stage", "commit", "postcommit"],
    (True, False): ["preflight", "setup", "e24", "apply", "generate", "precommit", "stage", "commit", "postcommit"],
    (False, True): ["preflight", "setup", "apply", "focused", "generate", "precommit", "stage", "commit", "postcommit"],
    (False, False): ["preflight", "setup", "apply", "generate", "precommit", "stage", "commit", "postcommit"],
}
FIRST_AFTER_APPLY = {(True, True): "focused", (True, False): "generate", (False, True): "focused", (False, False): "generate"}


@pytest.mark.parametrize("e24,focused", sorted(EXPECTED))
def test_every_step_combination_matches_the_written_expectation(tmp_path, e24, focused):
    fake = Fake(tmp_path)
    sim, _ = _sim(tmp_path, fake)
    sim.production(_prompt(tmp_path, e24=e24, focused=focused))
    assert fake.runner_steps() == EXPECTED[(e24, focused)] + ["push"]
    spec = {"kind": "production", "e24": e24, "focused": {} if focused else None}
    assert list(bs.production_steps(spec)) == EXPECTED[(e24, focused)]
    assert list(bs.resume_steps(spec)) == EXPECTED[(e24, focused)][:EXPECTED[(e24, focused)].index("apply") + 1]


@pytest.mark.parametrize("e24,focused", sorted(EXPECTED))
@pytest.mark.parametrize("negative", ["runner", "author"])
def test_negatives_stop_at_the_written_step_for_every_combination(tmp_path, e24, focused, negative):
    step = FIRST_AFTER_APPLY[(e24, focused)]
    code = "CONTROL_BINDING_DRIFT" if negative == "runner" else step.upper() + "_AUTHOR_DRIFT"
    fake = Fake(tmp_path, steps={(TASK, step): (1, "S1 " + code + " | step " + step)}, head=BASE)
    sim, _ = _sim(tmp_path, fake)
    sim.production(_prompt(tmp_path, e24=e24, focused=focused), negative=negative)
    upto = EXPECTED[(e24, focused)]
    assert fake.runner_steps() == upto[:upto.index("apply") + 1] + [step]


@pytest.mark.parametrize("e24,focused", sorted(EXPECTED))
def test_adopt_negative_stops_at_setup_for_every_combination(tmp_path, e24, focused):
    adopt = {"mode": "adopt", "start_branch": "batch/sim-unit-261010", "adopt_hashes": {"docs/A.md": "0" * 64}}
    stopped = _prompt(tmp_path, task="STOPPED-261010", e24=e24, focused=focused)
    fake = Fake(tmp_path, steps={(TASK, "setup"): (1, "S1 ADOPT_HASH_MISMATCH | step setup")}, head=BASE)
    sim, _ = _sim(tmp_path, fake)
    sim.production(_prompt(tmp_path, start=adopt, e24=e24, focused=focused), resume_prompt=stopped, negative="adopt")
    resumed = EXPECTED[(e24, focused)][:EXPECTED[(e24, focused)].index("apply") + 1]
    assert fake.runner_steps() == resumed + ["preflight", "setup"]


def _builder_repo(tmp_path):
    root = tmp_path / "repo"
    (root / "docs").mkdir(parents=True)
    _w(root / "docs" / "BOARD.md", "# Board\n**NEXT_SLICE**：old\n")
    # The prospective CHECK16 guard expects the same tracked EXEC-LOG baseline as production.
    _w(root / "docs" / "EXEC-LOG.md", "| commit | status |\n|---|---|\n| BOOTSTRAP | ok |\n")
    for rel in br.MUST_READ_KERNEL + br.MUST_READ_PRODUCTION:   # the runner's must-read closure (G4 slice 2)
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        _w(root / rel, "# " + rel + "\n")
    _w(root / "scripts" / "batch_runner.py", b"PRODUCTION_STEPS = ('preflight', 'setup', 'apply')\n")
    _git_real(str(root), "init", "-q", "-b", "main")
    _git_real(str(root), "add", ".")
    _git_real(str(root), "commit", "-q", "-m", "base")
    return str(root), _git_real(str(root), "rev-parse", "HEAD")


@pytest.mark.parametrize("e24,focused", sorted(EXPECTED))
def test_real_runner_specs_built_by_prompt_builder_follow_the_written_steps(tmp_path, e24, focused):
    # Fixture conformity: prompts produced by the canonical builder and accepted by the runner's own load_spec.
    import prompt_builder as pb
    root, base = _builder_repo(tmp_path)
    d = tmp_path / "def"
    d.mkdir()
    _w(d / "head.txt", "{TASK_ID}\n二、動手前必讀\n{MUST_READ}\n")
    _w(d / "tail.txt", "end\n")
    _w(d / "e24.json", json.dumps({"schema_version": 1, "base_oid": base, "mode": "REQUIRED", "queries": [],
                                   "results": [{"query_id": "q1", "matched_paths": ["docs/BOARD.md"]}]}))
    defn = {"schema_version": 1, "task_id": TASK, "kind": "production", "base_oid": base,
            "branch": "batch/sim-unit-r1-261010", "commit_message": "Unit: sim", "one_liner": "模擬測試用的一句話說明文字", "e24": e24,
            "focused": {"pytest_args": ["-q"], "limit_sec": 60} if focused else None,
            "text_ops": [{"path": "docs/BOARD.md", "type": "replace_line", "prefix": "**NEXT_SLICE**：", "new": "**NEXT_SLICE**：new"}],
            "prose_head": "head.txt", "prose_tail": "tail.txt"}
    if e24:
        defn["e24_evidence"] = "e24.json"
    _w(d / "def.json", json.dumps(defn, ensure_ascii=False))
    text = pb.build(root, str(d / "def.json"))[0]
    spec = br.load_spec(br.prompt_lines(text.encode("utf-8")), TASK)
    assert list(bs.production_steps(spec)) == EXPECTED[(e24, focused)]
    assert br.derive_steps(spec)[-1] == "push"


def test_source_working_tree_change_is_detected(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _git_real(str(src), "init", "-q", "-b", "main")
    _w(src / "f.txt", b"x\n")
    _git_real(str(src), "add", "f.txt")
    _git_real(str(src), "commit", "-q", "-m", "base")
    base = _git_real(str(src), "rev-parse", "HEAD")
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lambda line: None)
    sim.make_origin(base)
    sim.check_source_unchanged()
    _w(src / "f.txt", b"changed\n")
    with pytest.raises(bs.SimError) as exc:
        sim.check_source_unchanged()
    assert str(exc.value) == "SOURCE_MODIFIED"
    for change in (lambda: _w(src / "untracked.txt", b"u\n"), lambda: _w(src / ".git" / "info" / "extra", b"e\n")):
        sim2 = bs.Sim(str(src), str(tmp_path / ("wd" + str(id(change)))), "utf8", out=lambda line: None)
        sim2.make_origin(base)
        change()
        assert _code(sim2.check_source_unchanged) == "SOURCE_MODIFIED"


def _source_with_commit(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _git_real(str(src), "init", "-q", "-b", "main")
    _w(src / "f.txt", b"x\n")
    _git_real(str(src), "add", "f.txt")
    _git_real(str(src), "commit", "-q", "-m", "base")
    return src, _git_real(str(src), "rev-parse", "HEAD")


def _changed_names(lines):
    return [line for line in lines if line.startswith("BATCH_SIM SOURCE_CHANGED ")]


def _fields_lines(lines):
    return [line for line in lines if line.startswith("BATCH_SIM SOURCE_CHANGED_FIELDS ")]


def test_source_modification_lists_changed_paths_by_name_only(tmp_path):
    src, base = _source_with_commit(tmp_path)
    lines = []
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lines.append)
    sim.make_origin(base)
    _w(src / "f.txt", b"SECRET-CONTENT\n")
    _w(src / "untracked.txt", b"u\n")
    _w(src / ".git" / "info" / "extra", b"e\n")
    assert _code(sim.check_source_unchanged) == "SOURCE_MODIFIED"
    assert _changed_names(lines) == ["BATCH_SIM SOURCE_CHANGED .git/info/extra",
                                     "BATCH_SIM SOURCE_CHANGED f.txt",
                                     "BATCH_SIM SOURCE_CHANGED untracked.txt"]
    fields = _fields_lines(lines)
    assert len(fields) == 1 and fields[0].startswith("BATCH_SIM SOURCE_CHANGED_FIELDS size=2->15 ")
    assert fields[0].endswith(" f.txt")
    assert not any("SECRET-CONTENT" in line for line in lines)


def test_source_modification_lists_changed_paths_in_exact_byte_mode(tmp_path):
    src, base = _source_with_commit(tmp_path)
    lines = []
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lines.append, verify_source_bytes=True)
    sim.make_origin(base)
    _w(src / "f.txt", b"y\n")
    assert _code(sim.check_source_unchanged) == "SOURCE_MODIFIED"
    assert _changed_names(lines) == ["BATCH_SIM SOURCE_CHANGED f.txt"]
    assert len(_fields_lines(lines)) == 1


def test_source_modification_lists_deleted_path(tmp_path):
    src, base = _source_with_commit(tmp_path)
    lines = []
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lines.append)
    sim.make_origin(base)
    (src / "f.txt").unlink()
    assert _code(sim.check_source_unchanged) == "SOURCE_MODIFIED"
    assert lines == ["BATCH_SIM SOURCE_CHANGED f.txt"]


def test_repeated_source_check_lists_same_change_once(tmp_path):
    src, base = _source_with_commit(tmp_path)
    lines = []
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lines.append, verify_source_bytes=True)
    sim.make_origin(base)
    _w(src / "f.txt", b"y\n")
    assert _code(sim.check_source_unchanged) == "SOURCE_MODIFIED"
    assert _code(sim.check_source_unchanged) == "SOURCE_MODIFIED"
    assert _changed_names(lines) == ["BATCH_SIM SOURCE_CHANGED f.txt"]
    assert len(_fields_lines(lines)) == 1
    _w(src / "g.txt", b"g\n")
    assert _code(sim.check_source_unchanged) == "SOURCE_MODIFIED"
    assert _changed_names(lines) == ["BATCH_SIM SOURCE_CHANGED f.txt", "BATCH_SIM SOURCE_CHANGED f.txt",
                                     "BATCH_SIM SOURCE_CHANGED g.txt"]
    assert len(_fields_lines(lines)) == 2


def test_unchanged_source_prints_no_change_lines(tmp_path):
    src, base = _source_with_commit(tmp_path)
    lines = []
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lines.append)
    sim.make_origin(base)
    sim.check_source_unchanged()
    assert lines == []


def test_source_changed_lines_report_refs_cap_and_escape_names():
    before = ("refs/heads/main " + BASE, ())
    after = ("refs/heads/main " + HEAD, ())
    assert bs.source_changed_lines(before, after) == ["BATCH_SIM SOURCE_REFS_CHANGED"]
    assert bs.SOURCE_CHANGED_LIMIT == 20
    many = tuple((f"d/f{n:02d}.txt", 33188, 1, 1, 1) for n in range(bs.SOURCE_CHANGED_LIMIT + 5))
    lines = bs.source_changed_lines((BASE, ()), (BASE, many))
    assert len(lines) == bs.SOURCE_CHANGED_LIMIT + 1
    assert lines[0] == "BATCH_SIM SOURCE_CHANGED d/f00.txt"
    assert lines[-1] == "BATCH_SIM SOURCE_CHANGED_MORE 5"
    odd = (("a\nBATCH_SIM PASS x\u4e2d.txt", 33188, 1, 1, 1),)
    assert bs.source_changed_lines((BASE, ()), (BASE, odd)) == [
        "BATCH_SIM SOURCE_CHANGED a\\nBATCH_SIM PASS x\\u4e2d.txt"]


def test_source_directory_metadata_alone_is_not_a_modification(tmp_path):
    # native_preview S1 of 2026-11-15: only a plain directory's own lstat values differ, nothing is added,
    # removed or changed. A directory is its path and type only in the snapshot, so this is not a modification.
    src, base = _source_with_commit(tmp_path)
    (src / "sub").mkdir()
    lines = []
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lines.append)
    sim.make_origin(base)
    before = sim.source_metadata()
    for directory in (src / "sub", src / ".git" / "objects", src / ".git"):
        os.utime(directory, ns=(1_000_000_000, 1_000_000_000))
    os.chmod(src / "sub", 0o700)
    assert sim.source_metadata() == before
    sim.check_source_unchanged()
    assert lines == []
    entries = dict((entry[0], entry[1:]) for entry in before[1])
    assert entries["sub"] == ("DIR",) and entries[".git/objects"] == ("DIR",)
    assert len(entries["f.txt"]) == 4



def test_td207_sim_intake_passes_brief_flag_and_checks_files(tmp_path):
    from test_batch_runner import production_blocks, production_spec, prompt as mk_prompt
    spec_t = production_spec(task_id=TASK)
    spec_t["prompt_brief"] = True
    data_t = ("一、目標\nTASK_ID=" + TASK + "\n" + mk_prompt(production_blocks(spec_t))).encode("utf-8")
    expected_brief = br.derive_prompt_brief(data_t, TASK)

    seen_args = []
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    wd = tmp_path / "sim_wd"
    sim = bs.Sim(str(src_dir), str(wd), "utf8", out=lambda s: None)
    work = Path(sim.work)
    (work / ".git").mkdir(parents=True)

    def _fake_py(*args):
        seen_args.append(args)
        (work / ".git" / (TASK + "-brief.txt")).write_bytes(expected_brief)
        return 0, b""

    sim.py = _fake_py
    sim.intake(TASK, data_t)
    assert "--brief" in seen_args[-1]

    # Tampered brief fails closed
    def _bad_py(*args):
        (work / ".git" / (TASK + "-brief.txt")).write_bytes(b"tampered\n")
        return 0, b""

    sim.py = _bad_py
    assert _code(sim.intake, TASK, data_t) == "BRIEF_SIM_MISMATCH"

    # Missing brief file fails closed; non-dict spec fails closed
    sim.py = lambda *a: ((work / ".git" / (TASK + "-brief.txt")).unlink() if (work / ".git" / (TASK + "-brief.txt")).exists() else None, (0, b""))[1]
    assert _code(sim.intake, TASK, data_t) == "BRIEF_SIM_MISMATCH"
    bad_spec_data = b"<<<BEGIN BATCH_SPEC_JSON>>>\n[]\n<<<END BATCH_SPEC_JSON>>>\n"
    assert _code(sim.intake, TASK, bad_spec_data) == "INTAKE_SPEC_INVALID"

    # promotion with prompt_brief=True/False and production with omitted prompt_brief never require/forbid brief
    seen_p = []
    for p_spec in (
        {"schema_version": 1, "task_id": TASK, "kind": "promotion", "prompt_brief": True},
        {"schema_version": 1, "task_id": TASK, "kind": "promotion", "prompt_brief": False},
        production_spec(task_id=TASK),
    ):
        p_data = ("<<<BEGIN BATCH_SPEC_JSON>>>\n" + json.dumps(p_spec) + "\n<<<END BATCH_SPEC_JSON>>>\n").encode("utf-8")
        (work / ".git" / (TASK + "-brief.txt")).write_bytes(b"stray\n")
        sim.py = lambda *a: (seen_p.append(a) or (0, b""))
        sim.intake(TASK, p_data)
        assert "--brief" not in seen_p[-1]

    # prompt_brief=False forbids --brief and rejects lingering brief file
    spec_f = production_spec(task_id=TASK)
    spec_f["prompt_brief"] = False
    data_f = ("一、目標\nTASK_ID=" + TASK + "\n" + mk_prompt(production_blocks(spec_f))).encode("utf-8")
    seen_f = []

    def _clean_py(*args):
        seen_f.append(args)
        bp = work / ".git" / (TASK + "-brief.txt")
        if bp.exists():
            bp.unlink()
        return 0, b""

    sim.py = _clean_py
    sim.intake(TASK, data_f)
    assert "--brief" not in seen_f[-1]
    (work / ".git" / (TASK + "-brief.txt")).write_bytes(b"lingering\n")
    sim.py = lambda *a: (0, b"")
    assert _code(sim.intake, TASK, data_f) == "BRIEF_SIM_UNEXPECTED"


def test_source_reparse_point_directory_keeps_full_metadata(tmp_path, monkeypatch):
    # A Windows junction is a directory by mode but a reparse point: it is never reduced to (path, 'DIR').
    src, base = _source_with_commit(tmp_path)
    (src / "junction").mkdir()
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lambda line: None)
    real = bs._link_or_reparse
    monkeypatch.setattr(bs, "_link_or_reparse", lambda st: real(st) or stat.S_ISDIR(st.st_mode))
    entries = dict((entry[0], entry[1:]) for entry in sim.source_metadata()[1])
    assert len(entries["junction"]) == 4 and entries["junction"][0] != "DIR"


def test_source_empty_directory_added_or_removed_is_a_modification(tmp_path):
    src, base = _source_with_commit(tmp_path)
    (src / "gone").mkdir()
    lines = []
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lines.append)
    sim.make_origin(base)
    (src / "gone").rmdir()
    assert _code(sim.check_source_unchanged) == "SOURCE_MODIFIED"
    assert lines == ["BATCH_SIM SOURCE_CHANGED gone"]
    lines.clear()
    sim2 = bs.Sim(str(src), str(tmp_path / "wd2"), "utf8", out=lines.append)
    sim2.make_origin(base)
    (src / "fresh").mkdir()
    assert _code(sim2.check_source_unchanged) == "SOURCE_MODIFIED"
    assert lines == ["BATCH_SIM SOURCE_CHANGED fresh"]


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_source_directory_replaced_by_a_link_is_a_modification_with_type_change(tmp_path):
    src, base = _source_with_commit(tmp_path)
    (src / "sub").mkdir()
    (tmp_path / "elsewhere").mkdir()
    lines = []
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lines.append)
    sim.make_origin(base)
    (src / "sub").rmdir()
    try:
        os.symlink(str(tmp_path / "elsewhere"), str(src / "sub"))
    except OSError:
        pytest.skip("symlink not permitted")
    assert _code(sim.check_source_unchanged) == "SOURCE_MODIFIED"
    assert _changed_names(lines) == ["BATCH_SIM SOURCE_CHANGED sub"]
    assert _fields_lines(lines) == ["BATCH_SIM SOURCE_CHANGED_FIELDS type=DIR->ENTRY sub"]


def test_source_file_time_only_change_reports_the_changed_fields(tmp_path):
    src, base = _source_with_commit(tmp_path)
    lines = []
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lines.append)
    sim.make_origin(base)
    os.utime(src / "f.txt", ns=(1_000_000_000, 1_000_000_000))
    assert _code(sim.check_source_unchanged) == "SOURCE_MODIFIED"
    assert _changed_names(lines) == ["BATCH_SIM SOURCE_CHANGED f.txt"]
    fields = _fields_lines(lines)
    assert len(fields) == 1 and fields[0].endswith(" f.txt")
    assert " mtime_ns=" in fields[0] and "->1000000000" in fields[0] and " size=" not in fields[0]


def test_source_changed_fields_lines_are_numbers_only_capped_and_escaped():
    one = ("d/f.txt", 33188, 5, 100, 200)
    assert bs.source_changed_lines((BASE, (one,)), (BASE, (("d/f.txt", 33261, 5, 100, 250),))) == [
        "BATCH_SIM SOURCE_CHANGED d/f.txt",
        "BATCH_SIM SOURCE_CHANGED_FIELDS mode=33188->33261 ctime_ns=200->250 d/f.txt"]
    assert bs.source_changed_lines((BASE, (("d", "DIR"),)), (BASE, (("d", "DIR"),))) == []
    assert bs.source_changed_lines((BASE, (("d", "DIR"),)), (BASE, (("d", 16877, 4096, 1, 1),))) == [
        "BATCH_SIM SOURCE_CHANGED d",
        "BATCH_SIM SOURCE_CHANGED_FIELDS type=DIR->ENTRY d"]
    before = tuple((f"d/f{n:02d}.txt", 33188, 1, 1, 1) for n in range(bs.SOURCE_CHANGED_LIMIT + 5))
    after = tuple((f"d/f{n:02d}.txt", 33188, 2, 1, 1) for n in range(bs.SOURCE_CHANGED_LIMIT + 5))
    lines = bs.source_changed_lines((BASE, before), (BASE, after))
    fields = [line for line in lines if line.startswith("BATCH_SIM SOURCE_CHANGED_FIELDS ")]
    assert len(fields) == bs.SOURCE_CHANGED_LIMIT
    assert fields[0] == "BATCH_SIM SOURCE_CHANGED_FIELDS size=1->2 d/f00.txt"
    odd = (("a\nBATCH_SIM PASS x\u4e2d.txt", 33188, 1, 1, 1),)
    odd_after = (("a\nBATCH_SIM PASS x\u4e2d.txt", 33188, 2, 1, 1),)
    assert bs.source_changed_lines((BASE, odd), (BASE, odd_after)) == [
        "BATCH_SIM SOURCE_CHANGED a\\nBATCH_SIM PASS x\\u4e2d.txt",
        "BATCH_SIM SOURCE_CHANGED_FIELDS size=1->2 a\\nBATCH_SIM PASS x\\u4e2d.txt"]
    exact = bs.source_changed_lines((BASE, (("f.txt", "aa"),)), (BASE, (("f.txt", "bb"),)))
    assert exact == ["BATCH_SIM SOURCE_CHANGED f.txt"]


# --- second opinion on S3-R1 ---------------------------------------------------------------------------

def test_source_snapshot_starts_no_command_configured_in_the_source(tmp_path):
    # Counterexample from the second opinion: "git status" in the source starts the source's own file-system
    # monitor (and filter drivers). The snapshot now reads file metadata with Python only.
    src = tmp_path / "src"
    src.mkdir()
    _git_real(str(src), "init", "-q", "-b", "main")
    _w(src / "f.txt", b"x\n")
    _git_real(str(src), "add", "f.txt")
    _git_real(str(src), "commit", "-q", "-m", "base")
    base = _git_real(str(src), "rev-parse", "HEAD")
    marker = tmp_path / "marker"
    hook = tmp_path / "hook.sh"
    _w(hook, "#!/bin/sh\necho hit >> '" + marker.as_posix() + "'\ncat\n")
    hook.chmod(0o755)
    _git_real(str(src), "config", "core.fsmonitor", hook.as_posix())
    _git_real(str(src), "config", "filter.x.clean", hook.as_posix())
    _w(src / ".git" / "info" / "attributes", b"* filter=x\n")
    _w(src / "f.txt", b"x\n")                      # same content, new stat data: a status would run the filter
    if os.name == "posix":                          # control: the configured commands are live where sh exists
        _git_real(str(src), "--no-optional-locks", "status", "--porcelain")
        assert marker.exists()
        marker.unlink()
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lambda line: None)
    sim.make_origin(base)
    sim.check_source_unchanged()
    assert not marker.exists()


@pytest.mark.parametrize("broken", ["lstat", "scandir"])
def test_unreadable_source_snapshot_is_a_failure(tmp_path, monkeypatch, broken):
    src = tmp_path / "src"
    _w(src / "d" / "f.txt", b"x\n")
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", run=Fake(tmp_path), out=lambda line: None)
    real = getattr(os, broken)

    def failing(path, *a, **k):
        if Path(path).name in ("f.txt", "d"):
            raise PermissionError(13, "denied")
        return real(path, *a, **k)
    monkeypatch.setattr(os, broken, failing)
    assert _code(sim.source_refs) == "SOURCE_UNREADABLE"


def test_source_snapshot_stat_calls_go_through_os_lstat():
    """Path.lstat() bypasses os.lstat on Python 3.11 to 3.13 (CI ran 3.11 until D-CI-PY moved it to 3.14), so the
    injected failure above would not be seen there; every lstat in batch_sim must be a call on the os module on every Python version."""
    import ast

    tree = ast.parse(Path(bs.__file__).read_text(encoding="utf-8"))
    bad = [node.lineno for node in ast.walk(tree)
           if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "lstat"
           and not (isinstance(node.func.value, ast.Name) and node.func.value.id == "os")]
    assert bad == []


@pytest.mark.parametrize("line", ["S1 CONTROL_BINDING_DRIFT | step apply", "S1 TASK_ALREADY_HALTED apply", "S1 USAGE",
                                  "S1 NONE", "S1 NONE unexpected_text"])
def test_any_s1_line_fails_the_step_even_with_exit_zero(tmp_path, line):
    fake = Fake(tmp_path, steps={(TASK, "apply"): (0, "STEP_PASS apply\n" + line)})
    sim, _ = _sim(tmp_path, fake)
    assert _code(sim.production, _prompt(tmp_path)).startswith("STEP_FAILED_APPLY_")
    assert fake.runner_steps()[-1] == "apply"
    ok = Fake(tmp_path / "ok", steps={(TASK, "apply"): (0, "STEP_PASS apply\nCOMMIT " + HEAD + " | CI PASS | S1 NONE")})
    sim2, _ = _sim(tmp_path / "ok", ok)
    sim2.production(_prompt(tmp_path))


def test_negative_with_an_s1_line_before_the_stop_step_is_a_failure(tmp_path):
    adopt = {"mode": "adopt", "start_branch": "batch/sim-unit-261010", "adopt_hashes": {"docs/A.md": "0" * 64}}
    stopped = _prompt(tmp_path, task="STOPPED-261010")
    fake = Fake(tmp_path, steps={(TASK, "preflight"): (0, "S1 CONTROL_BINDING_DRIFT | step preflight"),
                                 (TASK, "setup"): (1, "S1 ADOPT_HASH_MISMATCH | step setup")}, head=BASE)
    sim, _ = _sim(tmp_path, fake)
    assert _code(sim.production, _prompt(tmp_path, start=adopt), resume_prompt=stopped,
                 negative="adopt") == "NEGATIVE_STOPPED_EARLY_PREFLIGHT"


def test_resume_of_a_runner_update_batch_is_refused(tmp_path):
    adopt = {"mode": "adopt", "start_branch": "batch/sim-unit-261010", "adopt_hashes": {"docs/A.md": "0" * 64}}
    authored = dict(AUTHORED, **{br.RUNNER_REL: b"# runner v2\n"})
    stopped = _prompt(tmp_path, task="STOPPED-261010", authored=authored, runner_update=True)
    fake = Fake(tmp_path)
    sim, _ = _sim(tmp_path, fake)
    assert _code(sim.production, _prompt(tmp_path, start=adopt), resume_prompt=stopped) == \
        "RESUME_RUNNER_UPDATE_UNSUPPORTED"
    assert fake.runner_steps() == []


def test_author_negative_needs_an_author_other_than_the_runner(tmp_path):
    fake = Fake(tmp_path, head=BASE)
    sim, _ = _sim(tmp_path, fake)
    prompt = _prompt(tmp_path, authored={br.RUNNER_REL: b"# runner v2\n"}, runner_update=True)
    assert _code(sim.production, prompt, negative="author") == "NEGATIVE_AUTHOR_UNAVAILABLE"


def test_true_bundle_runner_step_model_and_no_bundle_execution(tmp_path):
    """True works at canonical model, but deliberately does not claim post-push bundle proof."""
    p = _prompt(tmp_path)
    blob = Path(p).read_text(encoding='utf-8')
    import json as _json
    # Replace just the embedded spec block in this synthetic prompt.
    block = blob.split('<<<BEGIN BATCH_SPEC_JSON>>>\n', 1)[1].split('\n<<<END BATCH_SPEC_JSON>>>', 1)[0]
    obj = _json.loads(block)
    obj['bundle_output'] = True
    Path(p).write_bytes(blob.replace(block, _json.dumps(obj)).encode('utf-8'))
    fake = Fake(tmp_path)
    sim, lines = _sim(tmp_path, fake)
    sim.production(p)
    assert list(bs.production_steps(obj)) == FULL_STEPS
    assert fake.runner_steps() == FULL_STEPS + ['push']
    assert lines[-1] == 'BATCH_SIM POST_PUSH_BUNDLE NOT_TESTED'
    assert fake.stub_seen['push'] is True


def test_invalid_production_step_tail_fails_closed(monkeypatch):
    monkeypatch.setattr(br, 'derive_steps', lambda spec: ['preflight', 'setup', 'apply', 'push', 'bundle', 'bundle'])
    assert _code(bs.production_steps, {'kind': 'production', 'bundle_output': True}) == 'STEP_LIST_UNEXPECTED'
    monkeypatch.setattr(br, 'derive_steps', lambda spec: ['preflight', 'setup', 'apply', 'bundle', 'push'])
    assert _code(bs.production_steps, {'kind': 'production', 'bundle_output': True}) == 'STEP_LIST_UNEXPECTED'


# --- B-123a: HOME/XDG isolation and Git profiles (three kinds of Git subprocess) ---------------------------

def _real_source(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _git_real(str(src), "init", "-q", "-b", "main")
    _w(src / "f.txt", b"x\n")
    _git_real(str(src), "add", "f.txt")
    _git_real(str(src), "commit", "-q", "-m", "base")
    return src, _git_real(str(src), "rev-parse", "HEAD")


@pytest.mark.parametrize("profile", bs.GIT_PROFILES)
def test_isolated_env_points_home_and_xdg_at_simulation_dirs(tmp_path, monkeypatch, profile):
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("HOME", str(tmp_path / "host-home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "host-xdg"))
    env = bs.isolated_env(tmp_path / "root", {"LC_ALL": "POSIX"}, profile)
    root = (tmp_path / "root").resolve()
    assert Path(env["HOME"]).resolve() == root / "home" and Path(env["XDG_CONFIG_HOME"]).resolve() == root / "home" / ".config"
    assert sorted((root / "home").rglob("*")) == [root / "home" / ".config"] and env["LC_ALL"] == "POSIX"
    assert (root / "isolated-gitconfig").read_bytes() == b"" and env["GIT_CONFIG_GLOBAL"].endswith("isolated-gitconfig")
    assert "GIT_DIR" not in env
    if profile == "windows":
        assert "GIT_CONFIG_NOSYSTEM" not in env
        assert Path(env["GIT_CONFIG_SYSTEM"]).read_bytes() == bs.WINDOWS_SYSTEM_CONFIG
    else:
        assert env["GIT_CONFIG_NOSYSTEM"] == "1" and "GIT_CONFIG_SYSTEM" not in env
    assert _code(bs.isolated_env, tmp_path / "r2", None, "linux") == "GIT_PROFILE_INVALID"


def test_windows_profile_effective_values_for_the_three_kinds(tmp_path):
    src, base = _real_source(tmp_path)
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lambda line: None, git_profile="windows")
    sim.make_origin(base)                                  # runs check_git_profile on the real clone
    run, env = bs.default_run, sim.env
    tool = dict(env, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    fresh = str(sim.workdir / "probe-fresh")
    # ambient: system file + local clone config
    assert bs._effective(run, env, sim.work, "core.autocrlf") == ("system", "true")
    assert bs._effective(run, env, sim.work, "core.symlinks") == ("local", "false")
    # isolated tool: NOSYSTEM keeps precedence over the simulated system file; only the local config applies
    assert bs._effective(run, tool, sim.work, "core.autocrlf") is None
    assert bs._effective(run, tool, sim.work, "core.symlinks") == ("local", "false")
    # fresh repository under the ambient environment
    assert bs._effective(run, env, fresh, "core.autocrlf") == ("system", "true")
    assert bs._effective(run, env, fresh, "core.symlinks")[1] == "false"


def test_isolated_profile_keeps_nosystem_and_has_no_windows_values(tmp_path):
    src, base = _real_source(tmp_path)
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lambda line: None)
    sim.make_origin(base)
    assert sim.env["GIT_CONFIG_NOSYSTEM"] == "1"
    for cwd in (sim.work, str(sim.workdir / "probe-fresh")):
        assert bs._effective(bs.default_run, sim.env, cwd, "core.autocrlf") is None


def test_host_home_and_xdg_git_config_never_reach_the_simulation(tmp_path, monkeypatch):
    host = tmp_path / "host-home"
    _w(host / ".gitconfig", b"[core]\n\tautocrlf = input\n")
    _w(tmp_path / "host-xdg" / "git" / "config", b"[core]\n\tsymlinks = true\n")
    monkeypatch.setenv("HOME", str(host))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "host-xdg"))
    src, base = _real_source(tmp_path)
    for profile in bs.GIT_PROFILES:
        sim = bs.Sim(str(src), str(tmp_path / ("wd-" + profile)), "utf8", out=lambda line: None, git_profile=profile)
        sim.make_origin(base)
        no_global = {k: v for k, v in sim.env.items() if k != "GIT_CONFIG_GLOBAL"}
        assert bs._effective(bs.default_run, no_global, sim.work, "core.autocrlf") != ("global", "input")
        # Negative: pointing HOME back at the host home (a tool that drops GIT_CONFIG_GLOBAL) is detected.
        leaked = dict(sim.env, HOME=str(host))
        leaked.pop("XDG_CONFIG_HOME")
        assert _code(bs.check_git_profile, bs.default_run, leaked, tmp_path / ("leak-" + profile), profile,
                     sim.work) == "GIT_PROFILE_HOST_LEAK"


def test_profile_checks_fail_closed_on_each_wrong_source(tmp_path):
    # windows profile whose system file lost the installer defaults
    env = bs.isolated_env(tmp_path / "a", None, "windows")
    Path(env["GIT_CONFIG_SYSTEM"]).write_bytes(b"")
    assert _code(bs.check_git_profile, bs.default_run, env, tmp_path / "a", "windows") == "GIT_PROFILE_FRESH_MISMATCH"
    # isolated profile into which a system file leaks (NOSYSTEM dropped)
    env = bs.isolated_env(tmp_path / "b", None, "isolated")
    system = tmp_path / "b" / "leaked-system"
    _w(system, bs.WINDOWS_SYSTEM_CONFIG)
    env.pop("GIT_CONFIG_NOSYSTEM")
    env["GIT_CONFIG_SYSTEM"] = str(system)
    assert _code(bs.check_git_profile, bs.default_run, env, tmp_path / "b", "isolated") == "GIT_PROFILE_FRESH_MISMATCH"
    # a Git whose tool isolation would let the system file through (NOSYSTEM ignored) is detected
    def nosystem_ignored(args, cwd, e, timeout, merge=True):
        if e.get("GIT_CONFIG_GLOBAL") == os.devnull:
            e = {k: v for k, v in e.items() if k != "GIT_CONFIG_NOSYSTEM"}
        return bs.default_run(args, cwd, e, timeout, merge)
    env = bs.isolated_env(tmp_path / "c", None, "windows")
    assert _code(bs.check_git_profile, nosystem_ignored, env, tmp_path / "c", "windows") == "GIT_PROFILE_ISOLATED_MISMATCH"
    # the work clone of a windows simulation must carry the local core.symlinks=false
    src, base = _real_source(tmp_path)
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lambda line: None, git_profile="windows")
    sim.make_origin(base)
    _git_real(sim.work, "config", "--unset", "core.symlinks")
    assert _code(bs.check_git_profile, bs.default_run, sim.env, tmp_path / "d", "windows",
                 sim.work) == "GIT_PROFILE_AMBIENT_MISMATCH"


@pytest.mark.parametrize("profile", bs.GIT_PROFILES)
def test_winemu_runs_tests_in_isolated_home_with_the_profile(tmp_path, monkeypatch, profile):
    _git_real(str(tmp_path), "init", "-q")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    seen = {}

    def fake(args, cwd, env, timeout, merge):
        seen.update(env)
        return 0, b"1 passed in 0.01s\n"
    bs.winemu(str(tmp_path), ["t.py"], run=fake, git_profile=profile)
    assert "GIT_DIR" not in seen and "batch-sim-winemu-" in seen["HOME"]
    assert seen["XDG_CONFIG_HOME"].startswith(seen["HOME"])
    assert ("GIT_CONFIG_SYSTEM" in seen) == (profile == "windows")
    assert (seen.get("GIT_CONFIG_NOSYSTEM") == "1") == (profile == "isolated")
    assert not Path(seen["HOME"]).exists()                # temporary home removed afterwards


def test_winemu_default_profile_is_windows_and_simulations_default_to_isolated():
    import inspect
    assert inspect.signature(bs.winemu).parameters["git_profile"].default == "windows"
    assert inspect.signature(bs.Sim).parameters["git_profile"].default == "isolated"


def _winemu_repo(tmp_path):
    """A plain top-level repository holding the emulation plugin, as a project clone does (no CI checkout config)."""
    repo = tmp_path / "winemu-repo"
    _git_real(str(tmp_path), "init", "-q", str(repo))
    _w(repo / "scripts" / "sim_windows_emulation.py", Path(SCRIPTS_DIR, "sim_windows_emulation.py").read_bytes())
    return repo


CHANGE_LEDGER_R2_SHAPE = (
    "import subprocess\n"
    "def _g(cwd, *a):\n"
    "    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *a], cwd=cwd, check=True,\n"
    "                   capture_output=True)\n"
    "def test_cr_edit_reaches_the_candidate(tmp_path):\n"
    "    # B116-B115-T1-CHANGE-LEDGER-R2-261025 fixture shape: worktree write + git add + git commit.\n"
    "    _g(tmp_path, 'init', '-q')\n"
    "    (tmp_path / 'BOARD.md').write_bytes(b'| X-1 | row |\\n')\n"
    "    _g(tmp_path, 'add', 'BOARD.md')\n"
    "    _g(tmp_path, 'commit', '-q', '-m', 'base')\n"
    "    (tmp_path / 'BOARD.md').write_bytes(b'| X-1 | row |\\r\\n')\n"
    "    _g(tmp_path, 'add', 'BOARD.md')\n"
    "    _g(tmp_path, 'commit', '-q', '--allow-empty', '-m', 'candidate')\n"
    "    blob = subprocess.run(['git', 'show', 'HEAD:BOARD.md'], cwd=tmp_path, check=True, capture_output=True).stdout\n"
    "    assert blob == b'| X-1 | row |\\r\\n'\n"
)


def test_change_ledger_r2_fixture_shape_fails_only_under_the_windows_profile(tmp_path, capsys):
    # The R2 Windows S1 (core.autocrlf=true normalised the CR case away) must be reproduced by the simulation.
    repo = _winemu_repo(tmp_path)
    _w(repo / "test_r2_shape.py", CHANGE_LEDGER_R2_SHAPE)
    bs.winemu(str(repo), ["-q", "test_r2_shape.py"], git_profile="isolated")
    assert _code(bs.winemu, str(repo), ["-q", "test_r2_shape.py"], git_profile="windows") == "WINEMU_TESTS_FAILED"
    capsys.readouterr()


def test_make_origin_and_winemu_run_the_profile_check_before_anything_else(tmp_path):
    src, base = _real_source(tmp_path)
    sim = bs.Sim(str(src), str(tmp_path / "wd"), "utf8", out=lambda line: None, git_profile="windows")
    Path(sim.env["GIT_CONFIG_SYSTEM"]).write_bytes(b"")          # installer defaults lost
    assert _code(sim.make_origin, base) in ("GIT_PROFILE_FRESH_MISMATCH", "GIT_PROFILE_AMBIENT_MISMATCH")

    # The probe replaces the simulated system file with an empty one of its own. It never removes the variable:
    # without GIT_CONFIG_SYSTEM Git would read the host's system file, which on Git for Windows itself carries
    # core.autocrlf=true (B123A R2 Windows S1: the result then depended on the host).
    empty_system = tmp_path / "empty-system"
    _w(empty_system, b"")

    def system_emptied(args, cwd, env, timeout, merge=True):
        return bs.default_run(args, cwd, dict(env, GIT_CONFIG_SYSTEM=str(empty_system)), timeout, merge)
    ran = []
    assert _code(bs.winemu, str(_winemu_repo(tmp_path)), ["t.py"], lambda *a: ran.append(a) or (0, b""), "windows",
                 system_emptied) == "GIT_PROFILE_FRESH_MISMATCH"
    assert ran == []                                             # pytest never started


# --- second-opinion B01 (B123A R1): winemu must check the repository the tests actually run in --------------

def _never_runs(calls):
    def run(*a):
        calls.append(a)
        return 0, b"1 passed in 0.01s\n"
    return run


def _config_bytes(repo):
    return (repo / ".git" / "config").read_bytes()


@pytest.mark.parametrize("profile", bs.GIT_PROFILES)
def test_winemu_rejects_a_local_override_in_the_actual_repo_before_pytest(tmp_path, profile):
    repo = _winemu_repo(tmp_path)
    _git_real(str(repo), "config", "core.autocrlf", "input")
    before, calls = _config_bytes(repo), []
    assert _code(bs.winemu, str(repo), ["t.py"], _never_runs(calls), profile) == "GIT_PROFILE_REPO_MISMATCH"
    assert calls == [] and _config_bytes(repo) == before


@pytest.mark.parametrize("key", ["include.path", "includeIf.gitdir:winemu-repo/.path"])
def test_winemu_rejects_external_include_files_even_when_values_are_harmless(tmp_path, key):
    repo = _winemu_repo(tmp_path)
    outside = tmp_path / "outside.config"
    _w(outside, b"[advisor]\n\tmarker = benign\n")
    _git_real(str(repo), "config", key, str(outside).replace("\\", "/"))
    before, calls = _config_bytes(repo), []
    assert _code(bs.winemu, str(repo), ["t.py"], _never_runs(calls), "windows") == "GIT_PROFILE_HOST_LEAK"
    assert calls == [] and _config_bytes(repo) == before


def test_winemu_accepts_a_repo_with_only_its_own_harmless_local_config(tmp_path):
    repo = _winemu_repo(tmp_path)
    _git_real(str(repo), "config", "core.hooksPath", ".githooks")
    _git_real(str(repo), "config", "core.symlinks", "false")      # what a Windows clone (W2) carries locally
    before, calls = _config_bytes(repo), []
    bs.winemu(str(repo), ["t.py"], _never_runs(calls), "windows")
    assert len(calls) == 1 and _config_bytes(repo) == before


@pytest.mark.parametrize("where", ["not-a-repo", "subdirectory"])
def test_winemu_requires_the_repo_to_be_a_top_level_work_tree(tmp_path, where):
    if where == "not-a-repo":
        repo = tmp_path / "plain"
        repo.mkdir()
    else:
        repo = _winemu_repo(tmp_path) / "scripts"
    calls = []
    assert _code(bs.winemu, str(repo), ["t.py"], _never_runs(calls), "windows") == "GIT_PROFILE_REPO_IDENTITY"
    assert calls == []


def test_git_profile_tests_never_fall_back_to_the_host_system_config():
    # B123A R2 Windows S1 regression guard: an env without GIT_CONFIG_SYSTEM and without GIT_CONFIG_NOSYSTEM makes
    # Git read the host system file (/etc/gitconfig, or Git for Windows' etc/gitconfig with core.autocrlf=true).
    src = Path(__file__).read_bytes().decode("utf-8")
    name = '"GIT_CONFIG_' + 'SYSTEM"'                   # split so this guard does not match itself
    for pattern in ("!= " + name, ".pop(" + name, "delenv(" + name):
        assert pattern not in src, pattern


def test_uv_simulator_uses_local_offline_sync_only(tmp_path, monkeypatch):
    sim = bs.Sim(str(tmp_path/'source'),str(tmp_path/'wd'),out=lambda line: None)
    work = Path(sim.work)
    # B6: the simulator uses the platform venv layout (Windows: Scripts/python.exe; POSIX: bin/python)
    bin_dir = work/'.venv'/('Scripts' if os.name == 'nt' else 'bin')
    bin_dir.mkdir(parents=True)
    (bin_dir/('python.exe' if os.name == 'nt' else 'python')).write_bytes(b'test')
    (work/'.python-version').write_bytes(b'3.14\n')
    calls = []
    monkeypatch.setattr(bs.shutil, 'which', lambda name: '/test/uv' if name == 'uv' else None)
    def fake_run(args, cwd, env, timeout, merge=True):
        calls.append((args,env))
        return 0,b''
    sim.run_cmd=fake_run
    sim.prepare_uv_simulation()
    assert '--offline' in calls[0][0] and '--no-python-downloads' in calls[0][0]
    assert '--no-config' in calls[0][0]
    assert calls[0][0][-2:] == ['--python', '3.14']  # B5: pin is explicit under --no-config
    assert calls[0][1]['UV_OFFLINE']=='1'
    assert sim.runner_python.startswith(str(work/'.venv'))
    assert sim.env['PATH'].startswith(str(bin_dir))


def test_uv_simulator_rejects_missing_cache_and_sync_failure(tmp_path, monkeypatch):
    sim=bs.Sim(str(tmp_path/'source'),str(tmp_path/'wd'),out=lambda line:None)
    monkeypatch.setattr(bs.shutil,'which',lambda name:'/test/uv')
    Path(sim.work).mkdir(parents=True, exist_ok=True)
    (Path(sim.work)/'.python-version').write_bytes(b'3.14\n')
    monkeypatch.setattr(sim,'run_cmd',lambda *a,**kw:(2,b'ignored'))
    with pytest.raises(bs.SimError,match='UV_SIM_SYNC_FAILED'):
        sim.prepare_uv_simulation()


@pytest.mark.parametrize('pin', [None, '', '3', '3.14.7', '>=3.14', 'cpython-3.14'])
def test_uv_simulator_requires_exact_python_pin_before_sync(tmp_path, monkeypatch, pin):
    # B5: without a valid major.minor pin the sync would silently use the first PATH interpreter.
    sim = bs.Sim(str(tmp_path/'source'), str(tmp_path/'wd'), out=lambda line: None)
    Path(sim.work).mkdir(parents=True, exist_ok=True)
    if pin is not None:
        (Path(sim.work)/'.python-version').write_bytes((pin + '\n').encode('ascii'))
    monkeypatch.setattr(bs.shutil, 'which', lambda name: '/test/uv')
    calls = []
    monkeypatch.setattr(sim, 'run_cmd', lambda *a, **kw: calls.append(a) or (0, b''))
    with pytest.raises(bs.SimError, match='UV_SIM_PYTHON_PIN_INVALID'):
        sim.prepare_uv_simulation()
    assert calls == []


def test_b123b_w8_structured_winemu_returns_rc_without_weakening_public_cli(tmp_path):
    repo = _winemu_repo(tmp_path)
    xml = tmp_path / 'result.xml'
    def fake(args, cwd, env, timeout, merge):
        from pathlib import Path
        assert any(x.startswith('--junitxml=') for x in args)
        Path(args[-1].split('=', 1)[1]).write_bytes(
            b'<testsuite tests="1" failures="1" errors="0" skipped="0">'
            b'<testcase classname="test_r2_shape" name="test_red"><failure/></testcase></testsuite>')
        return 1, b'fixture failed\n'
    rc,_ = bs.winemu_collect(str(repo), ['-q', 'test_r2_shape.py'], str(xml), run=fake)
    assert rc == 1 and xml.is_file()
    assert _code(bs.winemu, str(repo), ['-q','test_r2_shape.py'], run=lambda *a:(1,b'1 failed in 0.01s\n')) == 'WINEMU_TESTS_FAILED'


# --- G5-b2: a prompt that offers the single run command is rehearsed with that command ---------------

def _stepline(steps):
    return ["BATCH_SIM STEP " + s + " rc=0" for s in steps]


def test_g5b2_a_run_prompt_is_rehearsed_with_one_run_and_the_stand_in_only_around_push(tmp_path):
    fake = Fake(tmp_path)
    fake.run_plan = [(FULL_STEPS + ["push"], "END")]
    sim, lines = _sim(tmp_path, fake)
    path = _prompt(tmp_path, via_run=True)
    sim.production(path)
    assert fake.runner_steps() == FULL_STEPS + ["push"] and fake.run_invocations == 1
    assert [c[0][1] for c in fake.calls if c[0][1] == ".git/batch-sim-run.py"] == [".git/batch-sim-run.py"]
    assert fake.stub_seen["push"] is True and not any(v for k, v in fake.stub_seen.items() if k != "push")
    assert (tmp_path / "wd" / "work" / "scripts" / "verification_primitives.py").read_bytes() == b"REAL\n"
    assert (tmp_path / "wd" / "work" / ".git" / "batch-sim-run.py").read_bytes() == bs.RUN_WRAPPER.encode("utf-8")
    assert lines == _stepline(FULL_STEPS + ["push"]) + ["BATCH_SIM RUN rc=0 stop=END"]
    spec = bs.read_prompt(path)[2]
    assert lines == bs.expected_production_log(spec, True)


def test_g5b2_a_runner_update_batch_is_run_a_second_time_after_its_stop(tmp_path):
    fake = Fake(tmp_path)
    cut = FULL_STEPS.index("apply") + 1
    fake.run_plan = [(FULL_STEPS[:cut], "RUNNER_UPDATED"), (FULL_STEPS[cut:] + ["push"], "END")]
    sim, lines = _sim(tmp_path, fake)
    path = _prompt(tmp_path, via_run=True, runner_update=True)
    sim.production(path)
    assert fake.runner_steps() == FULL_STEPS + ["push"] and fake.run_invocations == 2
    assert lines == (_stepline(FULL_STEPS[:cut]) + ["BATCH_SIM RUN rc=5 stop=RUNNER_UPDATED"]
                     + _stepline(FULL_STEPS[cut:] + ["push"]) + ["BATCH_SIM RUN rc=0 stop=END"])
    assert lines == bs.expected_production_log(bs.read_prompt(path)[2], True)
    assert fake.stub_seen["push"] is True


def test_g5b2_a_runner_stop_in_a_batch_that_does_not_update_the_runner_fails_the_rehearsal(tmp_path):
    fake = Fake(tmp_path)
    fake.run_plan = [(FULL_STEPS[:4], "RUNNER_UPDATED")]
    sim, lines = _sim(tmp_path, fake)
    assert _code(sim.production, _prompt(tmp_path, via_run=True)) == "STEP_FAILED_RUN"
    assert lines[-1] == "BATCH_SIM RUN rc=5 stop=RUNNER_UPDATED" and fake.run_invocations == 1


def test_g5b2_a_second_runner_stop_is_not_accepted(tmp_path):
    fake = Fake(tmp_path)
    cut = FULL_STEPS.index("apply") + 1
    fake.run_plan = [(FULL_STEPS[:cut], "RUNNER_UPDATED"), (["focused"], "RUNNER_UPDATED")]
    sim, _ = _sim(tmp_path, fake)
    assert _code(sim.production, _prompt(tmp_path, via_run=True, runner_update=True)) == "STEP_FAILED_RUN"


def test_g5b2_a_failing_step_inside_run_is_reported_with_its_s1_code(tmp_path):
    fake = Fake(tmp_path, steps={(TASK, "focused"): (1, "noise secret-looking text\nS1 FOCUSED_NONZERO | step focused\n")})
    fake.run_plan = [(FULL_STEPS + ["push"], "END")]
    sim, lines = _sim(tmp_path, fake)
    assert _code(sim.production, _prompt(tmp_path, via_run=True)) == "STEP_FAILED_FOCUSED_FOCUSED_NONZERO"
    assert lines[-2:] == ["BATCH_SIM S1 FOCUSED_NONZERO", "BATCH_SIM RUN rc=1 stop=STEP_FAILED"]
    assert not any("secret" in line for line in lines)
    assert (tmp_path / "wd" / "work" / "scripts" / "verification_primitives.py").read_bytes() == b"REAL\n"


def test_g5b2_a_bundle_batch_is_rehearsed_step_by_step_and_says_so(tmp_path):
    fake = Fake(tmp_path)
    sim, lines = _sim(tmp_path, fake)
    path = _prompt(tmp_path, via_run=True, bundle=True)
    sim.production(path)
    assert fake.run_invocations == 0 and fake.runner_steps() == FULL_STEPS + ["push"]
    assert lines[-2:] == ["BATCH_SIM RUN NOT_TESTED", "BATCH_SIM POST_PUSH_BUNDLE NOT_TESTED"]
    assert lines == bs.expected_production_log(bs.read_prompt(path)[2], True)


def test_g5b2_a_run_promotion_uses_the_command_line_run_inside_the_stand_in(tmp_path):
    fake = Fake(tmp_path)
    fake.run_plan = [(list(bs.PROMOTION_STEPS), "END")]
    sim, lines = _sim(tmp_path, fake)
    sim.promotion(_prompt(tmp_path, kind="promotion", via_run=True))
    assert fake.runner_steps() == ["run"] + list(bs.PROMOTION_STEPS) and fake.run_invocations == 1
    assert all(fake.stub_seen[s] for s in bs.PROMOTION_STEPS)
    assert lines[-1] == "BATCH_SIM RUN rc=0 stop=END"


def test_g5b2_only_a_prompt_that_lists_its_own_run_command_is_rehearsed_with_run():
    head = b"x\npython scripts/batch_runner.py --task-id T-1 run\n<<<BEGIN BATCH_SPEC_JSON>>>\n"
    assert bs.prompt_uses_run("T-1", head) is True
    assert bs.prompt_uses_run("T-2", head) is False
    assert bs.prompt_uses_run("T-1", b"x\npython scripts/batch_runner.py --task-id T-1 preflight\n<<<BEGIN BATCH_SPEC_JSON>>>\n") is False
    # a mention after the machine blocks never counts
    assert bs.prompt_uses_run("T-1", b"x\n<<<BEGIN BATCH_SPEC_JSON>>>\nscripts/batch_runner.py --task-id T-1 run\n") is False
    assert bs.prompt_uses_run("T-1", b"\xff\xfe") is False


def test_g5b2_the_expected_rehearsal_log_follows_the_batch_kind():
    plain = {"kind": "production", "native_preview": True, "e24": False, "focused": None}
    steps = list(bs.production_steps(plain)) + ["push"]
    assert bs.expected_production_log(plain, False) == _stepline(steps)
    assert bs.expected_production_log(plain, True) == _stepline(steps) + ["BATCH_SIM RUN rc=0 stop=END"]
    update = dict(plain, runner_update=True)
    log = bs.expected_production_log(update, True)
    assert log.count("BATCH_SIM RUN rc=5 stop=RUNNER_UPDATED") == 1
    assert log[log.index("BATCH_SIM STEP apply rc=0") + 1] == "BATCH_SIM RUN rc=5 stop=RUNNER_UPDATED"
    bundle = dict(plain, bundle_output=True)
    assert bs.expected_production_log(bundle, False)[-1] == "BATCH_SIM POST_PUSH_BUNDLE NOT_TESTED"
    assert bs.expected_production_log(bundle, True)[-2:] == ["BATCH_SIM RUN NOT_TESTED", "BATCH_SIM POST_PUSH_BUNDLE NOT_TESTED"]


def test_g5b2_a_runner_stop_line_with_another_exit_code_is_a_failure_not_a_second_run(tmp_path):
    # Only the documented pair (the RUNNER_UPDATED line and exit code 5) allows the second run.
    fake = Fake(tmp_path)
    cut = FULL_STEPS.index("apply") + 1
    fake.run_plan = [(FULL_STEPS[:cut], "RUNNER_UPDATED", 1), (FULL_STEPS[cut:] + ["push"], "END")]
    sim, lines = _sim(tmp_path, fake)
    assert _code(sim.production, _prompt(tmp_path, via_run=True, runner_update=True)) == "STEP_FAILED_RUN"
    assert fake.run_invocations == 1 and lines[-1] == "BATCH_SIM RUN rc=1 stop=RUNNER_UPDATED"


# --- Q2 Option A: --winemu-receipt reuses focused result via native w2_focused=False ------------

def test_q2_winemu_receipt_validation_and_staging(tmp_path, monkeypatch):
    import affected_tests as af

    src, base = _source_with_commit(tmp_path)
    _w(src / "docs" / "A.md", b"base\n")
    _git_real(str(src), "add", "docs/A.md")
    _git_real(str(src), "commit", "-q", "-m", "add doc")
    base = _git_real(str(src), "rev-parse", "HEAD")

    wt = tmp_path / "wt"
    _w(wt / "docs" / "A.md", b"changed\n")
    tree_oid = af.compute_author_tree_oid(src, base, ["docs/A.md"], worktree_root=wt)
    spec = {
        "base_oid": base,
        "focused": {"pytest_args": ["-q", "-rs", "scripts/tests/test_a.py"], "limit_sec": 120},
        "w2_focused": False,
        "authors": {"docs/A.md": {"source": {"kind": "block"}}},
    }
    wrec = af.build_winemu_receipt(
        base_oid=base,
        author_tree_oid=tree_oid,
        author_paths=["docs/A.md"],
        pytest_args=["-q", "-rs", "scripts/tests/test_a.py"],
        parsed_candidate={"tests": 2, "failures": 0, "errors": 0, "junit_sha256": "a" * 64, "elapsed_sec": 1.0},
    )
    rp = af.write_winemu_receipt(tmp_path / "winemu-candidate-receipt.json", wrec)
    monkeypatch.setattr(bs.batch_runner, "build_authors", lambda s, sp, ln: {"docs/A.md": "changed\n"})
    monkeypatch.setattr(bs.batch_runner, "prompt_lines", lambda d: [])

    sim = bs.Sim(str(src), str(tmp_path / "wd_ok"), "utf8", out=lambda _ln: None, winemu_receipt=str(rp))
    (Path(sim.work) / ".git").mkdir(parents=True)
    doc = sim._verify_and_stage_winemu_receipt(spec, b"prompt")
    assert doc["author_tree_oid"] == tree_oid
    assert (Path(sim.work) / ".git" / "batch-sim-winemu-receipt.json").read_bytes() == rp.read_bytes()

    # Reject quick_gate4 conflict, focused=None, and missing w2_focused=False
    sim_q = bs.Sim(str(src), str(tmp_path / "wd_q"), "utf8", out=lambda _ln: None, quick_gate4=True, winemu_receipt=str(rp))
    assert _code(sim_q._verify_and_stage_winemu_receipt, spec, b"p") == "WINEMU_RECEIPT_CONFLICT_QUICK_GATE4"
    sim_nf = bs.Sim(str(src), str(tmp_path / "wd_nf"), "utf8", out=lambda _ln: None, winemu_receipt=str(rp))
    assert _code(sim_nf._verify_and_stage_winemu_receipt, {**spec, "focused": None}, b"p") == "WINEMU_RECEIPT_NO_FOCUSED"
    sim_nw2 = bs.Sim(str(src), str(tmp_path / "wd_nw2"), "utf8", out=lambda _ln: None, winemu_receipt=str(rp))
    assert _code(sim_nw2._verify_and_stage_winemu_receipt, {**spec, "w2_focused": True}, b"p") == "WINEMU_RECEIPT_REQUIRES_W2_FOCUSED"

    # Reject kind=affected and tampered tree OID
    bad_kind = af.write_winemu_receipt(tmp_path / "bad_kind.json", {**wrec, "kind": "affected"})
    sim_bk = bs.Sim(str(src), str(tmp_path / "wd_bk"), "utf8", out=lambda _ln: None, winemu_receipt=str(bad_kind))
    assert _code(sim_bk._verify_and_stage_winemu_receipt, spec, b"p") == "WINEMU_RECEIPT_INVALID_WINEMU_RECEIPT_KIND_MISMATCH"
    bad_tree = af.write_winemu_receipt(tmp_path / "bad_tree.json", {**wrec, "author_tree_oid": "9" * 40})
    sim_bt = bs.Sim(str(src), str(tmp_path / "wd_bt"), "utf8", out=lambda _ln: None, winemu_receipt=str(bad_tree))
    assert _code(sim_bt._verify_and_stage_winemu_receipt, spec, b"p") == "WINEMU_RECEIPT_INVALID_WINEMU_RECEIPT_AUTHOR_TREE_OID_MISMATCH"


def test_q2_run_wrapper_and_run_steps_reuse_receipt_without_step_focused(tmp_path):
    # RUN_WRAPPER execution against stubbed batch_runner verifies SIM_ROOT_ENV scoping and printed marker
    work = tmp_path / "w"
    (work / "scripts").mkdir(parents=True)
    (work / ".git").mkdir(parents=True)
    _w(work / ".git" / "batch-sim-winemu-receipt.json", json.dumps({"author_tree_oid": "c" * 40}).encode("utf-8"))
    _w(
        work / "scripts" / "batch_runner.py",
        (
            "import os\n"
            "SIM_ROOT_ENV = 'HHAI_BATCH_SIM_ROOT'\n"
            "def _git_idle_check(b): raise AssertionError('idle should be bypassed')\n"
            "def _spawn_step(root, task, step):\n"
            "    print(f'SEEN {step} sim={os.environ.get(SIM_ROOT_ENV)!r}', flush=True)\n"
            "    return 0\n"
            "def run_all(root, task, spawn, idle):\n"
            "    assert idle('b') == 'GIT_IDLE_OK'\n"
            "    for st in ('preflight', 'native_preview', 'apply', 'generate'):\n"
            "        assert spawn(root, task, st) == 0\n"
            "    print('RUN_END STATE=COMPLETE TIMING_RC=0', flush=True)\n"
            "    return 0\n"
        ).encode("utf-8"),
    )
    _w(work / ".git" / "batch-sim-run.py", bs.RUN_WRAPPER.encode("utf-8"))
    env = dict(os.environ)
    env["HHAI_BATCH_SIM_ROOT"] = str(tmp_path / "simroot")
    res = subprocess.run([sys.executable, "-B", ".git/batch-sim-run.py", "T-Q2"], cwd=str(work), env=env, capture_output=True, text=True, check=True)
    assert "SEEN preflight sim=None" in res.stdout
    assert "SEEN native_preview sim=" in res.stdout and "simroot" in res.stdout
    assert "SEEN apply sim=None" in res.stdout
    assert "SEEN generate sim=None" in res.stdout
    assert "FOCUSED_REUSED_RECEIPT task=T-Q2 author_tree_oid=" + "c" * 40 in res.stdout

    # run_steps fallback pops SIM_ROOT_ENV and logs BATCH_SIM FOCUSED_REUSED_RECEIPT
    fake = Fake(tmp_path)
    sim, lines = _sim(tmp_path, fake)
    _w(Path(sim.work) / "scripts" / "verification_primitives.py", b"REAL\n")
    sim._verified_winemu_receipt = {"author_tree_oid": "d" * 40}
    sim.run_steps("T-Q2", ["apply", "focused", "generate"])
    assert fake.runner_steps() == ["apply", "generate"]
    assert bs.batch_runner.SIM_ROOT_ENV not in sim.env
    assert "BATCH_SIM FOCUSED_REUSED_RECEIPT task=T-Q2 author_tree_oid=" + "d" * 40 in lines


def test_b2_auto_resume_capability_split_and_wrapper(tmp_path):
    """Q1 / TD-228: batch_sim splits expected log and run_through by Base runner auto_resume capability."""
    plain = {"kind": "production", "native_preview": True, "e24": False, "focused": None}
    steps = list(bs.production_steps(plain)) + ["push"]
    update = dict(plain, runner_update=True)
    assert bs.expected_production_log(update, True, base_auto_resume=False).count(
        "BATCH_SIM RUN rc=5 stop=RUNNER_UPDATED"
    ) == 1
    assert bs.expected_production_log(update, True, base_auto_resume=True) == (
        _stepline(steps) + ["BATCH_SIM RUN rc=0 stop=END"]
    )

    # Base runner declaring RUNNER_CAPABILITIES = ('auto_resume',) runs once to END
    fake_new = Fake(tmp_path / "new")
    fake_new.state["blobs"][br.RUNNER_REL] = b"RUNNER_CAPABILITIES = ('auto_resume',)\n"
    fake_new.run_plan = [(FULL_STEPS + ["push"], "END")]
    sim_new, lines_new = _sim(tmp_path / "new", fake_new)
    path_new = _prompt(tmp_path / "new", via_run=True, runner_update=True)
    sim_new.production(path_new)
    assert fake_new.run_invocations == 1
    assert lines_new == _stepline(FULL_STEPS + ["push"]) + ["BATCH_SIM RUN rc=0 stop=END"]

    # New Base runner unexpectedly stopping with RUNNER_UPDATED fails (no 2nd invocation)
    fake_bad = Fake(tmp_path / "bad")
    fake_bad.state["blobs"][br.RUNNER_REL] = b"RUNNER_CAPABILITIES = ('auto_resume',)\n"
    fake_bad.run_plan = [(FULL_STEPS[:4], "RUNNER_UPDATED")]
    sim_bad, _ = _sim(tmp_path / "bad", fake_bad)
    assert _code(sim_bad.production, _prompt(tmp_path / "bad", via_run=True, runner_update=True)) == "STEP_FAILED_RUN"
    assert fake_bad.run_invocations == 1

    # _base_supports_auto_resume passes merge=False and fails closed (strict bool False) on rc!=0 or empty blob
    seen_merge = []
    orig_sh = sim_bad.sh
    sim_bad.sh = lambda *a, **kw: (seen_merge.append(kw.get("merge")) or orig_sh(*a, **kw))
    assert sim_bad._base_supports_auto_resume(BASE) is True
    assert seen_merge == [False]
    sim_bad.sh = lambda *a, **kw: (1, b"RUNNER_CAPABILITIES = ('auto_resume',)\n")
    assert sim_bad._base_supports_auto_resume(BASE) is False
    sim_bad.sh = lambda *a, **kw: (0, b"")
    assert sim_bad._base_supports_auto_resume(BASE) is False
    sim_bad.sh = orig_sh

    # run_through strict checks: update=False with base_auto_resume=True uses normal loop;
    # update=True & base_auto_resume=True rejects non-zero rc, non-END stop, or non-None s1
    for label, rc_val, stop_val, s1_val in (
        ("bad_rc", 1, "END", None),
        ("bad_stop", 0, "RUNNER_UPDATED", None),
        ("bad_s1", 0, "END", "PUSH_FAILED"),
    ):
        sim_bad.run_command = lambda *a: (rc_val, f"RUN_END STATE=COMPLETE\n")
        sim_bad.report_run = lambda t, r, o, _st=stop_val, _s1=s1_val: (_st, "push", _s1)
        assert _code(sim_bad.run_through, "T-STRICT", update, True, base_auto_resume=True).startswith("STEP_FAILED_PUSH"), label
    sim_bad.run_command = lambda *a: (0, "")
    sim_bad.report_run = lambda t, r, o: ("END", None, None)
    sim_bad.run_through("T-PLAIN", plain, True, base_auto_resume=True)
    # Default base_auto_resume=False takes legacy 2-attempt RUNNER_UPDATED path
    seen_calls = []
    sim_bad.run_command = lambda *a: (seen_calls.append(1), (5 if len(seen_calls) == 1 else 0, ""))[1]
    sim_bad.report_run = lambda t, r, o: ("RUNNER_UPDATED", "apply", None) if r == 5 else ("END", None, None)
    sim_bad.run_through("T-LEGACY", update, True)
    assert len(seen_calls) == 2

    # Non-runner_update never retries RUNNER_UPDATED; wrong stop never retries; second RUNNER_UPDATED raises STEP_FAILED_APPLY
    for label, sp_obj, stops, want_calls, want_err in (
        ("plain_no_retry", plain, [("RUNNER_UPDATED", "apply", None)], 1, "STEP_FAILED_APPLY"),
        ("wrong_stop", update, [("HALTED", "apply", None)], 1, "STEP_FAILED_APPLY"),
        ("twice_fails_apply", update, [("RUNNER_UPDATED", "apply", None), ("RUNNER_UPDATED", "apply", None)], 2, "STEP_FAILED_APPLY"),
    ):
        cnt = []
        sim_bad.run_command = lambda *a, _c=cnt: (_c.append(1), (5, ""))[1]
        sim_bad.report_run = lambda t, r, o, _st=stops, _c=cnt: _st[len(_c) - 1]
        assert _code(sim_bad.run_through, label, sp_obj, True, base_auto_resume=False) == want_err, label
        assert len(cnt) == want_calls, label

    # RUN_WRAPPER forwards timeout, runner_resumed, total_timeout, and resume_spawn when auto_resume declared
    work = tmp_path / "wrap"
    (work / "scripts").mkdir(parents=True)
    (work / ".git").mkdir(parents=True)
    _w(
        work / "scripts" / "batch_runner.py",
        (
            "RUNNER_CAPABILITIES = ('auto_resume',)\n"
            "RUN_TOTAL_TIMEOUT_SECONDS = 14400\n"
            "SIM_ROOT_ENV = 'HHAI_BATCH_SIM_ROOT'\n"
            "class Halt(Exception): pass\n"
            "class StepTimeoutError(Exception):\n"
            "    def __init__(self, s, l, k): self.s, self.l, self.k = s, l, k\n"
            "def _git_idle_check(b): return 'GIT_IDLE_OK'\n"
            "def _spawn_step(root, task, step, timeout=None):\n"
            "    print(f'STEP {step} timeout={timeout}', flush=True)\n"
            "    return 0\n"
            "def _run_streaming_bounded(cmd, cwd, timeout):\n"
            "    print('RESUME_CMD ' + ' '.join(cmd[1:]), flush=True)\n"
            "    return type('R', (), {'launch_error': None, 'timed_out': False, 'returncode': 0, 'kill_status': 'NOT_NEEDED'})()\n"
            "def run_all(root, task, spawn, idle, *, runner_resumed=False, total_timeout=0, resume_spawn=None):\n"
            "    assert spawn(root, task, 'apply', timeout=123) == 0\n"
            "    assert runner_resumed is True and total_timeout == 99.5\n"
            "    assert resume_spawn(root, task, 50.0, 200.0) == 0\n"
            "    return 0\n"
        ).encode("utf-8"),
    )
    _w(work / ".git" / "batch-sim-run.py", bs.RUN_WRAPPER.encode("utf-8"))
    res = subprocess.run(
        [sys.executable, "-B", ".git/batch-sim-run.py", "T-AR", "--runner-resumed", "--run-budget-sec", "99.5"],
        cwd=str(work), capture_output=True, text=True, check=True,
    )
    assert "STEP apply timeout=123" in res.stdout
    assert "RESUME_CMD .git/batch-sim-run.py T-AR --runner-resumed --run-budget-sec 50.000" in res.stdout

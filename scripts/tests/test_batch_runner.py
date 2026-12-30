# -*- coding: utf-8 -*-
"""
scripts/tests/test_batch_runner.py

Negative and positive controls for scripts/batch_runner.py (B-107 canonical batch runner).
Covers block parsing, batch spec validation, step derivation, the control state machine,
unique-anchor application and the pre-write hash gate, stdout-only path parsing while git
prints CRLF warnings on stderr, bounded execution that terminates a whole process tree, safe
author paths (no drive letter, colon or unsafe segment; reads and writes stay inside the work tree)
the generate step checking authors before any generator runs, and the must-read closure (derived list,
blob hashes at the binding commit, unmapped rule files, and the preflight comparison with MUST_READ_JSON).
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

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import batch_runner as br  # noqa: E402

BASE = "a" * 40
TASK = "UNIT-BATCH-261008"
GEN = list(br.GENERATED)


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def prompt(blocks):
    parts = ["header line"]
    for name, body in blocks.items():
        parts.append("<<<BEGIN " + name + ">>>")
        parts.append(body if isinstance(body, str) else json.dumps(body, ensure_ascii=False))
        parts.append("<<<END " + name + ">>>")
    parts.append("tail line")
    return "\n".join(parts) + "\n"


def lines_of(text):
    return br.prompt_lines(text.encode("utf-8"))


def production_spec(**over):
    authors = {
        "docs/a.md": {"source": {"kind": "base"}, "sha256": "0" * 64},
        "scripts/new_tool.py": {"source": {"kind": "block", "name": "NEW_TOOL_PY"}, "sha256": sha("print(1)\n")},
    }
    spec = {
        "schema_version": 1, "task_id": TASK, "kind": "production", "base_oid": BASE,
        "branch": "batch/unit-batch-261008", "commit_message": "Unit: batch", "e24": True, "focused": None,
        "start": {"mode": "clean"}, "authors": authors,
        "ops": [{"path": "docs/a.md", "old": "x", "new": "y"}],
    }
    spec.update(over)
    return spec


def production_blocks(spec):
    allowed = sorted(set(spec["authors"]) | set(GEN))
    return {
        "BATCH_SPEC_JSON": spec,
        "PLAN_JSON": {"task_id": TASK, "base_oid": BASE, "allowed_paths": list(allowed), "required_paths": list(allowed)},
        "ALLOWED_SCOPE_JSON": {"schema_version": 1, "allowed_scope": list(allowed)},
        "E24_EVIDENCE_JSON": {"schema_version": 1, "base_oid": BASE, "mode": "REQUIRED", "queries": [], "results": []},
        "NEW_TOOL_PY": "print(1)",
    }


def halt_code(fn, *args):
    with pytest.raises(br.Halt) as exc:
        fn(*args)
    return str(exc.value)


# --- blocks -----------------------------------------------------------------

def test_extract_block_requires_exactly_one_pair_and_normalizes_crlf():
    text = prompt({"X_JSON": '{"k": 1}'}).replace("\n", "\r\n")
    lines = br.prompt_lines(text.encode("utf-8"))
    assert br.block_json(lines, "X_JSON") == {"k": 1}
    dup = lines_of(prompt({"X_JSON": "{}"}) + "<<<BEGIN X_JSON>>>\n{}\n<<<END X_JSON>>>\n")
    assert halt_code(br.extract_block, dup, "X_JSON") == "BLOCK_BOUNDARY_INVALID"
    assert halt_code(br.extract_block, lines_of("no blocks\n"), "X_JSON") == "BLOCK_BOUNDARY_INVALID"
    assert halt_code(br.block_json, lines_of(prompt({"X_JSON": "{not json"})), "X_JSON") == "BLOCK_JSON_INVALID"
    assert halt_code(br.extract_block, lines_of("x\n"), "bad-name") == "BLOCK_NAME_INVALID"


# --- spec -------------------------------------------------------------------

def test_production_spec_valid_and_steps_follow_spec():
    spec = br.load_spec(lines_of(prompt(production_blocks(production_spec()))), TASK)
    assert br.derive_steps(spec) == ["preflight", "setup", "e24", "apply", "generate", "precommit", "stage",
                                     "commit", "postcommit", "push"]
    focused = production_spec(e24=False, focused={"pytest_args": ["scripts/tests/x.py", "-q"], "limit_sec": 900})
    spec2 = br.load_spec(lines_of(prompt(production_blocks(focused))), TASK)
    assert br.derive_steps(spec2) == ["preflight", "setup", "apply", "focused", "generate", "precommit", "stage",
                                      "commit", "postcommit", "push"]
    assert br.allowed_paths(spec2) == sorted(["docs/a.md", "scripts/new_tool.py"] + GEN)


@pytest.mark.parametrize("mutate,code", [
    (lambda s: s.update(task_id="OTHER-TASK"), "SPEC_TASK_MISMATCH"),
    (lambda s: s.update(base_oid="abc"), "SPEC_BASE_INVALID"),
    (lambda s: s.update(kind="other"), "SPEC_KIND_INVALID"),
    (lambda s: s.update(branch="main"), "SPEC_BRANCH_INVALID"),
    (lambda s: s.update(commit_message="two\nlines"), "SPEC_MESSAGE_INVALID"),
    (lambda s: s["authors"].update({"../escape.md": {"source": {"kind": "base"}, "sha256": "0" * 64}}), "SPEC_AUTHOR_PATH_INVALID"),
    (lambda s: s["authors"].update({GEN[0]: {"source": {"kind": "base"}, "sha256": "0" * 64}}), "SPEC_AUTHOR_PATH_INVALID"),
    (lambda s: s["authors"].update({".git/x": {"source": {"kind": "base"}, "sha256": "0" * 64}}), "SPEC_AUTHOR_PATH_INVALID"),
    (lambda s: s["authors"]["docs/a.md"].update(sha256="zz"), "SPEC_AUTHOR_HASH_INVALID"),
    (lambda s: s["authors"]["docs/a.md"].update(source={"kind": "keep"}), "SPEC_SOURCE_INVALID"),
    (lambda s: s["authors"]["docs/a.md"].update(source={"kind": "block", "name": "PLAN_JSON"}), "SPEC_SOURCE_INVALID"),
    (lambda s: s["authors"]["docs/a.md"].update(source={"kind": "shell"}), "SPEC_SOURCE_INVALID"),
    (lambda s: s.update(ops=[{"path": "docs/unknown.md", "old": "x", "new": "y"}]), "SPEC_OPS_INVALID"),
    (lambda s: s.update(ops=[{"path": "docs/a.md", "old": "", "new": "y"}]), "SPEC_OPS_INVALID"),
    (lambda s: s.update(focused={"pytest_args": [], "limit_sec": 900}), "SPEC_FOCUSED_INVALID"),
    (lambda s: s.update(start={"mode": "adopt"}), "SPEC_START_INVALID"),
])
def test_production_spec_rejections(mutate, code):
    spec = production_spec()
    blocks = production_blocks(spec)
    mutate(spec)
    assert halt_code(br.load_spec, lines_of(prompt(blocks)), TASK) == code


def test_plan_and_scope_must_pair_with_authors_and_generators():
    spec = production_spec()
    blocks = production_blocks(spec)
    blocks["PLAN_JSON"]["allowed_paths"] = blocks["PLAN_JSON"]["allowed_paths"][:-1]
    assert halt_code(br.load_spec, lines_of(prompt(blocks)), TASK) == "PLAN_SCOPE_MISMATCH"
    blocks = production_blocks(spec)
    blocks["ALLOWED_SCOPE_JSON"]["allowed_scope"].append("docs/extra.md")
    assert halt_code(br.load_spec, lines_of(prompt(blocks)), TASK) == "E24_SCOPE_MISMATCH"
    blocks = production_blocks(spec)
    blocks["E24_EVIDENCE_JSON"]["base_oid"] = "b" * 40
    assert halt_code(br.load_spec, lines_of(prompt(blocks)), TASK) == "E24_BINDING_DRIFT"


def test_adopt_mode_requires_start_branch_and_matching_keep_hashes():
    spec = production_spec()
    spec["authors"]["scripts/new_tool.py"]["source"] = {"kind": "keep"}
    keep_hash = spec["authors"]["scripts/new_tool.py"]["sha256"]
    spec["start"] = {"mode": "adopt", "start_branch": "batch/earlier-261008", "adopt_hashes": {"scripts/new_tool.py": keep_hash}}
    assert br.load_spec(lines_of(prompt(production_blocks(spec))), TASK)["start"]["mode"] == "adopt"
    spec["start"]["adopt_hashes"]["scripts/new_tool.py"] = "1" * 64
    assert halt_code(br.load_spec, lines_of(prompt(production_blocks(spec))), TASK) == "SPEC_START_INVALID"


def test_promotion_spec_and_steps():
    ptask = "PROMOTE-UNIT-BATCH-261008"
    spec = {"schema_version": 1, "task_id": ptask, "kind": "promotion", "base_oid": BASE,
            "candidate_oid": "c" * 40, "candidate_branch": "batch/unit-batch-261008"}
    loaded = br.load_spec(lines_of(prompt({"BATCH_SPEC_JSON": spec})), ptask)
    assert br.derive_steps(loaded) == ["preflight", "verify", "promote", "postmain"]
    spec["candidate_oid"] = BASE
    assert halt_code(br.load_spec, lines_of(prompt({"BATCH_SPEC_JSON": spec})), ptask) == "SPEC_CANDIDATE_INVALID"


# --- branch and TASK_ID must correspond (the lowercase branch is not a free field) --------------------

@pytest.mark.parametrize("branch", [
    "batch/unit-batch-r1-261008",   # revision number left behind after a rename
    "batch/unit-batch-261009",      # date drift
    "batch/other-batch-261008",     # different slice
    "batch/unit-batch-261008-x",    # extra suffix
])
def test_production_branch_must_equal_batch_slash_lowercase_task_id(branch):
    spec = production_spec(branch=branch)
    assert halt_code(br.load_spec, lines_of(prompt(production_blocks(spec))), TASK) == "SPEC_BRANCH_TASK_MISMATCH"


def test_production_branch_derivation_is_the_single_accepted_value():
    assert br.production_branch_for_task(TASK) == "batch/unit-batch-261008"
    spec = production_spec(branch=br.production_branch_for_task(TASK))
    assert br.load_spec(lines_of(prompt(production_blocks(spec))), TASK)["branch"] == "batch/unit-batch-261008"


@pytest.mark.parametrize("task,branch,ok", [
    ("PROMOTE-UNIT-BATCH-261008", "batch/unit-batch-261008", True),
    ("PROMOTE-UNIT-BATCH-R2-261008", "batch/unit-batch-r1-261008", False),   # production id renamed, branch not
    ("PROMOTE-UNIT-BATCH-261008", "batch/unit-batch-261009", False),
    ("UNIT-BATCH-261008", "batch/unit-batch-261008", False),                 # promotion without the PROMOTE- prefix
    ("promote-unit-batch-261008", "batch/unit-batch-261008", False),         # the comparison is case-sensitive
    ("PROMOTE-UNIT-BATCH-1-261008", "batch/unit-batch.1-261008", True),      # a dot in the branch maps to a dash
])
def test_promotion_task_id_must_follow_candidate_branch(task, branch, ok):
    spec = {"schema_version": 1, "task_id": task, "kind": "promotion", "base_oid": BASE,
            "candidate_oid": "c" * 40, "candidate_branch": branch}
    lines = lines_of(prompt({"BATCH_SPEC_JSON": spec}))
    if ok:
        assert br.load_spec(lines, task)["candidate_branch"] == branch
    else:
        assert halt_code(br.load_spec, lines, task) == "SPEC_BRANCH_TASK_MISMATCH"


def test_promotion_task_for_branch_derives_the_promotion_task_id():
    assert br.promotion_task_for_branch("batch/b117-g5-x-r2-261114") == "PROMOTE-B117-G5-X-R2-261114"
    assert br.promotion_task_for_branch("batch/a.b-261114") == "PROMOTE-A-B-261114"


# --- control ------------------------------------------------------------------

def test_control_enforces_order_uniqueness_binding_and_lock():
    steps = ["preflight", "verify", "promote", "postmain"]
    c = {"task_id": TASK, "prompt_sha256": "p", "runner_sha256": "r", "done": [], "halted": None}
    assert br.check_control(c, TASK, "p", "r", steps, "preflight") == "OK"
    assert halt_code(br.check_control, c, TASK, "p", "r", steps, "verify") == "STEP_ORDER_VIOLATION"
    c["done"] = ["preflight"]
    assert halt_code(br.check_control, c, TASK, "p", "r", steps, "preflight") == "STEP_ORDER_VIOLATION"
    assert br.check_control(c, TASK, "p", "r", steps, "verify") == "OK"
    assert halt_code(br.check_control, c, TASK, "p2", "r", steps, "verify") == "CONTROL_BINDING_DRIFT"
    assert halt_code(br.check_control, c, TASK, "p", "r2", steps, "verify") == "CONTROL_BINDING_DRIFT"
    c["halted"] = "verify:MAIN_DRIFT"
    assert br.check_control(c, TASK, "p", "r", steps, "verify") == "HALTED"


# --- author content ---------------------------------------------------------------

def test_apply_ops_requires_unique_anchor():
    texts = {"f": "alpha beta alpha\n"}
    assert halt_code(br.apply_ops, dict(texts), [{"path": "f", "old": "alpha", "new": "x"}]) == "ANCHOR_NOT_UNIQUE"
    assert halt_code(br.apply_ops, dict(texts), [{"path": "f", "old": "gamma", "new": "x"}]) == "ANCHOR_NOT_UNIQUE"
    assert br.apply_ops(dict(texts), [{"path": "f", "old": "beta", "new": "BETA"}])["f"] == "alpha BETA alpha\n"


def test_build_authors_rejects_hash_mismatch_before_any_write(tmp_path):
    spec = {"base_oid": BASE, "authors": {"tool.py": {"source": {"kind": "block", "name": "TOOL_PY"}, "sha256": sha("ok\n")}},
            "ops": []}
    lines = lines_of(prompt({"TOOL_PY": "ok"}))
    assert br.build_authors(str(tmp_path), spec, lines) == {"tool.py": "ok\n"}
    spec["authors"]["tool.py"]["sha256"] = sha("other\n")
    assert halt_code(br.build_authors, str(tmp_path), spec, lines) == "PREWRITE_HASH_MISMATCH"
    assert not (tmp_path / "tool.py").exists()


# --- git output parsing --------------------------------------------------------------

def _git(repo, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=repo,
                          check=True, capture_output=True)


def test_changed_paths_ignore_crlf_warning_on_stderr(tmp_path):
    repo = str(tmp_path)
    _git(repo, "init", "-q")
    (tmp_path / ".gitattributes").write_bytes(b"* text=auto eol=lf\n")
    (tmp_path / "gen.json").write_bytes(b'{\n  "a": 1\n}\n')
    _git(repo, "add", ".gitattributes", "gen.json")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    (tmp_path / "gen.json").write_bytes(b'{\r\n  "a": 2\r\n}\r\n')
    (tmp_path / "new file.txt").write_bytes(b"x\n")
    merged = subprocess.run(["git", "diff", "--name-only", base], cwd=repo, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT).stdout.decode("utf-8", "replace")
    assert "CRLF will be replaced by LF" in merged, "negative control: the warning must actually occur on stderr"
    assert br.changed_paths(repo, base) == ["gen.json", "new file.txt"]


# --- bounded execution (shared primitive: scripts/bounded_process.py) ---------------------

def _bounded_batch(tmp_path, monkeypatch):
    batch = br.Batch.__new__(br.Batch)
    batch.root, batch.task_id = str(tmp_path), TASK
    monkeypatch.setattr(batch, "artifact", lambda suffix: suffix)
    return batch


def test_runner_has_no_private_process_code():
    # Convergence guard: the runner launches bounded steps only through bounded_process.run_bounded.
    source = open(br.__file__, encoding="utf-8").read()
    assert not hasattr(br, "bounded_run") and not hasattr(br, "kill_tree")
    assert "Popen(" not in source and "killpg" not in source and "taskkill" not in source
    import bounded_process
    assert br.run_bounded is bounded_process.run_bounded


def test_bounded_writes_record_and_reports_exit_code(tmp_path, monkeypatch, capsys):
    batch = _bounded_batch(tmp_path, monkeypatch)
    with pytest.raises(br.Halt) as exc:
        batch.bounded("FOCUSED", ["-c", "import sys; print('done'); sys.stderr.write('err\\n'); sys.exit(3)"], 60)
    assert str(exc.value) == "FOCUSED_NONZERO"
    record = (tmp_path / "bounded-focused.txt").read_text(encoding="utf-8")
    assert "done" in record and "err" in record, "stdout and stderr are both kept in the step record"
    assert "BOUNDED_EXIT FOCUSED code=3 | (summary withheld)" in capsys.readouterr().out
    (tmp_path / "ok").mkdir()
    _bounded_batch(tmp_path / "ok", monkeypatch).bounded("FOCUSED", ["-c", "print('7 passed in 0.10s')"], 60)
    assert "BOUNDED_EXIT FOCUSED code=0 | 7 passed in 0.10s" in capsys.readouterr().out


def test_bounded_passes_runner_environment_and_merges_output(tmp_path, monkeypatch):
    seen = {}

    import bounded_process

    def fake(cmd, cwd, timeout, env=None, merge_stderr=False, **kw):
        seen.update(cmd=cmd, cwd=cwd, timeout=timeout, env=env, merge=merge_stderr)
        return bounded_process.BoundedResult(0, False, None, b"1 passed in 0.01s\n", b"", "NOT_NEEDED")

    monkeypatch.setattr(br, "run_bounded", fake)
    _bounded_batch(tmp_path, monkeypatch).bounded("PRECOMMIT", ["scripts/gate_runner.py"], 123)
    assert seen["cmd"][0] == br.PY and seen["timeout"] == 123 and seen["merge"] is True
    assert seen["env"]["PYTHONUTF8"] == "1" and seen["env"]["PYTHONIOENCODING"] == "utf-8"


@pytest.mark.parametrize("result,code,printed", [
    ((None, False, "OSError", b"", b"", "NOT_NEEDED"), "FOCUSED_LAUNCH_FAILED", None),
    ((None, True, None, b"partial\n", b"", "TREE_KILL_FAILED"), "FOCUSED_TIMEOUT", "kill=TREE_KILL_FAILED"),
    ((None, True, None, b"", b"", "TREE_SIGNALLED"), "FOCUSED_TIMEOUT", "kill=TREE_SIGNALLED"),
])
def test_bounded_failure_paths_stop(tmp_path, monkeypatch, capsys, result, code, printed):
    # Fault injection: launch failure and timeouts (including a failed tree kill) are stops, never passes.
    import bounded_process
    def synthetic_bounded(*a, **k):
        # New durable primitive creates and writes the task-local file itself.
        from pathlib import Path
        Path(k['capture_path']).write_bytes(result[3])
        return bounded_process.BoundedResult(*result)
    monkeypatch.setattr(br, "run_bounded", synthetic_bounded)
    batch = _bounded_batch(tmp_path, monkeypatch)
    assert halt_code(batch.bounded, "FOCUSED", ["-c", "pass"], 60) == code
    out = capsys.readouterr().out
    if printed:
        assert "BOUNDED_TIMEOUT FOCUSED limit=60s " + printed in out
    assert "BOUNDED_EXIT" not in out
    # Whatever was captured before the stop (for example partial output before a timeout) is kept in the record.
    assert (tmp_path / "bounded-focused.txt").read_bytes() == result[3]


def test_bounded_capture_failure_stops_and_leaves_only_the_empty_record(tmp_path, monkeypatch):
    # Durable primitive can fail after opening an empty raw record, but may
    # never invent success or run the next stage.
    def broken(*a, **k):
        from pathlib import Path
        Path(k['capture_path']).touch(exist_ok=False)
        raise OSError("injected capture failure")

    monkeypatch.setattr(br, "run_bounded", broken)
    batch = _bounded_batch(tmp_path, monkeypatch)
    with pytest.raises(OSError):
        batch.bounded("FOCUSED", ["-c", "print('x')"], 60)
    assert (tmp_path / "bounded-focused.txt").read_bytes() == b""


def test_bounded_refuses_second_run_of_a_stage(tmp_path, monkeypatch):
    batch = _bounded_batch(tmp_path, monkeypatch)
    (tmp_path / "bounded-focused.txt").write_text("", encoding="utf-8")
    assert halt_code(batch.bounded, "FOCUSED", ["-c", "pass"], 60) == "FOCUSED_ALREADY_RUN"


def _alive(pid):
    # Shared probe: a failed platform query raises instead of reporting the process as dead.
    import bounded_process
    return bounded_process.process_alive(pid)


def test_bounded_timeout_terminates_whole_tree(tmp_path, monkeypatch, capsys):
    pid_file = tmp_path / "grandchild.pid"
    child = (
        "import subprocess, sys, time\n"
        "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "open(sys.argv[1], 'w').write(str(g.pid))\n"
        "time.sleep(120)\n"
    )
    batch = _bounded_batch(tmp_path, monkeypatch)
    started = time.monotonic()
    # The limit leaves room for two interpreter start-ups on slow Windows hosts before the tree is terminated.
    assert halt_code(batch.bounded, "FOCUSED", ["-c", child, str(pid_file)], 10) == "FOCUSED_TIMEOUT"
    assert time.monotonic() - started < 90
    assert "BOUNDED_TIMEOUT FOCUSED limit=10s kill=TREE_SIGNALLED" in capsys.readouterr().out
    assert pid_file.exists(), "grandchild must have started before the timeout"
    grandchild = int(pid_file.read_text())
    deadline = time.monotonic() + 15
    while _alive(grandchild) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not _alive(grandchild), "grandchild must be terminated with the tree"


# --- B-107 runner update path: (2) fixed-vocabulary failure detail ------------------------------

def test_child_env_pins_utf8_like_verify_all():
    env = br.child_env()
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["PYTHONUTF8"] == "1"


DETAIL_SHAPE = re.compile(r"exit=-?\d+ class=[A-Z_]+")
SECRET_SAMPLES = [
    "password=hunter2",                                                   # short value
    "Authorization: Bearer " + "abcdefghijklmnopqrstuvwxyz",              # letters only
    "token=" + "abc.def.ghi" + "123456.tail",                             # separators
    "ghp_" + "Q7" * 18,                                                   # long signature
    "plain unknown failure text",
]


@pytest.mark.parametrize("sample", SECRET_SAMPLES)
def test_classify_failure_never_echoes_output(sample):
    for stderr, stdout in ((sample.encode(), b""), (b"", sample.encode()), (b"\xff\xfe" + sample.encode(), b"")):
        detail = br.classify_failure(2, stderr, stdout)
        assert DETAIL_SHAPE.fullmatch(detail), detail
        assert detail == "exit=2 class=DETAIL_UNAVAILABLE"
        for part in re.split(r"[\s=.:]+", sample):
            if len(part) >= 4:
                assert part not in detail


@pytest.mark.parametrize("text,cls", [
    ("[SECRET_SCAN BLOCK] x:1 detector=GENERIC", "SECRET_SCAN_BLOCK"),
    ("SECRET_SCAN BLOCK detector=GENERIC path=a.py line=1\n", "SECRET_SCAN_BLOCK"),
    ("hook banner\nSECRET_SCAN BLOCK detector=AWS_KEY path=x.py line=2\n", "SECRET_SCAN_BLOCK"),
    ("SECRET_SCAN BLOCK detector=GENERIC path=a.py line=1\nindex.lock", "SECRET_SCAN_BLOCK"),
    ("fatal: Unable to create '/r/.git/index.lock': File exists.", "GIT_INDEX_LOCKED"),
    (" ! [rejected]        main -> main (non-fast-forward)", "GIT_REMOTE_REJECTED"),
    ("fatal: Authentication failed for 'https://example.invalid/'", "GIT_AUTH_FAILED"),
    ("fatal: unable to access: Could not resolve host: example.invalid", "NETWORK_UNAVAILABLE"),
    ("The process cannot access the file because it is being used by another process.", "FILE_IN_USE"),
    ("error: open(\"x\"): Permission denied", "ACCESS_DENIED"),
    ("[SECRET_SCAN BLOCK] and index.lock", "SECRET_SCAN_BLOCK"),
])
def test_classify_failure_known_classes_first_match_wins(text, cls):
    assert br.classify_failure(1, text.encode(), b"") == "exit=1 class=" + cls
    assert br.classify_failure(1, b"", text.encode()) == "exit=1 class=" + cls  # stdout-only output is classified too


def test_classify_failure_random_text_stays_in_fixed_vocabulary():
    import random
    rng = random.Random(261009)
    alphabet = "abcXYZ0129_-+/=.:;[]() \t\u4e2d\u6587"
    for _ in range(300):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 80)))
        detail = br.classify_failure(rng.randint(-5, 300), text.encode("utf-8"), b"")
        assert DETAIL_SHAPE.fullmatch(detail), detail


def test_run_failure_keeps_fixed_code_and_fixed_detail(tmp_path):
    secret = "password=hunter2"
    script = "import sys; sys.stderr.write('boom " + secret + "\\n'); sys.exit(2)"
    with pytest.raises(br.Halt) as exc:
        br.run([sys.executable, "-c", script], "UNIT_FAILED", str(tmp_path))
    assert str(exc.value) == "UNIT_FAILED"
    assert exc.value.detail == "exit=2 class=DETAIL_UNAVAILABLE"
    lock = "import sys; sys.stderr.write(\"fatal: Unable to create 'x/.git/index.lock': File exists.\\n\"); sys.exit(128)"
    with pytest.raises(br.Halt) as locked:
        br.run([sys.executable, "-c", lock], "STAGE_FAILED", str(tmp_path))
    assert locked.value.detail == "exit=128 class=GIT_INDEX_LOCKED"


def test_report_halt_prints_detail_only_when_present(capsys):
    br.report_halt(br.Halt("STAGE_FAILED", "exit=128 class=GIT_INDEX_LOCKED"), "stage")
    br.report_halt(br.Halt("SETUP_DIRTY"), "setup")
    assert capsys.readouterr().out.splitlines() == [
        "S1 STAGE_FAILED | step stage", "S1_DETAIL exit=128 class=GIT_INDEX_LOCKED", "S1 SETUP_DIRTY | step setup"]


@pytest.mark.parametrize("line,shown", [
    ("GATE_RUNNER FAIL stage=PRECOMMIT", True),
    ("112 passed in 12.68s", True),
    ("=========== 3 failed, 740 passed, 1 skipped in 121.60s (0:02:01) ===========", True),
    ("leak password=hunter2", False),
    ("password=hunter2 1 passed in 1s", False),
    ("GATE_RUNNER FAIL stage=PRECOMMIT " + "secret", False),
])
def test_bounded_summary_prints_only_fixed_shapes(line, shown):
    assert br.bounded_summary(["earlier", line]) == (line if shown else "(summary withheld)")
    assert br.bounded_summary([]) == "(no output)"


def test_bounded_prints_withheld_summary_for_unknown_output(tmp_path, monkeypatch, capsys):
    secret = "password=hunter2"
    batch = br.Batch.__new__(br.Batch)
    batch.root, batch.task_id = str(tmp_path), TASK
    monkeypatch.setattr(batch, "artifact", lambda suffix: "bounded.txt")
    with pytest.raises(br.Halt) as exc:
        batch.bounded("FOCUSED", ["-c", "print('leak " + secret + "'); raise SystemExit(1)"], 60)
    assert str(exc.value) == "FOCUSED_NONZERO"
    out = capsys.readouterr().out
    assert "BOUNDED_EXIT FOCUSED code=1 | (summary withheld)" in out and "hunter2" not in out


# --- (3) author hashes at stage and commit -----------------------------------------------

def _repo_with(tmp_path, files):
    repo = str(tmp_path)
    _git(repo, "init", "-q")
    for name, data in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    _git(repo, "add", *files)
    _git(repo, "commit", "-q", "-m", "base")
    return repo, _git(repo, "rev-parse", "HEAD").stdout.decode().strip()


def test_verify_blob_hashes_checks_index_and_commit_with_lf_normalization(tmp_path):
    repo, _ = _repo_with(tmp_path, {"docs/a.md": b"one\n"})
    assert br.verify_blob_hashes(repo, {"docs/a.md": sha("one\n")}, "HEAD", "COMMITTED_AUTHOR_MISMATCH") is None
    (tmp_path / "docs/a.md").write_bytes(b"two\n")
    _git(repo, "add", "docs/a.md")
    assert br.verify_blob_hashes(repo, {"docs/a.md": sha("two\n")}, "", "STAGED_AUTHOR_MISMATCH") is None
    assert halt_code(br.verify_blob_hashes, repo, {"docs/a.md": sha("one\n")}, "", "STAGED_AUTHOR_MISMATCH") == "STAGED_AUTHOR_MISMATCH"
    assert halt_code(br.verify_blob_hashes, repo, {"docs/a.md": sha("two\n")}, "HEAD", "COMMITTED_AUTHOR_MISMATCH") == "COMMITTED_AUTHOR_MISMATCH"
    crlf_repo = tmp_path / "crlf"
    crlf_repo.mkdir()
    r2, _ = _repo_with(crlf_repo, {"c.txt": b"x\r\ny\r\n"})
    assert br.verify_blob_hashes(r2, {"c.txt": sha("x\ny\n")}, "HEAD", "L") is None


def test_verify_blob_hashes_fails_closed_when_blob_unreadable(tmp_path):
    # Fault injection: a missing blob is a failure, never a pass.
    repo, _ = _repo_with(tmp_path, {"docs/a.md": b"one\n"})
    assert halt_code(br.verify_blob_hashes, repo, {"docs/missing.md": sha("one\n")}, "HEAD", "L") == "GIT_READ_FAILED"


class _Recorder:
    def __init__(self):
        self.calls = []


def _stage_batch(monkeypatch, rec, fail=None):
    spec = production_spec()
    batch = br.Batch.__new__(br.Batch)
    batch.root, batch.task_id, batch.spec = "/nonexistent", TASK, spec
    paths = br.allowed_paths(spec)

    def verify_hashes(root, table, label):
        rec.calls.append(("worktree", label))
        if fail == label:
            raise br.Halt(label)

    def verify_blob_hashes(root, table, rev, label):
        rec.calls.append(("blob", rev, label))
        if fail == label:
            raise br.Halt(label)

    monkeypatch.setattr(br, "expect_scope", lambda *a, **k: rec.calls.append(("scope",)))
    monkeypatch.setattr(br, "verify_hashes", verify_hashes)
    monkeypatch.setattr(br, "verify_blob_hashes", verify_blob_hashes)
    monkeypatch.setattr(br, "run", lambda args, label, root, timeout=600: rec.calls.append(("run", args[1])) or "")
    monkeypatch.setattr(br, "staged_paths", lambda root: paths)
    monkeypatch.setattr(br, "status_lines", lambda root: ["M  " + p for p in paths])
    monkeypatch.setattr(batch, "gate", lambda stage: rec.calls.append(("gate", stage)))
    return batch


def test_stage_verifies_author_hashes_before_add_and_in_index_around_gate(monkeypatch):
    rec = _Recorder()
    _stage_batch(monkeypatch, rec).step_stage()
    assert rec.calls == [("scope",), ("worktree", "STAGE_AUTHOR_DRIFT"), ("run", "add"),
                         ("blob", "", "STAGED_AUTHOR_MISMATCH"), ("gate", "STAGED"), ("blob", "", "STAGED_AUTHOR_DRIFT")]


@pytest.mark.parametrize("label", ["STAGE_AUTHOR_DRIFT", "STAGED_AUTHOR_MISMATCH", "STAGED_AUTHOR_DRIFT"])
def test_stage_stops_on_each_author_hash_failure(monkeypatch, label):
    rec = _Recorder()
    batch = _stage_batch(monkeypatch, rec, fail=label)
    assert halt_code(batch.step_stage) == label
    if label == "STAGE_AUTHOR_DRIFT":
        assert ("run", "add") not in rec.calls, "nothing is staged after a working-tree drift"
    if label == "STAGED_AUTHOR_MISMATCH":
        assert ("gate", "STAGED") not in rec.calls


def test_commit_verifies_committed_author_blobs(monkeypatch):
    rec = _Recorder()
    spec = production_spec()
    batch = br.Batch.__new__(br.Batch)
    batch.root, batch.task_id, batch.spec = "/nonexistent", TASK, spec
    answers = {("rev-parse", "HEAD"): BASE, ("branch", "--show-current"): spec["branch"], ("rev-parse", "HEAD~1"): BASE}
    monkeypatch.setattr(br, "git", lambda root, *args, **k: answers[args])
    monkeypatch.setattr(br, "run", lambda args, label, root, timeout=600: rec.calls.append(("run", args[1])) or "")
    monkeypatch.setattr(br, "status_lines", lambda root: [])
    monkeypatch.setattr(br, "git_paths", lambda root, *args: br.allowed_paths(spec))
    monkeypatch.setattr(br, "staged_paths", lambda root: br.allowed_paths(spec))

    def verify_blob_hashes(root, table, rev, label):
        rec.calls.append(("blob", rev, label))
        if rev == "HEAD":
            raise br.Halt(label)

    monkeypatch.setattr(br, "verify_blob_hashes", verify_blob_hashes)
    assert halt_code(batch.step_commit) == "COMMITTED_AUTHOR_MISMATCH"
    assert rec.calls == [("blob", "", "COMMIT_INDEX_DRIFT"), ("run", "commit"), ("blob", "HEAD", "COMMITTED_AUTHOR_MISMATCH")]


def test_commit_refuses_drifted_index_and_leaves_head_unchanged(tmp_path):
    # Real git: the index is changed after staging; nothing may be committed.
    files = {"docs/a.md": b"old\n", GEN[0]: b"{}\n", GEN[1]: b"{}\n"}
    repo, base = _repo_with(tmp_path, files)
    spec = production_spec(base_oid=base)
    spec["authors"] = {"docs/a.md": {"source": {"kind": "base"}, "sha256": sha("new\n")}}
    _git(repo, "switch", "-q", "-c", spec["branch"])
    _git(repo, "config", "user.name", "t")  # the runner commits without -c overrides; CI hosts may lack an identity
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "commit.gpgsign", "false")
    for path, data in ((GEN[0], b'{"g": 1}\n'), (GEN[1], b'{"g": 2}\n'), ("docs/a.md", b"new\n")):
        (tmp_path / path).write_bytes(data)
        _git(repo, "add", path)
    batch = br.Batch.__new__(br.Batch)
    batch.root, batch.task_id, batch.spec = repo, TASK, spec
    blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=repo, input=b"tampered\n",
                          capture_output=True, check=True).stdout.decode().strip()
    head = lambda: _git(repo, "rev-parse", "HEAD").stdout.decode().strip()  # noqa: E731
    _git(repo, "update-index", "--cacheinfo", "100644," + blob + ",docs/a.md")
    assert halt_code(batch.step_commit) == "COMMIT_INDEX_DRIFT" and head() == base  # author content drift
    _git(repo, "add", "docs/a.md")
    _git(repo, "update-index", "--force-remove", GEN[1])
    assert halt_code(batch.step_commit) == "COMMIT_INDEX_DRIFT" and head() == base  # generated output unstaged
    _git(repo, "add", GEN[1])
    _git(repo, "update-index", "--cacheinfo", "100644," + blob + "," + GEN[0])
    assert halt_code(batch.step_commit) == "COMMIT_INDEX_DRIFT" and head() == base  # index differs from worktree
    _git(repo, "add", GEN[0])
    (tmp_path / "extra.md").write_bytes(b"x\n")
    _git(repo, "add", "extra.md")
    assert halt_code(batch.step_commit) == "COMMIT_INDEX_DRIFT" and head() == base  # undeclared path staged
    _git(repo, "rm", "-q", "--cached", "extra.md")
    (tmp_path / "extra.md").unlink()
    assert batch.step_commit() is None and head() != base  # positive control: consistent index is committed


# --- (7) adopt a workspace that stopped before generate ------------------------------------

def _adopt_spec():
    spec = production_spec()
    spec["authors"] = {"docs/a.md": {"source": {"kind": "keep"}, "sha256": sha("new\n")}}
    spec["ops"] = []
    spec["start"] = {"mode": "adopt", "start_branch": "batch/earlier-261008", "adopt_hashes": {"docs/a.md": sha("new\n")}}
    return spec


def test_adopt_scope_accepts_stop_before_or_after_generate(tmp_path):
    repo, base = _repo_with(tmp_path, {"docs/a.md": b"old\n", GEN[0]: b"{}\n", GEN[1]: b"{}\n", "docs/other.md": b"o\n"})
    spec = _adopt_spec()
    spec["base_oid"] = base
    (tmp_path / "docs/a.md").write_bytes(b"new\n")
    assert br.expect_adopt_scope(repo, spec, "START") is None  # stopped before generate
    (tmp_path / GEN[0]).write_bytes(b'{"x": 1}\n')
    assert br.expect_adopt_scope(repo, spec, "START") is None  # stopped after generate


def test_adopt_scope_rejects_outside_change_and_missing_adopted_file(tmp_path):
    repo, base = _repo_with(tmp_path, {"docs/a.md": b"old\n", "docs/other.md": b"o\n"})
    spec = _adopt_spec()
    spec["base_oid"] = base
    assert halt_code(br.expect_adopt_scope, repo, spec, "START") == "START_SCOPE_MISMATCH"
    (tmp_path / "docs/a.md").write_bytes(b"new\n")
    (tmp_path / "docs/other.md").write_bytes(b"changed\n")
    assert halt_code(br.expect_adopt_scope, repo, spec, "START") == "START_SCOPE_DRIFT"
    (tmp_path / "docs/other.md").write_bytes(b"o\n")
    (tmp_path / "stray.txt").write_bytes(b"x\n")
    assert halt_code(br.expect_adopt_scope, repo, spec, "START") == "START_SCOPE_DRIFT"


# --- runner update: controlled succession ----------------------------------------------------

def _runner_update_spec(new_runner_text, base):
    spec = production_spec(base_oid=base, runner_update=True)
    spec["authors"][br.RUNNER_REL] = {"source": {"kind": "block", "name": "RUNNER_PY"}, "sha256": sha(new_runner_text)}
    return spec


def test_runner_update_must_be_declared_both_ways():
    spec = _runner_update_spec("new\n", BASE)
    blocks = production_blocks(spec)
    blocks["RUNNER_PY"] = "new"
    assert br.load_spec(lines_of(prompt(blocks)), TASK)["runner_update"] is True
    spec.pop("runner_update")
    assert halt_code(br.load_spec, lines_of(prompt(production_blocks(spec))), TASK) == "SPEC_RUNNER_UPDATE_UNDECLARED"
    plain = production_spec(runner_update=True)
    assert halt_code(br.load_spec, lines_of(prompt(production_blocks(plain))), TASK) == "SPEC_RUNNER_UPDATE_UNDECLARED"
    plain = production_spec(runner_update="yes")
    assert halt_code(br.load_spec, lines_of(prompt(production_blocks(plain))), TASK) == "SPEC_RUNNER_UPDATE_INVALID"


def _succession_case(tmp_path):
    old, new = "old runner\n", "new runner\n"
    repo, base = _repo_with(tmp_path, {br.RUNNER_REL: old.encode()})
    spec = _runner_update_spec(new, base)
    control = {"task_id": TASK, "prompt_sha256": "p", "runner_sha256": sha(old),
               "done": ["preflight", "setup", "e24", "apply"], "halted": None}
    return repo, spec, control, sha(old), sha(new)


def test_successor_runner_is_accepted_only_after_apply_with_declared_hash(tmp_path):
    repo, spec, control, old_sha, new_sha = _succession_case(tmp_path)
    steps = br.derive_steps(dict(spec, focused={}))
    accepted = br.accepted_runner_sha(repo, spec, control, new_sha)
    assert accepted == old_sha
    assert br.check_control(control, TASK, "p", accepted, list(steps), "focused") == "OK"
    assert br.accepted_runner_sha(repo, spec, control, old_sha) == old_sha


@pytest.mark.parametrize("mutate", [
    lambda spec, control: control.update(done=["preflight", "setup", "e24"]),             # before apply
    lambda spec, control: spec["authors"][br.RUNNER_REL].update(sha256="1" * 64),        # not the declared file
    lambda spec, control: control.update(runner_sha256="2" * 64),                        # bound value is not the Base runner
    lambda spec, control: spec.update(runner_update=False),                              # undeclared
    lambda spec, control: spec.update(kind="promotion"),                                 # never in promotion
])
def test_successor_runner_rejected_otherwise(tmp_path, mutate):
    repo, spec, control, old_sha, new_sha = _succession_case(tmp_path)
    mutate(spec, control)
    accepted = br.accepted_runner_sha(repo, spec, control, new_sha)
    assert accepted == new_sha
    assert halt_code(br.check_control, control, TASK, "p", accepted, list(br.PRODUCTION_STEPS), "focused") == "CONTROL_BINDING_DRIFT"


def test_successor_check_fails_closed_when_base_runner_unreadable(tmp_path):
    # Fault injection: the Base blob probe failing is a stop, never an acceptance.
    repo, spec, control, old_sha, new_sha = _succession_case(tmp_path)
    spec["base_oid"] = "f" * 40
    assert halt_code(br.accepted_runner_sha, repo, spec, control, new_sha) == "GIT_READ_FAILED"


# --- G4 slice 1: safe author paths and generate order (B-107) --------------------------------

UNSAFE_AUTHOR_PATHS = [
    "C:/escape.py",            # drive-absolute on Windows
    "c:escape.py",             # drive-relative on Windows
    "D:",                      # bare drive
    "docs/a:b.md",             # colon inside a segment
    "docs/a.md:stream",        # NTFS alternate data stream
    "docs//a.md",              # empty segment
    "docs/./a.md",             # '.' segment
    "docs/a.md/",              # trailing slash (empty last segment)
    "docs/../a.md",            # '..' segment
    "/abs/a.md",               # absolute POSIX
    "docs\\a.md",              # backslash
    "docs/a\tb.md",            # control character
    "docs/a\x7fb.md",          # DEL
    "",                        # empty
    "docs./a.md",              # segment ending in '.' (Windows drops it)
    "docs/a.md.",              # last segment ending in '.'
    "docs/a.md ",              # last segment ending in a space
    "sub/.git/config",         # nested .git segment
    "sub/.GIT/config",         # .git segment in another letter case
    "sub/.git.",               # Windows alias of sub/.git
    "Docs/Fingerprints/Exec-Latest.json",   # generator output in another letter case
]


@pytest.mark.parametrize("path", UNSAFE_AUTHOR_PATHS)
def test_unsafe_author_path_is_rejected_by_load_spec(path):
    spec = production_spec()
    blocks = production_blocks(spec)
    spec["authors"][path] = {"source": {"kind": "base"}, "sha256": "0" * 64}
    assert br.safe_author_path(path) is False
    assert halt_code(br.load_spec, lines_of(prompt(blocks)), TASK) == "SPEC_AUTHOR_PATH_INVALID"


@pytest.mark.parametrize("path", ["docs/TASKBOARD.md", "scripts/tests/test_batch_runner.py", "scripts/batch_runner.py",
                                  ".agents/rules/role-boundaries.md", "runtime/channel-gateway/src/a-b_c.v2.js",
                                  "docs/中文檔名.md", "docs/.gitkeep-notes.md", ".github/workflows/verify.yml",
                                  ".gitignore", ".gitattributes", ".gitmodules"])
def test_ordinary_repository_paths_stay_accepted(path):
    assert br.safe_author_path(path) is True



# G5 author-path policy: reject .git metadata components, not valid tracked dotfiles/.github.
@pytest.mark.parametrize("path", [
    ".git", ".GIT", "docs/.git", "docs/.GIT/config", ".git/config", ".GIT/config",
    "docs/.git/config", ".github/../.git/config", ".github//x.yml",
    ".github/./workflows/a.yml", ".github/workflows/x.yml.",
    ".github/workflows/x.yml ", ".github/CON", ".github/aux.txt",
    ".github/COM1.ini", ".github/CONIN$", ".github/a:b.yml",
    ".github\\workflows\\verify.yml", "x/.git", "x/.GiT/HEAD", "a:b",
])
def test_git_metadata_or_alias_path_stays_rejected(path):
    assert br.safe_author_path(path) is False
    spec = production_spec()
    blocks = production_blocks(spec)
    spec["authors"][path] = {"source": {"kind": "base"}, "sha256": "0" * 64}
    assert halt_code(br.load_spec, lines_of(prompt(blocks)), TASK) == "SPEC_AUTHOR_PATH_INVALID"


@pytest.mark.parametrize("path", [
    ".github/workflows/verify.yml", ".gitignore", ".gitattributes", ".gitmodules",
    "docs/.gitkeep-notes.md", ".github/policies/rule.yml",
])
def test_dotfile_author_path_accepted_by_runner_load_spec(path):
    assert br.safe_author_path(path) is True
    spec = production_spec()
    spec["authors"][path] = {"source": {"kind": "base"}, "sha256": "0" * 64}
    assert br.load_spec(lines_of(prompt(production_blocks(spec))), TASK)["authors"][path]


def test_github_workflow_plain_target_is_accessible(tmp_path):
    parent = tmp_path / ".github" / "workflows"
    parent.mkdir(parents=True)
    target = parent / "verify.yml"
    target.write_text("name: verify\n", encoding="utf-8")
    assert br.safe_author_path(".github/workflows/verify.yml") is True
    assert br.author_target(str(tmp_path), ".github/workflows/verify.yml") == str(target)


def test_github_workflow_linked_parent_forbidden(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "workflows").mkdir()
    _symlink_or_skip(str(outside), str(tmp_path / ".github"), True)
    assert halt_code(br.author_target, str(tmp_path), ".github/workflows/verify.yml") == "AUTHOR_PATH_UNSAFE_TARGET"


def test_github_workflow_linked_file_forbidden(tmp_path):
    parent = tmp_path / ".github" / "workflows"
    parent.mkdir(parents=True)
    target = parent / "real.yml"
    target.write_text("name: real\n", encoding="utf-8")
    _symlink_or_skip(str(target), str(parent / "verify.yml"), False)
    assert halt_code(br.author_target, str(tmp_path), ".github/workflows/verify.yml") == "AUTHOR_PATH_UNSAFE_TARGET"


def test_author_paths_equal_apart_from_letter_case_are_rejected():
    spec = production_spec()
    blocks = production_blocks(spec)
    spec["authors"]["Docs/A.md"] = {"source": {"kind": "base"}, "sha256": "0" * 64}
    assert br.safe_author_path("Docs/A.md") is True
    assert halt_code(br.load_spec, lines_of(prompt(blocks)), TASK) == "SPEC_AUTHOR_PATH_INVALID"


@pytest.mark.parametrize("path", ["C:/escape.py", "D:/escape.py", "d:escape.py", "docs/a.md:stream"])
def test_rejected_drive_and_stream_paths_would_not_name_a_work_tree_file_on_windows(path):
    # Why the colon rule exists: the former Path(root) / path join leaves a Windows work tree or addresses a stream.
    import pathlib
    ws = pathlib.PureWindowsPath("C:/ws")
    joined = ws / path
    assert not joined.is_relative_to(ws) or ":" in joined.name
    assert br.safe_author_path(path) is False


def _symlink_or_skip(src, dst, is_dir):
    try:
        os.symlink(src, dst, target_is_directory=is_dir)
    except (OSError, NotImplementedError) as exc:
        pytest.skip("capability gap: symbolic links cannot be created here (" + type(exc).__name__ + ")")


def test_author_target_with_a_plain_parent_chain_is_returned(tmp_path):
    (tmp_path / "docs" / "sub").mkdir(parents=True)
    target = br.author_target(str(tmp_path), "docs/sub/a.md")
    assert target == os.path.join(os.path.realpath(str(tmp_path)), "docs", "sub", "a.md")
    assert br.author_target(str(tmp_path), "top.md") == os.path.join(os.path.realpath(str(tmp_path)), "top.md")


def test_author_target_through_a_linked_directory_outside_stops(tmp_path):
    work, outside = tmp_path / "work", tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    _symlink_or_skip(str(outside), str(work / "docs"), True)
    assert halt_code(br.author_target, str(work), "docs/a.md") == "AUTHOR_PATH_UNSAFE_TARGET"


def test_author_target_through_a_link_to_git_metadata_inside_stops(tmp_path):
    # Second-opinion counterexample: meta -> .git stays inside the work tree but must never be reachable.
    (tmp_path / ".git").mkdir()
    _symlink_or_skip(str(tmp_path / ".git"), str(tmp_path / "meta"), True)
    assert halt_code(br.author_target, str(tmp_path), "meta/synthetic.dat") == "AUTHOR_PATH_UNSAFE_TARGET"


def test_author_target_through_a_link_to_a_generator_directory_inside_stops(tmp_path):
    (tmp_path / "docs" / "fingerprints").mkdir(parents=True)
    _symlink_or_skip(str(tmp_path / "docs" / "fingerprints"), str(tmp_path / "alias"), True)
    assert halt_code(br.author_target, str(tmp_path), "alias/exec-latest.json") == "AUTHOR_PATH_UNSAFE_TARGET"


def test_author_target_that_is_itself_a_link_stops(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "real.md").write_bytes(b"x\n")
    _symlink_or_skip(str(tmp_path / "docs" / "real.md"), str(tmp_path / "docs" / "a.md"), False)
    assert halt_code(br.author_target, str(tmp_path), "docs/a.md") == "AUTHOR_PATH_UNSAFE_TARGET"


def test_author_target_through_a_link_loop_stops(tmp_path):
    _symlink_or_skip(str(tmp_path / "loop"), str(tmp_path / "loop"), True)
    assert halt_code(br.author_target, str(tmp_path), "loop/a.md") == "AUTHOR_PATH_UNSAFE_TARGET"


def test_author_target_missing_parent_or_file_parent_is_parent_directory_missing(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "file.md").write_bytes(b"x\n")
    assert halt_code(br.author_target, str(tmp_path), "nodir/a.md") == "PARENT_DIRECTORY_MISSING"
    assert halt_code(br.author_target, str(tmp_path), "docs/file.md/a.md") == "PARENT_DIRECTORY_MISSING"


@pytest.mark.parametrize("error", [PermissionError, OSError, ValueError, RuntimeError])
def test_author_target_resolution_failure_stops(tmp_path, monkeypatch, error):
    # Fault injection: when strict resolution itself fails, the result is a stop, never a path.
    (tmp_path / "docs").mkdir()
    def broken(path, strict=False):
        raise error("resolution failed")
    monkeypatch.setattr(br.os.path, "realpath", broken)
    assert halt_code(br.author_target, str(tmp_path), "docs/a.md") == "AUTHOR_PATH_UNSAFE_TARGET"


def test_author_target_probe_failure_after_resolution_stops(tmp_path, monkeypatch):
    (tmp_path / "docs").mkdir()
    def broken(path):
        raise OSError("probe failed")
    monkeypatch.setattr(br.os.path, "islink", broken)
    assert halt_code(br.author_target, str(tmp_path), "docs/a.md") == "AUTHOR_PATH_UNSAFE_TARGET"


def test_worktree_hash_check_rejects_before_any_read_process(tmp_path, monkeypatch):
    # Second-opinion counterexample: no hash child process may read a file behind a link.
    # docs/a.md sorts first and is safe; zlink/ leads outside: no path may be read before all are checked.
    work, outside = tmp_path / "work", tmp_path / "outside"
    (work / "docs").mkdir(parents=True)
    outside.mkdir()
    (outside / "a.md").write_bytes(b"synthetic outside text\n")
    _symlink_or_skip(str(outside), str(work / "zlink"), True)
    calls = []
    monkeypatch.setattr(br, "run", lambda args, label, root, timeout=600: calls.append(args) or "")
    table = {"docs/a.md": "0" * 64, "zlink/a.md": "1" * 64}
    assert halt_code(br.verify_hashes, str(work), table, "ADOPT_HASH_MISMATCH") == "AUTHOR_PATH_UNSAFE_TARGET"
    assert calls == []


def test_worktree_hash_check_reads_through_the_primitive_when_paths_are_safe(tmp_path, monkeypatch):
    (tmp_path / "docs").mkdir()
    calls = []
    monkeypatch.setattr(br, "run", lambda args, label, root, timeout=600: calls.append((args[4], args[6], label)) or "")
    br.verify_hashes(str(tmp_path), {"docs/a.md": "0" * 64}, "FOCUSED_AUTHOR_DRIFT")
    assert calls == [("docs/a.md", "0" * 64, "FOCUSED_AUTHOR_DRIFT")]


def test_only_verify_hashes_starts_the_worktree_hash_primitive():
    src = open(br.__file__, encoding="utf-8").read()
    assert src.count("'scripts/verification_primitives.py', 'sha256'") == 1


def _adopt_apply_batch(work, monkeypatch, calls):
    spec = production_spec(start={"mode": "adopt", "start_branch": "batch/prev-261008",
                                  "adopt_hashes": {"docs/a.md": "0" * 64}})
    spec["authors"]["docs/a.md"] = {"source": {"kind": "keep"}, "sha256": "0" * 64}
    spec["ops"] = []
    batch = br.Batch.__new__(br.Batch)
    batch.root, batch.task_id, batch.spec = str(work), TASK, spec
    batch.lines = lines_of(prompt(production_blocks(spec)))
    monkeypatch.setattr(br, "expect_scope", lambda *a, **k: None)
    monkeypatch.setattr(br, "expect_adopt_scope", lambda *a, **k: None)
    monkeypatch.setattr(br, "run", lambda args, label, root, timeout=600: calls.append(args) or "")
    monkeypatch.setattr(batch, "write_new_artifact", lambda suffix, text: ".git/" + TASK + "-" + suffix)
    return batch


def test_adopt_apply_stops_before_reading_a_linked_start_file(tmp_path, monkeypatch):
    work, outside = tmp_path / "work", tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    (outside / "a.md").write_bytes(b"synthetic outside text\n")
    _symlink_or_skip(str(outside), str(work / "docs"), True)
    calls = []
    batch = _adopt_apply_batch(work, monkeypatch, calls)
    assert halt_code(batch.step_apply) == "AUTHOR_PATH_UNSAFE_TARGET"
    assert calls == [], "the start-hash read process never started"


def test_apply_writes_nothing_when_an_author_path_leads_outside(tmp_path, monkeypatch):
    # docs/a.md sorts first and is inside; scripts/ leads outside. Nothing may be written anywhere.
    work, outside = tmp_path / "work", tmp_path / "outside"
    (work / "docs").mkdir(parents=True)
    outside.mkdir()
    _symlink_or_skip(str(outside), str(work / "scripts"), True)
    spec = production_spec()
    batch = br.Batch.__new__(br.Batch)
    batch.root, batch.task_id, batch.spec = str(work), TASK, spec
    batch.lines = lines_of(prompt(production_blocks(spec)))
    monkeypatch.setattr(br, "expect_head_clean", lambda *a: None)
    monkeypatch.setattr(br, "git", lambda root, *a: spec["branch"])
    monkeypatch.setattr(br, "build_authors", lambda root, s, lines: {"docs/a.md": "y\n", "scripts/new_tool.py": "print(1)\n"})
    monkeypatch.setattr(batch, "write_new_artifact", lambda suffix, text: ".git/" + TASK + "-" + suffix)
    assert halt_code(batch.step_apply) == "AUTHOR_PATH_UNSAFE_TARGET"
    assert os.listdir(str(outside)) == []
    assert not (work / "docs" / "a.md").exists()


def test_apply_writes_nothing_into_git_metadata_through_an_inside_link(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / "docs").mkdir()
    _symlink_or_skip(str(tmp_path / ".git"), str(tmp_path / "meta"), True)
    spec = production_spec()
    spec["authors"]["meta/synthetic.dat"] = {"source": {"kind": "block", "name": "NEW_TOOL_PY"}, "sha256": sha("print(1)\n")}
    batch = br.Batch.__new__(br.Batch)
    batch.root, batch.task_id, batch.spec = str(tmp_path), TASK, spec
    batch.lines = lines_of(prompt(production_blocks(spec)))
    monkeypatch.setattr(br, "expect_head_clean", lambda *a: None)
    monkeypatch.setattr(br, "git", lambda root, *a: spec["branch"])
    monkeypatch.setattr(br, "build_authors", lambda root, s, lines: {"docs/a.md": "y\n", "meta/synthetic.dat": "print(1)\n",
                                                                       "scripts/new_tool.py": "print(1)\n"})
    monkeypatch.setattr(batch, "write_new_artifact", lambda suffix, text: ".git/" + TASK + "-" + suffix)
    assert halt_code(batch.step_apply) == "AUTHOR_PATH_UNSAFE_TARGET"
    assert os.listdir(str(tmp_path / ".git")) == []
    assert not (tmp_path / "docs" / "a.md").exists()


def test_apply_writes_nothing_when_a_later_parent_directory_is_missing(tmp_path, monkeypatch):
    (tmp_path / "docs").mkdir()
    spec = production_spec()
    batch = br.Batch.__new__(br.Batch)
    batch.root, batch.task_id, batch.spec = str(tmp_path), TASK, spec
    batch.lines = lines_of(prompt(production_blocks(spec)))
    monkeypatch.setattr(br, "expect_head_clean", lambda *a: None)
    monkeypatch.setattr(br, "git", lambda root, *a: spec["branch"])
    monkeypatch.setattr(br, "build_authors", lambda root, s, lines: {"docs/a.md": "y\n", "scripts/new_tool.py": "print(1)\n"})
    monkeypatch.setattr(batch, "write_new_artifact", lambda suffix, text: ".git/" + TASK + "-" + suffix)
    assert halt_code(batch.step_apply) == "PARENT_DIRECTORY_MISSING"
    assert not (tmp_path / "docs" / "a.md").exists()


def test_adopt_keep_source_is_read_only_through_a_plain_parent_chain(tmp_path):
    work, outside = tmp_path / "work", tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    (outside / "a.md").write_bytes(b"synthetic outside text\n")
    _symlink_or_skip(str(outside), str(work / "docs"), True)
    spec = production_spec(start={"mode": "adopt"})
    spec["authors"]["docs/a.md"]["source"] = {"kind": "keep"}
    assert halt_code(br.source_text, str(work), spec, [], "docs/a.md") == "AUTHOR_PATH_UNSAFE_TARGET"


def _generate_batch(monkeypatch, rec, fail=None):
    spec = production_spec()
    batch = br.Batch.__new__(br.Batch)
    batch.root, batch.task_id, batch.spec = "/nonexistent", TASK, spec

    def verify_hashes(root, table, label):
        rec.calls.append(("worktree", label))
        if fail == label and sum(1 for c in rec.calls if c == ("worktree", label)) == 1:
            raise br.Halt(label)

    monkeypatch.setattr(br, "expect_scope", lambda root, s, label, exact: rec.calls.append(("scope", exact)))
    monkeypatch.setattr(br, "verify_hashes", verify_hashes)
    monkeypatch.setattr(br, "run", lambda args, label, root, timeout=600: rec.calls.append(("run", os.path.basename(args[1]))) or "")
    return batch


def test_generate_checks_authors_before_any_generator_and_again_after(monkeypatch):
    rec = _Recorder()
    _generate_batch(monkeypatch, rec).step_generate()
    assert rec.calls == [("scope", False), ("worktree", "GENERATE_AUTHOR_DRIFT"), ("run", "fingerprint.py"),
                         ("run", "execution_record.py"), ("scope", True), ("worktree", "GENERATE_AUTHOR_DRIFT")]


def test_generate_runs_no_generator_on_drifted_authors(monkeypatch):
    rec = _Recorder()
    batch = _generate_batch(monkeypatch, rec, fail="GENERATE_AUTHOR_DRIFT")
    assert halt_code(batch.step_generate) == "GENERATE_AUTHOR_DRIFT"
    assert not any(c[0] == "run" for c in rec.calls)


# --- G4 slice 2: must-read closure (B-107) ---------------------------------------------------

ALL_RULES = br.MUST_READ_KERNEL + br.MUST_READ_PRODUCTION + tuple(r for _, rs in br.MUST_READ_BY_PREFIX for r in rs)


def _rules_repo(tmp_path, extra=None):
    files = {rel: ("# " + rel + "\n").encode() for rel in ALL_RULES}
    files.update({"runtime/gw/AGENTS.md": b"# gw\n", "skills/AGENTS.md": b"# skills\n",
                  "skills/execution/AGENTS.md": b"# exec\n", "docs/a.md": b"a\n", "skills/execution/x/SKILL.md": b"s\n"})
    files.update(extra or {})
    return _repo_with(tmp_path, files)


def _paths(closure):
    return [f["path"] for f in closure["files"]]


def test_promotion_must_read_is_the_kernel_at_the_candidate(tmp_path):
    repo, head = _rules_repo(tmp_path)
    spec = {"kind": "promotion", "base_oid": "a" * 40, "candidate_oid": head}
    closure = br.derive_must_read(repo, spec)
    assert closure["commit"] == head and _paths(closure) == list(br.MUST_READ_KERNEL)


def test_production_must_read_adds_production_rules_without_unrelated_scoped_files(tmp_path):
    repo, head = _rules_repo(tmp_path)
    spec = production_spec(base_oid=head)
    assert _paths(br.derive_must_read(repo, spec)) == list(br.MUST_READ_KERNEL + br.MUST_READ_PRODUCTION)


def test_skills_and_runtime_paths_add_path_rules_and_every_scoped_agents_on_the_way(tmp_path):
    repo, head = _rules_repo(tmp_path)
    spec = production_spec(base_oid=head)
    spec["authors"] = {"skills/execution/x/SKILL.md": {}, "runtime/gw/src/a.js": {}}
    expected = list(br.MUST_READ_KERNEL + br.MUST_READ_PRODUCTION + br.MUST_READ_BY_PREFIX[0][1]) + \
        ["runtime/gw/AGENTS.md", "skills/AGENTS.md", "skills/execution/AGENTS.md"]
    assert _paths(br.derive_must_read(repo, spec)) == expected


def test_must_read_hashes_are_lf_blob_hashes_at_the_binding_commit(tmp_path):
    repo, head = _rules_repo(tmp_path, {"AGENTS.md": b"# root\r\nline\r\n"})
    (tmp_path / "AGENTS.md").write_bytes(b"changed in the work tree\n")   # the work tree is not the source
    closure = br.derive_must_read(repo, production_spec(base_oid=head))
    assert closure["files"][0] == {"path": "AGENTS.md", "sha256": sha("# root\nline\n")}


@pytest.mark.parametrize("rel", [".agents/rules/new-rule.md", ".agents/rules/nested/deeper.md"])
def test_unmapped_rule_file_stops(tmp_path, rel):
    repo, head = _rules_repo(tmp_path, {rel: b"# new\n"})
    assert halt_code(br.derive_must_read, repo, production_spec(base_oid=head)) == "MUST_READ_RULE_UNMAPPED"


def test_missing_kernel_file_stops(tmp_path):
    repo, _ = _rules_repo(tmp_path)
    _git(repo, "rm", "-q", "PRINCIPLES.md")
    _git(repo, "commit", "-q", "-m", "drop")
    head = _git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    assert halt_code(br.derive_must_read, repo, production_spec(base_oid=head)) == "MUST_READ_FILE_MISSING"


def test_unknown_binding_commit_stops(tmp_path):
    # Fault injection: a binding commit the repository cannot read is a stop, never an empty closure.
    repo, _ = _rules_repo(tmp_path)
    assert halt_code(br.derive_must_read, repo, production_spec(base_oid="e" * 40)) == "GIT_FAILED"


def _must_read_lines(spec, closure, section=None, body=None):
    """A prompt with a formal must-read section (default: the exact generated lines) and the MUST_READ_JSON block."""
    blocks = production_blocks(spec)
    blocks["MUST_READ_JSON"] = closure
    if section is None:
        section = br.must_read_lines(TASK, closure)
    head = body if body is not None else "二、動手前必讀\n" + "\n".join(section) + "\n每個檔案都必須讀到檔尾。\n三、固定命令\n"
    return lines_of(head + prompt(blocks))


def test_check_must_read_accepts_the_exact_closure(tmp_path):
    repo, head = _rules_repo(tmp_path)
    spec = production_spec(base_oid=head)
    assert br.check_must_read(repo, spec, _must_read_lines(spec, br.derive_must_read(repo, spec))) is None


@pytest.mark.parametrize("mutate", [
    lambda c: c["files"].pop(),                                              # a rule left out
    lambda c: c["files"].append({"path": "docs/a.md", "sha256": "0" * 64}),  # an extra file
    lambda c: c["files"].reverse(),                                          # another order
    lambda c: c["files"][0].update(sha256="0" * 64),                        # stale content
    lambda c: c.update(commit="a" * 40),                                     # another commit
    lambda c: c.update(schema_version=2),
])
def test_check_must_read_stops_on_any_difference(tmp_path, mutate):
    repo, head = _rules_repo(tmp_path)
    spec = production_spec(base_oid=head)
    closure = br.derive_must_read(repo, spec)
    mutate(closure)
    assert halt_code(br.check_must_read, repo, spec, _must_read_lines(spec, closure)) == "MUST_READ_MISMATCH"


@pytest.mark.parametrize("body", [None, "not json", "[]"])
def test_check_must_read_stops_on_a_missing_or_invalid_block(tmp_path, body):
    repo, head = _rules_repo(tmp_path)
    spec = production_spec(base_oid=head)
    blocks = production_blocks(spec)
    if body is not None:
        blocks["MUST_READ_JSON"] = body
    assert halt_code(br.check_must_read, repo, spec, lines_of(prompt(blocks))) == "MUST_READ_BLOCK_INVALID"


def test_must_read_block_name_cannot_be_an_author_source():
    spec = production_spec()
    blocks = production_blocks(spec)
    spec["authors"]["docs/a.md"]["source"] = {"kind": "block", "name": "MUST_READ_JSON"}
    assert halt_code(br.load_spec, lines_of(prompt(blocks)), TASK) == "SPEC_SOURCE_INVALID"


def test_every_tracked_rule_file_is_mapped():
    # Repository conformity: the real .agents/rules/ has no file outside the runner's lists.
    out = subprocess.run(["git", "ls-files", "-z", ".agents/rules"], cwd=os.path.dirname(SCRIPTS_DIR),
                         capture_output=True, check=True).stdout.decode().split("\0")
    assert {p for p in out if p.endswith(".md")} <= set(ALL_RULES)


def _preflight_batch(monkeypatch, calls, fail=None):
    batch = br.Batch.__new__(br.Batch)
    batch.root, batch.task_id, batch.spec, batch.lines = os.path.dirname(SCRIPTS_DIR), TASK, production_spec(), ["x"]
    batch.prompt_rel = ".git/" + TASK + "-prompt.txt"
    runner_blob = br.git_blob_sha1(open(br.__file__, "rb").read())
    monkeypatch.setattr(br, "git", lambda root, *a, **k: runner_blob)
    monkeypatch.setattr(br, "run", lambda args, label, root, timeout=600: calls.append(label) or "")

    def check(root, spec, lines):
        calls.append("MUST_READ")
        if fail:
            raise br.Halt(fail)
    monkeypatch.setattr(br, "check_must_read", check)
    return batch


def test_preflight_checks_the_must_read_closure_then_the_work_tree(monkeypatch):
    calls = []
    batch = _preflight_batch(monkeypatch, calls)
    monkeypatch.setattr(br, "derive_must_read", lambda root, spec: {"files": []})
    monkeypatch.setattr(br, "check_must_read_worktree", lambda root, closure: calls.append("WORKTREE"))
    batch.step_preflight()
    assert calls[-2:] == ["MUST_READ", "WORKTREE"]


def test_preflight_stops_when_the_work_tree_differs(monkeypatch):
    calls = []
    batch = _preflight_batch(monkeypatch, calls)
    monkeypatch.setattr(br, "derive_must_read", lambda root, spec: {"files": []})

    def drift(root, closure):
        raise br.Halt("MUST_READ_WORKTREE_DRIFT")
    monkeypatch.setattr(br, "check_must_read_worktree", drift)
    assert halt_code(batch.step_preflight) == "MUST_READ_WORKTREE_DRIFT"


def test_preflight_stops_when_the_must_read_closure_differs(monkeypatch):
    calls = []
    assert halt_code(_preflight_batch(monkeypatch, calls, fail="MUST_READ_MISMATCH").step_preflight) == "MUST_READ_MISMATCH"


# Hand-written expectations from the decided specification (independent of the runner's constants).
SPEC_KERNEL = ["AGENTS.md", "PRINCIPLES.md", ".agents/rules/role-boundaries.md", ".agents/rules/git-and-reporting.md",
               ".agents/rules/governance-gate-integrity.md", ".agents/rules/powershell-encoding-protocol.md"]
SPEC_PRODUCTION = SPEC_KERNEL + [".agents/rules/prompt-preflight.md", ".agents/rules/secret-output-safety.md"]
SPEC_SKILLS = [".agents/rules/skills-architecture.md", ".agents/rules/skill-engineering-guardrails.md"]


def test_written_specification_promotion_production_and_skills(tmp_path):
    repo, head = _rules_repo(tmp_path)
    promo = {"kind": "promotion", "base_oid": "a" * 40, "candidate_oid": head}
    assert _paths(br.derive_must_read(repo, promo)) == SPEC_KERNEL
    assert _paths(br.derive_must_read(repo, production_spec(base_oid=head))) == SPEC_PRODUCTION
    skills = production_spec(base_oid=head)
    skills["authors"] = {"skills/execution/x/SKILL.md": {}}
    assert _paths(br.derive_must_read(repo, skills)) == SPEC_PRODUCTION + SPEC_SKILLS + ["skills/AGENTS.md", "skills/execution/AGENTS.md"]


def _section_case(tmp_path):
    repo, head = _rules_repo(tmp_path)
    spec = production_spec(base_oid=head)
    return repo, spec, br.derive_must_read(repo, spec)


@pytest.mark.parametrize("edit", [
    lambda s: s[:2],                                          # the section leaves rules out (JSON still complete)
    lambda s: [s[0], s[2], s[1]] + s[3:],                     # another order
    lambda s: ["1. AGENTS.md"],                               # a hand-written list only
    lambda s: s + ["99. 本批允許修改之路徑無 scoped 規則檔"],      # any other numbered line in the section
    lambda s: [line.replace("2. ", "3. ", 1) for line in s],  # wrong numbering
])
def test_check_must_read_stops_when_the_section_differs(tmp_path, edit):
    repo, spec, closure = _section_case(tmp_path)
    lines = _must_read_lines(spec, closure, section=edit(br.must_read_lines(TASK, closure)))
    assert halt_code(br.check_must_read, repo, spec, lines) == "MUST_READ_SECTION_MISMATCH"


def test_check_must_read_stops_when_the_list_sits_outside_the_formal_section(tmp_path):
    repo, spec, closure = _section_case(tmp_path)
    listed = "\n".join(br.must_read_lines(TASK, closure))
    for body in ("二、其他說明\n" + listed + "\n三、固定命令\n",                                   # no formal section
                 "二、動手前必讀\n三、固定命令\n" + listed + "\n",                               # list under another heading
                 "二、動手前必讀\n```\n" + listed + "\n```\n三、固定命令\n",                    # list inside a code fence
                 "二、動手前必讀\n" + listed + "\n# 動手前必讀\n" + listed + "\n"):           # two formal sections
        lines = _must_read_lines(spec, closure, body=body)
        assert halt_code(br.check_must_read, repo, spec, lines) == "MUST_READ_SECTION_MISMATCH", body


def test_check_must_read_section_probe_failure_stops(tmp_path, monkeypatch):
    # Fault injection: the section locator failing is a stop, never an acceptance.
    repo, spec, closure = _section_case(tmp_path)
    lines = _must_read_lines(spec, closure)

    def broken(text):
        raise ValueError("locator failed")
    monkeypatch.setattr(br, "extract_must_read_section", broken)
    assert halt_code(br.check_must_read, repo, spec, lines) == "MUST_READ_SECTION_MISMATCH"


def test_runner_uses_the_validators_section_rule():
    import validate_prompt_manifest as vpm
    assert br.extract_must_read_section is vpm.extract_must_read_section


def test_worktree_must_read_files_equal_to_the_binding_commit_pass(tmp_path):
    repo, spec, closure = _section_case(tmp_path)
    (tmp_path / "AGENTS.md").write_bytes(("# AGENTS.md\n").replace("\n", "\r\n").encode())   # CRLF checkout is fine
    assert br.check_must_read_worktree(repo, closure) is None


@pytest.mark.parametrize("change", [
    lambda root: (root / ".agents/rules/role-boundaries.md").write_bytes(b"# locally edited\n"),   # adopt or local edit
    lambda root: (root / "PRINCIPLES.md").unlink(),                                                # file missing
])
def test_worktree_must_read_drift_stops(tmp_path, change):
    repo, spec, closure = _section_case(tmp_path)
    change(tmp_path)
    assert halt_code(br.check_must_read_worktree, repo, closure) == "MUST_READ_WORKTREE_DRIFT"


def test_worktree_must_read_file_behind_a_link_stops(tmp_path):
    repo, spec, closure = _section_case(tmp_path)
    real = tmp_path / "elsewhere.md"
    real.write_bytes((tmp_path / "AGENTS.md").read_bytes())
    (tmp_path / "AGENTS.md").unlink()
    _symlink_or_skip(str(real), str(tmp_path / "AGENTS.md"), False)
    assert halt_code(br.check_must_read_worktree, repo, closure) == "AUTHOR_PATH_UNSAFE_TARGET"


def test_adopt_start_with_an_edited_rule_file_stops_at_preflight(tmp_path):
    # Second-opinion counterexample: adopt hashes cannot stand in for the must-read binding.
    repo, head = _rules_repo(tmp_path)
    (tmp_path / ".agents/rules/role-boundaries.md").write_bytes(b"# edited under adopt\n")
    spec = production_spec(base_oid=head, start={"mode": "adopt", "start_branch": "batch/prev-261008",
                                                 "adopt_hashes": {".agents/rules/role-boundaries.md": sha("# edited under adopt\n")}})
    spec["authors"][".agents/rules/role-boundaries.md"] = {"source": {"kind": "keep"}, "sha256": sha("# edited under adopt\n")}
    closure = br.derive_must_read(repo, spec)
    assert br.check_must_read(repo, spec, _must_read_lines(spec, closure)) is None   # the prompt itself is consistent
    assert halt_code(br.check_must_read_worktree, repo, closure) == "MUST_READ_WORKTREE_DRIFT"


# --- G4 slice 3a: Windows device names and hard links (B-107) -------------------------------

# Hand-written expectations. Official: Microsoft "Naming Files, Paths, and Namespaces" (reserved device names,
# also followed by an extension; superscript digits one to three count as digits). Policy: project additions.
OFFICIAL_DEVICE_SEGMENTS = (["CON", "PRN", "AUX", "NUL"] + ["COM%d" % i for i in range(1, 10)]
                            + ["LPT%d" % i for i in range(1, 10)]
                            + ["COM¹", "COM²", "COM³", "LPT¹", "LPT²", "LPT³"])
POLICY_DEVICE_SEGMENTS = ["COM0", "LPT0", "CONIN$", "CONOUT$"]


@pytest.mark.parametrize("name", OFFICIAL_DEVICE_SEGMENTS + POLICY_DEVICE_SEGMENTS)
def test_windows_device_name_is_rejected_in_any_case_with_any_extension_in_any_segment(name):
    for seg in (name, name.lower(), name.title(), name + ".txt", name.lower() + ".tar.gz", name.title() + ".md",
                name + " .md"):
        for path in (seg, "docs/" + seg, seg + "/a.md", "docs/" + seg + "/a.md"):
            assert br.windows_device_segment(seg) is True, seg
            assert br.safe_author_path(path) is False, path


@pytest.mark.parametrize("path", ["docs/nul.txt", "AUX/a.md", "docs/Com¹.md", "docs/conout$", "docs/lpt0.md"])
def test_device_name_author_path_stops_load_spec(path):
    spec = production_spec()
    blocks = production_blocks(spec)
    spec["authors"][path] = {"source": {"kind": "base"}, "sha256": "0" * 64}
    assert halt_code(br.load_spec, lines_of(prompt(blocks)), TASK) == "SPEC_AUTHOR_PATH_INVALID"


@pytest.mark.parametrize("path", ["docs/console.md", "docs/CONNECT.md", "docs/com10.md", "docs/LPT10.txt", "docs/com.md",
                                  "docs/lpt", "docs/auxiliary/a.md", "docs/nul_notes.md", "docs/prn-guide.md",
                                  "docs/xcon.md", "docs/CONIN.md", "docs/COM⁴.md", "docs/.con", "docs/a.nul"])
def test_names_that_only_resemble_device_names_stay_accepted(path):
    assert br.safe_author_path(path) is True


def test_device_name_rule_keeps_the_trailing_dot_and_space_rules():
    for path in ("docs/a.md.", "docs/a.md ", "docs/CON.", "docs/nul "):
        assert br.safe_author_path(path) is False


def _hardlink_or_skip(src, dst):
    try:
        os.link(src, dst)
    except (OSError, NotImplementedError, AttributeError) as exc:
        pytest.skip("capability gap: hard links cannot be created here (" + type(exc).__name__ + ")")


def test_author_target_hard_linked_to_a_file_outside_stops_and_the_outside_file_is_unchanged(tmp_path):
    work, outside = tmp_path / "work", tmp_path / "outside"
    (work / "docs").mkdir(parents=True)
    outside.mkdir()
    (outside / "a.md").write_bytes(b"synthetic outside text\n")
    _hardlink_or_skip(str(outside / "a.md"), str(work / "docs" / "a.md"))
    assert halt_code(br.author_target, str(work), "docs/a.md") == "AUTHOR_PATH_UNSAFE_TARGET"
    assert (outside / "a.md").read_bytes() == b"synthetic outside text\n"


def test_author_target_hard_linked_inside_the_work_tree_stops_for_both_names(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_bytes(b"x\n")
    _hardlink_or_skip(str(tmp_path / "docs" / "a.md"), str(tmp_path / "docs" / "b.md"))
    assert halt_code(br.author_target, str(tmp_path), "docs/a.md") == "AUTHOR_PATH_UNSAFE_TARGET"
    assert halt_code(br.author_target, str(tmp_path), "docs/b.md") == "AUTHOR_PATH_UNSAFE_TARGET"


def test_author_target_single_link_file_and_missing_file_are_returned(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_bytes(b"x\n")
    base = os.path.realpath(str(tmp_path))
    assert br.author_target(str(tmp_path), "docs/a.md") == os.path.join(base, "docs", "a.md")
    assert br.author_target(str(tmp_path), "docs/new.md") == os.path.join(base, "docs", "new.md")


def test_author_target_directory_in_place_of_the_file_stops(tmp_path):
    (tmp_path / "docs" / "a.md").mkdir(parents=True)
    assert halt_code(br.author_target, str(tmp_path), "docs/a.md") == "AUTHOR_PATH_UNSAFE_TARGET"


def _fake_target_lstat(monkeypatch, target, result):
    real = os.lstat
    def fake(path, *a, **k):
        if os.fspath(path) == target:
            if isinstance(result, BaseException):
                raise result
            return result
        return real(path, *a, **k)
    monkeypatch.setattr(br.os, "lstat", fake)


@pytest.mark.parametrize("nlink", [0, 2, 3])
def test_author_target_link_count_other_than_one_stops(tmp_path, monkeypatch, nlink):
    # Fault injection: 0 stands for a link count that cannot be determined.
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_bytes(b"x\n")
    target = os.path.join(os.path.realpath(str(tmp_path)), "docs", "a.md")
    st = os.lstat(target)
    fake = os.stat_result((st.st_mode, st.st_ino, st.st_dev, nlink, st.st_uid, st.st_gid, st.st_size,
                           int(st.st_atime), int(st.st_mtime), int(st.st_ctime)))
    _fake_target_lstat(monkeypatch, target, fake)
    assert halt_code(br.author_target, str(tmp_path), "docs/a.md") == "AUTHOR_PATH_UNSAFE_TARGET"


@pytest.mark.parametrize("error", [PermissionError("denied"), OSError("probe failed"), ValueError("bad path")])
def test_author_target_link_count_probe_failure_stops(tmp_path, monkeypatch, error):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_bytes(b"x\n")
    target = os.path.join(os.path.realpath(str(tmp_path)), "docs", "a.md")
    _fake_target_lstat(monkeypatch, target, error)
    assert halt_code(br.author_target, str(tmp_path), "docs/a.md") == "AUTHOR_PATH_UNSAFE_TARGET"


def _apply_batch(work, monkeypatch, texts):
    spec = production_spec()
    batch = br.Batch.__new__(br.Batch)
    batch.root, batch.task_id, batch.spec = str(work), TASK, spec
    batch.lines = lines_of(prompt(production_blocks(spec)))
    monkeypatch.setattr(br, "expect_head_clean", lambda *a: None)
    monkeypatch.setattr(br, "git", lambda root, *a: spec["branch"])
    monkeypatch.setattr(br, "build_authors", lambda root, s, lines: dict(texts))
    monkeypatch.setattr(batch, "write_new_artifact", lambda suffix, text: ".git/" + TASK + "-" + suffix)
    return batch


def test_apply_writes_nothing_when_a_later_target_is_hard_linked_outside(tmp_path, monkeypatch):
    # docs/a.md sorts first and is a plain file; scripts/new_tool.py is a hard link to a file outside.
    work, outside = tmp_path / "work", tmp_path / "outside"
    (work / "docs").mkdir(parents=True)
    (work / "scripts").mkdir()
    outside.mkdir()
    (work / "docs" / "a.md").write_bytes(b"original\n")
    (outside / "tool.py").write_bytes(b"synthetic outside program\n")
    _hardlink_or_skip(str(outside / "tool.py"), str(work / "scripts" / "new_tool.py"))
    batch = _apply_batch(work, monkeypatch, {"docs/a.md": "y\n", "scripts/new_tool.py": "print(1)\n"})
    assert halt_code(batch.step_apply) == "AUTHOR_PATH_UNSAFE_TARGET"
    assert (work / "docs" / "a.md").read_bytes() == b"original\n"
    assert (outside / "tool.py").read_bytes() == b"synthetic outside program\n"


def test_apply_writes_nothing_when_a_later_target_is_a_directory(tmp_path, monkeypatch):
    (tmp_path / "docs").mkdir()
    (tmp_path / "scripts" / "new_tool.py").mkdir(parents=True)
    (tmp_path / "docs" / "a.md").write_bytes(b"original\n")
    batch = _apply_batch(tmp_path, monkeypatch, {"docs/a.md": "y\n", "scripts/new_tool.py": "print(1)\n"})
    assert halt_code(batch.step_apply) == "AUTHOR_PATH_UNSAFE_TARGET"
    assert (tmp_path / "docs" / "a.md").read_bytes() == b"original\n"


def test_worktree_hash_check_stops_on_a_hard_link_before_any_read_process(tmp_path, monkeypatch):
    work, outside = tmp_path / "work", tmp_path / "outside"
    (work / "docs").mkdir(parents=True)
    outside.mkdir()
    (outside / "z.md").write_bytes(b"synthetic outside text\n")
    _hardlink_or_skip(str(outside / "z.md"), str(work / "docs" / "z.md"))
    calls = []
    monkeypatch.setattr(br, "run", lambda args, label, root, timeout=600: calls.append(args) or "")
    table = {"docs/a.md": "0" * 64, "docs/z.md": "1" * 64}
    assert halt_code(br.verify_hashes, str(work), table, "FOCUSED_AUTHOR_DRIFT") == "AUTHOR_PATH_UNSAFE_TARGET"
    assert calls == []


def test_adopt_keep_source_that_is_hard_linked_stops_before_reading(tmp_path):
    work, outside = tmp_path / "work", tmp_path / "outside"
    (work / "docs").mkdir(parents=True)
    outside.mkdir()
    (outside / "a.md").write_bytes(b"synthetic outside text\n")
    _hardlink_or_skip(str(outside / "a.md"), str(work / "docs" / "a.md"))
    spec = production_spec(start={"mode": "adopt"})
    spec["authors"]["docs/a.md"]["source"] = {"kind": "keep"}
    assert halt_code(br.source_text, str(work), spec, [], "docs/a.md") == "AUTHOR_PATH_UNSAFE_TARGET"


def test_worktree_must_read_file_that_is_hard_linked_stops(tmp_path):
    repo, spec, closure = _section_case(tmp_path)
    _hardlink_or_skip(str(tmp_path / "AGENTS.md"), str(tmp_path.parent / (tmp_path.name + "-agents-copy.md")))
    assert halt_code(br.check_must_read_worktree, repo, closure) == "AUTHOR_PATH_UNSAFE_TARGET"


def test_author_target_non_regular_entry_with_one_link_stops(tmp_path, monkeypatch):
    # Fault injection: on Windows a directory reports one link, so the regular-file rule must stop it by itself.
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_bytes(b"x\n")
    target = os.path.join(os.path.realpath(str(tmp_path)), "docs", "a.md")
    st = os.lstat(target)
    fake = os.stat_result((stat.S_IFDIR | 0o755, st.st_ino, st.st_dev, 1, st.st_uid, st.st_gid, st.st_size,
                           int(st.st_atime), int(st.st_mtime), int(st.st_ctime)))
    _fake_target_lstat(monkeypatch, target, fake)
    assert halt_code(br.author_target, str(tmp_path), "docs/a.md") == "AUTHOR_PATH_UNSAFE_TARGET"


def test_author_target_named_pipe_stops(tmp_path):
    (tmp_path / "docs").mkdir()
    if not hasattr(os, "mkfifo"):
        pytest.skip("capability gap: named pipes cannot be created here (no os.mkfifo)")
    os.mkfifo(str(tmp_path / "docs" / "a.md"))
    assert os.lstat(str(tmp_path / "docs" / "a.md")).st_nlink == 1
    assert halt_code(br.author_target, str(tmp_path), "docs/a.md") == "AUTHOR_PATH_UNSAFE_TARGET"


def test_apply_write_failure_after_the_checks_is_not_atomic(tmp_path, monkeypatch):
    # Documented limitation (second opinion N1): the checks precede every write, but the writes are not one
    # transaction. An access error on the second target leaves the first target written and stops the step.
    (tmp_path / "docs").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "docs" / "a.md").write_bytes(b"original\n")
    batch = _apply_batch(tmp_path, monkeypatch, {"docs/a.md": "y\n", "scripts/new_tool.py": "print(1)\n"})
    real_open = open
    failing = os.path.join(os.path.realpath(str(tmp_path)), "scripts", "new_tool.py")
    def fake_open(file, mode="r", *a, **k):
        if os.fspath(file) == failing and "w" in mode:
            raise PermissionError("synthetic access error")
        return real_open(file, mode, *a, **k)
    monkeypatch.setattr("builtins.open", fake_open)
    with pytest.raises(PermissionError):
        batch.step_apply()
    monkeypatch.setattr("builtins.open", real_open)
    assert (tmp_path / "docs" / "a.md").read_bytes() == b"y\n"
    assert not (tmp_path / "scripts" / "new_tool.py").exists()




class _SyntheticStepRecord:
    """Test-only stdout sink for fake Batch objects without a .git task-artifact guard."""
    def __init__(self, *_args):
        self.stdout = sys.stdout
    def write(self, value):
        return self.stdout.write(value)
    def flush(self):
        self.stdout.flush()
    def finish(self, result):
        return True
    def abort(self):
        pass

def test_main_locks_the_task_when_a_step_raises_unexpectedly(monkeypatch, capsys):
    # The stop after a non-atomic write failure: main records UNEXPECTED_<type> and the task stays locked.
    from pathlib import Path as _P
    monkeypatch.chdir(str(_P(br.__file__).resolve().parent.parent))
    saved = {}

    class FakeBatch:
        def __init__(self, root, task_id):
            self.root, self.task_id = root, task_id
            self.spec = {"kind": "production", "e24": True, "focused": None}
            self.prompt_bytes = b"synthetic prompt"

        def step_apply(self):
            raise PermissionError("synthetic access error")

    monkeypatch.setattr(br, "Batch", FakeBatch)
    monkeypatch.setattr(br, "load_control", lambda b: {"task_id": TASK, "prompt_sha256": br.sha256_bytes(b"synthetic prompt"),
                                                       "runner_sha256": "R", "done": ["preflight", "setup", "e24"],
                                                       "halted": None})
    monkeypatch.setattr(br, "accepted_runner_sha", lambda root, spec, control, runner_sha: "R")
    monkeypatch.setattr(br, "save_control", lambda b, c: saved.update(c))
    monkeypatch.setattr(br, '_StepRecord', _SyntheticStepRecord)
    assert br.main(["--task-id", TASK, "apply"]) == 1
    assert saved["halted"] == "apply:UNEXPECTED_PermissionError"
    assert "S1 UNEXPECTED_PermissionError | step apply" in capsys.readouterr().out


# --- B-119 / U-04: before-control production admission ------------------------

def _u04_batch(mode='clean'):
    b=br.Batch.__new__(br.Batch)
    b.root='isolated-root'
    b.spec={'kind':'production','base_oid':BASE,
            'start': {'mode': mode, 'start_branch':'batch/adopt-261020',
                      'adopt_hashes': {'docs/a.md': '1'*64}} if mode=='adopt' else {'mode':'clean'},
            'branch':'batch/u04-261020'}
    return b


def _u04_git(monkeypatch, *, head=BASE, branch='', remote=BASE, shallow=False):
    calls=[]
    def fake(root,*args,**kwargs):
        calls.append(args)
        if args==('rev-parse','--is-shallow-repository'):
            return 'true' if shallow else 'false'
        if args==('rev-parse','HEAD'):
            return head
        if args==('branch','--show-current'):
            return branch
        if args==('ls-remote','origin','refs/heads/main'):
            if remote == 'RAISE':
                raise br.Halt('START_REMOTE_QUERY_FAILED')
            return remote+'\trefs/heads/main' if remote else ''
        raise AssertionError(args)
    monkeypatch.setattr(br,'git',fake)
    monkeypatch.setattr(br,'status_lines',lambda root: [])
    monkeypatch.setattr(br,'runtime_readiness_check',lambda root: None)
    monkeypatch.setattr(br,'check_sync_client_stopped',lambda *a, **k: None)
    monkeypatch.setattr(br,'check_worktree_sync_hygiene',lambda root: {'files_checked':0,'elapsed_sec':0.0,'budget_sec':30.0,'budget_exceeded':False})
    return calls


@pytest.mark.parametrize('branch', ['', 'main', 'batch/old-261019'])
def test_u04_clean_correct_head_accepts_detached_and_old_branch(monkeypatch,branch):
    calls=_u04_git(monkeypatch,branch=branch)
    br.precontrol_start_guard(_u04_batch())
    assert ('ls-remote','origin','refs/heads/main') in calls
    assert not any(args and args[0] in ('fetch','switch','commit') for args in calls)


@pytest.mark.parametrize('case', ['wrong_head','dirty','remote_drift','remote_missing',
                                   'remote_bad_sha','query_error','shallow'])
def test_u04_rejects_without_fetch_or_branch_mutation(monkeypatch,case):
    head='b'*40 if case=='wrong_head' else BASE
    remote=('b'*40 if case=='remote_drift' else '' if case=='remote_missing' else
            'bad' if case=='remote_bad_sha' else 'RAISE' if case=='query_error' else BASE)
    calls=_u04_git(monkeypatch,head=head,remote=remote,shallow=case=='shallow')
    if case=='dirty':
        monkeypatch.setattr(br,'status_lines',lambda root:['?? illegal.tmp'])
    expected=('START_STATE_MISMATCH' if case in ('wrong_head','dirty') else
              'ORIGIN_MAIN_DRIFT' if case=='remote_drift' else
              'START_REMOTE_QUERY_INVALID' if case in ('remote_missing','remote_bad_sha') else
              'START_REMOTE_QUERY_FAILED' if case=='query_error' else 'SHALLOW_CLONE')
    assert halt_code(br.precontrol_start_guard,_u04_batch())==expected
    assert not any(args and args[0] in ('fetch','switch','commit') for args in calls)


def test_u04_adopt_accepts_valid_existing_scope_and_hashes(monkeypatch):
    calls=_u04_git(monkeypatch,branch='batch/adopt-261020')
    monkeypatch.setattr(br,'staged_paths',lambda root:[])
    monkeypatch.setattr(br,'expect_adopt_scope',lambda *args: None)
    monkeypatch.setattr(br,'verify_hashes',lambda *args: None)
    br.precontrol_start_guard(_u04_batch('adopt'))
    assert ('ls-remote','origin','refs/heads/main') in calls


@pytest.mark.parametrize('problem', ['branch','index','scope','hash'])
def test_u04_adopt_rejects_invalid_start(monkeypatch,problem):
    calls=_u04_git(monkeypatch,branch='wrong' if problem=='branch' else 'batch/adopt-261020')
    monkeypatch.setattr(br,'staged_paths',lambda root:['docs/a.md'] if problem=='index' else [])
    def scope(*args):
        if problem=='scope':
            raise br.Halt('PRECONTROL_SCOPE_MISMATCH')
    def hashes(*args):
        if problem=='hash':
            raise br.Halt('PRECONTROL_ADOPT_HASH_MISMATCH')
    monkeypatch.setattr(br,'expect_adopt_scope',scope)
    monkeypatch.setattr(br,'verify_hashes',hashes)
    assert halt_code(br.precontrol_start_guard,_u04_batch('adopt'))=='START_STATE_MISMATCH'
    assert ('ls-remote','origin','refs/heads/main') not in calls


def test_u04_first_preflight_checks_guard_before_new_control(monkeypatch,tmp_path):
    class Stub:
        def __init__(self,*args):
            self.spec={'kind':'production','base_oid':BASE,'start':{'mode':'clean'}}
            self.root=str(tmp_path)
            self.prompt_bytes=b'canonical bytes'
            self.prompt_rel='.git/UNIT-BATCH-261008-prompt.txt'
            self.lines=[]
            self.control_rel='.git/UNIT-BATCH-261008-control.json'
            self.task_id=TASK
        def write_new_artifact(self,*args):
            raise AssertionError('control must not be written on invalid HEAD')
    monkeypatch.setattr(br,'Batch',Stub)
    monkeypatch.setattr(br,'derive_steps',lambda spec:['preflight','setup'])
    monkeypatch.setattr(br,'load_control',lambda batch:None)
    monkeypatch.setattr(br,'precontrol_start_guard',lambda batch: (_ for _ in ()).throw(br.Halt('START_STATE_MISMATCH')))
    monkeypatch.setattr(br.Path,'cwd',lambda:tmp_path)
    monkeypatch.setattr(br,'__file__',str(tmp_path/'scripts'/'batch_runner.py'))
    # main uses the repo root derived from its source file; this is a synthetic
    # admission test and does not need a GitHub remote or a working control file.
    assert br.main(['--task-id', TASK, 'preflight'])==1

# B-115/B-119: readonly is a non-executable delivery kind, not a disguised production batch.
def test_readonly_spec_fixed_probe_only_no_mutations():
    spec = {'schema_version':1, 'task_id':TASK, 'kind':'readonly', 'base_oid':BASE,
            'probe_id':'C9_RECOVERY_PREFLIGHT_V1',
            's1_task_id':'B119-N7N8-POSTMAIN-STATE-R1-261018',
            's1_base_oid':'fdd59488a0632d0654fc6a1251bba004502cef51',
            'allowed_mutation_paths':'NONE', 'required_mutation_paths':'NONE',
            'execution_record_required':False, 'external_artifact_write':'FORBIDDEN'}
    parsed = br.load_spec(lines_of(prompt({'BATCH_SPEC_JSON': spec})), TASK)
    assert parsed == spec and br.derive_steps(parsed) == []
    for key, val in [('probe_id', 'COMMAND'), ('s1_task_id','UNBOUNDED'),
                     ('s1_base_oid','f'*40)]:
        altered = dict(spec, **{key:val})
        assert halt_code(br.load_spec, lines_of(prompt({'BATCH_SPEC_JSON': altered})), TASK) == 'READONLY_PROBE_NOT_REGISTERED'
    for key, val in [('allowed_mutation_paths','docs/TASKBOARD.md'),
                     ('required_mutation_paths','docs/TASKBOARD.md'),
                     ('execution_record_required',True),
                     ('external_artifact_write','DOWNLOADS_BUNDLE_AFTER_PUSH')]:
        altered = dict(spec, **{key:val})
        assert halt_code(br.load_spec, lines_of(prompt({'BATCH_SPEC_JSON': altered})), TASK) == 'READONLY_MUTATION_FORBIDDEN'
    for key in ('script_sha256','readonly_script','branch','authors','ops','commit_message','e24','bundle_output'):
        altered = dict(spec, **{key:'unsafe'})
        assert halt_code(br.load_spec, lines_of(prompt({'BATCH_SPEC_JSON': altered})), TASK) == 'READONLY_SPEC_FIELDS'
    assert halt_code(br.load_spec, lines_of(prompt({'BATCH_SPEC_JSON': spec,
        'READONLY_SCRIPT': 'git push origin main'})), TASK) == 'READONLY_ARBITRARY_SCRIPT_FORBIDDEN'


def test_readonly_runner_rejects_all_steps_before_control_creation(monkeypatch,tmp_path):
    class Stub:
        def __init__(self,*args):
            self.spec={'kind':'readonly'}
            self.prompt_bytes=b'bound'
            self.root=str(tmp_path)
    monkeypatch.setattr(br,'Batch',Stub)
    monkeypatch.setattr(br.Path,'cwd',lambda:tmp_path)
    monkeypatch.setattr(br,'__file__',str(tmp_path/'scripts'/'batch_runner.py'))
    monkeypatch.setattr(br,'load_control',lambda _: (_ for _ in ()).throw(AssertionError('must not load control')))
    for step in ('preflight', 'setup', 'apply', 'stage', 'commit', 'push', 'verify', 'promote', 'postmain'):
        assert br.main(['--task-id', TASK, step]) == 1


@pytest.mark.parametrize('reason', [
    'PYTEST_UNAVAILABLE', 'PYTEST_MISMATCH', 'NODE_MISSING',
    'NODE_RANGE_MISMATCH', 'ENGINES_UNSUPPORTED', 'PYTHON_ALIAS_FORBIDDEN',
])
def test_g5_runtime_reason_classified_without_raw_leak(reason):
    output=('RUNTIME_MISMATCH '+reason+'\n').encode('ascii')
    assert br.classify_failure(1,b'',output)=='exit=1 class='+reason
    assert br.classify_failure(1,b'',b'RUNTIME_MISMATCH PRIVATE_PATH=/user/private')=='exit=1 class=DETAIL_UNAVAILABLE'

def test_g5_runtime_outer_timeout_allows_two_probe_budgets(monkeypatch):
    observed=[]
    def fake_run(args,label,root,timeout=600):
        observed.append((list(args),label,timeout))
        return 'RUNTIME_READY'
    monkeypatch.setattr(br,'run',fake_run)
    br.runtime_readiness_check('/synthetic')
    assert observed==[([br.PY,'scripts/runtime_readiness.py'],'RUNTIME_MISMATCH',50)]


G5_RUNTIME_W01_CLASSES = (
    'PYTEST_MISMATCH', 'PYTEST_UNAVAILABLE', 'NODE_MISSING',
    'NODE_RANGE_MISMATCH', 'ENGINES_UNSUPPORTED', 'PYTHON_ALIAS_FORBIDDEN',
    'NODE_ALIAS_FORBIDDEN', 'PROCESS_NONZERO', 'PROCESS_UNAVAILABLE',
    'SOURCE_INVALID', 'SOURCE_UNREADABLE', 'PYTEST_PIN_INVALID',
    'NVMRC_INVALID', 'ENGINES_INVALID', 'NODE_VERSION_INVALID',
    'PROCESS_OUTPUT_INVALID',
)


@pytest.mark.parametrize('reason', G5_RUNTIME_W01_CLASSES)
@pytest.mark.parametrize('newline', [b'\n', b'\r\n'])
@pytest.mark.parametrize('channel', ['stdout', 'stderr'])
def test_g5_w01_runtime_crlf_exact_both_channels(reason, newline, channel):
    payload = b'RUNTIME_MISMATCH ' + reason.encode('ascii') + newline
    stderr, stdout = (payload, b'') if channel == 'stderr' else (b'', payload)
    assert br.classify_failure(1, stderr, stdout) == 'exit=1 class=' + reason


@pytest.mark.parametrize('newline', [b'\n', b'\r\n'])
def test_g5_w01_rejects_nonanchored_or_invalid_runtime_lines(newline):
    for prefix, suffix in [(b'x', b''), (b'', b' suffix'), (b'', b'\r\r')]:
        payload = prefix + b'RUNTIME_MISMATCH NODE_MISSING' + suffix + newline
        # `\r\r\n` must not be accepted as a valid single CRLF suffix.
        assert br.classify_failure(1, b'', payload) == 'exit=1 class=DETAIL_UNAVAILABLE'
    payload = b'RUNTIME_MISMATCH PRIVATE_DETAIL=token\r\n'
    assert br.classify_failure(1, b'', payload) == 'exit=1 class=DETAIL_UNAVAILABLE'


# B-117/G5 D-2: control atomicity and bounded failure injection; synthetic .git only.
class _D2ControlBatch:
    def __init__(self, root):
        self.root = str(root)
        self.task_id = TASK
        self.control_rel = '.git/' + TASK + '-control.json'

    def artifact(self, suffix):
        rel = '.git/' + self.task_id + '-' + suffix
        import governance_preflight as gp
        ok, reason = gp.verify_task_artifact_path(self.root, self.task_id, rel)
        if not ok:
            raise br.Halt('ARTIFACT_PATH_GUARD_FAILED')
        return rel


def _d2_control(tmp_path):
    (tmp_path / '.git').mkdir()
    batch = _D2ControlBatch(tmp_path)
    path = tmp_path / batch.control_rel
    path.write_bytes(b'{"prior":true}\n')
    return batch, path


def test_d2_save_control_replaces_same_directory_fsyncs_and_keeps_json(tmp_path, monkeypatch):
    batch, path = _d2_control(tmp_path)
    old = path.stat().st_ino
    original_fsync = br.os.fsync
    original_replace = br.os.replace
    calls = []
    def track_fsync(fd):
        calls.append('fsync')
        return original_fsync(fd)
    def track_replace(src, dst):
        assert Path(src).parent == path.parent
        assert Path(dst) == path
        assert 'fsync' in calls
        calls.append('replace')
        return original_replace(src, dst)
    monkeypatch.setattr(br.os, 'fsync', track_fsync)
    monkeypatch.setattr(br.os, 'replace', track_replace)
    br.save_control(batch, {'done':['apply'], 'halted':None})
    assert json.loads(path.read_text()) == {'done':['apply'], 'halted':None}
    assert path.stat().st_ino != old
    assert calls == ['fsync','replace']
    br.save_control(batch, {'done':['apply','focused'], 'halted':None})
    assert json.loads(path.read_text())['done'] == ['apply','focused']
    assert list(path.parent.glob(TASK + '-control-tmp-*')) == []


@pytest.mark.parametrize('fault', ['write', 'fsync', 'replace'])
def test_d2_control_save_fault_preserves_old_bytes_and_cleans_temp(tmp_path, monkeypatch, fault):
    batch, path = _d2_control(tmp_path)
    original = path.read_bytes()
    if fault == 'write':
        original_fdopen = br.os.fdopen
        class FailStream:
            def __init__(self, stream): self.stream = stream
            def __enter__(self): self.stream.__enter__(); return self
            def __exit__(self, *args): return self.stream.__exit__(*args)
            def write(self, data): raise OSError('synthetic write failure')
            def flush(self): self.stream.flush()
            def fileno(self): return self.stream.fileno()
        monkeypatch.setattr(br.os, 'fdopen', lambda fd,mode: FailStream(original_fdopen(fd,mode)))
    elif fault == 'fsync':
        monkeypatch.setattr(br.os, 'fsync', lambda *args: (_ for _ in ()).throw(OSError('synthetic fsync failure')))
    else:
        monkeypatch.setattr(br.os, 'replace', lambda *args: (_ for _ in ()).throw(PermissionError('synthetic locked target')))
    assert halt_code(br.save_control, batch, {'done':['preflight']}) == 'CONTROL_SAVE_FAILED'
    assert path.read_bytes() == original
    assert list(path.parent.glob(TASK + '-control-tmp-*')) == []


def test_d2_replace_transient_permission_error_is_retried_bounded_then_saved(tmp_path, monkeypatch):
    batch, path = _d2_control(tmp_path)
    real_replace = br.os.replace
    calls, sleeps = [], []
    def flaky(src, dst):
        calls.append(1)
        if len(calls) <= 3:
            raise PermissionError('synthetic transient lock')
        return real_replace(src, dst)
    monkeypatch.setattr(br.os, 'replace', flaky)
    monkeypatch.setattr(br.time, 'sleep', lambda s: sleeps.append(s))
    br.save_control(batch, {'done':['apply'], 'halted':None})
    assert json.loads(path.read_text()) == {'done':['apply'], 'halted':None}
    assert len(calls) == 4 and sleeps == [0.05, 0.1, 0.2]
    assert list(path.parent.glob(TASK + '-control-tmp-*')) == []


def test_d2_replace_persistent_permission_error_stops_after_bounded_attempts(tmp_path, monkeypatch):
    batch, path = _d2_control(tmp_path)
    original = path.read_bytes()
    calls, sleeps = [], []
    def locked(src, dst):
        calls.append(1)
        raise PermissionError('synthetic persistent lock')
    monkeypatch.setattr(br.os, 'replace', locked)
    monkeypatch.setattr(br.time, 'sleep', lambda s: sleeps.append(s))
    assert halt_code(br.save_control, batch, {'done':['preflight']}) == 'CONTROL_SAVE_FAILED'
    assert len(calls) == len(br.CONTROL_REPLACE_RETRY_DELAYS) + 1
    assert sleeps == list(br.CONTROL_REPLACE_RETRY_DELAYS) and sum(sleeps) <= 2.0
    assert path.read_bytes() == original
    assert list(path.parent.glob(TASK + '-control-tmp-*')) == []


@pytest.mark.parametrize('exc', [OSError('synthetic io'), FileNotFoundError('synthetic missing')])
def test_d2_replace_non_permission_error_is_not_retried(tmp_path, monkeypatch, exc):
    batch, path = _d2_control(tmp_path)
    original = path.read_bytes()
    calls, sleeps = [], []
    def broken(src, dst):
        calls.append(1)
        raise exc
    monkeypatch.setattr(br.os, 'replace', broken)
    monkeypatch.setattr(br.time, 'sleep', lambda s: sleeps.append(s))
    assert halt_code(br.save_control, batch, {'done':['preflight']}) == 'CONTROL_SAVE_FAILED'
    assert len(calls) == 1 and sleeps == []
    assert path.read_bytes() == original


def test_d2_existing_control_hardlink_to_outside_rejected_without_mutation(tmp_path):
    batch, path = _d2_control(tmp_path)
    outside = tmp_path / 'outside-control.json'
    try:
        os.link(path, outside)
    except OSError as exc:
        pytest.fail('D-2 hardlink capability missing: ' + type(exc).__name__)
    old = path.read_bytes()
    assert halt_code(br.save_control, batch, {'done':['preflight']}) == 'ARTIFACT_PATH_GUARD_FAILED'
    assert path.read_bytes() == old and outside.read_bytes() == old
    assert list(path.parent.glob(TASK + '-control-tmp-*')) == []


def test_d2_main_emits_s1_and_no_step_pass_when_atomic_control_replace_fails(tmp_path, monkeypatch, capsys):
    # Exercise the caller, not only the save helper: no successful step line is allowed.
    class Stub:
        def __init__(self,*args):
            self.root = str(tmp_path)
            self.task_id = TASK
            self.control_rel = '.git/' + TASK + '-control.json'
            self.prompt_bytes = b'synthetic prompt'
            self.spec = {'kind':'promotion'}
            self.lines = []
        def step_preflight(self): return None
        def artifact(self, suffix): return '.git/' + TASK + '-' + suffix
        def write_new_artifact(self, *args): raise AssertionError('unexpected new control')
    (tmp_path / '.git').mkdir()
    (tmp_path / 'scripts').mkdir()
    (tmp_path / 'scripts' / 'batch_runner.py').write_text('synthetic runner\n')
    (tmp_path / '.git' / (TASK + '-control.json')).write_text('{}')
    monkeypatch.setattr(br, 'Batch', Stub)
    monkeypatch.setattr(br, 'derive_steps', lambda _: ['preflight'])
    monkeypatch.setattr(br, 'load_control', lambda _: {'task_id':TASK,
        'prompt_sha256':br.sha256_bytes(b'synthetic prompt'), 'runner_sha256':'fixed', 'done':[], 'halted':None})
    monkeypatch.setattr(br, 'save_control', lambda *args: (_ for _ in ()).throw(br.Halt('CONTROL_SAVE_FAILED')))
    monkeypatch.setattr(br, 'accepted_runner_sha', lambda *a:'fixed')
    monkeypatch.setattr(br.Path, 'cwd', lambda:tmp_path)
    monkeypatch.setattr(br, '__file__', str(tmp_path / 'scripts' / 'batch_runner.py'))
    monkeypatch.setattr(br, '_StepRecord', _SyntheticStepRecord)
    assert br.main(['--task-id', TASK, 'preflight']) == 1
    out = capsys.readouterr().out
    assert 'S1 CONTROL_SAVE_FAILED | step preflight' in out
    assert 'STEP_PASS' not in out


# B117 R3 — per-stage envelope and gate-only timeout mapping.
def test_r3_gate_envelope_covers_nested_kill_and_margin():
    for stage, limit in br.GATE_LIMITS.items():
        expected = sum(br.stage_timeouts(stage)) + len(br.CANONICAL_GATES[stage]) * 2 * br.KILL_GRACE_SECONDS + br.GATE_MARGIN_SECONDS
        assert limit >= expected
        assert br.validate_gate_limits()
        reduced = dict(br.GATE_LIMITS)
        reduced[stage] = expected - 1
        assert not br.validate_gate_limits(reduced)


def test_r3_gate_timeout_code_only_for_gate_step(tmp_path, monkeypatch):
    import bounded_process
    result = bounded_process.BoundedResult(br.GATE_TIMEOUT_EXIT_CODE, False, None, b'', b'', 'NOT_NEEDED')
    def fake(*args, **kw):
        Path(kw['capture_path']).write_bytes(b'')
        return result
    monkeypatch.setattr(br, 'run_bounded', fake)
    b1 = _bounded_batch(tmp_path/'gate', monkeypatch)
    (tmp_path/'gate').mkdir()
    with pytest.raises(br.Halt, match='PRECOMMIT_GATE_TIMEOUT'):
        b1.bounded('PRECOMMIT', ['-c','pass'], 20, gate_timeout=True)
    b2 = _bounded_batch(tmp_path/'focused', monkeypatch)
    (tmp_path/'focused').mkdir()
    assert halt_code(b2.bounded, 'FOCUSED', ['-c','pass'], 20) == 'FOCUSED_NONZERO'


def test_r3_gate_nonzero_stays_nonzero_and_external_timeout_stays_timeout(tmp_path, monkeypatch):
    import bounded_process
    for status, expected in [
        (bounded_process.BoundedResult(3, False, None, b'', b'', 'NOT_NEEDED'), 'POSTCOMMIT_NONZERO'),
        (bounded_process.BoundedResult(None, True, None, b'', b'', 'TREE_SIGNALLED'), 'POSTCOMMIT_TIMEOUT'),
        (bounded_process.BoundedResult(None, False, 'launch', b'', b'', 'NOT_NEEDED'), 'POSTCOMMIT_LAUNCH_FAILED'),
    ]:
        folder = tmp_path/expected; folder.mkdir()
        def fake(*args, **kw):
            Path(kw['capture_path']).write_bytes(b'')
            return status
        monkeypatch.setattr(br, 'run_bounded', fake)
        b = _bounded_batch(folder, monkeypatch)
        with pytest.raises(br.Halt) as exc:
            b.bounded('POSTCOMMIT', ['-c','pass'], 10, gate_timeout=True)
        assert str(exc.value) == expected

# G3: Original S1 is authoritative even when a second failure hits cleanup/diagnostics.
def test_g3_primary_control_write_s1_survives_secondary_temp_cleanup_failure(tmp_path, monkeypatch):
    batch, path = _d2_control(tmp_path)
    old = path.read_bytes()
    monkeypatch.setattr(br.os, 'fsync', lambda *_: (_ for _ in ()).throw(OSError('first write failure')))
    monkeypatch.setattr(br.os, 'unlink', lambda *_: (_ for _ in ()).throw(PermissionError('second cleanup failure')))
    assert halt_code(br.save_control, batch, {'done':['preflight']}) == 'CONTROL_SAVE_FAILED'
    assert path.read_bytes() == old
    # Cleanup failed: retain the untouched task-local temporary artifact for diagnosis.
    assert len(list(path.parent.glob(TASK + '-control-tmp-*'))) == 1


def test_g3_primary_path_guard_s1_survives_secondary_temp_cleanup_failure(tmp_path, monkeypatch):
    batch, path = _d2_control(tmp_path)
    old = path.read_bytes()
    original_artifact = batch.artifact
    calls = []
    def fail_second_artifact(name):
        calls.append(name)
        if len(calls) == 2:
            raise br.Halt('ARTIFACT_PATH_GUARD_FAILED')
        return original_artifact(name)
    monkeypatch.setattr(batch, 'artifact', fail_second_artifact)
    monkeypatch.setattr(br.os, 'unlink', lambda *_: (_ for _ in ()).throw(PermissionError('cleanup fails')))
    assert halt_code(br.save_control, batch, {'halted':'precommit:PRECOMMIT_NONZERO'}) == 'ARTIFACT_PATH_GUARD_FAILED'
    assert path.read_bytes() == old
    assert len(list(path.parent.glob(TASK + '-control-tmp-*'))) == 1


def test_g3_secondary_unexpected_metadata_error_does_not_mask_original_s1(tmp_path, monkeypatch, capsys):
    class DiagnosticsBatch:
        root = str(tmp_path)
        task_id = TASK
        def artifact(self, name): return '.git/' + TASK + '-' + name
    def fail_metadata(*_args, **_kwargs):
        raise RuntimeError('synthetic secondary metadata error; must not leak')
    def fail_capture(*_args, **_kwargs):
        raise RuntimeError('synthetic tertiary capture error; must not leak')
    monkeypatch.setattr(br, 'create_metadata', fail_metadata)
    monkeypatch.setattr(br, 'create_full_capture', fail_capture)
    batch = DiagnosticsBatch()
    reason = br.Halt('PRECOMMIT_NONZERO')
    br.report_halt(reason, 'precommit')
    br.report_s1_metadata(batch, 'precommit', reason)
    br.report_s1_full_capture(batch, 'precommit', reason)
    assert capsys.readouterr().out.splitlines() == [
        'S1 PRECOMMIT_NONZERO | step precommit',
        'S1_EVIDENCE_STATUS=UNAVAILABLE',
        'S1_FULL_CAPTURE_STATUS=UNAVAILABLE',
    ]


# G3 next slice: a failed control save after a step S1 must not erase the first S1.
@pytest.mark.parametrize('exception,original', [
    (br.Halt('PRECOMMIT_GATE_TIMEOUT'), 'PRECOMMIT_GATE_TIMEOUT'),
    (RuntimeError('synthetic failure'), 'UNEXPECTED_RuntimeError'),
])
def test_g3_halted_step_control_save_failure_preserves_primary_code(tmp_path, monkeypatch, capsys, exception, original):
    class Stub:
        def __init__(self, *_args):
            self.root = str(tmp_path)
            self.task_id = TASK
            self.prompt_bytes = b'synthetic prompt'
            self.spec = {'kind': 'promotion'}
        def step_preflight(self):
            raise exception
    (tmp_path / '.git').mkdir()
    (tmp_path / 'scripts').mkdir()
    (tmp_path / 'scripts' / 'batch_runner.py').write_text('synthetic runner\n')
    monkeypatch.setattr(br, 'Batch', Stub)
    monkeypatch.setattr(br, 'derive_steps', lambda _: ['preflight'])
    monkeypatch.setattr(br, 'load_control', lambda _: {
        'task_id': TASK, 'prompt_sha256': br.sha256_bytes(b'synthetic prompt'),
        'runner_sha256': 'fixed', 'done': [], 'halted': None,
    })
    monkeypatch.setattr(br, 'save_control', lambda *args: (_ for _ in ()).throw(br.Halt('CONTROL_SAVE_FAILED')))
    monkeypatch.setattr(br, 'accepted_runner_sha', lambda *args: 'fixed')
    monkeypatch.setattr(br.Path, 'cwd', lambda: tmp_path)
    monkeypatch.setattr(br, '__file__', str(tmp_path / 'scripts' / 'batch_runner.py'))
    monkeypatch.setattr(br, '_StepRecord', _SyntheticStepRecord)
    assert br.main(['--task-id', TASK, 'preflight']) == 1
    assert capsys.readouterr().out.splitlines() == [
        'S1 CONTROL_SAVE_FAILED | step preflight',
        'S1_PRIMARY ' + original + ' | step preflight',
        'EXECUTOR_REPLY_UNAVAILABLE TIMING_UNAVAILABLE',
    ]

# B115 G3 CI-PENDING-REPLY R1: task-local, single-writer step output and timing.

def _lf(path, text):
    """Byte-exact LF fixture: Path.write_text translates newlines on Windows (B-123 class)."""
    path.write_bytes(text.encode('utf-8'))


def _g3_output_stub(root, spec=None, task=TASK):
    class Stub:
        def __init__(self):
            self.root = str(root)
            self.task_id = task
            self.spec = spec or {'kind': 'promotion'}
            self.prompt_rel = '.git/' + task + '-prompt.txt'
            self.prompt_bytes = b'prompt'
        def artifact(self, name):
            return '.git/' + self.task_id + '-' + name
        def write_new_artifact(self, name, text):
            rel = self.artifact(name)
            with open(Path(self.root) / rel, 'x', encoding='utf-8', newline='') as f:
                f.write(text)
            return rel
    return Stub()


def test_g3_step_record_complete_once_and_preserves_stdout(tmp_path, capsys):
    (tmp_path / '.git').mkdir()
    b = _g3_output_stub(tmp_path)
    record = br._StepRecord(b, 'preflight')
    record.write('STEP_PASS preflight\n')
    assert record.finish(0) is True
    assert capsys.readouterr().out == 'STEP_PASS preflight\n'
    out = tmp_path / '.git' / (TASK + '-step-preflight.out')
    assert out.read_bytes() == b'STEP_PASS preflight\nSTEP_OUTPUT_COMPLETE step=preflight result=0\n'
    assert halt_code(br._StepRecord, b, 'preflight') == 'STEP_OUTPUT_ALREADY_EXISTS'


def test_g3_step_record_secondary_io_failure_never_masks_stdout(tmp_path, monkeypatch, capsys):
    (tmp_path / '.git').mkdir()
    b = _g3_output_stub(tmp_path)
    rec = br._StepRecord(b, 'precommit')
    monkeypatch.setattr(br.os, 'fsync', lambda fd: (_ for _ in ()).throw(OSError('synthetic fsync')))
    rec.write('S1 PRECOMMIT_NONZERO | step precommit\n')
    assert rec.finish(1) is False
    assert capsys.readouterr().out == 'S1 PRECOMMIT_NONZERO | step precommit\n'
    raw = (tmp_path / '.git' / (TASK + '-step-precommit.out')).read_text()
    assert 'STEP_OUTPUT_COMPLETE' not in raw


def test_g3_step_output_complete_and_truncation_fail_closed(tmp_path):
    (tmp_path / '.git').mkdir()
    b = _g3_output_stub(tmp_path)
    st = ['preflight', 'verify']
    control = {'done': st, 'halted': None}
    for step in st:
        _lf((tmp_path / '.git' / (TASK + '-step-' + step + '.out')),
            'STEP_PASS ' + step + '\nSTEP_OUTPUT_COMPLETE step=' + step + ' result=0\n')
    assert br._step_output_lines(b, st, control) == ['STEP_PASS preflight', 'STEP_PASS verify']
    p = tmp_path / '.git' / (TASK + '-step-verify.out')
    _lf(p, 'STEP_PASS verify\n')
    assert halt_code(br._step_output_lines, b, st, control) == 'REPLY_STEP_OUTPUT_TRUNCATED'
    _lf(p, 'STEP_PASS verify\nSTEP_OUTPUT_COMPLETE step=verify result=0\n')
    assert halt_code(br._step_output_lines, b, st, {'done': ['verify'], 'halted': None}) == 'REPLY_CONTROL_INVALID'


def test_g3_legacy_runner_preapply_without_step_records_is_bound(tmp_path, monkeypatch):
    (tmp_path / '.git').mkdir()
    (tmp_path / 'scripts').mkdir()
    _lf((tmp_path / 'scripts' / 'batch_runner.py'), 'new runner\n')
    base = b"PRODUCTION_STEPS = ('preflight', 'setup', 'e24', 'apply', 'generate')\n"
    steps = ['preflight', 'setup', 'e24', 'apply', 'generate']
    spec = {'kind': 'production', 'runner_update': True, 'base_oid': BASE,
            'authors': {br.RUNNER_REL: {'sha256': br.sha256_bytes(b'new runner\n')}}}
    b = _g3_output_stub(tmp_path, spec)
    control = {'done': steps, 'halted': None, 'runner_sha256': br.sha256_bytes(base)}
    monkeypatch.setattr(br, 'git_bytes', lambda root, *args: base)
    _lf((tmp_path / '.git' / (TASK + '-step-generate.out')),
        'STEP_PASS generate\nSTEP_OUTPUT_COMPLETE step=generate result=0\n')
    assert br._step_output_lines(b, steps, control) == ['STEP_PASS ' + s for s in steps]
    assert halt_code(br._step_output_lines, b, steps, {**control, 'done': steps[:3], 'halted': 'apply:APPLY_FAILED'}) \
           == 'REPLY_STEP_OUTPUT_MISSING'
    assert br._legacy_preapply_record_allowed(b, control, 'generate', steps) is False
    assert br._legacy_preapply_record_allowed(b, control, 'apply', steps) is True


def test_g3_timing_emits_single_bound_reply_and_self_check_after_end(tmp_path, monkeypatch, capsys):
    (tmp_path / '.git').mkdir()
    b = _g3_output_stub(tmp_path)
    st = ['preflight', 'verify']
    for step in st:
        _lf((tmp_path / '.git' / (TASK + '-step-' + step + '.out')),
            'STEP_PASS ' + step + '\nSTEP_OUTPUT_COMPLETE step=' + step + ' result=0\n')
    control = {'task_id': TASK, 'done': st, 'halted': None, 'prompt_sha256': br.sha256_bytes(b'prompt')}
    t = 'TIMING start=2026-11-08T00:00:00+08:00 end=2026-11-08T00:00:02+08:00 elapsed_sec=2.0 elapsed_min=0'
    s = 'STATE done=preflight,verify halted=None'
    monkeypatch.setattr(br, '_timing_lines', lambda root, task: (t, s, control))
    monkeypatch.setattr(br, 'Batch', lambda root, task: b)
    monkeypatch.setattr(br, 'derive_steps', lambda spec: st)
    observed = []
    monkeypatch.setattr(br, '_self_check_reply', lambda batch, reply: observed.append(reply) or 'PASS')
    assert br.timing(str(tmp_path), TASK) == 0
    output = capsys.readouterr().out
    assert output.index('EXECUTOR_REPLY_BEGIN') < output.index('EXECUTOR_REPLY_END') < output.index('REPLY_SELF_CHECK=PASS')
    body = ['STEP_PASS preflight', 'STEP_PASS verify', t, s]
    expected_sha = br.canonical_reply_block_sha256(body)
    assert observed[0] == '\n'.join(body + ['REPLY_BLOCK_SHA256=' + expected_sha]) + '\n'
    assert f'EXECUTOR_REPLY_FILE=.git/{TASK}-executor-reply.txt sha256={br.sha256_bytes(observed[0].encode("utf-8"))}' in output


def test_g3_selfcheck_cli_pending_is_not_pass(tmp_path, monkeypatch):
    (tmp_path / '.git').mkdir()
    b = _g3_output_stub(tmp_path)
    from types import SimpleNamespace
    p = SimpleNamespace(returncode=2,
                        stdout=('REPLY_CHECK TASK=' + TASK + ' KIND=production OUTCOME=COMMIT=x\n'
                                'REPLY_CHECK FIELDS=PASS\nREPLY_CHECK RESULT=CI_PENDING\n').encode(), stderr=b'')
    monkeypatch.setattr(br.subprocess, 'run', lambda *a, **kw: p)
    assert br._self_check_reply(b, 'COMMIT x | CI PENDING | S1 NONE\n') == 'CI_PENDING'
    p.returncode = 0
    (tmp_path / 'second' / '.git').mkdir(parents=True)
    assert halt_code(br._self_check_reply, _g3_output_stub(tmp_path / 'second'), 'x') == 'REPLY_SELF_CHECK_CONTRADICTION'


# SO F-1: RESULT=PASS of a well-formed S1 reply (evidence N/A) must never surface as CLASS=PASS.
@pytest.mark.parametrize('rc_, result, outcome, expected', [
    (0, 'PASS', 'S1=commit:COMMIT_FAILED', 'S1'),
    (2, 'NOT_VERIFIED', 'S1=precommit:PRECOMMIT_NONZERO', 'S1'),
    (0, 'PASS', 'COMMIT=x', 'PASS'),
])
def test_g3_selfcheck_class_never_reports_s1_as_pass(tmp_path, monkeypatch, rc_, result, outcome, expected):
    (tmp_path / '.git').mkdir()
    from types import SimpleNamespace
    p = SimpleNamespace(returncode=rc_, stderr=b'', stdout=(
        'REPLY_CHECK TASK=' + TASK + ' KIND=production OUTCOME=' + outcome + '\n'
        'REPLY_CHECK FIELDS=PASS\nREPLY_CHECK RESULT=' + result + '\n').encode())
    monkeypatch.setattr(br.subprocess, 'run', lambda *a, **kw: p)
    assert br._self_check_reply(_g3_output_stub(tmp_path), 'x\n') == expected


@pytest.mark.parametrize('stdout', [
    'REPLY_CHECK FIELDS=PASS\nREPLY_CHECK RESULT=PASS\n',
    'REPLY_CHECK TASK=OTHER-TASK-261108 KIND=production OUTCOME=COMMIT=x\nREPLY_CHECK FIELDS=PASS\nREPLY_CHECK RESULT=PASS\n',
])
def test_g3_selfcheck_requires_single_task_bound_outcome(tmp_path, monkeypatch, stdout):
    (tmp_path / '.git').mkdir()
    from types import SimpleNamespace
    p = SimpleNamespace(returncode=0, stderr=b'', stdout=stdout.encode())
    monkeypatch.setattr(br.subprocess, 'run', lambda *a, **kw: p)
    assert halt_code(br._self_check_reply, _g3_output_stub(tmp_path), 'x\n') == 'REPLY_SELF_CHECK_INVALID'


# SO: D5 negatives that the author suite did not kill under mutation.
def test_g3_interrupted_step_leaves_no_completion_marker(tmp_path, monkeypatch):
    class Stub:
        def __init__(self, *_args):
            self.root = str(tmp_path)
            self.task_id = TASK
            self.prompt_bytes = b'synthetic prompt'
            self.spec = {'kind': 'promotion'}
        def artifact(self, name):
            return '.git/' + TASK + '-' + name
        def step_preflight(self):
            print('BEFORE_INTERRUPT')
            raise KeyboardInterrupt
    (tmp_path / '.git').mkdir()
    (tmp_path / 'scripts').mkdir()
    _lf((tmp_path / 'scripts' / 'batch_runner.py'), 'synthetic runner\n')
    monkeypatch.setattr(br, 'Batch', Stub)
    monkeypatch.setattr(br, 'derive_steps', lambda _: ['preflight'])
    monkeypatch.setattr(br, 'load_control', lambda _: {
        'task_id': TASK, 'prompt_sha256': br.sha256_bytes(b'synthetic prompt'),
        'runner_sha256': 'fixed', 'done': [], 'halted': None})
    monkeypatch.setattr(br, 'accepted_runner_sha', lambda *a: 'fixed')
    monkeypatch.setattr(br.Path, 'cwd', lambda: tmp_path)
    monkeypatch.setattr(br, '__file__', str(tmp_path / 'scripts' / 'batch_runner.py'))
    with pytest.raises(KeyboardInterrupt):
        br.main(['--task-id', TASK, 'preflight'])
    raw = (tmp_path / '.git' / (TASK + '-step-preflight.out')).read_text()
    assert 'BEFORE_INTERRUPT' in raw and 'STEP_OUTPUT_COMPLETE' not in raw


@pytest.mark.parametrize('body', [
    'STEP_PASS verify\nSTEP_PASS verify\nSTEP_OUTPUT_COMPLETE step=verify result=0\n',
    'STEP_OUTPUT_COMPLETE step=verify result=0\nSTEP_PASS verify\nSTEP_OUTPUT_COMPLETE step=verify result=0\n',
    'S1 X | step verify\nSTEP_OUTPUT_COMPLETE step=verify result=0\n',
])
def test_g3_step_output_duplicate_or_missing_pass_or_marker_fail_closed(tmp_path, body):
    (tmp_path / '.git').mkdir()
    b = _g3_output_stub(tmp_path)
    st = ['preflight', 'verify']
    _lf((tmp_path / '.git' / (TASK + '-step-preflight.out')),
        'STEP_PASS preflight\nSTEP_OUTPUT_COMPLETE step=preflight result=0\n')
    _lf((tmp_path / '.git' / (TASK + '-step-verify.out')), body)
    assert halt_code(br._step_output_lines, b, st, {'done': st, 'halted': None}) == 'REPLY_STEP_OUTPUT_INVALID'


def test_g3_timing_rejects_prompt_binding_drift(tmp_path, monkeypatch, capsys):
    (tmp_path / '.git').mkdir()
    b = _g3_output_stub(tmp_path)
    control = {'task_id': TASK, 'done': ['preflight'], 'halted': None, 'prompt_sha256': br.sha256_bytes(b'other')}
    monkeypatch.setattr(br, '_timing_lines', lambda root, task: ('TIMING x', 'STATE y', control))
    monkeypatch.setattr(br, 'Batch', lambda root, task: b)
    monkeypatch.setattr(br, 'derive_steps', lambda spec: ['preflight'])
    monkeypatch.setattr(br, '_self_check_reply', lambda batch, reply: 'PASS')
    br.timing(str(tmp_path), TASK)
    out = capsys.readouterr().out
    assert 'EXECUTOR_REPLY_UNAVAILABLE REPLY_CONTROL_BINDING_DRIFT' in out and 'EXECUTOR_REPLY_BEGIN' not in out


# G3 F — keep the original S1 as authority; auto timing is terminal, not a new tool action.
def test_g3_f_auto_s1_timing_same_invocation(tmp_path, monkeypatch, capsys):
    (tmp_path / '.git').mkdir()
    (tmp_path / 'scripts').mkdir()
    (tmp_path / 'scripts' / 'batch_runner.py').write_bytes(b'fixture runner\n')
    class Stub:
        def __init__(self, *_args):
            self.root = str(tmp_path)
            self.task_id = TASK
            self.prompt_bytes = b'prompt'
            self.spec = {'kind': 'promotion'}
        def step_preflight(self):
            raise br.Halt('TEST_HALT')
    monkeypatch.setattr(br, 'Batch', Stub)
    monkeypatch.setattr(br, 'derive_steps', lambda _: ['preflight'])
    monkeypatch.setattr(br, 'load_control', lambda _: {'task_id': TASK, 'done': [], 'halted': None,
        'prompt_sha256': br.sha256_bytes(b'prompt'), 'runner_sha256': 'fixed'})
    monkeypatch.setattr(br, 'accepted_runner_sha', lambda *args: 'fixed')
    monkeypatch.setattr(br.Path, 'cwd', lambda: tmp_path)
    monkeypatch.setattr(br, '__file__', str(tmp_path / 'scripts' / 'batch_runner.py'))
    monkeypatch.setattr(br, '_StepRecord', _SyntheticStepRecord)
    monkeypatch.setattr(br, 'save_control', lambda *args: None)
    calls=[]
    def reporter(root, task):
        calls.append((root,task))
        print('TIMING synthetic')
        return 0
    monkeypatch.setattr(br, 'timing', reporter)
    assert br.main(['--task-id', TASK, 'preflight']) == 1
    out=capsys.readouterr().out
    assert 'S1 TEST_HALT | step preflight' in out
    assert out.endswith('TIMING synthetic\n')
    assert calls == [(str(tmp_path),TASK)]


def test_g3_f_budget_warn_sanitized_and_forwarded_without_relaxing_summary(tmp_path, monkeypatch, capsys):
    import bounded_process
    folder=tmp_path/'warn';folder.mkdir()
    b=_bounded_batch(folder, monkeypatch)
    raw=b'GATE_BUDGET_WARN stage=PRECOMMIT gate=4 elapsed=3155.690 limit=3600 pct=87.7\nGATE_RUNNER PASS stage=PRECOMMIT\n'
    def fake(*args, **kw):
        Path(kw['capture_path']).write_bytes(raw)
        return bounded_process.BoundedResult(0, False, None, raw, b'', 'NOT_NEEDED')
    monkeypatch.setattr(br, 'run_bounded', fake)
    b.bounded('PRECOMMIT', ['-c', 'pass'], 8000, gate_timeout=True)
    out=capsys.readouterr().out
    assert out.splitlines()==[
        'GATE_BUDGET_WARN stage=PRECOMMIT gate=4 elapsed=3155.690 limit=3600 pct=87.7',
        'BOUNDED_EXIT PRECOMMIT code=0 | GATE_RUNNER PASS stage=PRECOMMIT',
    ]
    assert br.bounded_summary(['arbitrary secret text'])=='(summary withheld)'
    assert br.checked_budget_warnings('GATE_BUDGET_WARN stage=PRECOMMIT gate=4 elapsed=3155.690 limit=3600 pct=87.7', 'PRECOMMIT')
    assert halt_code(br.checked_budget_warnings, 'GATE_BUDGET_WARN stage=PRECOMMIT gate=4 elapsed=3155.690 limit=3601 pct=87.7', 'PRECOMMIT')=='GATE_BUDGET_WARN_INVALID'
    assert halt_code(br.checked_budget_warnings, 'GATE_BUDGET_WARN stage=PRECOMMIT gate=4 elapsed=3155.690 limit=3600 pct=87.7\nGATE_BUDGET_WARN stage=PRECOMMIT gate=4 elapsed=3155.690 limit=3600 pct=87.7', 'PRECOMMIT')=='GATE_BUDGET_WARN_INVALID'


def test_g3_f_handoff_carries_only_verified_task_local_budget_warnings(tmp_path, monkeypatch, capsys):
    # Exercise the real bundle helper's warning path without publishing a commit.
    from types import MethodType
    (tmp_path / '.git').mkdir()
    base = 'a'*40
    cand = 'b'*40
    branch = 'batch/local-test'
    b = br.Batch.__new__(br.Batch)
    b.root, b.task_id = str(tmp_path), TASK
    b.spec = {'kind': 'production', 'base_oid':base, 'branch':branch}
    b.artifact = MethodType(lambda self, name:'.git/'+self.task_id+'-'+name,b)
    def write_new(suffix, value):
        path=tmp_path/b.artifact(suffix)
        with path.open('x',encoding='utf-8',newline='') as f: f.write(value)
        return b.artifact(suffix)
    b.write_new_artifact=write_new
    b.remote_sha=lambda ref:base if ref=='refs/heads/main' else cand
    def fake_git(root,*args):
        if args[:2]==('rev-parse','HEAD'):return cand
        if args[:2]==('rev-parse','HEAD~1'):return base
        if args[:2]==('rev-parse','--is-shallow-repository'):return 'false'
        if args[:2]==('branch','--show-current'):return branch
        raise AssertionError(args)
    monkeypatch.setattr(br,'git',fake_git)
    monkeypatch.setattr(br,'status_lines',lambda root:[])
    monkeypatch.setattr(br,'create_bundle',lambda *a,**k: 'C:\\Downloads\\HH.AI_v2-20261110-110000-aaaaaaa-bbbbbbb.bundle')
    warn='GATE_BUDGET_WARN stage=PRECOMMIT gate=4 elapsed=3155.690 limit=3600 pct=87.7'
    for step in ('precommit','stage','postcommit'):
        body=('STEP_PASS '+step+'\n'+ (warn+'\n' if step=='precommit' else '')+
              'STEP_OUTPUT_COMPLETE step='+step+' result=0\n')
        _lf(tmp_path/b.artifact('step-'+step+'.out'),body)
    assert br.Batch.step_bundle(b)=='READY'
    out=capsys.readouterr().out
    card=json.loads(next(x.removeprefix('HANDOFF_CARD_JSON=') for x in out.splitlines()
                         if x.startswith('HANDOFF_CARD_JSON=')))
    assert card['gate_budget_warnings']==[warn]
    assert 'HANDOFF_CARD_SHA256=' in out


# G3 F (E27 second-opinion additions): each WARN guard and the pre-step S1 path
# has its own killing case; one guard cannot silently cover for another.
@pytest.mark.parametrize('line', [
    'GATE_BUDGET_WARN stage=PRECOMMIT gate=4 elapsed=2400.000 limit=3600 pct=66.7',
    'GATE_BUDGET_WARN stage=PRECOMMIT gate=4 elapsed=3155.690 limit=3600 pct=90.0',
    'GATE_BUDGET_WARN stage=STAGED gate=1 elapsed=250.000 limit=300 pct=83.3',
    'GATE_BUDGET_WARN stage=PRECOMMIT gate=4 elapsed=2520.700 limit=3601 pct=70.0',
], ids=['below_threshold', 'pct_inconsistent', 'other_stage', 'self_consistent_wrong_limit'])
def test_g3_f_checked_budget_warnings_each_guard_is_independent(line):
    assert halt_code(br.checked_budget_warnings, line, 'PRECOMMIT') == 'GATE_BUDGET_WARN_INVALID'


def test_g3_f_prestep_halt_also_reports_timing_in_same_invocation(tmp_path, monkeypatch, capsys):
    (tmp_path / 'scripts').mkdir()
    monkeypatch.setattr(br, '__file__', str(tmp_path / 'scripts' / 'batch_runner.py'))
    monkeypatch.setattr(br.Path, 'cwd', lambda: tmp_path / 'not-the-repo')
    calls = []
    def reporter(root, task):
        calls.append((root, task))
        print('TIMING synthetic')
        return 0
    monkeypatch.setattr(br, 'timing', reporter)
    assert br.main(['--task-id', TASK, 'preflight']) == 1
    out = capsys.readouterr().out
    assert out.startswith('S1 WORKING_DIRECTORY_MISMATCH | step preflight\n')
    assert out.endswith('TIMING synthetic\n')
    assert calls == [(str(tmp_path), TASK)]


# B117 R4 — a step that is still running (or was interrupted) is reported as such, never as a bare order error.
IN_PROGRESS_STEPS = ['preflight', 'native_preview', 'setup']


def _admission_harness(tmp_path, monkeypatch, control, steps=None, record=None):
    """main() with a synthetic Batch: only the admission path runs; control is never written."""
    steps = steps or IN_PROGRESS_STEPS
    class Stub:
        def __init__(self, *_args):
            self.root = str(tmp_path)
            self.task_id = TASK
            self.prompt_bytes = b'synthetic prompt'
            self.spec = {'kind': 'production'}
        def artifact(self, name):
            return '.git/' + TASK + '-' + name
    (tmp_path / '.git').mkdir(exist_ok=True)
    (tmp_path / 'scripts').mkdir(exist_ok=True)
    _lf(tmp_path / 'scripts' / 'batch_runner.py', 'synthetic runner\n')
    if record is not None:
        _lf(tmp_path / '.git' / (TASK + '-step-native_preview.out'), record)
    saved = []
    monkeypatch.setattr(br, 'Batch', Stub)
    monkeypatch.setattr(br, 'derive_steps', lambda _: steps)
    monkeypatch.setattr(br, 'load_control', lambda _: dict(control, task_id=TASK, runner_sha256='fixed',
                                                           prompt_sha256=br.sha256_bytes(b'synthetic prompt')))
    monkeypatch.setattr(br, 'save_control', lambda batch, ctl: saved.append(dict(ctl)))
    monkeypatch.setattr(br, 'accepted_runner_sha', lambda *a: 'fixed')
    monkeypatch.setattr(br, 'timing', lambda root, task: 0)
    monkeypatch.setattr(br.Path, 'cwd', lambda: tmp_path)
    monkeypatch.setattr(br, '__file__', str(tmp_path / 'scripts' / 'batch_runner.py'))
    return saved


@pytest.mark.parametrize('record,expected', [
    (None, 'STEP_ORDER_VIOLATION'),
    ('', 'STEP_IN_PROGRESS'),
    ('NATIVE_PREVIEW working\n', 'STEP_IN_PROGRESS'),
    ('STEP_OUTPUT_COMPLETE step=native_preview result=0', 'STEP_IN_PROGRESS'),
    ('STEP_OUTPUT_COMPLETE step=setup result=0\n', 'STEP_IN_PROGRESS'),
    ('NATIVE_PREVIEW working\nSTEP_OUTPUT_COMPLETE step=native_preview result=0\npartial', 'STEP_IN_PROGRESS'),
    ('S1 X | step native_preview\nSTEP_OUTPUT_COMPLETE step=native_preview result=1\n', 'STEP_ORDER_VIOLATION'),
    ('STEP_PASS native_preview\nSTEP_OUTPUT_COMPLETE step=native_preview result=0\n', 'STEP_ORDER_VIOLATION'),
])
def test_admission_names_a_running_previous_step_and_never_writes_control(tmp_path, monkeypatch, capsys, record, expected):
    control = {'done': ['preflight'], 'halted': None}
    saved = _admission_harness(tmp_path, monkeypatch, control, record=record)
    assert br.main(['--task-id', TASK, 'setup']) == 1
    out = capsys.readouterr().out.splitlines()
    assert out == ['S1 ' + expected + ' | step setup']
    assert saved == []
    assert not (tmp_path / '.git' / (TASK + '-step-setup.out')).exists()


def test_admission_in_progress_applies_only_to_the_next_step_position(tmp_path, monkeypatch, capsys):
    steps = IN_PROGRESS_STEPS
    batch = type('B', (), {'root': str(tmp_path), 'artifact': lambda self, n: '.git/' + TASK + '-' + n})()
    (tmp_path / '.git').mkdir()
    _lf(tmp_path / '.git' / (TASK + '-step-native_preview.out'), 'running\n')
    assert br.step_in_progress(batch, steps, {'done': ['preflight'], 'halted': None}) is True
    assert br.step_in_progress(batch, steps, {'done': ['preflight'], 'halted': 'native_preview:X'}) is False
    assert br.step_in_progress(batch, steps, {'done': [], 'halted': None}) is False
    assert br.step_in_progress(batch, steps, {'done': ['native_preview'], 'halted': None}) is False
    assert br.step_in_progress(batch, steps, {'done': steps, 'halted': None}) is False
    assert br.step_in_progress(batch, steps, {'done': 'preflight', 'halted': None}) is False
    assert br.step_in_progress(batch, steps, {'halted': None}) is False


def test_admission_in_progress_only_replaces_the_order_violation(tmp_path, monkeypatch, capsys):
    control = {'done': ['preflight'], 'halted': None}
    saved = _admission_harness(tmp_path, monkeypatch, control, record='running\n')
    monkeypatch.setattr(br, 'load_control', lambda _: dict(control, task_id=TASK, runner_sha256='other',
                                                           prompt_sha256=br.sha256_bytes(b'synthetic prompt')))
    assert br.main(['--task-id', TASK, 'setup']) == 1
    assert capsys.readouterr().out.splitlines() == ['S1 CONTROL_BINDING_DRIFT | step setup']
    assert saved == []


def test_admission_with_an_unreadable_record_keeps_the_order_violation(tmp_path, monkeypatch, capsys):
    control = {'done': ['preflight'], 'halted': None}
    saved = _admission_harness(tmp_path, monkeypatch, control)
    (tmp_path / '.git' / (TASK + '-step-native_preview.out')).mkdir()
    assert br.main(['--task-id', TASK, 'setup']) == 1
    assert capsys.readouterr().out.splitlines() == ['S1 STEP_ORDER_VIOLATION | step setup']
    assert saved == []


def test_admission_halted_task_keeps_its_lock_message_with_a_record_still_open(tmp_path, monkeypatch, capsys):
    control = {'done': ['preflight'], 'halted': 'native_preview:NATIVE_PREVIEW_FAILED'}
    saved = _admission_harness(tmp_path, monkeypatch, control, record='partial\n')
    assert br.main(['--task-id', TASK, 'setup']) == 1
    assert capsys.readouterr().out.splitlines() == ['S1 TASK_ALREADY_HALTED native_preview:NATIVE_PREVIEW_FAILED']
    assert saved == []


@pytest.mark.parametrize('record,expected,locks', [
    ('', 'STEP_IN_PROGRESS', False),
    ('running\n', 'STEP_IN_PROGRESS', False),
    ('STEP_OUTPUT_COMPLETE step=native_preview result=0\npartial', 'STEP_IN_PROGRESS', False),
    ('S1 X | step native_preview\nSTEP_OUTPUT_COMPLETE step=native_preview result=1\n',
     'STEP_OUTPUT_ALREADY_EXISTS', True),
])
def test_admission_same_step_twice_never_writes_control_while_its_record_is_open(
        tmp_path, monkeypatch, capsys, record, expected, locks):
    # A running original step rewrites control when it ends, so a lock written by the duplicate call would be lost;
    # its open record already blocks every later step. A completed record keeps the existing lock.
    control = {'done': ['preflight'], 'halted': None}
    saved = _admission_harness(tmp_path, monkeypatch, control, record=record)
    assert br.main(['--task-id', TASK, 'native_preview']) == 1
    assert capsys.readouterr().out.splitlines() == ['S1 ' + expected + ' | step native_preview']
    assert bool(saved) == locks
    if locks:
        assert saved[0]['halted'] == 'native_preview:STEP_OUTPUT_ALREADY_EXISTS'


def test_reply_assembly_names_a_step_that_has_not_completed(tmp_path):
    (tmp_path / '.git').mkdir()
    b = _g3_output_stub(tmp_path)
    st = ['preflight', 'verify']
    _lf((tmp_path / '.git' / (TASK + '-step-preflight.out')),
        'STEP_PASS preflight\nSTEP_OUTPUT_COMPLETE step=preflight result=0\n')
    p = tmp_path / '.git' / (TASK + '-step-verify.out')
    pending = {'done': ['preflight'], 'halted': None}
    for body in ('', 'partial\n', 'STEP_OUTPUT_COMPLETE step=verify result=1', 'STEP_OUTPUT_COMPLETE step=promote result=1\n'):
        _lf(p, body)
        assert halt_code(br._step_output_lines, b, st, pending) == 'REPLY_STEP_IN_PROGRESS'
    # A complete record with result=1 is the "halted write failed" case and keeps its own handling.
    _lf(p, 'S1 X | step verify\nSTEP_OUTPUT_COMPLETE step=verify result=1\n')
    assert br._step_output_lines(b, st, pending) == ['STEP_PASS preflight', 'S1 X | step verify']
    # A step that control reports as passed or halted never becomes "in progress".
    _lf(p, 'partial\n')
    assert halt_code(br._step_output_lines, b, st, {'done': st, 'halted': None}) == 'REPLY_STEP_OUTPUT_TRUNCATED'
    assert halt_code(br._step_output_lines, b, st, {'done': ['preflight'], 'halted': 'verify:X'}) \
           == 'REPLY_STEP_OUTPUT_TRUNCATED'
    _lf(p, '')
    assert halt_code(br._step_output_lines, b, st, {'done': ['preflight'], 'halted': 'verify:X'}) \
           == 'REPLY_STEP_OUTPUT_INVALID'
    assert not (tmp_path / '.git' / (TASK + '-step-verify.out')).read_bytes()


def test_timing_reports_a_running_step_instead_of_an_invalid_record(tmp_path, monkeypatch, capsys):
    (tmp_path / '.git').mkdir()
    b = _g3_output_stub(tmp_path)
    st = ['preflight', 'native_preview', 'setup']
    _lf((tmp_path / '.git' / (TASK + '-step-preflight.out')),
        'STEP_PASS preflight\nSTEP_OUTPUT_COMPLETE step=preflight result=0\n')
    _lf((tmp_path / '.git' / (TASK + '-step-native_preview.out')), '')
    control = {'task_id': TASK, 'done': ['preflight'], 'halted': None, 'prompt_sha256': br.sha256_bytes(b'prompt')}
    t = 'TIMING start=2026-11-14T00:00:00+08:00 end=2026-11-14T00:00:02+08:00 elapsed_sec=2.0 elapsed_min=0'
    s = 'STATE done=preflight halted=None'
    monkeypatch.setattr(br, '_timing_lines', lambda root, task: (t, s, control))
    monkeypatch.setattr(br, 'Batch', lambda root, task: b)
    monkeypatch.setattr(br, 'derive_steps', lambda spec: st)
    assert br.timing(str(tmp_path), TASK) == 0
    assert capsys.readouterr().out.splitlines() == ['EXECUTOR_REPLY_UNAVAILABLE REPLY_STEP_IN_PROGRESS', t, s]


def test_rc2_pending_step_completed_after_control_read_is_control_stale(tmp_path):
    # RC-2: a pending step whose record already ends with result=0 means control was read before the
    # step wrote it. Never TRUNCATED, never PASS.
    (tmp_path / '.git').mkdir()
    b = _g3_output_stub(tmp_path)
    st = ['preflight', 'stage', 'commit']
    _lf((tmp_path / '.git' / (TASK + '-step-preflight.out')),
        'STEP_PASS preflight\nSTEP_OUTPUT_COMPLETE step=preflight result=0\n')
    _lf((tmp_path / '.git' / (TASK + '-step-stage.out')), 'STEP_PASS stage\nSTEP_OUTPUT_COMPLETE step=stage result=0\n')
    pending = {'done': ['preflight'], 'halted': None}
    assert halt_code(br._step_output_lines, b, st, pending) == 'REPLY_CONTROL_STALE'
    # The same record is accepted once control lists the step as done (here the last step of the list).
    assert br._step_output_lines(b, st[:2], {'done': st[:2], 'halted': None}) == ['STEP_PASS preflight', 'STEP_PASS stage']
    # A pending record that ends with result=1 keeps the existing halted-write-failed handling.
    _lf((tmp_path / '.git' / (TASK + '-step-stage.out')), 'S1 X | step stage\nSTEP_OUTPUT_COMPLETE step=stage result=1\n')
    assert br._step_output_lines(b, st, pending) == ['STEP_PASS preflight', 'S1 X | step stage']


def _rc2_timing(tmp_path, monkeypatch, snapshots):
    (tmp_path / '.git').mkdir()
    b = _g3_output_stub(tmp_path)
    st = ['preflight', 'stage', 'commit']
    _lf((tmp_path / '.git' / (TASK + '-step-preflight.out')),
        'STEP_PASS preflight\nSTEP_OUTPUT_COMPLETE step=preflight result=0\n')
    _lf((tmp_path / '.git' / (TASK + '-step-stage.out')), 'STEP_PASS stage\nSTEP_OUTPUT_COMPLETE step=stage result=0\n')
    t = 'TIMING start=2026-11-16T00:00:00+08:00 end=2026-11-16T00:00:02+08:00 elapsed_sec=2.0 elapsed_min=0'
    s = 'STATE done=preflight halted=None'
    calls = []

    def lines(root, task):
        calls.append(task)
        item = snapshots[min(len(calls), len(snapshots)) - 1]
        if isinstance(item, Exception):
            raise item
        return t, s, item
    monkeypatch.setattr(br, '_timing_lines', lines)
    monkeypatch.setattr(br, 'Batch', lambda root, task: b)
    monkeypatch.setattr(br, 'derive_steps', lambda spec: st)
    return t, s, calls


def _rc2_control(done):
    return {'task_id': TASK, 'done': list(done), 'halted': None, 'prompt_sha256': br.sha256_bytes(b'prompt')}


def test_rc2_timing_reports_running_step_when_control_changes_during_assembly(tmp_path, monkeypatch, capsys):
    # The step finished between the control read and the record read: report it as running, not TRUNCATED.
    t, s, calls = _rc2_timing(tmp_path, monkeypatch, [_rc2_control(['preflight']), _rc2_control(['preflight', 'stage'])])
    assert br.timing(str(tmp_path), TASK) == 0
    assert capsys.readouterr().out.splitlines() == ['EXECUTOR_REPLY_UNAVAILABLE REPLY_STEP_IN_PROGRESS', t, s]
    assert len(calls) == 2


def test_rc2_timing_keeps_control_stale_when_control_does_not_change(tmp_path, monkeypatch, capsys):
    # A lost control write is not hidden as "running": the stale code stays visible.
    t, s, _ = _rc2_timing(tmp_path, monkeypatch, [_rc2_control(['preflight'])])
    assert br.timing(str(tmp_path), TASK) == 0
    assert capsys.readouterr().out.splitlines() == ['EXECUTOR_REPLY_UNAVAILABLE REPLY_CONTROL_STALE', t, s]


def test_rc2_timing_rechecks_control_after_a_successful_assembly(tmp_path, monkeypatch, capsys):
    # Records are consistent with the first snapshot, but control moved before the reply was emitted.
    t, s, _ = _rc2_timing(tmp_path, monkeypatch, [_rc2_control(['preflight', 'stage']),
                                                   _rc2_control(['preflight', 'stage', 'commit'])])
    assert br.timing(str(tmp_path), TASK) == 0
    assert capsys.readouterr().out.splitlines() == ['EXECUTOR_REPLY_UNAVAILABLE REPLY_STEP_IN_PROGRESS', t, s]


def test_rc2_timing_control_reread_failure_fails_closed(tmp_path, monkeypatch, capsys):
    # Fault injection: the second control read fails; the reply degrades to the manual fallback.
    t, s, _ = _rc2_timing(tmp_path, monkeypatch, [_rc2_control(['preflight', 'stage']), OSError('boom')])
    assert br.timing(str(tmp_path), TASK) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == ['EXECUTOR_REPLY_UNAVAILABLE REPLY_UNAVAILABLE', t, s]
    assert 'EXECUTOR_REPLY_BEGIN' not in out


def test_rc2_timing_rechecks_control_after_a_truly_successful_assembly(tmp_path, monkeypatch, capsys):
    # SO regression: assembly really succeeds (all steps done and complete); control then changes before the
    # reply is emitted. Kills the mutant that drops the post-success _require_control_unchanged call.
    full = _rc2_control(['preflight', 'stage', 'commit'])
    moved = dict(full, halted='commit:X')
    t, s, calls = _rc2_timing(tmp_path, monkeypatch, [full, moved])
    _lf((tmp_path / '.git' / (TASK + '-step-commit.out')), 'STEP_PASS commit\nSTEP_OUTPUT_COMPLETE step=commit result=0\n')
    monkeypatch.setattr(br, '_self_check_reply', lambda batch, reply_text: 'PASS')
    assert br.timing(str(tmp_path), TASK) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == ['EXECUTOR_REPLY_UNAVAILABLE REPLY_STEP_IN_PROGRESS', t, s]
    assert 'EXECUTOR_REPLY_BEGIN' not in out and len(calls) == 2


# ---------------------------------------------------------------------------
# G5-b: one command that runs every remaining step, and the read-only position check
# ---------------------------------------------------------------------------

RUN_STEPS = ['preflight', 'setup', 'apply', 'push']
RUN_PROMPT = b'synthetic prompt'


class _RunBatch:
    def __init__(self, root):
        self.root = str(root)
        self.task_id = TASK
        self.prompt_bytes = RUN_PROMPT
        self.spec = {'kind': 'production'}
        self.control_rel = '.git/' + TASK + '-control.json'

    def artifact(self, name):
        return '.git/' + TASK + '-' + name


def _run_control(tmp_path, done, halted=None, **over):
    ctl = {'task_id': TASK, 'prompt_sha256': br.sha256_bytes(RUN_PROMPT), 'runner_sha256': 'fixed',
           'done': list(done), 'halted': halted}
    ctl.update(over)
    _lf(tmp_path / '.git' / (TASK + '-control.json'), json.dumps(ctl))
    return ctl


def _run_passed(tmp_path, done):
    for step in done:  # a step in control has, like a real one, its passing record
        _run_record(tmp_path, step, True)


def _run_record(tmp_path, step, complete, result=0):
    text = 'STEP_PASS ' + step + '\n' + (
        'STEP_OUTPUT_COMPLETE step=' + step + ' result=' + str(result) + '\n' if complete else '')
    _lf(tmp_path / '.git' / (TASK + '-step-' + step + '.out'), text)


def _run_world(tmp_path, monkeypatch, done=None, halted=None):
    (tmp_path / '.git').mkdir(exist_ok=True)
    batch = _RunBatch(tmp_path)
    monkeypatch.setattr(br, 'Batch', lambda root, task: batch)
    monkeypatch.setattr(br, 'derive_steps', lambda spec: list(RUN_STEPS))
    monkeypatch.setattr(br, 'check_sync_client_stopped', lambda *a, **k: None)
    monkeypatch.setattr(br, 'check_worktree_sync_hygiene', lambda root: {'files_checked':0,'elapsed_sec':0.0,'budget_sec':30.0,'budget_exceeded':False})
    if done is not None:
        _run_control(tmp_path, done, halted)
        _run_passed(tmp_path, done)
    return batch


def _run_spawn(tmp_path, calls, fail_at=None, stall_at=None):
    """Stands in for one step process: a passing step is appended to control, like the real step does."""
    def spawn(root, task, step):
        calls.append(step)
        if step == 'timing':
            return 0
        if step == fail_at:
            return 1
        if step != stall_at:
            ctl = json.loads((tmp_path / '.git' / (TASK + '-control.json')).read_text(encoding='utf-8')) \
                if (tmp_path / '.git' / (TASK + '-control.json')).exists() else _run_control(tmp_path, [])
            ctl['done'].append(step)
            _run_record(tmp_path, step, True)
            _run_control(tmp_path, ctl['done'])
        return 0
    return spawn


def _snapshot(tmp_path):
    return {str(p.relative_to(tmp_path)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in sorted(tmp_path.rglob('*')) if p.is_file()}


@pytest.mark.parametrize('case,expected', [
    ('missing', ('NOT_STARTED', 'preflight')),
    ('fresh', ('RESUMABLE', 'preflight')),
    ('between', ('RESUMABLE', 'setup')),
    ('open_record', ('INTERRUPTED', 'setup')),
    ('complete_record_not_in_control', ('CONTROL_INCONSISTENT', 'setup')),
    ('all_done', ('COMPLETE', None)),
    ('halted', ('HALTED', None)),
    ('other_task', ('BINDING_DRIFT', None)),
    ('other_prompt', ('BINDING_DRIFT', None)),
    ('not_a_prefix', ('CONTROL_INCONSISTENT', None)),
])
def test_g5b_run_position_classifies_every_state(tmp_path, monkeypatch, case, expected):
    batch = _run_world(tmp_path, monkeypatch)
    control = {
        'missing': lambda: None,
        'fresh': lambda: _run_control(tmp_path, []),
        'between': lambda: _run_control(tmp_path, ['preflight']),
        'open_record': lambda: _run_control(tmp_path, ['preflight']),
        'complete_record_not_in_control': lambda: _run_control(tmp_path, ['preflight']),
        'all_done': lambda: _run_control(tmp_path, RUN_STEPS),
        'halted': lambda: _run_control(tmp_path, ['preflight'], halted='setup:X'),
        'other_task': lambda: _run_control(tmp_path, [], task_id='OTHER-TASK'),
        'other_prompt': lambda: _run_control(tmp_path, [], prompt_sha256='0' * 64),
        'not_a_prefix': lambda: _run_control(tmp_path, ['setup']),
    }[case]()  # only this case's control is written
    if control is not None:
        _run_passed(tmp_path, control['done'])
    if case == 'open_record':
        _run_record(tmp_path, 'setup', False)
    if case == 'complete_record_not_in_control':
        _run_record(tmp_path, 'setup', True)
    assert br._run_position(batch, RUN_STEPS, control) == expected


def test_g5b_run_executes_every_step_once_then_reports_and_frees_the_lock(tmp_path, monkeypatch, capsys):
    batch = _run_world(tmp_path, monkeypatch)
    calls = []
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls)) == 0
    assert calls == RUN_STEPS + ['timing']
    out = capsys.readouterr().out.splitlines()
    assert out[0] == 'RUN_START task=' + TASK + ' state=NOT_STARTED next=preflight'
    assert out[-1] == 'RUN_END STATE=COMPLETE TIMING_RC=0'
    assert [l for l in out if l.startswith('RUN_STEP_DONE')] == ['RUN_STEP_DONE step=' + s for s in RUN_STEPS]
    assert br._probe_run_lock(batch) == 'FREE'


def test_g5b_run_continues_after_the_last_completed_step_and_never_repeats_one(tmp_path, monkeypatch, capsys):
    _run_world(tmp_path, monkeypatch, done=['preflight', 'setup'])
    calls = []
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls)) == 0
    assert calls == ['apply', 'push', 'timing']
    assert 'state=RESUMABLE next=apply' in capsys.readouterr().out


def test_g5b_run_stops_at_the_first_failing_step_and_adds_no_second_reply(tmp_path, monkeypatch, capsys):
    _run_world(tmp_path, monkeypatch)
    calls = []
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls, fail_at='apply')) == 1
    assert calls == ['preflight', 'setup', 'apply']
    assert 'RUN_STOPPED STEP=apply RC=1' in capsys.readouterr().out


def test_g5b_run_does_not_trust_a_zero_exit_that_left_control_behind(tmp_path, monkeypatch, capsys):
    _run_world(tmp_path, monkeypatch)
    calls = []
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls, stall_at='setup')) == 1
    assert calls == ['preflight', 'setup', 'timing']
    assert 'RUN_STOPPED STEP=setup CODE=CONTROL_NOT_ADVANCED' in capsys.readouterr().out


def test_g5b_run_never_repeats_a_step_that_began_and_did_not_finish(tmp_path, monkeypatch, capsys):
    _run_world(tmp_path, monkeypatch, done=['preflight'])
    _run_record(tmp_path, 'setup', False)
    calls = []
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls)) == br.RUN_UNRESOLVED_EXIT
    assert calls == []
    assert 'RUN_STOPPED STATE=INTERRUPTED NEXT=setup' in capsys.readouterr().out


def test_g5b_run_on_a_halted_task_only_reports(tmp_path, monkeypatch, capsys):
    _run_world(tmp_path, monkeypatch, done=['preflight'], halted='setup:X')
    calls = []
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls)) == 1
    # The halting step already printed its S1 and its one-shot reply; a second timing is forbidden.
    assert calls == []
    assert 'RUN_STOPPED STATE=HALTED HALTED=setup:X CODE=REPLY_NOT_REPEATED' in capsys.readouterr().out


def test_g5b_a_run_started_on_a_complete_task_never_repeats_the_reply(tmp_path, monkeypatch, capsys):
    _run_world(tmp_path, monkeypatch, done=RUN_STEPS)
    calls = []
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls)) == br.RUN_UNRESOLVED_EXIT
    assert calls == []
    assert capsys.readouterr().out.splitlines()[-1] == 'RUN_STOPPED STATE=COMPLETE HALTED=None CODE=REPLY_NOT_REPEATED'


def test_g5b_second_run_is_refused_while_the_lock_is_held_and_touches_nothing(tmp_path, monkeypatch, capsys):
    batch = _run_world(tmp_path, monkeypatch, done=['preflight'])
    holder = br._open_run_lock(batch)
    assert br._lock_region(holder, True)
    before = _snapshot(tmp_path)
    calls = []
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls)) == br.RUN_ACTIVE_EXIT
    assert calls == [] and _snapshot(tmp_path) == before
    assert 'RUN_REFUSED CODE=RUN_ALREADY_ACTIVE' in capsys.readouterr().out
    assert br._lock_region(holder, False)
    holder.close()
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls)) == 0


_LOCK_HOLDER = (
    "import sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "import batch_runner as br\n"
    "h = open(sys.argv[2], 'r+b')\n"
    "print('LOCKED' if br._lock_region(h, True) else 'DENIED', flush=True)\n"
    "sys.stdin.readline()\n"
)


def test_g5b_the_lock_is_a_real_operating_system_lock_held_by_another_process(tmp_path, monkeypatch, capsys):
    batch = _run_world(tmp_path, monkeypatch, done=['preflight'])
    br._open_run_lock(batch).close()
    lock_path = str(tmp_path / '.git' / (TASK + '-' + br.RUN_LOCK))
    holder = subprocess.Popen([sys.executable, '-c', _LOCK_HOLDER, SCRIPTS_DIR, lock_path], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == 'LOCKED'
        assert br._probe_run_lock(batch) == 'HELD'
        calls = []
        assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls)) == br.RUN_ACTIVE_EXIT
        assert calls == []
    finally:
        holder.stdin.close()
        holder.wait(timeout=60)
    # The process that held it is gone: the operating system dropped the lock, nothing stale is left to clear.
    assert br._probe_run_lock(batch) == 'FREE'
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls)) == 0


@pytest.mark.parametrize('case,line', [
    ('missing', 'RESUME_CHECK STATE=NOT_STARTED NEXT=preflight DONE=none HALTED=None LOCK=FREE'),
    ('between', 'RESUME_CHECK STATE=RESUMABLE NEXT=setup DONE=preflight HALTED=None LOCK=FREE'),
    ('open_record', 'RESUME_CHECK STATE=INTERRUPTED NEXT=setup DONE=preflight HALTED=None LOCK=FREE'),
    ('all_done', 'RESUME_CHECK STATE=COMPLETE NEXT=none DONE=preflight,setup,apply,push HALTED=None LOCK=FREE'),
    ('halted', 'RESUME_CHECK STATE=HALTED NEXT=none DONE=preflight HALTED=setup:X LOCK=FREE'),
    ('running', 'RESUME_CHECK STATE=RUNNING NEXT=setup DONE=preflight HALTED=None LOCK=HELD'),
])
def test_g5b_resume_check_reports_the_position_and_changes_nothing(tmp_path, monkeypatch, capsys, case, line):
    batch = _run_world(tmp_path, monkeypatch)
    if case != 'missing':
        done = {'between': ['preflight'], 'open_record': ['preflight'], 'running': ['preflight'],
                'all_done': RUN_STEPS, 'halted': ['preflight']}[case]
        _run_control(tmp_path, done, halted='setup:X' if case == 'halted' else None)
        _run_passed(tmp_path, done)
    if case == 'open_record':
        _run_record(tmp_path, 'setup', False)
    holder = None
    if case == 'running':
        holder = br._open_run_lock(batch)
        assert br._lock_region(holder, True)
    before = _snapshot(tmp_path)
    assert br.resume_check(str(tmp_path), TASK) == 0
    assert capsys.readouterr().out.splitlines() == [line]
    assert _snapshot(tmp_path) == before
    if holder:
        br._lock_region(holder, False)
        holder.close()


def test_g5b_resume_check_never_creates_the_lock_file(tmp_path, monkeypatch, capsys):
    _run_world(tmp_path, monkeypatch, done=['preflight'])
    assert br.resume_check(str(tmp_path), TASK) == 0
    assert not (tmp_path / '.git' / (TASK + '-' + br.RUN_LOCK)).exists()


def test_g5b_resume_check_and_run_fail_closed_when_the_task_cannot_be_loaded(tmp_path, monkeypatch, capsys):
    (tmp_path / '.git').mkdir()

    def broken(root, task):
        raise br.Halt('PROMPT_MISSING')
    monkeypatch.setattr(br, 'Batch', broken)
    assert br.resume_check(str(tmp_path), TASK) == 1
    assert br.run_all(str(tmp_path), TASK, spawn=lambda *a: pytest.fail('no step may start')) == br.RUN_REFUSED_EXIT
    assert capsys.readouterr().out.splitlines() == ['RESUME_CHECK STATE=UNAVAILABLE CODE=PROMPT_MISSING',
                                                    'RUN_REFUSED CODE=PROMPT_MISSING']
    assert list((tmp_path / '.git').iterdir()) == []


def test_g5b_main_routes_run_and_resume_check_before_any_step_validation(tmp_path, monkeypatch):
    (tmp_path / 'scripts').mkdir()
    _lf(tmp_path / 'scripts' / 'batch_runner.py', 'synthetic runner\n')
    monkeypatch.setattr(br.Path, 'cwd', lambda: tmp_path)
    monkeypatch.setattr(br, '__file__', str(tmp_path / 'scripts' / 'batch_runner.py'))
    monkeypatch.setattr(br, 'Batch', lambda *a: pytest.fail('main must not build a step batch for these commands'))
    monkeypatch.setattr(br, 'run_all', lambda root, task: 7)
    monkeypatch.setattr(br, 'resume_check', lambda root, task: 8)
    assert br.main(['--task-id', TASK, 'run']) == 7
    assert br.main(['--task-id', TASK, 'resume-check']) == 8
    assert 'run' not in br.PRODUCTION_STEPS + br.PROMOTION_STEPS
    assert 'resume-check' not in br.PRODUCTION_STEPS + br.PROMOTION_STEPS


def test_g5b_spawn_step_runs_the_runner_file_with_the_same_python_and_the_task(tmp_path, monkeypatch):
    import bounded_process as bp
    seen = {}

    def fake_bounded(cmd, cwd, timeout, env=None, merge_stderr=False, capture_path=None, **kw):
        seen.update(cmd=cmd, cwd=cwd, timeout=timeout, env=env, merge_stderr=merge_stderr, capture_path=capture_path)
        return bp.BoundedResult(5, False, None, b'', b'', 'NOT_NEEDED')

    monkeypatch.setattr(br, 'run_bounded', fake_bounded)
    assert br._spawn_step(str(tmp_path), TASK, 'setup') == 5
    assert seen['cmd'] == [br.PY, str(tmp_path / br.RUNNER_REL), '--task-id', TASK, 'setup']
    assert seen['cwd'] == str(tmp_path)
    assert seen['timeout'] == br.step_timeout_limit('setup')
    assert seen['merge_stderr'] is True and isinstance(seen['capture_path'], str)
    assert seen['env'] == br.child_env()  # the same UTF-8 and no-bytecode settings as every other child

    monkeypatch.setattr(br, 'run_bounded', lambda *a, **kw: bp.BoundedResult(None, False, 'OSError', b'', b'', 'NOT_NEEDED'))
    assert br._spawn_step(str(tmp_path), TASK, 'setup') == 127

    monkeypatch.setattr(br, 'run_bounded', lambda *a, **kw: bp.BoundedResult(None, True, None, b'', b'', 'CUSTOM_KILL'))
    with pytest.raises(br.StepTimeoutError) as exc_info:
        br._spawn_step(str(tmp_path), TASK, 'setup', timeout=77)
    assert (exc_info.value.step, exc_info.value.limit, exc_info.value.kill_status) == ('setup', 77, 'CUSTOM_KILL')

    seen_foc = {}

    def _fake_batch(r, t):
        seen_foc['batch_args'] = (r, t)
        return type('B', (), {'spec': {'focused': {'limit_sec': 1800}}})()

    monkeypatch.setattr(br, 'Batch', _fake_batch)
    monkeypatch.setattr(
        br, 'run_bounded',
        lambda cmd, cwd, timeout, **kw: (seen_foc.update(timeout=timeout) or bp.BoundedResult(0, False, None, b'', b'', 'NOT_NEEDED')),
    )
    assert br._spawn_step(str(tmp_path), TASK, 'focused') == 0
    assert seen_foc['batch_args'] == (str(tmp_path), TASK)
    assert seen_foc['timeout'] == br.step_timeout_limit('focused', {'focused': {'limit_sec': 1800}})


def test_g5b_windows_lock_uses_one_byte_far_beyond_the_end_of_the_file(monkeypatch):
    calls = []

    class FakeMsvcrt:
        LK_NBLCK, LK_UNLCK = 'NBLCK', 'UNLCK'

        @staticmethod
        def locking(fd, mode, nbytes):
            calls.append(('locking', fd, mode, nbytes))
            if mode == 'NBLCK' and len(calls) > 3:
                raise OSError('denied')

    class Handle:
        def seek(self, pos):
            calls.append(('seek', pos))

        def fileno(self):
            return 9
    monkeypatch.setitem(sys.modules, 'msvcrt', FakeMsvcrt)
    monkeypatch.setattr(br, '_IS_WINDOWS', True)
    assert br._lock_region(Handle(), True) is True
    assert br._lock_region(Handle(), False) is True
    assert calls == [('seek', br.RUN_LOCK_OFFSET), ('locking', 9, 'NBLCK', 1),
                     ('seek', br.RUN_LOCK_OFFSET), ('locking', 9, 'UNLCK', 1)]
    assert br._lock_region(Handle(), True) is False  # a refused lock is reported, not raised


def test_g5b_one_run_never_starts_the_same_step_twice_whatever_control_says(tmp_path, monkeypatch, capsys):
    # Belt and braces: even if the position were to point at a step again, the loop must stop, not spin.
    _run_world(tmp_path, monkeypatch, done=['setup'])
    monkeypatch.setattr(br, '_run_position', lambda batch, steps, control: ('RESUMABLE', 'setup'))
    calls = []
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls)) == br.RUN_UNRESOLVED_EXIT
    assert calls == ['setup']
    assert 'RUN_STOPPED STEP=setup CODE=STEP_REPEATED' in capsys.readouterr().out


def test_g5b_an_unreadable_prompt_is_a_refusal_not_a_crash(tmp_path, monkeypatch, capsys):
    (tmp_path / '.git').mkdir()

    def unreadable(root, task):
        raise OSError('prompt file cannot be read')
    monkeypatch.setattr(br, 'Batch', unreadable)
    assert br.resume_check(str(tmp_path), TASK) == 1
    assert br.run_all(str(tmp_path), TASK, spawn=lambda *a: pytest.fail('no step may start')) == br.RUN_REFUSED_EXIT
    assert capsys.readouterr().out.splitlines() == ['RESUME_CHECK STATE=UNAVAILABLE CODE=PROMPT_UNREADABLE',
                                                    'RUN_REFUSED CODE=PROMPT_UNREADABLE']


@pytest.mark.parametrize('record', ['missing', 'open', 'failed'])
def test_g5b_run_never_continues_after_a_step_without_a_passing_record(tmp_path, monkeypatch, capsys, record):
    # control already lists preflight, but its record is absent, has no marker, or ends with result=1
    # (an S1 such as STEP_OUTPUT_WRITE_FAILED that did not lock the task): nothing may run.
    batch = _run_world(tmp_path, monkeypatch, done=['preflight'])
    rec = tmp_path / '.git' / (TASK + '-step-preflight.out')
    if record == 'missing':
        rec.unlink()
    else:
        _run_record(tmp_path, 'preflight', record == 'failed', result=1)
    control = json.loads((tmp_path / '.git' / (TASK + '-control.json')).read_text(encoding='utf-8'))
    assert br._run_position(batch, RUN_STEPS, control) == ('PREVIOUS_STEP_UNCONFIRMED', 'preflight')
    calls = []
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls)) == br.RUN_UNRESOLVED_EXIT
    assert calls == []
    assert 'RUN_STOPPED STATE=PREVIOUS_STEP_UNCONFIRMED NEXT=preflight' in capsys.readouterr().out


def test_g5b_run_end_never_claims_pass_when_the_reply_is_unavailable(tmp_path, monkeypatch, capsys):
    _run_world(tmp_path, monkeypatch, done=RUN_STEPS[:-1])
    step_spawn = _run_spawn(tmp_path, [])

    def spawn(root, task, step):
        if step != 'timing':
            return step_spawn(root, task, step)
        print('EXECUTOR_REPLY_UNAVAILABLE REPLY_UNAVAILABLE')  # timing's fallback still exits 0
        return 0
    assert br.run_all(str(tmp_path), TASK, spawn=spawn) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == 'RUN_END STATE=COMPLETE TIMING_RC=0'
    assert not any('PASS' in line for line in out if line.startswith('RUN_'))


def test_g5b_an_interrupted_run_reports_it_and_frees_the_lock(tmp_path, monkeypatch, capsys):
    batch = _run_world(tmp_path, monkeypatch, done=['preflight'])

    def spawn(root, task, step):
        raise KeyboardInterrupt
    assert br.run_all(str(tmp_path), TASK, spawn=spawn) == 130
    assert capsys.readouterr().out.splitlines()[-1] == 'RUN_INTERRUPTED'
    assert br._probe_run_lock(batch) == 'FREE'


def test_g5b_an_unreadable_next_record_is_treated_as_begun_never_as_absent(tmp_path, monkeypatch):
    batch = _run_world(tmp_path, monkeypatch, done=['preflight'])
    (tmp_path / '.git' / (TASK + '-step-setup.out')).mkdir()  # exists, but cannot be read as a file
    control = json.loads((tmp_path / '.git' / (TASK + '-control.json')).read_text(encoding='utf-8'))
    assert br._run_position(batch, RUN_STEPS, control) == ('INTERRUPTED', 'setup')


@pytest.mark.skipif(not hasattr(os, 'O_NOFOLLOW') or not hasattr(os, 'symlink'), reason='POSIX O_NOFOLLOW only')
def test_g5b_the_lock_file_is_never_opened_through_a_symbolic_link(tmp_path, monkeypatch, capsys):
    _run_world(tmp_path, monkeypatch, done=['preflight'])
    target = tmp_path / 'elsewhere.txt'
    _lf(target, 'untouched')
    os.symlink(target, tmp_path / '.git' / (TASK + '-' + br.RUN_LOCK))
    calls = []
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls)) == br.RUN_REFUSED_EXIT
    assert calls == [] and target.read_text(encoding='utf-8') == 'untouched'
    assert 'RUN_REFUSED CODE=RUN_LOCK_OPEN_FAILED' in capsys.readouterr().out


# ---------------------------------------------------------------------------
# G5-b2: a runner update stops the run once; the 210 s idle check of a native_preview batch is part of run
# ---------------------------------------------------------------------------

def _run_spec(tmp_path, monkeypatch, **spec):
    batch = _run_world(tmp_path, monkeypatch)
    batch.spec = dict({'kind': 'production'}, **spec)
    return batch


def test_g5b2_run_stops_once_after_the_step_that_replaced_the_runner(tmp_path, monkeypatch, capsys):
    batch = _run_spec(tmp_path, monkeypatch, runner_update=True)
    digest = {'value': 'old'}
    monkeypatch.setattr(br, '_runner_digest', lambda root: digest['value'])
    calls = []
    resume_seen = {}
    step_spawn = _run_spawn(tmp_path, calls)

    def spawn(root, task, step):
        rc = step_spawn(root, task, step)
        if step == 'apply':
            digest['value'] = 'new'  # the step wrote the declared successor of the runner
        return rc

    def resume_spawn(root, task, remaining, outer_timeout):
        resume_seen['lock'] = br._probe_run_lock(batch)
        resume_seen['remaining'] = remaining
        resume_seen['outer'] = outer_timeout
        return br.run_all(root, task, spawn=spawn, runner_resumed=True, total_timeout=remaining,
                          resume_spawn=lambda *a: pytest.fail('must not resume twice'))

    assert br.run_all(str(tmp_path), TASK, spawn=spawn, resume_spawn=resume_spawn) == 0
    assert resume_seen['lock'] == 'FREE'
    assert 0 < resume_seen['remaining'] <= br.RUN_TOTAL_TIMEOUT_SECONDS
    assert resume_seen['outer'] > resume_seen['remaining']
    assert calls == ['preflight', 'setup', 'apply', 'push', 'timing']
    out = capsys.readouterr().out.splitlines()
    assert 'RUN_RUNNER_RESUMING NEXT=push' in out
    assert 'RUN_START task=' + TASK + ' state=RESUMABLE next=push' in out
    assert out[-1] == 'RUN_END STATE=COMPLETE TIMING_RC=0'


def test_g5b2_the_real_runner_digest_follows_the_runner_file_content_and_path(tmp_path):
    runner = tmp_path / br.RUNNER_REL
    runner.parent.mkdir(parents=True)
    runner.write_bytes(b'one')
    other = tmp_path / 'scripts' / 'other.py'
    other.write_bytes(b'one')
    first = br._runner_digest(str(tmp_path))
    assert first == br.sha256_bytes(b'one')
    other.write_bytes(b'two')
    assert br._runner_digest(str(tmp_path)) == first  # only the runner file itself is watched
    runner.write_bytes(b'two')
    assert br._runner_digest(str(tmp_path)) == br.sha256_bytes(b'two') != first


def test_g5b2_a_real_rewrite_of_the_runner_file_stops_the_run_with_the_real_digest(tmp_path, monkeypatch, capsys):
    batch = _run_spec(tmp_path, monkeypatch, runner_update=True)
    runner = tmp_path / br.RUNNER_REL
    runner.parent.mkdir(parents=True, exist_ok=True)
    runner.write_bytes(b'old runner')
    calls = []
    resumed = []
    step_spawn = _run_spawn(tmp_path, calls)

    def spawn(root, task, step):
        rc = step_spawn(root, task, step)
        if step == 'setup':
            runner.write_bytes(b'new runner')
        return rc

    def resume_spawn(root, task, remaining, outer_timeout):
        assert br._probe_run_lock(batch) == 'FREE'
        resumed.append((task, remaining, outer_timeout))
        return 0

    assert br.run_all(str(tmp_path), TASK, spawn=spawn, resume_spawn=resume_spawn) == 0
    assert calls == ['preflight', 'setup']
    assert len(resumed) == 1 and resumed[0][0] == TASK
    assert 'RUN_RUNNER_RESUMING NEXT=apply' in capsys.readouterr().out


def test_g5b2_the_run_exit_codes_and_the_idle_seconds_are_the_documented_numbers():
    # docs/ops/g5-run-protocol.md names these numbers; a reader of that file must find the same ones here.
    assert (br.RUN_REFUSED_EXIT, br.RUN_ACTIVE_EXIT, br.RUN_UNRESOLVED_EXIT, br.RUN_RUNNER_UPDATED_EXIT,
            br.RUN_IDLE_EXIT) == (2, 3, 4, 5, 6)
    assert br.IDLE_SECONDS == 210


def test_g5b2_a_batch_without_a_runner_update_never_reads_the_runner_file(tmp_path, monkeypatch):
    _run_spec(tmp_path, monkeypatch)
    monkeypatch.setattr(br, '_runner_digest', lambda root: pytest.fail('the runner file is not watched'))
    calls = []
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls)) == 0
    assert calls == RUN_STEPS + ['timing']


def test_g5b2_an_unreadable_runner_file_stops_before_any_step(tmp_path, monkeypatch, capsys):
    _run_spec(tmp_path, monkeypatch, runner_update=True)

    def unreadable(root):
        raise OSError('gone')
    monkeypatch.setattr(br, '_runner_digest', unreadable)
    assert br.run_all(str(tmp_path), TASK, spawn=lambda *a: pytest.fail('no step may start')) == br.RUN_UNRESOLVED_EXIT
    assert 'RUN_STOPPED CODE=RUNNER_UNREADABLE' in capsys.readouterr().out


def test_g5b2_a_native_preview_run_waits_for_an_idle_tree_before_the_first_step(tmp_path, monkeypatch, capsys):
    _run_spec(tmp_path, monkeypatch, native_preview=True, base_oid='0' * 40)
    calls = []
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls), idle=lambda batch: 'GIT_IDLE_OK') == 0
    out = capsys.readouterr().out.splitlines()
    assert out[:3] == ['RUN_START task=' + TASK + ' state=NOT_STARTED next=preflight', 'RUN_IDLE_CHECK seconds=210',
                       'GIT_IDLE_OK']
    assert calls == RUN_STEPS + ['timing']


@pytest.mark.parametrize('verdict', ['GIT_IDLE_CHANGED', 'GIT_IDLE_CHECK_FAILED'])
def test_g5b2_a_busy_tree_stops_the_run_before_any_step_or_control_file(tmp_path, monkeypatch, capsys, verdict):
    _run_spec(tmp_path, monkeypatch, native_preview=True, base_oid='0' * 40)
    assert br.run_all(str(tmp_path), TASK, spawn=lambda *a: pytest.fail('no step may start'),
                      idle=lambda batch: verdict) == br.RUN_IDLE_EXIT
    out = capsys.readouterr().out.splitlines()
    assert out[-2:] == [verdict, 'RUN_STOPPED CODE=' + verdict]
    assert not (tmp_path / '.git' / (TASK + '-control.json')).exists()


def test_g5b2_the_idle_check_is_only_for_a_run_that_starts_from_nothing(tmp_path, monkeypatch):
    _run_world(tmp_path, monkeypatch, done=['preflight'])
    br_batch = br.Batch(str(tmp_path), TASK)
    br_batch.spec = {'kind': 'production', 'native_preview': True, 'base_oid': '0' * 40}
    calls = []
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls),
                      idle=lambda batch: pytest.fail('a resumed run does not wait again')) == 0
    assert calls == RUN_STEPS[1:] + ['timing']


def test_g5b2_a_simulated_worktree_and_other_batches_never_wait(tmp_path, monkeypatch):
    import native_preview
    batch = _run_spec(tmp_path, monkeypatch, native_preview=True, base_oid='0' * 40)
    monkeypatch.setattr(native_preview, 'simulated_worktree', lambda root, base: True)
    assert br._idle_check_required(batch) is False
    for spec in ({'kind': 'production'}, {'kind': 'production', 'native_preview': False}, {'kind': 'promotion'}):
        batch.spec = spec
        assert br._idle_check_required(batch) is False



# --- TD-207: prompt_brief SPEC_FLAGS, derive_prompt_brief, must_read and step_preflight -----------------------

_BRIEF_OMIT = object()


def _brief_prompt_bytes(task=TASK, *, prompt_brief=True, include_extra=True, include_selfcheck=True,
                        include_manifest=True, crlf=False):
    spec = production_spec(task_id=task)
    if prompt_brief is not _BRIEF_OMIT:
        spec["prompt_brief"] = prompt_brief
    blocks = production_blocks(spec)
    if include_extra:
        blocks["EXTRA_DATA"] = "line1\nline2\n" + "x" * 200
    head = "一、目標\nTASK_ID=" + task + "\n"
    tail = "\n八、執行契約\n"
    if include_selfcheck:
        tail += "<<<BEGIN AUDITOR_SELFCHECK_JSON>>>\n{\"ok\": true}\n<<<END AUDITOR_SELFCHECK_JSON>>>\n"
    if include_manifest:
        tail += (
            "BEGIN_HHAI_PROMPT_MANIFEST\nschema_version: 1\nEND_HHAI_PROMPT_MANIFEST\n"
            "BEGIN_HHAI_EXECUTION_CONTRACT\ncontract_version: 2\nEND_HHAI_EXECUTION_CONTRACT\n"
        )
    text = head + prompt(blocks) + tail
    if crlf:
        text = text.replace("\n", "\r\n")
    return text.encode("utf-8")


def test_td207_spec_flags_load_spec_and_base_binding(monkeypatch):
    assert "prompt_brief" in br.SPEC_FLAGS
    assert br.load_spec(lines_of(_brief_prompt_bytes(prompt_brief=True).decode("utf-8")), TASK)["prompt_brief"] is True
    assert br.load_spec(lines_of(_brief_prompt_bytes(prompt_brief=False).decode("utf-8")), TASK)["prompt_brief"] is False
    for bad in (1, 0, "true", None):
        assert halt_code(br.load_spec, lines_of(_brief_prompt_bytes(prompt_brief=bad).decode("utf-8")), TASK) == "SPEC_PROMPT_BRIEF_INVALID"

    # Base declaring prompt_brief requires the key (True or False); older Base rejects it.
    monkeypatch.setattr(br, "git_bytes", lambda root, *a: b"PRODUCTION_STEPS = ('preflight',)\nSPEC_FLAGS = ('w2_focused', 'prompt_brief')\n")
    assert br.base_supports_prompt_brief(".", BASE) is True
    assert br.verify_prompt_brief_binding(".", {"base_oid": BASE, "prompt_brief": True}) is None
    assert br.verify_prompt_brief_binding(".", {"base_oid": BASE, "prompt_brief": False}) is None
    assert halt_code(br.verify_prompt_brief_binding, ".", {"base_oid": BASE}) == "PROMPT_BRIEF_SPEC_MISMATCH"

    monkeypatch.setattr(br, "git_bytes", lambda root, *a: b"PRODUCTION_STEPS = ('preflight',)\nSPEC_FLAGS = ('w2_focused',)\n")
    assert br.base_supports_prompt_brief(".", BASE) is False
    assert br.verify_prompt_brief_binding(".", {"base_oid": BASE}) is None
    assert halt_code(br.verify_prompt_brief_binding, ".", {"base_oid": BASE, "prompt_brief": True}) == "PROMPT_BRIEF_SPEC_MISMATCH"
    assert halt_code(br.verify_prompt_brief_binding, ".", {"base_oid": BASE, "prompt_brief": False}) == "PROMPT_BRIEF_SPEC_MISMATCH"


def test_td207_derive_prompt_brief_strips_blocks_and_preserves_selfcheck_and_section8():
    raw = _brief_prompt_bytes(prompt_brief=True, include_extra=True, include_selfcheck=True, include_manifest=True)
    brief = br.derive_prompt_brief(raw, TASK)
    text = brief.decode("utf-8")
    assert "一、目標" in text
    assert "<<<BEGIN BATCH_SPEC_JSON>>>" not in text
    assert "<<<BEGIN EXTRA_DATA>>>" not in text
    assert "<<<OMITTED_MACHINE_BLOCK name=BATCH_SPEC_JSON " in text
    assert "<<<OMITTED_MACHINE_BLOCK name=EXTRA_DATA " in text
    assert "source=.git/" + TASK + "-prompt.txt>>>" in text
    assert "<<<BEGIN AUDITOR_SELFCHECK_JSON>>>" in text and '{"ok": true}' in text
    assert "<<<END AUDITOR_SELFCHECK_JSON>>>" in text
    assert "BEGIN_HHAI_PROMPT_MANIFEST" in text and "END_HHAI_EXECUTION_CONTRACT" in text
    # B1: derive_prompt_brief itself enforces NO 25KB/300L cap (cap lives in prompt_builder only).
    big_raw = ("一、目標\n" + "a" * 30000 + "\n" + _brief_prompt_bytes(prompt_brief=True).decode("utf-8")).encode("utf-8")
    assert len(br.derive_prompt_brief(big_raw, TASK)) > br.PROMPT_BRIEF_MAX_BYTES


def test_td207_derive_prompt_brief_fail_closed_cases():
    assert halt_code(br.derive_prompt_brief, "not-bytes", TASK) == "PROMPT_BRIEF_CRLF"
    assert halt_code(br.derive_prompt_brief, _brief_prompt_bytes(crlf=True), TASK) == "PROMPT_BRIEF_CRLF"
    assert halt_code(br.derive_prompt_brief, b"\xff\xfe", TASK) == "PROMPT_BRIEF_ENCODING"
    assert halt_code(br.derive_prompt_brief, _brief_prompt_bytes(prompt_brief=False), TASK) == "PROMPT_BRIEF_DISABLED"
    assert halt_code(br.derive_prompt_brief, _brief_prompt_bytes(prompt_brief=_BRIEF_OMIT), TASK) == "PROMPT_BRIEF_DISABLED"
    assert halt_code(br.derive_prompt_brief, _brief_prompt_bytes(prompt_brief=True), "OTHER-TASK") == "PROMPT_BRIEF_SPEC_INVALID"
    assert halt_code(br.derive_prompt_brief, b"no spec block\n", TASK) == "PROMPT_BRIEF_SPEC_INVALID"
    promo_spec = {"schema_version": 1, "task_id": TASK, "kind": "promotion", "prompt_brief": True}
    promo_raw = ("<<<BEGIN BATCH_SPEC_JSON>>>\n" + json.dumps(promo_spec) + "\n<<<END BATCH_SPEC_JSON>>>\n").encode("utf-8")
    assert halt_code(br.derive_prompt_brief, promo_raw, TASK) == "PROMPT_BRIEF_SPEC_INVALID"
    no_man = _brief_prompt_bytes(prompt_brief=True, include_manifest=False)
    assert br.derive_prompt_brief(no_man, TASK).decode("utf-8").count("BEGIN_HHAI_PROMPT_MANIFEST") == 0
    for drift_txt in (
        "BEGIN_HHAI_PROMPT_MANIFEST\n",
        "END_HHAI_PROMPT_MANIFEST\n",
        "END_HHAI_PROMPT_MANIFEST\nBEGIN_HHAI_PROMPT_MANIFEST\n",
    ):
        drifted = _brief_prompt_bytes(prompt_brief=True, include_manifest=False).decode("utf-8") + drift_txt
        assert halt_code(br.derive_prompt_brief, drifted.encode("utf-8"), TASK) == "PROMPT_BRIEF_SECTION8_DRIFT"
    # Manifest hidden inside a stripped machine block triggers drift check (full, begin-only, end-only)
    for hidden_body in (
        "BEGIN_HHAI_PROMPT_MANIFEST\nx\nEND_HHAI_PROMPT_MANIFEST\n",
        "BEGIN_HHAI_PROMPT_MANIFEST\n",
        "END_HHAI_PROMPT_MANIFEST\n",
    ):
        inside_blk = _brief_prompt_bytes(prompt_brief=True, include_extra=False, include_manifest=False).decode("utf-8")
        inside_blk += "<<<BEGIN EXTRA_DATA>>>\n" + hidden_body + "<<<END EXTRA_DATA>>>\n"
        assert halt_code(br.derive_prompt_brief, inside_blk.encode("utf-8"), TASK) == "PROMPT_BRIEF_SECTION8_DRIFT"
    # NB1: valid manifest outside blocks + markers inside stripped machine block -> SUCCEEDS
    outside_and_extra = _brief_prompt_bytes(prompt_brief=True, include_extra=False, include_manifest=True).decode("utf-8")
    outside_and_extra += "<<<BEGIN EXTRA_DATA>>>\nBEGIN_HHAI_PROMPT_MANIFEST\ninside\nEND_HHAI_PROMPT_MANIFEST\n<<<END EXTRA_DATA>>>\n"
    ok_nb1 = br.derive_prompt_brief(outside_and_extra.encode("utf-8"), TASK).decode("utf-8")
    assert "BEGIN_HHAI_PROMPT_MANIFEST" in ok_nb1 and "inside" not in ok_nb1
    # Valid manifest outside blocks + fake manifest inside kept block placed before it -> DRIFT
    kept_drift = (
        "<<<BEGIN AUDITOR_SELFCHECK_JSON>>>\n"
        "BEGIN_HHAI_PROMPT_MANIFEST\nfake\nEND_HHAI_PROMPT_MANIFEST\n"
        "<<<END AUDITOR_SELFCHECK_JSON>>>\n"
        + _brief_prompt_bytes(prompt_brief=True, include_extra=False, include_selfcheck=False, include_manifest=True).decode("utf-8")
    )
    assert halt_code(br.derive_prompt_brief, kept_drift.encode("utf-8"), TASK) == "PROMPT_BRIEF_SECTION8_DRIFT"
    assert br._extract_named_segment("BEGIN...END", "BEGIN", "END") == "BEGIN...END"
    assert br._extract_named_segment("X", "X", "X") == "X"
    assert halt_code(br._extract_named_segment, "BEGIN", "BEGIN", "END") == "PROMPT_BRIEF_SECTION8_DRIFT"
    assert halt_code(br._extract_named_segment, "xBEGIN", "BEGIN", "END") == "PROMPT_BRIEF_SECTION8_DRIFT"
    assert halt_code(br._extract_named_segment, "END", "BEGIN", "END") == "PROMPT_BRIEF_SECTION8_DRIFT"
    assert halt_code(br._extract_named_segment, "xEND", "BEGIN", "END") == "PROMPT_BRIEF_SECTION8_DRIFT"
    dup = _brief_prompt_brief_dup = _brief_prompt_bytes(prompt_brief=True).decode("utf-8") + "\n<<<BEGIN EXTRA_DATA>>>\nx\n<<<END EXTRA_DATA>>>\n"
    assert halt_code(br.derive_prompt_brief, dup.encode("utf-8"), TASK) in ("PROMPT_BRIEF_BLOCK_DUPLICATE", "PROMPT_BRIEF_SPEC_INVALID")
    dup2 = "<<<BEGIN EXTRA_DATA>>>\n1\n<<<END EXTRA_DATA>>>\n<<<BEGIN EXTRA_DATA>>>\n2\n<<<END EXTRA_DATA>>>\n"
    assert halt_code(br.derive_prompt_brief, dup2.encode("utf-8"), TASK) == "PROMPT_BRIEF_BLOCK_DUPLICATE"
    nested = "<<<BEGIN A>>>\n<<<BEGIN B>>>\n<<<END B>>>\n<<<END A>>>\n"
    assert halt_code(br.derive_prompt_brief, nested.encode("utf-8"), TASK) == "PROMPT_BRIEF_BLOCK_NESTED"
    unclosed = "<<<BEGIN A>>>\nx\n"
    assert halt_code(br.derive_prompt_brief, unclosed.encode("utf-8"), TASK) == "PROMPT_BRIEF_BLOCK_MALFORMED"
    mismatched = "<<<BEGIN A>>>\nx\n<<<END B>>>\n"
    assert halt_code(br.derive_prompt_brief, mismatched.encode("utf-8"), TASK) == "PROMPT_BRIEF_BLOCK_MALFORMED"
    stray_end = "<<<END A>>>\n"
    assert halt_code(br.derive_prompt_brief, stray_end.encode("utf-8"), TASK) == "PROMPT_BRIEF_BLOCK_MALFORMED"


def test_td207_must_read_lines_n2_authority_and_step_preflight(tmp_path, monkeypatch):
    closure = {"schema_version": 1, "commit": BASE, "files": [{"path": "AGENTS.md", "sha256": "0" * 64}]}
    legacy = br.must_read_lines(TASK, closure)
    assert legacy[0] == "1. .git/" + TASK + "-prompt.txt（本提示詞；機器區塊由 runner 使用，確認存在即可）"
    assert legacy[1] == "2. AGENTS.md"
    brief_l = br.must_read_lines(TASK, closure, prompt_brief=True)
    assert ".git/" + TASK + "-brief.txt" in brief_l[0]
    assert "授權、runner 執行與上下文遺失恢復唯一來源仍為 .git/" + TASK + "-prompt.txt" in brief_l[0]
    assert brief_l[1] == "2. AGENTS.md"

    # Exercise check_must_read directly for prompt_brief=True (accepts brief line 1, rejects legacy line 1)
    monkeypatch.setattr(br, "derive_must_read", lambda *a, **kw: closure)
    spec_t = production_spec(task_id=TASK)
    spec_t["prompt_brief"] = True
    def _mr_lines(first_line):
        return [
            "四、動手前必讀",
            first_line,
            "2. AGENTS.md",
            "五、唯一 canonical runner 操作",
            "<<<BEGIN MUST_READ_JSON>>>",
            json.dumps(closure),
            "<<<END MUST_READ_JSON>>>",
        ]
    assert br.check_must_read(str(tmp_path), spec_t, _mr_lines(brief_l[0])) is None
    assert halt_code(br.check_must_read, str(tmp_path), spec_t, _mr_lines(legacy[0])) == "MUST_READ_SECTION_MISMATCH"

    # Exercise step_preflight brief checks (missing / mismatch / invalid dir / valid / unexpected on False / omitted ok)
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    monkeypatch.setattr(br, "check_sync_client_stopped", lambda: None)
    monkeypatch.setattr(br, "git", lambda root, *a, **kw: br.git_blob_sha1((tmp_path / br.RUNNER_REL).read_bytes()))
    runner_dst = tmp_path / br.RUNNER_REL
    runner_dst.parent.mkdir(parents=True, exist_ok=True)
    runner_dst.write_bytes(b"# stub\n")
    monkeypatch.setattr(br, "run", lambda *a, **kw: None)
    monkeypatch.setattr(br, "check_must_read", lambda *a, **kw: None)
    monkeypatch.setattr(br, "check_must_read_worktree", lambda *a, **kw: None)
    monkeypatch.setattr(br, "verify_preview_binding", lambda *a, **kw: None)
    monkeypatch.setattr(br, "verify_w2_focused_binding", lambda *a, **kw: None)

    p_true = _brief_prompt_bytes(prompt_brief=True)
    (git_dir / (TASK + "-prompt.txt")).write_bytes(p_true)
    # Batch.__init__ enforces verify_prompt_brief_binding
    monkeypatch.setattr(br, "base_supports_prompt_brief", lambda *a, **kw: False)
    assert halt_code(br.Batch, str(tmp_path), TASK) == "PROMPT_BRIEF_SPEC_MISMATCH"
    monkeypatch.setattr(br, "verify_prompt_brief_binding", lambda *a, **kw: None)

    b_true = br.Batch(str(tmp_path), TASK)
    assert halt_code(b_true.step_preflight) == "PROMPT_BRIEF_MISSING"
    brief_file = git_dir / (TASK + "-brief.txt")
    brief_file.mkdir()
    assert halt_code(b_true.step_preflight) == "PROMPT_BRIEF_INVALID"
    brief_file.rmdir()
    brief_file.write_bytes(b"tampered\n")
    assert halt_code(b_true.step_preflight) == "PROMPT_BRIEF_MISMATCH"
    brief_file.write_bytes(br.derive_prompt_brief(p_true, TASK))
    hl = tmp_path / "brief_hardlink.txt"
    os.link(brief_file, hl)
    assert halt_code(b_true.step_preflight) == "PROMPT_BRIEF_INVALID"
    hl.unlink()
    assert b_true.step_preflight() is None

    # prompt_brief=False rejects lingering brief file
    p_false = _brief_prompt_bytes(prompt_brief=False)
    (git_dir / (TASK + "-prompt.txt")).write_bytes(p_false)
    b_false = br.Batch(str(tmp_path), TASK)
    assert halt_code(b_false.step_preflight) == "PROMPT_BRIEF_UNEXPECTED"
    brief_file.unlink()
    assert b_false.step_preflight() is None

    # Omitted prompt_brief (legacy Base) ignores stray brief file
    p_omit = _brief_prompt_bytes(prompt_brief=_BRIEF_OMIT)
    (git_dir / (TASK + "-prompt.txt")).write_bytes(p_omit)
    brief_file.write_bytes(b"stray\n")
    b_omit = br.Batch(str(tmp_path), TASK)
    assert b_omit.step_preflight() is None


def test_g5b2_the_idle_check_compares_two_snapshots_a_full_wait_apart(tmp_path):
    waits = []
    snaps = iter([('a',), ('a',), ('a',), ('b',)])
    batch = _RunBatch(tmp_path)
    assert br._git_idle_check(batch, sleep=waits.append, snapshot=lambda b: next(snaps)) == 'GIT_IDLE_OK'
    assert br._git_idle_check(batch, sleep=waits.append, snapshot=lambda b: next(snaps)) == 'GIT_IDLE_CHANGED'
    assert waits == [210, 210]

    def broken(b):
        raise OSError('unreadable')
    assert br._git_idle_check(batch, sleep=waits.append, snapshot=broken) == 'GIT_IDLE_CHECK_FAILED'


def test_g5b2_the_idle_snapshot_ignores_only_this_tasks_own_artifacts(tmp_path):
    (tmp_path / '.git').mkdir()
    tracked = tmp_path / 'tracked.txt'
    _lf(tracked, 'one')
    _lf(tmp_path / '.git' / 'index', 'index')
    _lf(tmp_path / '.git' / (TASK + '-run.lock'), '')
    batch = _RunBatch(tmp_path)
    names = [entry[0] for entry in br._idle_snapshot(batch)]
    assert 'tracked.txt' in names and '.git/index' in names
    assert not any(name.startswith('.git/' + TASK + '-') for name in names)
    before = br._idle_snapshot(batch)
    assert br._idle_snapshot(batch) == before
    _lf(tracked, 'two!')  # any other file: a change
    assert br._idle_snapshot(batch) != before


def test_g5b2_an_unprovable_simulation_hint_still_waits(tmp_path, monkeypatch):
    # A leftover simulation hint in the real work tree makes simulated_worktree raise: the run must still wait.
    import native_preview
    batch = _run_spec(tmp_path, monkeypatch, native_preview=True, base_oid='0' * 40)

    def unproven(root, base):
        raise native_preview.PreviewError('NATIVE_PREVIEW_SIM_IDENTITY')
    monkeypatch.setattr(native_preview, 'simulated_worktree', unproven)
    assert br._idle_check_required(batch) is True


def test_g5b2_a_runner_file_that_cannot_be_read_after_a_step_stops_the_run(tmp_path, monkeypatch, capsys):
    _run_spec(tmp_path, monkeypatch, runner_update=True)
    reads = {'n': 0}

    def digest(root):
        reads['n'] += 1
        if reads['n'] > 1:
            raise OSError('gone')  # readable when the run starts, not after the first step
        return 'old'
    monkeypatch.setattr(br, '_runner_digest', digest)
    calls = []
    assert br.run_all(str(tmp_path), TASK, spawn=_run_spawn(tmp_path, calls),
                      resume_spawn=lambda *a: pytest.fail('must not resume unreadable runner')) == br.RUN_UNRESOLVED_EXIT
    assert calls == ['preflight']
    assert capsys.readouterr().out.splitlines()[-1] == 'RUN_STOPPED CODE=RUNNER_UNREADABLE'


# ---------------------------------------------------------------------------
# 5.4.9b (b2): TD-228 auto-resume + TD-230(3) bounded streaming step/wall/push timeouts (C1-C7, Q1)
# ---------------------------------------------------------------------------

def test_b2_c2_step_timeout_constants_and_unknown_step_rejection(tmp_path, monkeypatch, capsys):
    import native_preview
    import s1_full_capture
    import gate_runner

    assert br.S1_CAPTURE_GIT_TIMEOUT == 180
    assert br.NATIVE_PREVIEW_INNER_TIMEOUT == native_preview.PREVIEW_TIMEOUT
    assert br.UV_CHECK_TIMEOUT == native_preview.UV_CHECK_TIMEOUT
    assert 'auto_resume' in br.RUNNER_CAPABILITIES
    assert (br.RUN_STEP_TIMEOUT_EXIT, br.RUN_TOTAL_TIMEOUT_EXIT) == (7, 8)
    assert br.RUN_TOTAL_TIMEOUT_SECONDS == 14400
    assert (
        br.RUN_DEFAULT_TIMEOUT, br.RETURNCODE_DEFAULT_TIMEOUT, br.GIT_BYTES_TIMEOUT,
        br.ARTIFACT_GUARD_TIMEOUT, br.REMOTE_PROBE_TIMEOUT, br.FETCH_TIMEOUT,
        br.PUSH_TIMEOUT, br.COMMIT_TIMEOUT, br.RUNTIME_READINESS_TIMEOUT,
        br.REPLY_SELF_CHECK_TIMEOUT, br.NATIVE_PREVIEW_INNER_TIMEOUT, br.UV_CHECK_TIMEOUT,
        br.BUNDLE_GIT_TIMEOUT, br.S1_CAPTURE_GIT_TIMEOUT, br.S1_DRAFT_GIT_TIMEOUT,
        br.STEP_S1_DIAG_OVERHEAD, br.STEP_OUTER_MARGIN,
    ) == (600, 300, 120, 120, 60, 300, 600, 900, 50, 90, 7200, 300, 120, 180, 30, 840, 300)
    assert br.ci_status_timeout(2, 10) == 260
    assert br.ci_status_timeout(2, 10, 5, 100) == 365
    assert br.ci_status_timeout(20, 100) == 1920
    assert br.ci_status_timeout(br.CI_POLL_ATTEMPTS, br.CI_POLL_INTERVAL_SECONDS,
                                br.CI_INITIAL_DELAY_SECONDS, br.CI_RATE_LIMIT_WAIT_BUDGET) == 5580
    for st in ('PRECOMMIT', 'STAGED', 'POSTCOMMIT'):
        assert br.GATE_LIMITS[st] > sum(gate_runner.stage_timeouts(st))
    spec = {'kind': 'production', 'focused': {'limit_sec': 1800}}
    all_steps = set(br.PRODUCTION_STEPS) | set(br.PROMOTION_STEPS) | {'timing'}
    assert len(all_steps) == 17
    expected_inner = {
        'apply': 720, 'bundle': 1080, 'commit': 1500, 'e24': 840, 'focused': 2460,
        'generate': 1800, 'native_preview': 7800, 'postcommit': 2220, 'postmain': 5640,
        'precommit': 5880, 'preflight': 2810, 'promote': 2580, 'push': 10140,
        'setup': 1260, 'stage': 1740, 'timing': 450, 'verify': 5130,
    }
    for s in sorted(all_steps):
        inner = br.step_inner_timeout_budget(s, spec)
        outer = br.step_timeout_limit(s, spec)
        assert inner == expected_inner[s], (s, inner, expected_inner[s])
        assert outer == inner + (0 if s == 'timing' else 840) + 300, (s, inner, outer)
    assert halt_code(br.step_timeout_limit, 'bogus', spec) == 'UNKNOWN_STEP_TIMEOUT'
    for bad_focused in ({'kind': 'production'}, {'kind': 'production', 'focused': {'limit_sec': 0}},
                        {'kind': 'production', 'focused': {'limit_sec': -5}},
                        {'kind': 'production', 'focused': {'limit_sec': True}}):
        assert halt_code(br.step_timeout_limit, 'focused', bad_focused) == 'UNKNOWN_STEP_TIMEOUT', bad_focused
    assert br.step_inner_timeout_budget('focused', {'kind': 'production', 'focused': {'limit_sec': 1}}) == 661
    # Verify each step method invokes br.run with its exact single-source timeout (kills STMT_CALL_DELETE + const deltas)
    run_calls = []
    with monkeypatch.context() as mp:
        mp.setattr(br, 'run', lambda args, label, root, timeout=br.RUN_DEFAULT_TIMEOUT: (run_calls.append((tuple(args[:2]), label, timeout)) or ''))
        mp.setattr(br, 'git', lambda root, *a, **kw: (
            'false' if '--is-shallow-repository' in a else (
                BASE if ('origin/main' in a or 'HEAD~1' in a or (len(a) >= 2 and a[1].endswith('~1'))) else (
                    'batch/t' if 'branch' in a else 'b' * 40
                )
            )
        ))
        mp.setattr(br, 'git_paths', lambda *a: ['docs/a.md'])
        mp.setattr(br, 'expect_head_clean', lambda *a: None)
        mp.setattr(br, 'status_lines', lambda *a: [])
        mp.setattr(br, '_expect_head_branch', lambda *a: None)
        mp.setattr(br, 'staged_paths', lambda *a: ['docs/a.md'])
        mp.setattr(br, 'allowed_paths', lambda *a: ['docs/a.md'])
        mp.setattr(br, 'verify_blob_hashes', lambda *a: None)
        mp.setattr(br, 'final_hashes', lambda *a: {})
        mp.setattr(br, 'returncode', lambda *a, **kw: 0)
        b_t = object.__new__(br.Batch)
        b_t.root = str(tmp_path)
        b_t.task_id = TASK
        b_t.spec = {'kind': 'production', 'base_oid': BASE, 'branch': 'batch/t', 'commit_message': 'm', 'start': {'mode': 'clean'}}
        b_t.artifact('x.json')
        br.runtime_readiness_check(str(tmp_path))
        b_t.step_commit()
        mp.setattr(b_t, 'remote_sha', lambda ref, timeout=60: ('b' * 40 if 'batch/t' in ref else BASE))
        mp.setattr(b_t, 'ci_status', lambda *a, **kw: (0, {'conclusion': 'success'}))
        with pytest.raises(br.Halt):
            b_t.step_setup()
        b_t.step_push()
        b_v = object.__new__(br.Batch)
        b_v.root = str(tmp_path)
        b_v.task_id = TASK
        b_v.spec = {'kind': 'promotion', 'base_oid': BASE, 'candidate_oid': 'b' * 40, 'candidate_branch': 'batch/t'}
        mp.setattr(b_v, 'remote_sha', lambda ref, timeout=60: ('b' * 40 if 'batch/t' in ref else BASE))
        mp.setattr(b_v, 'ci_status', lambda *a, **kw: (0, {'conclusion': 'success'}))
        b_v.step_verify()
    assert (('git', 'commit'), 'COMMIT_FAILED', br.COMMIT_TIMEOUT) in run_calls
    assert (('git', 'fetch'), 'FETCH_FAILED', br.FETCH_TIMEOUT) in run_calls
    assert sum(1 for item in run_calls if item == (('git', 'fetch'), 'FETCH_FAILED', br.FETCH_TIMEOUT)) == 3
    assert any(lbl == 'ARTIFACT_PATH_GUARD_FAILED' and to == br.ARTIFACT_GUARD_TIMEOUT for _, lbl, to in run_calls)
    assert any(lbl == 'RUNTIME_MISMATCH' and to == br.RUNTIME_READINESS_TIMEOUT for _, lbl, to in run_calls)
    # s1_full_capture source timeout sanity (180s constant match)
    assert 'timeout=180' in Path(s1_full_capture.__file__).read_text(encoding='utf-8')
    # run_all refuses unknown step before acquiring lock or running any step
    _run_world(tmp_path, monkeypatch)
    monkeypatch.setattr(br, 'derive_steps', lambda sp: ['preflight', 'mystery'])
    assert br.run_all(str(tmp_path), TASK, spawn=lambda *a: pytest.fail('no step may run')) == br.RUN_REFUSED_EXIT
    assert 'RUN_REFUSED CODE=UNKNOWN_STEP_TIMEOUT' in capsys.readouterr().out


def test_b2_c1_live_streaming_bounded_and_byte_fidelity(tmp_path, monkeypatch):
    import io
    import threading
    import bounded_process as bp

    go_file = tmp_path / 'go.flag'
    child_saw_go = tmp_path / 'saw_go.flag'
    child_code = (
        "import os, sys, time\n"
        "time.sleep(0.25)\n"
        "sys.stdout.buffer.write(b'LIVE_1\\n')\n"
        "sys.stdout.buffer.flush()\n"
        "end = time.monotonic() + 5\n"
        f"while not os.path.exists({str(go_file)!r}) and time.monotonic() < end:\n"
        "    time.sleep(0.02)\n"
        f"if os.path.exists({str(go_file)!r}):\n"
        f"    open({str(child_saw_go)!r}, 'wb').write(b'ok')\n"
        "payload = ('中文_' * 4000).encode('utf-8') + b'LIVE_2\\n' + b'X' * 70000 + b'\\nEND_OK\\n'\n"
        "sys.stdout.buffer.write(payload)\n"
        "sys.stdout.buffer.flush()\n"
    )
    saw_live = threading.Event()
    chunks = []
    buf_flushes = [0]

    class _LiveBuf:
        def write(self, data):
            chunks.append(data)
            if b'LIVE_1\n' in b''.join(chunks) and not saw_live.is_set():
                saw_live.set()
                go_file.write_bytes(b'go')
            return len(data)

        def flush(self):
            buf_flushes[0] += 1

    class _LiveStream:
        buffer = _LiveBuf()

        def flush(self):
            pass

    # stream=None defaults to sys.stdout; spy Event/Thread FIRST so stop_event.set()/relay.join() deletions fail fast (no hang)
    class _FlushText(io.StringIO):
        def __init__(self):
            super().__init__()
            self.flushes = 0

        def flush(self):
            self.flushes += 1

    text_stream = _FlushText()
    real_ev_fn = br.threading.Event
    real_th_cls = br.threading.Thread
    ev_sets = []
    th_joins = []
    held_events = []
    held_threads = []
    relay_errs = []
    wait_after_set = [0]

    class _SpyEvent:
        def __init__(self):
            self._ev = real_ev_fn()
            self._is_stop = not held_threads
            if self._is_stop:
                held_events.append(self._ev)

        def set(self):
            if self._is_stop:
                ev_sets.append(True)
            return self._ev.set()

        def wait(self, timeout=None):
            if self._is_stop and self._ev.is_set():
                wait_after_set[0] += 1
                if wait_after_set[0] > 1:
                    relay_errs.append('wait_looped_after_stop_set')
                    return False
            return self._ev.wait(timeout)

        def is_set(self):
            return self._ev.is_set()

        def clear(self):
            return self._ev.clear()

    class _SpyThread(real_th_cls):
        def __init__(self, *a, **kw):
            held_threads.append(self)
            super().__init__(*a, **kw)

        def join(self, timeout=None):
            th_joins.append(len(ev_sets))
            if not ev_sets:
                for ev in held_events:
                    ev.set()
                super().join(timeout=2)
                raise AssertionError('stop_event.set() must be called before relay.join()')
            return super().join(timeout=timeout)

    with monkeypatch.context() as mp:
        mp.setattr(br.sys, 'stdout', text_stream)
        mp.setattr(br.threading, 'Event', _SpyEvent)
        mp.setattr(br.threading, 'Thread', _SpyThread)
        mp.setattr(br, 'run_bounded', lambda *a, **kw: bp.BoundedResult(0, False, None, '你好\n'.encode('utf-8'), b'', 'NOT_NEEDED'))
        res_mock = br._run_streaming_bounded([br.PY, '-c', 'pass'], str(tmp_path), 10, poll_interval=0.01)
    for t in held_threads:
        if t.is_alive():
            for ev in held_events:
                ev.set()
            real_th_cls.join(t, timeout=2)
    assert ev_sets == [True] and th_joins == [1] and relay_errs == []
    assert res_mock.returncode == 0 and text_stream.getvalue() == '你好\n' and text_stream.flushes >= 1, f"mock stream rc={res_mock.returncode}"

    res = br._run_streaming_bounded(
        [br.PY, '-c', child_code], str(tmp_path), 30, stream=_LiveStream(), poll_interval=0.02,
    )
    assert saw_live.is_set() and child_saw_go.is_file(), 'output must be visible BEFORE child exits (C1)'
    assert buf_flushes[0] >= 1
    got = b''.join(chunks)
    expected = b'LIVE_1\n' + ('中文_' * 4000).encode('utf-8') + b'LIVE_2\n' + b'X' * 70000 + b'\nEND_OK\n'
    assert res.returncode == 0 and got == expected and res.stdout == expected, f"streaming child rc={res.returncode} stderr={res.stderr!r}"

    err_stream = _FlushText()
    with monkeypatch.context() as mp:
        mp.setattr(br, 'run_bounded', lambda *a, **kw: bp.BoundedResult(None, False, 'OSError', b'NOPE', b'', 'NOT_NEEDED'))
        res_err = br._run_streaming_bounded([br.PY, '-c', 'pass'], str(tmp_path), 10, stream=err_stream, poll_interval=0.01)
    assert res_err.launch_error == 'OSError' and err_stream.getvalue() == ''

    part_stream = _FlushText()
    with monkeypatch.context() as mp:
        mp.setattr(br, 'run_bounded', lambda *a, **kw: bp.BoundedResult(0, False, None, b'\xe4', b'', 'NOT_NEEDED'))
        br._run_streaming_bounded([br.PY, '-c', 'pass'], str(tmp_path), 10, stream=part_stream, poll_interval=0.01)
    assert part_stream.getvalue() == '\ufffd' and part_stream.flushes >= 1

    # Direct _write_stream_bytes decoder branch, empty stdout zero writes, _LiveStream trailing partial byte,
    # and direct _relay_stream_file final drain after stop_event is already set
    import codecs
    dec = codecs.getincrementaldecoder('utf-8')('replace')
    dec_stream = _FlushText()
    br._write_stream_bytes(dec_stream, b'\xe4\xb8', dec)
    assert dec_stream.getvalue() == ''
    br._write_stream_bytes(dec_stream, b'\xad', dec)
    assert dec_stream.getvalue() == '中'

    zero_wsb = []
    with monkeypatch.context() as mp:
        mp.setattr(br, '_write_stream_bytes', lambda *a: zero_wsb.append(a))
        mp.setattr(br, 'run_bounded', lambda *a, **kw: bp.BoundedResult(0, False, None, b'', b'', 'NOT_NEEDED'))
        br._run_streaming_bounded([br.PY, '-c', 'pass'], str(tmp_path), 10, stream=_FlushText(), poll_interval=0.01)
    assert zero_wsb == []

    buf_writes = []
    dec_calls = []
    class _OnlyBufStream:
        class _B:
            def write(self, data):
                buf_writes.append(data)
                return len(data)
            def flush(self):
                pass
        buffer = _B()
        def write(self, s):
            raise AssertionError('buffer stream must never call text write')
    with monkeypatch.context() as mp:
        mp.setattr(br.codecs, 'getincrementaldecoder', lambda *a: (dec_calls.append(a) or codecs.getincrementaldecoder(*a)))
        mp.setattr(br, 'run_bounded', lambda *a, **kw: bp.BoundedResult(0, False, None, b'\xe4', b'', 'NOT_NEEDED'))
        br._run_streaming_bounded([br.PY, '-c', 'pass'], str(tmp_path), 10, stream=_OnlyBufStream(), poll_interval=0.01)
    assert buf_writes == [b'\xe4'] and dec_calls == []

    cap_f = tmp_path / 'final.out'
    cap_f.write_bytes(b'HI')
    class _AlreadySetEvent:
        def __init__(self):
            self.calls = 0

        def wait(self, _timeout=None):
            self.calls += 1
            assert self.calls <= 2, 'relay loop must stop immediately when stop_event is already set'
            return True

    ev_done = _AlreadySetEvent()
    rel_out = [0]
    rel_stream = _FlushText()
    br._relay_stream_file(str(cap_f), ev_done, rel_stream, codecs.getincrementaldecoder('utf-8')('replace'), 0.01, rel_out)
    assert rel_out == [2] and rel_stream.getvalue() == 'HI'

    # _call_spawn supports **kwargs doubles and StepTimeoutError.__init__ formats step:kill_status
    kw_seen = []
    assert br._call_spawn(lambda r, t, s, **kw: (kw_seen.append(kw) or 0), str(tmp_path), TASK, 'apply', 77) == 0
    assert kw_seen == [{'timeout': 77}]
    assert str(br.StepTimeoutError('apply', 10, 'SIGNALLED')) == 'apply:SIGNALLED'

    # _spawn_resumed_run handles launch_error, timed_out, and normal rc
    with monkeypatch.context() as mp:
        mp.setattr(br, '_run_streaming_bounded', lambda *a, **kw: bp.BoundedResult(None, False, 'OSError', b'', b'', 'NOT_NEEDED'))
        assert halt_code(br._spawn_resumed_run, str(tmp_path), TASK, 10.0, 20.0) == 'RUNNER_RESUME_LAUNCH_FAILED'
        mp.setattr(br, '_run_streaming_bounded', lambda *a, **kw: bp.BoundedResult(None, True, None, b'', b'', 'SIG_OK'))
        with pytest.raises(br.StepTimeoutError, match='run:SIG_OK'):
            br._spawn_resumed_run(str(tmp_path), TASK, 10.0, 20.0)
        mp.setattr(br, '_run_streaming_bounded', lambda *a, **kw: bp.BoundedResult(3, False, None, b'', b'', 'NOT_NEEDED'))
        assert br._spawn_resumed_run(str(tmp_path), TASK, 10.0, 20.0) == 3


def test_b2_c3_c4_wall_budget_non_truncating_and_step_timeout_finalization(tmp_path, monkeypatch, capsys):
    # C3: remaining > 0 (e.g. 10s) must pass FULL step_timeout_limit, never min(limit, remaining)
    d1, d2, d3 = tmp_path / 's1', tmp_path / 's2', tmp_path / 's3'
    for d in (d1, d2, d3):
        d.mkdir()
    _run_world(d1, monkeypatch)
    seen_timeouts = []
    now = [0.0]
    step_spawn = _run_spawn(d1, [])

    def spawn(root, task, step, timeout=None):
        seen_timeouts.append((step, timeout))
        return step_spawn(root, task, step)

    assert br.run_all(str(d1), TASK, spawn=spawn, total_timeout=10, clock=lambda: now[0]) == 0
    assert seen_timeouts[0] == ('preflight', br.step_timeout_limit('preflight'))
    assert seen_timeouts[0][1] > 10

    # C3: remaining <= 0 refuses next step without modifying control
    _run_world(d2, monkeypatch, done=['preflight'])
    now2 = [0.0]

    def clock2():
        v = now2[0]
        now2[0] += 50.0
        return v

    assert br.run_all(
        str(d2), TASK,
        spawn=lambda *a, **kw: pytest.fail('must not start next step'),
        total_timeout=10, clock=clock2,
    ) == br.RUN_TOTAL_TIMEOUT_EXIT
    out2 = capsys.readouterr().out
    assert 'RUN_STOPPED CODE=RUN_TOTAL_TIMEOUT NEXT=setup' in out2
    ctl = json.loads((d2 / '.git' / (TASK + '-control.json')).read_text(encoding='utf-8'))
    assert ctl['done'] == ['preflight'] and ctl['halted'] is None

    # C4: StepTimeoutError prints STEP_TIMEOUT + kill status, keeps control untouched, runs timing once,
    # and leaves an open step record so resume-check reports INTERRUPTED
    _run_world(d3, monkeypatch, done=['preflight'])
    t_calls = []

    def timeout_spawn(root, task, step, timeout=None):
        if step == 'setup':
            _run_record(d3, 'setup', False)
            raise br.StepTimeoutError('setup', timeout, 'SIGNALLED_OK')
        t_calls.append(step)
        return 0

    assert br.run_all(str(d3), TASK, spawn=timeout_spawn) == br.RUN_STEP_TIMEOUT_EXIT
    out4 = capsys.readouterr().out
    assert 'RUN_STOPPED STEP=setup CODE=STEP_TIMEOUT kill=SIGNALLED_OK' in out4
    assert t_calls == ['timing']
    ctl4 = json.loads((d3 / '.git' / (TASK + '-control.json')).read_text(encoding='utf-8'))
    assert ctl4['done'] == ['preflight'] and ctl4['halted'] is None
    assert br.resume_check(str(d3), TASK) == 0
    assert 'RESUME_CHECK STATE=INTERRUPTED NEXT=setup' in capsys.readouterr().out
    assert br.run_all(str(d3), TASK, spawn=lambda *a: pytest.fail('must not rerun')) == br.RUN_UNRESOLVED_EXIT


def test_b2_c5_push_and_promote_timeout_probe_never_repush(tmp_path, monkeypatch):
    head = 'b' * 40
    cand = 'c' * 40
    prod_batch = object.__new__(br.Batch)
    prod_batch.root = str(tmp_path)
    prod_batch.task_id = TASK
    prod_batch.spec = {'kind': 'production', 'base_oid': BASE, 'branch': 'batch/t'}
    monkeypatch.setattr(br, 'expect_head_clean', lambda *a: None)
    monkeypatch.setattr(br, 'git', lambda root, *a, **kw: (BASE if 'HEAD~1' in a or 'origin/main' in a else ('batch/t' if 'branch' in a else head)))

    for mode, probe_ret, expected in (
        ('landed', head, 'PUSH_TIMEOUT_REMOTE_LANDED'),
        ('unconfirmed', '', 'PUSH_TIMEOUT_REMOTE_UNCONFIRMED'),
        ('probe_err', br.Halt('GIT_FAILED_TIMEOUT'), 'PUSH_TIMEOUT_REMOTE_UNCONFIRMED'),
    ):
        pushes = []
        probes = []

        def fake_run(args, label, root, timeout=600):
            if args[:2] == ['git', 'push']:
                pushes.append((args, timeout))
                raise br.Halt('PUSH_FAILED_TIMEOUT')
            return ''

        def fake_remote(ref, timeout=br.REMOTE_PROBE_TIMEOUT):
            probes.append((ref, timeout))
            if isinstance(probe_ret, Exception):
                raise probe_ret
            return probe_ret

        monkeypatch.setattr(br, 'run', fake_run)
        monkeypatch.setattr(prod_batch, 'remote_sha', fake_remote)
        monkeypatch.setattr(prod_batch, 'ci_status', lambda *a, **kw: pytest.fail('must not call ci_status after timeout'))
        assert halt_code(prod_batch.step_push) == expected, mode
        assert len(pushes) == 1 and pushes[0][1] == br.PUSH_TIMEOUT
        assert probes == [('refs/heads/batch/t', 60)]

    # step_promote: COMMAND_TIMEOUT preserves AUTH_FILE_PRESENT/ABSENT and probes main with timeout=60
    promo_batch = object.__new__(br.Batch)
    promo_batch.root = str(tmp_path)
    promo_batch.task_id = TASK
    promo_batch.spec = {'kind': 'promotion', 'base_oid': BASE, 'candidate_oid': cand}
    monkeypatch.setattr(br, 'status_lines', lambda root: [])
    monkeypatch.setattr(br, 'git', lambda root, *a, **kw: cand)
    auth_path = tmp_path / br.AUTH_REL
    auth_path.parent.mkdir(parents=True, exist_ok=True)
    for auth_present in (True, False):
        for probe_ret, stem in (
            (cand, 'MAIN_PUSH_TIMEOUT_REMOTE_LANDED_'),
            ('', 'MAIN_PUSH_TIMEOUT_REMOTE_UNCONFIRMED_'),
            (br.Halt('GIT_FAILED_TIMEOUT'), 'MAIN_PUSH_TIMEOUT_REMOTE_UNCONFIRMED_'),
        ):
            auth_path.unlink(missing_ok=True)
            pushes = []
            probes = []

            def fake_run(args, label, root, timeout=600):
                if auth_present and '--create-main-auth' in args:
                    auth_path.write_bytes(b'{}')
                return ''

            def fake_rc(args, root, timeout=300):
                pushes.append((args, timeout))
                raise br.Halt('COMMAND_TIMEOUT')

            def fake_remote_p(ref, timeout=br.REMOTE_PROBE_TIMEOUT):
                probes.append((ref, timeout))
                if len(probes) == 1:
                    return BASE
                if isinstance(probe_ret, Exception):
                    raise probe_ret
                return probe_ret

            monkeypatch.setattr(br, 'run', fake_run)
            monkeypatch.setattr(br, 'returncode', fake_rc)
            monkeypatch.setattr(promo_batch, 'remote_sha', fake_remote_p)
            want = stem + ('AUTH_FILE_PRESENT' if auth_present else 'AUTH_FILE_ABSENT')
            assert halt_code(promo_batch.step_promote) == want
            assert len(pushes) == 1 and pushes[0][1] == br.PUSH_TIMEOUT
            assert probes == [('refs/heads/main', br.REMOTE_PROBE_TIMEOUT), ('refs/heads/main', 60)]

    # Non-timeout promote failure still emits MAIN_PUSH_FAILED_*
    auth_path.unlink(missing_ok=True)
    monkeypatch.setattr(br, 'returncode', lambda *a, **kw: 1)
    monkeypatch.setattr(promo_batch, 'remote_sha', lambda ref, timeout=60: BASE)
    assert halt_code(promo_batch.step_promote) == 'MAIN_PUSH_FAILED_AUTH_FILE_ABSENT'


def test_b2_c6_c7_resume_validation_second_change_and_cli_flags(tmp_path, monkeypatch, capsys):
    # C6: runner_resumed=True + second runner change stops with RUNNER_CHANGED_AGAIN (not RUNNER_UPDATED*)
    _run_spec(tmp_path, monkeypatch, runner_update=True)
    runner = tmp_path / br.RUNNER_REL
    runner.parent.mkdir(parents=True, exist_ok=True)
    runner.write_bytes(b'v1')
    _run_control(tmp_path, ['preflight', 'setup', 'apply'], runner_sha256=br.sha256_bytes(b'v0'))
    _run_passed(tmp_path, ['preflight', 'setup', 'apply'])
    calls = []
    step_spawn = _run_spawn(tmp_path, calls)

    def spawn_twice(root, task, step):
        rc = step_spawn(root, task, step)
        if step == 'push':
            runner.write_bytes(b'v2')
        return rc

    assert br.run_all(str(tmp_path), TASK, spawn=spawn_twice, runner_resumed=True) == br.RUN_UNRESOLVED_EXIT
    out6 = capsys.readouterr().out
    assert 'RUN_STOPPED CODE=RUNNER_CHANGED_AGAIN NEXT=none' in out6
    assert 'RUNNER_UPDATED' not in out6

    # C7: runner_resumed preconditions reject missing control, missing apply, unchanged digest, non-runner_update
    for label, setup_fn in (
        ('no_control', lambda d: None),
        ('no_apply', lambda d: _run_control(d, ['preflight'], runner_sha256=br.sha256_bytes(b'v0'))),
        ('same_hash', lambda d: _run_control(d, ['preflight', 'setup', 'apply'], runner_sha256=br.sha256_bytes(b'v1'))),
    ):
        sub = tmp_path / label
        sub.mkdir()
        _run_spec(sub, monkeypatch, runner_update=True)
        (sub / br.RUNNER_REL).parent.mkdir(parents=True, exist_ok=True)
        (sub / br.RUNNER_REL).write_bytes(b'v1')
        setup_fn(sub)
        assert br.run_all(str(sub), TASK, spawn=lambda *a: pytest.fail(label), runner_resumed=True) == br.RUN_REFUSED_EXIT
        assert 'RUN_REFUSED CODE=RUNNER_RESUME_INVALID' in capsys.readouterr().out

    # Failed step or control-not-advanced never triggers resume
    sub_f = tmp_path / 'fail'
    sub_f.mkdir()
    _run_spec(sub_f, monkeypatch, runner_update=True)
    (sub_f / br.RUNNER_REL).parent.mkdir(parents=True, exist_ok=True)
    (sub_f / br.RUNNER_REL).write_bytes(b'v1')
    step_spawn_f = _run_spawn(sub_f, [])
    def spawn_fail(root, task, step):
        if step == 'setup':
            (sub_f / br.RUNNER_REL).write_bytes(b'v2')
            return 1
        return step_spawn_f(root, task, step)
    assert br.run_all(str(sub_f), TASK, spawn=spawn_fail,
                      resume_spawn=lambda *a: pytest.fail('must not resume on rc!=0')) == 1

    # resume_spawn launch failure / timeout reported cleanly
    for label, exc, want_rc, want_line in (
        ('launch', br.Halt('RUNNER_RESUME_LAUNCH_FAILED'), br.RUN_UNRESOLVED_EXIT, 'RUN_STOPPED CODE=RUNNER_RESUME_LAUNCH_FAILED'),
        ('timeout', br.StepTimeoutError('run', 10, 'OK'), br.RUN_STEP_TIMEOUT_EXIT, 'RUN_STOPPED STEP=run CODE=RUNNER_RESUME_TIMEOUT kill=OK'),
    ):
        sub_r = tmp_path / label
        sub_r.mkdir()
        _run_spec(sub_r, monkeypatch, runner_update=True)
        (sub_r / br.RUNNER_REL).parent.mkdir(parents=True, exist_ok=True)
        (sub_r / br.RUNNER_REL).write_bytes(b'v1')
        step_spawn_r = _run_spawn(sub_r, [])
        def spawn_chg(root, task, step, _ss=step_spawn_r, _sr=sub_r):
            rc = _ss(root, task, step)
            if step == 'setup':
                (_sr / br.RUNNER_REL).write_bytes(b'v2')
            return rc
        assert br.run_all(str(sub_r), TASK, spawn=spawn_chg,
                          resume_spawn=lambda *a, _e=exc: (_ for _ in ()).throw(_e)) == want_rc
        assert want_line in capsys.readouterr().out

    # Exhausted budget after runner change stops with RUN_TOTAL_TIMEOUT before resuming
    sub_b = tmp_path / 'budget'
    sub_b.mkdir()
    _run_spec(sub_b, monkeypatch, runner_update=True)
    (sub_b / br.RUNNER_REL).parent.mkdir(parents=True, exist_ok=True)
    (sub_b / br.RUNNER_REL).write_bytes(b'v1')
    step_spawn_b = _run_spawn(sub_b, [])
    clk = [0.0]
    def spawn_chg_slow(root, task, step):
        rc = step_spawn_b(root, task, step)
        if step == 'setup':
            (sub_b / br.RUNNER_REL).write_bytes(b'v2')
            clk[0] = 999.0
        return rc
    assert br.run_all(str(sub_b), TASK, spawn=spawn_chg_slow, total_timeout=10, clock=lambda: clk[0],
                      resume_spawn=lambda *a: pytest.fail('budget exhausted')) == br.RUN_TOTAL_TIMEOUT_EXIT
    assert 'RUN_STOPPED CODE=RUN_TOTAL_TIMEOUT NEXT=apply' in capsys.readouterr().out

    # C7: runner_declares_auto_resume positive/negative + CLI flag rejection + invalid budget
    assert br.runner_declares_auto_resume(b"RUNNER_CAPABILITIES = ('auto_resume',)\n") is True
    assert br.runner_declares_auto_resume(b"PRODUCTION_STEPS = ('preflight',)\n") is False
    assert halt_code(br.runner_declares_auto_resume, b"RUNNER_CAPABILITIES = ['auto_resume']\n") == 'RUNNER_CAPABILITIES_BASE_INVALID'
    assert halt_code(br.runner_declares_auto_resume, b"def broken(\n") == 'RUNNER_CAPABILITIES_BASE_INVALID'

    monkeypatch.setattr(br.Path, 'cwd', lambda: tmp_path)
    monkeypatch.setattr(br, '__file__', str(tmp_path / 'scripts' / 'batch_runner.py'))
    for bad_argv in (
        ['--task-id', TASK, '--runner-resumed', 'setup'],
        ['--task-id', TASK, '--run-budget-sec', '100', 'run'],
        ['--task-id', TASK, '--runner-resumed', '--run-budget-sec', '0', 'run'],
        ['--task-id', TASK, '--runner-resumed', '--run-budget-sec', '14401', 'run'],
        ['--task-id', TASK, '--runner-resumed', '--run-budget-sec', 'nan', 'run'],
        ['--task-id', TASK, '--runner-resumed', '--run-budget-sec', 'inf', 'run'],
        ['--task-id', TASK, '--runner-resumed', '--run-budget-sec', 'abc', 'run'],
    ):
        assert br.main(bad_argv) == 2
        assert 'S1 USAGE' in capsys.readouterr().out

    # Fake env var never triggers runner resume
    monkeypatch.setenv('HHAI_RUNNER_RESUMED', '1')
    captured = []
    with monkeypatch.context() as mp:
        mp.setattr(br, 'run_all', lambda r, t, **kw: captured.append(kw) or 0)
        assert br.main(['--task-id', TASK, 'run']) == 0
        assert captured == [{}]
        assert br.main(['--task-id', TASK, '--runner-resumed', '--run-budget-sec', '120.5', 'run']) == 0
        assert captured[-1] == {'runner_resumed': True, 'total_timeout': 120.5}

    # Invalid total_timeout passed directly to run_all is refused
    assert br.run_all(str(tmp_path), TASK, total_timeout=0) == br.RUN_REFUSED_EXIT
    assert 'RUN_REFUSED CODE=RUN_BUDGET_INVALID' in capsys.readouterr().out

    # Exhaustive _is_valid_budget_sec / _validate_resume_preconditions / exact-0 deadline / lock-before-spawn / SIGTERM
    for good_b in (0.001, 1, 14400):
        assert br._is_valid_budget_sec(good_b) is True
    for bad_b in (True, False, '10', 0, -1, 14400.1, float('nan'), float('inf')):
        assert br._is_valid_budget_sec(bad_b) is False

    for bad_blob in (
        b"x = ('auto_resume',)\n",
        b"RUNNER_CAPABILITIES = other = ('auto_resume',)\n",
        b"obj.RUNNER_CAPABILITIES = ('auto_resume',)\n",
        b"RUNNER_CAPABILITIES: tuple = ('auto_resume',)\n",
    ):
        assert br.runner_declares_auto_resume(bad_blob) is False
    assert halt_code(br.runner_declares_auto_resume, b"RUNNER_CAPABILITIES = (1,)\n") == 'RUNNER_CAPABILITIES_BASE_INVALID'
    with monkeypatch.context() as mp:
        mp.setattr(br, 'git_bytes', lambda *a: b"RUNNER_CAPABILITIES = ('auto_resume',)\n")
        assert br.base_supports_auto_resume(str(tmp_path), BASE) is True

    # _validate_resume_preconditions extra branches
    for label, sp_ov, ctl_ov in (
        ('promo', {'kind': 'promotion', 'runner_update': True}, {'done': ['apply'], 'runner_sha256': 'a'}),
        ('no_upd', {'kind': 'production', 'runner_update': False}, {'done': ['apply'], 'runner_sha256': 'a'}),
        ('no_done', {'kind': 'production', 'runner_update': True}, {'done': None, 'runner_sha256': 'a'}),
        ('int_sha', {'kind': 'production', 'runner_update': True}, {'done': ['apply'], 'runner_sha256': 123}),
        ('empty_sha', {'kind': 'production', 'runner_update': True}, {'done': ['apply'], 'runner_sha256': ''}),
    ):
        sub_v = tmp_path / ('val_' + label)
        sub_v.mkdir()
        (sub_v / br.RUNNER_REL).parent.mkdir(parents=True, exist_ok=True)
        (sub_v / br.RUNNER_REL).write_bytes(b'v1')
        fake_b = type('B', (), {'spec': sp_ov, 'root': str(sub_v)})()
        with monkeypatch.context() as mp:
            mp.setattr(br, 'load_control', lambda b, _c=ctl_ov: _c)
            assert halt_code(br._validate_resume_preconditions, fake_b, str(sub_v)) == 'RUNNER_RESUME_INVALID', label

    # Exact remaining == 0 & rem_after == 0 stop; remaining == 0.5 & rem_after == 0.5 proceed
    sub_z = tmp_path / 'zero_rem'
    sub_z.mkdir()
    _run_spec(sub_z, monkeypatch, runner_update=True)
    (sub_z / br.RUNNER_REL).parent.mkdir(parents=True, exist_ok=True)
    (sub_z / br.RUNNER_REL).write_bytes(b'v1')
    clk_zero = [0.0, 10.0, 10.0, 10.0]
    assert br.run_all(str(sub_z), TASK, spawn=lambda *a: pytest.fail('no step'), total_timeout=10,
                      clock=lambda: clk_zero.pop(0) if len(clk_zero) > 1 else clk_zero[0]) == br.RUN_TOTAL_TIMEOUT_EXIT
    clk_half = [0.0, 9.5, 9.5, 9.5]
    ss_half = _run_spawn(sub_z, [])
    def spawn_half(root, task, step):
        rc = ss_half(root, task, step)
        if step == 'preflight':
            (sub_z / br.RUNNER_REL).write_bytes(b'v2')
        return rc
    res_half = []
    assert br.run_all(str(sub_z), TASK, spawn=spawn_half, total_timeout=10,
                      clock=lambda: clk_half.pop(0) if len(clk_half) > 1 else clk_half[0],
                      resume_spawn=lambda r, t, rem, outer: (res_half.append(rem) or 0)) == 0
    assert res_half == [0.5]
    # Direct _run_loop call defaults runner_resumed=False (returns _RESUME_RUNNER, never RUNNER_CHANGED_AGAIN)
    sub_def = tmp_path / 'def_loop'
    sub_def.mkdir()
    b_def = _run_spec(sub_def, monkeypatch, runner_update=True)
    (sub_def / br.RUNNER_REL).parent.mkdir(parents=True, exist_ok=True)
    (sub_def / br.RUNNER_REL).write_bytes(b'v1')
    ss_def = _run_spawn(sub_def, [])
    def spawn_def(root, task, step):
        rc = ss_def(root, task, step)
        if step == 'preflight':
            (sub_def / br.RUNNER_REL).write_bytes(b'v2')
        return rc
    out_def = br._run_loop(b_def, br.derive_steps(b_def.spec), spawn_def)
    assert isinstance(out_def, tuple) and out_def[0] == '_RESUME_RUNNER' and out_def[1] == 'setup'
    # rem_after == 0 stops with RUN_TOTAL_TIMEOUT
    sub_z2 = tmp_path / 'zero_after'
    sub_z2.mkdir()
    _run_spec(sub_z2, monkeypatch, runner_update=True)
    (sub_z2 / br.RUNNER_REL).parent.mkdir(parents=True, exist_ok=True)
    (sub_z2 / br.RUNNER_REL).write_bytes(b'v1')
    clk_z = [0.0]
    ss_z = _run_spawn(sub_z2, [])
    def spawn_exact(root, task, step):
        rc = ss_z(root, task, step)
        if step == 'preflight':
            (sub_z2 / br.RUNNER_REL).write_bytes(b'v2')
            clk_z[0] = 10.0
        return rc
    assert br.run_all(str(sub_z2), TASK, spawn=spawn_exact, total_timeout=10, clock=lambda: clk_z[0],
                      resume_spawn=lambda *a: pytest.fail('exact 0 budget')) == br.RUN_TOTAL_TIMEOUT_EXIT

    # Lock is released & closed BEFORE resume_spawn; SIGTERM handler installed & restored; non-main thread skips signal
    sub_lk = tmp_path / 'lock_order'
    sub_lk.mkdir()
    _run_spec(sub_lk, monkeypatch, runner_update=True)
    (sub_lk / br.RUNNER_REL).parent.mkdir(parents=True, exist_ok=True)
    (sub_lk / br.RUNNER_REL).write_bytes(b'v1')
    ev_order = []
    class _FakeLock:
        def close(self):
            ev_order.append('close')
    ss_lk = _run_spawn(sub_lk, [])
    def spawn_lk(root, task, step):
        rc = ss_lk(root, task, step)
        if step == 'preflight':
            (sub_lk / br.RUNNER_REL).write_bytes(b'v2')
        return rc
    with monkeypatch.context() as mp:
        mp.setattr(br, '_open_run_lock', lambda b: _FakeLock())
        mp.setattr(br, '_lock_region', lambda lk, acquire: (ev_order.append(('lock', acquire)) or True))
        prev_sig = br.signal.getsignal(br.signal.SIGTERM)
        sig_calls = []
        real_sig = br.signal.signal
        mp.setattr(br.signal, 'signal', lambda s, h: (sig_calls.append((s, h)) or real_sig(s, h)))
        seen_outer = []
        def fake_resume(r, t, rem, outer):
            ev_order.append('resume')
            seen_outer.append(outer)
            return 0
        assert br.run_all(str(sub_lk), TASK, spawn=spawn_lk, resume_spawn=fake_resume, total_timeout=500, clock=lambda: 0.0) == 0
        assert ev_order == [('lock', True), ('lock', False), 'close', 'resume']
        assert seen_outer == [500.0 + max(br.step_timeout_limit(s) for s in ('setup', 'apply', 'push', 'timing'))]
        assert len(sig_calls) == 2 and sig_calls[1][1] == prev_sig
        assert br.signal.getsignal(br.signal.SIGTERM) == prev_sig

    # next_step == 'none' outer_timeout uses only timing limit
    sub_end = tmp_path / 'last_step'
    sub_end.mkdir()
    _run_spec(sub_end, monkeypatch, runner_update=True)
    (sub_end / br.RUNNER_REL).parent.mkdir(parents=True, exist_ok=True)
    (sub_end / br.RUNNER_REL).write_bytes(b'v1')
    ss_end = _run_spawn(sub_end, [])
    def spawn_end(root, task, step):
        rc = ss_end(root, task, step)
        if step == 'push':
            (sub_end / br.RUNNER_REL).write_bytes(b'v2')
        return rc
    seen_end = []
    assert br.run_all(str(sub_end), TASK, spawn=spawn_end, total_timeout=500, clock=lambda: 0.0,
                      resume_spawn=lambda r, t, rem, outer: (seen_end.append((rem, outer)) or 0)) == 0
    assert seen_end == [(500.0, 500.0 + br.step_timeout_limit('timing'))]

    # Non-main thread skips signal.signal; main thread non-tuple outcome skips resume
    import threading as _th
    sub_th = tmp_path / 'worker_th'
    sub_th.mkdir()
    _run_spec(sub_th, monkeypatch, runner_update=True)
    (sub_th / br.RUNNER_REL).parent.mkdir(parents=True, exist_ok=True)
    (sub_th / br.RUNNER_REL).write_bytes(b'v1')
    th_rc = []
    clk_th = [0.0, 10.0, 10.0]
    with monkeypatch.context() as mp:
        mp.setattr(br.signal, 'signal', lambda *a: pytest.fail('worker thread must not touch signals'))
        t = _th.Thread(target=lambda: th_rc.append(br.run_all(
            str(sub_th), TASK, spawn=lambda *a: 0, total_timeout=10,
            clock=lambda: clk_th.pop(0) if len(clk_th) > 1 else clk_th[0],
        )))
        t.start()
        t.join()
    assert th_rc == [br.RUN_TOTAL_TIMEOUT_EXIT]

    # Signal module without SIGTERM runs cleanly without touching signal.signal
    from types import SimpleNamespace
    with monkeypatch.context() as mp:
        mp.setattr(br, 'signal', SimpleNamespace())
        clk_ns = [0.0, 10.0, 10.0]
        assert br.run_all(str(sub_th), TASK, spawn=lambda *a: 0, total_timeout=10,
                          clock=lambda: clk_ns.pop(0) if len(clk_ns) > 1 else clk_ns[0]) == br.RUN_TOTAL_TIMEOUT_EXIT

    with monkeypatch.context() as mp:
        mp.setattr(br, '_run_loop', lambda *a, **kw: ('OTHER', 'x', 1))
        assert br.run_all(str(tmp_path), TASK, resume_spawn=lambda *a: pytest.fail('not resume')) == ('OTHER', 'x', 1)

    # main: --runner-resumed without --run-budget-sec passes full RUN_TOTAL_TIMEOUT_SECONDS; --run-budget-sec on non-run rejected
    assert br.main(['--task-id', TASK, '--run-budget-sec', '100', 'setup']) == 2
    assert 'S1 USAGE' in capsys.readouterr().out
    cap2 = []
    with monkeypatch.context() as mp:
        mp.setattr(br, 'run_all', lambda r, t, **kw: cap2.append(kw) or 0)
        assert br.main(['--task-id', TASK, '--runner-resumed', 'run']) == 0
        assert cap2 == [{'runner_resumed': True, 'total_timeout': br.RUN_TOTAL_TIMEOUT_SECONDS}]

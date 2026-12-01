# -*- coding: utf-8 -*-
"""
scripts/tests/test_child_pytest_helper.py

Shared child-pytest isolation helpers and AST mechanical guards (S1C-027 / TD-135).
Eliminates Windows 8.3 short-path / ancestor rootdir leakage and bare returncode truncation.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path
import re
import subprocess
import sys

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import gate_runner  # noqa: E402

# Shrinking no-regression allowlist for legacy direct `subprocess` / `run_bounded` `-m pytest` callers (TD-135).
_LEGACY_DIRECT_CHILD_PYTEST_FILES: frozenset[str] = frozenset({
    "test_batch_sim.py",
    "test_gate_report.py",
})

# Shrinking no-regression allowlist of legacy bare `assert *.returncode` counts per test file (TD-135).
_LEGACY_BARE_RETURNCODE_COUNTS: dict[str, int] = {
    "test_anchor.py": 5,
    "test_bounded_process.py": 7,
    "test_bundle_after_push.py": 5,
    "test_check_17_18.py": 1,
    "test_draft_precheck.py": 2,
    "test_gate_report.py": 2,
    "test_gate_runner.py": 1,
    "test_governance_preflight.py": 44,
    "test_history_guard.py": 7,
    "test_prompt_builder.py": 1,
    "test_prompt_manifest.py": 3,
    "test_s1_recover.py": 5,
    "test_secret_hardening.py": 12,
    "test_secret_scan_fail_closed.py": 1,
    "test_verification_primitives.py": 49,
}


def normalize_path(path: str | os.PathLike[str]) -> Path:
    """Resolve path to a normalized long path (expanding Windows 8.3 short names)."""
    return Path(path).resolve()


def _decode_stream(data: bytes | str | None) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data


def format_child_output(cp: subprocess.CompletedProcess) -> str:
    """Format complete decoded stdout/stderr of a CompletedProcess without truncation."""
    stdout = _decode_stream(cp.stdout)
    stderr = _decode_stream(cp.stderr)
    return f"STDOUT:\n{stdout}\nSTDERR:\n{stderr}"


def assert_child_returncode(cp: subprocess.CompletedProcess, expected: int, *, context: str = "") -> None:
    """Assert child process returncode == expected with full untruncated stdout/stderr diagnostics."""
    if cp.returncode == expected:
        return
    prefix = f"{context}: " if context else ""
    raise AssertionError(
        f"{prefix}expected returncode {expected}, got {cp.returncode}\n{format_child_output(cp)}"
    )


def _prepend_pythonpath(existing: str | None, repo_root: Path) -> str:
    root_str = str(repo_root)
    norm_fn = (lambda p: os.path.normcase(os.path.normpath(p))) if os.name == "nt" else os.path.normpath
    target_key = norm_fn(root_str)
    parts = [root_str]
    if existing:
        for item in existing.split(os.pathsep):
            if item and norm_fn(item) != target_key:
                parts.append(item)
    return os.pathsep.join(parts)


def run_child_pytest(
    tests_dir: str | os.PathLike[str],
    tmp_path: str | os.PathLike[str],
    env: dict[str, str] | None = None,
    extra: list[str] | tuple[str, ...] = (),
    *,
    timeout: int | float = 120,
    python_executable: str | None = None,
) -> subprocess.CompletedProcess:
    """Run an isolated child pytest session confined to resolved long-path --rootdir/--confcutdir."""
    tests_resolved = normalize_path(tests_dir)
    tmp_resolved = normalize_path(tmp_path)
    basetemp = tmp_resolved / "bt"

    if env is None:
        run_env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("PYTEST_ADDOPTS", "HHAI_GATE_DURATIONS_PREFIX")
        }
    else:
        run_env = dict(env)

    run_env["PYTHONUTF8"] = "1"
    run_env["PYTHONIOENCODING"] = "utf-8"
    run_env["PYTHONDONTWRITEBYTECODE"] = "1"
    run_env["PYTHONPATH"] = _prepend_pythonpath(run_env.get("PYTHONPATH"), normalize_path(REPO_ROOT))

    raw_cmd = [
        python_executable or gate_runner.PY,
        "-m",
        "pytest",
        str(tests_resolved),
        "--rootdir",
        str(tests_resolved),
        "--confcutdir",
        str(tests_resolved),
        "-p",
        "no:cacheprovider",
        "--basetemp",
        str(basetemp),
        *extra,
    ]
    args = gate_runner.resolve_command(raw_cmd)
    return subprocess.run(
        args,
        cwd=str(tmp_resolved),
        env=run_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )


def _is_subprocess_or_bounded_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    fn = node.func
    if isinstance(fn, ast.Attribute) and fn.attr in ("run", "Popen", "call", "check_call", "check_output"):
        if isinstance(fn.value, ast.Name) and fn.value.id == "subprocess":
            return True
    if isinstance(fn, ast.Name) and fn.id == "run_bounded":
        return True
    if isinstance(fn, ast.Attribute) and fn.attr == "run_bounded":
        return True
    return False


def _expr_mentions_m_pytest(node: ast.AST, tracked_vars: set[str]) -> bool:
    strs = [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    if "-m" in strs and "pytest" in strs:
        return True
    names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
    return bool(names & tracked_vars)


def _collect_tracked_pytest_cmd_vars(statements: list[ast.stmt], initial: set[str] | None = None) -> set[str]:
    tracked = set(initial) if initial else set()
    changed = True
    while changed:
        changed = False
        for stmt in statements:
            for node in ast.walk(stmt):
                targets: list[ast.AST] = []
                value: ast.AST | None = None
                if isinstance(node, ast.Assign):
                    targets = list(node.targets)
                    value = node.value
                elif isinstance(node, ast.AnnAssign) and node.value is not None:
                    targets = [node.target]
                    value = node.value
                if value is not None and _expr_mentions_m_pytest(value, tracked):
                    for tgt in targets:
                        if isinstance(tgt, ast.Name) and tgt.id not in tracked:
                            tracked.add(tgt.id)
                            changed = True
    return tracked


def find_direct_child_pytest_violations(source: str, filename: str = "<input>") -> list[tuple[int, str]]:
    """Return [(lineno, reason)] for direct subprocess/run_bounded `-m pytest` calls outside helper."""
    tree = ast.parse(source, filename=filename)
    top_stmts = [s for s in tree.body if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    module_tracked = _collect_tracked_pytest_cmd_vars(top_stmts)
    violations: list[tuple[int, str]] = []

    def scan_node(node: ast.AST, tracked: set[str]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn_tracked = _collect_tracked_pytest_cmd_vars(node.body, initial=tracked)
            for sub in node.body:
                scan_node(sub, fn_tracked)
            return
        if _is_subprocess_or_bounded_call(node):
            assert isinstance(node, ast.Call)
            arg_nodes = list(node.args) + [kw.value for kw in node.keywords if kw.arg == "args"]
            if arg_nodes and any(_expr_mentions_m_pytest(a, tracked) for a in arg_nodes):
                violations.append((node.lineno, "direct subprocess -m pytest call without run_child_pytest"))
        for child in ast.iter_child_nodes(node):
            scan_node(child, tracked)

    for stmt in tree.body:
        scan_node(stmt, module_tracked)
    return sorted(set(violations))


def find_bare_returncode_asserts(source: str, filename: str = "<input>") -> list[int]:
    """Return sorted line numbers of `assert ...returncode...` statements without a diagnostic message."""
    tree = ast.parse(source, filename=filename)
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert) and node.msg is None:
            if any(isinstance(sub, ast.Attribute) and sub.attr == "returncode" for sub in ast.walk(node.test)):
                lines.append(node.lineno)
    return sorted(set(lines))


def test_fast_unit_assert_child_returncode_decodes_complete_streams():
    cp_ok = subprocess.CompletedProcess(args=["pytest"], returncode=2, stdout=b"ok", stderr=b"")
    assert_child_returncode(cp_ok, 2, context="positive")

    long_mid = b"A" * 600
    cp_bad = subprocess.CompletedProcess(
        args=["pytest"],
        returncode=2,
        stdout=b"HEAD_MARKER\nERROR collecting test_sample.py: SyntheticCollectionErr\n" + long_mid + b"\nTAIL_MARKER\n",
        stderr=b"STDERR_SENTINEL_42\n",
    )
    try:
        assert_child_returncode(cp_bad, 1, context="unit_probe")
    except AssertionError as exc:
        msg = str(exc)
        assert "unit_probe" in msg
        assert "expected returncode 1, got 2" in msg
        assert "ERROR collecting test_sample.py: SyntheticCollectionErr" in msg
        assert ("A" * 600) in msg
        assert "TAIL_MARKER" in msg
        assert "STDERR_SENTINEL_42" in msg
    else:
        raise AssertionError("Expected AssertionError for mismatched returncode")


def test_fast_unit_ast_guards_reject_real_r2_patterns():
    bad_r2_source = """
import subprocess
def _run_sample(tmp_path, env):
    args = gate_runner.resolve_command([PY, "-m", "pytest", str(tmp_path), "-q", "-p", "no:cacheprovider"])
    cp = subprocess.run(args, cwd=REPO_ROOT, env=env, stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    return cp

def test_bad(tmp_path):
    cp = _run_sample(tmp_path, {})
    assert cp.returncode == 1
"""
    sp_hits = find_direct_child_pytest_violations(bad_r2_source, "synthetic_bad.py")
    rc_hits = find_bare_returncode_asserts(bad_r2_source, "synthetic_bad.py")
    assert len(sp_hits) == 1, f"Expected R2 direct subprocess -m pytest hit, got {sp_hits}"
    assert rc_hits == [11], f"Expected R2 bare returncode assert at line 11, got {rc_hits}"

    good_r3_source = """
def test_good(tmp_path):
    cp = run_child_pytest(tmp_path / "sample", tmp_path)
    assert_child_returncode(cp, 1, context="test_good")
    assert cp.returncode == 1, "explicit failure context"
"""
    assert find_direct_child_pytest_violations(good_r3_source, "synthetic_good.py") == []
    assert find_bare_returncode_asserts(good_r3_source, "synthetic_good.py") == []


def test_fast_unit_ast_guard_no_new_direct_subprocess_m_pytest():
    tests_dir = Path(__file__).resolve().parent
    actual: dict[str, list[tuple[int, str]]] = {}
    for py in sorted(tests_dir.glob("*.py")):
        if py.name == Path(__file__).name:
            continue
        hits = find_direct_child_pytest_violations(py.read_text(encoding="utf-8"), py.name)
        if hits:
            actual[py.name] = hits
    assert "test_gate_durations.py" not in actual
    unexpected = sorted(set(actual) - _LEGACY_DIRECT_CHILD_PYTEST_FILES)
    assert not unexpected, f"New direct subprocess `-m pytest` calls disallowed; use run_child_pytest: { {k: actual[k] for k in unexpected} }"
    stale = sorted(_LEGACY_DIRECT_CHILD_PYTEST_FILES - set(actual))
    assert not stale, f"Shrink _LEGACY_DIRECT_CHILD_PYTEST_FILES allowlist; cleaned files: {stale}"


def test_fast_unit_ast_guard_no_new_bare_returncode_asserts():
    tests_dir = Path(__file__).resolve().parent
    actual: dict[str, list[int]] = {}
    for py in sorted(tests_dir.glob("*.py")):
        if py.name == Path(__file__).name:
            continue
        lines = find_bare_returncode_asserts(py.read_text(encoding="utf-8"), py.name)
        if lines:
            actual[py.name] = lines

    zero_required = (
        "test_gate_durations.py",
        "test_aud_pipeline.py",
        "test_diff_ast_mutate.py",
        "test_s1_registry.py",
    )
    for name in zero_required:
        assert name not in actual, f"{name} must have 0 bare `assert *.returncode` statements, found lines {actual.get(name)}"

    regressions: dict[str, str] = {}
    for name, lines in sorted(actual.items()):
        allowed = _LEGACY_BARE_RETURNCODE_COUNTS.get(name, 0)
        if len(lines) > allowed:
            regressions[name] = f"actual={len(lines)} > allowed={allowed} lines={lines}"
    assert not regressions, f"Bare `assert *.returncode` regressions detected: {regressions}"

    stale = sorted(k for k in _LEGACY_BARE_RETURNCODE_COUNTS if k not in actual)
    assert not stale, f"Shrink _LEGACY_BARE_RETURNCODE_COUNTS; cleaned files: {stale}"


def test_child_pytest_helper_integration_isolates_rootdir_and_expands_short_paths(tmp_path):
    tests = tmp_path / "sample"
    tests.mkdir()
    (tests / "test_sample_iso.py").write_text(
        (
            "import os\n"
            "from pathlib import Path\n"
            "import scripts.gate_durations  # noqa: F401\n\n"
            "def test_iso_env():\n"
            "    assert os.environ.get('PYTHONDONTWRITEBYTECODE') == '1'\n"
            f"    assert Path.cwd().resolve() == Path({str(tmp_path.resolve())!r}).resolve()\n"
        ),
        encoding="utf-8",
        newline="\n",
    )
    cp = run_child_pytest(tests, tmp_path, extra=("-v",), timeout=120)
    assert_child_returncode(cp, 0, context="isolated child pytest sample")
    stdout = _decode_stream(cp.stdout)
    match = re.search(r"^rootdir:\s*(.+)$", stdout, flags=re.M)
    assert match is not None, f"rootdir line missing from stdout:\n{stdout}"
    observed_rootdir = match.group(1).strip()
    expected_rootdir = str(tests.resolve())
    assert Path(observed_rootdir).resolve() == tests.resolve(), f"{observed_rootdir!r} != {expected_rootdir!r}"
    if os.name == "nt":
        assert not any("~" in part for part in Path(observed_rootdir).parts), (
            f"8.3 short segment leaked into rootdir: {observed_rootdir!r}"
        )
        assert observed_rootdir.lower() == expected_rootdir.lower(), (
            f"Windows rootdir mismatch: {observed_rootdir!r} != {expected_rootdir!r}"
        )

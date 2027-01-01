# -*- coding: utf-8 -*-
"""
scripts/tests/test_child_pytest_helper.py

Shared child-pytest isolation helpers and AST mechanical guards (S1C-027 / TD-135).
Eliminates Windows 8.3 short-path / ancestor rootdir leakage, host TEMP / color env leakage,
single-file --confcutdir crash, and bare returncode truncation.
"""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
import ctypes
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import gate_runner  # noqa: E402

# Shrinking no-regression allowlist for legacy direct `subprocess` / `run_bounded` `-m pytest` callers (TD-135 R1: 0).
_LEGACY_DIRECT_CHILD_PYTEST_FILES: frozenset[str] = frozenset()

# Shrinking no-regression allowlist of legacy bare `assert *.returncode` counts per test file (TD-135 -> TD-161).
_LEGACY_BARE_RETURNCODE_COUNTS: dict[str, int] = {}

_COLOR_ENV_KEYS: frozenset[str] = frozenset({
    "FORCE_COLOR",
    "PY_COLORS",
    "CLICOLOR",
    "CLICOLOR_FORCE",
})
_NONE_ENV_DROP_KEYS: frozenset[str] = frozenset({
    "PYTEST_ADDOPTS",
    "HHAI_GATE_DURATIONS_PREFIX",
})


def normalize_path(path: str | os.PathLike[str]) -> Path:
    """Resolve path to a normalized long path (expanding Windows 8.3 short names)."""
    return Path(path).resolve()


def _has_short_path_segment(value: str) -> bool:
    """Return True on Windows when any path segment still contains an 8.3 '~' short component."""
    return os.name == "nt" and any("~" in part for part in Path(value).parts)


def _require_process_result(cp: Any) -> None:
    missing = [attr for attr in ("returncode", "stdout", "stderr") if not hasattr(cp, attr)]
    if missing:
        raise TypeError(f"UNSUPPORTED_PROCESS_RESULT: {type(cp).__name__} missing {missing}")


def _read_stream(data: Any, *, exited: bool) -> Any:
    if hasattr(data, "read"):
        if not exited:
            return "<stream still open while returncode is None>"
        if getattr(data, "closed", False):
            return ""
        return data.read()
    return data


def _decode_stream(data: Any) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return str(data)


def format_child_output(cp: Any) -> str:
    """Format complete decoded stdout/stderr of a CompletedProcess/BoundedResult/Popen without truncation."""
    _require_process_result(cp)
    exited = cp.returncode is not None
    stdout = _decode_stream(_read_stream(cp.stdout, exited=exited))
    stderr = _decode_stream(_read_stream(cp.stderr, exited=exited))
    return f"STDOUT:\n{stdout}\nSTDERR:\n{stderr}"


def assert_child_returncode(cp: Any, expected: int, *, context: str = "") -> None:
    """Assert child process returncode == expected with full untruncated stdout/stderr diagnostics."""
    _require_process_result(cp)
    if cp.returncode == expected:
        return
    prefix = f"{context}: " if context else ""
    raise AssertionError(
        f"{prefix}expected returncode {expected}, got {cp.returncode}\n{format_child_output(cp)}"
    )


def assert_child_returncode_nonzero(cp: Any, *, context: str = "") -> None:
    """Assert child process exited non-zero (rejecting 0 and None) with full diagnostics."""
    _require_process_result(cp)
    if cp.returncode is not None and cp.returncode != 0:
        return
    prefix = f"{context}: " if context else ""
    raise AssertionError(
        f"{prefix}expected non-zero returncode, got {cp.returncode}\n{format_child_output(cp)}"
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


def _configure_child_temp_env(run_env: dict[str, str], tmp_resolved: Path, *, explicit_env: bool) -> Path:
    """Ensure child TEMP/TMP/TMPDIR use normalized long paths, isolating to _child_tmp when missing or 8.3."""
    child_tmp = normalize_path(tmp_resolved / "_child_tmp")
    existing: dict[str, str] = {}
    for k in list(run_env.keys()):
        ku = k.upper()
        if ku in ("TEMP", "TMP", "TMPDIR"):
            existing[ku] = run_env.pop(k)

    if not explicit_env:
        child_tmp.mkdir(parents=True, exist_ok=True)
        run_env["TEMP"] = str(child_tmp)
        run_env["TMP"] = str(child_tmp)
        run_env["TMPDIR"] = str(child_tmp)
        return child_tmp

    for key in ("TEMP", "TMP"):
        val = existing.get(key, "").strip()
        if not val or _has_short_path_segment(val):
            child_tmp.mkdir(parents=True, exist_ok=True)
            run_env[key] = str(child_tmp)
        else:
            resolved_val = normalize_path(val)
            if _has_short_path_segment(str(resolved_val)):
                child_tmp.mkdir(parents=True, exist_ok=True)
                run_env[key] = str(child_tmp)
            else:
                run_env[key] = str(resolved_val)

    tmpdir_val = existing.get("TMPDIR", "").strip()
    if tmpdir_val and not _has_short_path_segment(tmpdir_val):
        resolved_tmpdir = normalize_path(tmpdir_val)
        if not _has_short_path_segment(str(resolved_tmpdir)):
            run_env["TMPDIR"] = str(resolved_tmpdir)
        else:
            run_env["TMPDIR"] = run_env["TEMP"]
    else:
        run_env["TMPDIR"] = run_env["TEMP"]
    return child_tmp


def _prepare_child_pytest(
    tests_dir: str | os.PathLike[str],
    tmp_path: str | os.PathLike[str],
    env: dict[str, str] | None = None,
    extra: list[str] | tuple[str, ...] = (),
    *,
    python_executable: str | None = None,
    keep_color_env: bool = False,
) -> tuple[list[str], Path, dict[str, str]]:
    """Build isolated child-pytest args, normalized cwd, and scrubbed environment."""
    target_resolved = normalize_path(tests_dir)
    root_dir = target_resolved.parent if target_resolved.is_file() else target_resolved
    tmp_resolved = normalize_path(tmp_path)
    basetemp = tmp_resolved / "bt"

    if env is None:
        run_env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() not in _NONE_ENV_DROP_KEYS
            and (keep_color_env or k.upper() not in _COLOR_ENV_KEYS)
        }
    else:
        run_env = {
            k: v
            for k, v in env.items()
            if keep_color_env or k.upper() not in _COLOR_ENV_KEYS
        }

    _configure_child_temp_env(run_env, tmp_resolved, explicit_env=(env is not None))
    run_env["PYTHONUTF8"] = "1"
    run_env["PYTHONIOENCODING"] = "utf-8"
    run_env["PYTHONDONTWRITEBYTECODE"] = "1"
    run_env["PYTHONPATH"] = _prepend_pythonpath(run_env.get("PYTHONPATH"), normalize_path(REPO_ROOT))

    raw_cmd = [
        python_executable or gate_runner.PY,
        "-m",
        "pytest",
        str(target_resolved),
        "--rootdir",
        str(root_dir),
        "--confcutdir",
        str(root_dir),
        "-p",
        "no:cacheprovider",
        "--basetemp",
        str(basetemp),
        *extra,
    ]
    args = gate_runner.resolve_command(raw_cmd)
    return args, tmp_resolved, run_env


def run_child_pytest(
    tests_dir: str | os.PathLike[str],
    tmp_path: str | os.PathLike[str],
    env: dict[str, str] | None = None,
    extra: list[str] | tuple[str, ...] = (),
    *,
    timeout: int | float = 120,
    python_executable: str | None = None,
    keep_color_env: bool = False,
) -> subprocess.CompletedProcess:
    """Run an isolated child pytest session confined to resolved long-path --rootdir/--confcutdir."""
    args, tmp_resolved, run_env = _prepare_child_pytest(
        tests_dir,
        tmp_path,
        env=env,
        extra=extra,
        python_executable=python_executable,
        keep_color_env=keep_color_env,
    )
    return subprocess.run(
        args,
        cwd=str(tmp_resolved),
        env=run_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )


def popen_child_pytest(
    tests_dir: str | os.PathLike[str],
    tmp_path: str | os.PathLike[str],
    env: dict[str, str] | None = None,
    extra: list[str] | tuple[str, ...] = (),
    *,
    python_executable: str | None = None,
    keep_color_env: bool = False,
    stdout: int | None = subprocess.DEVNULL,
    stderr: int | None = subprocess.DEVNULL,
) -> subprocess.Popen:
    """Start an isolated child pytest process (e.g. for kill-on-progress tests) with scrubbed env."""
    args, tmp_resolved, run_env = _prepare_child_pytest(
        tests_dir,
        tmp_path,
        env=env,
        extra=extra,
        python_executable=python_executable,
        keep_color_env=keep_color_env,
    )
    return subprocess.Popen(
        args,
        cwd=str(tmp_resolved),
        env=run_env,
        stdin=subprocess.DEVNULL,
        stdout=stdout,
        stderr=stderr,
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


def _win_short_path(path: Path) -> Path:
    if os.name != "nt":
        return path
    buf = ctypes.create_unicode_buffer(32768)
    rc = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
    if rc <= 0:
        raise OSError(f"GetShortPathNameW failed for {path}")
    return Path(buf.value)


# ---- Fast unit tests (MUST precede integration tests per TD-153 (1)) ------------------------------------------------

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


def test_fast_unit_prepare_child_pytest_single_file_uses_parent_rootdir(tmp_path):
    target_dir = tmp_path / "pkg"
    target_dir.mkdir()
    single_file = target_dir / "test_one.py"
    single_file.write_text("def test_ok():\n    assert True\n", encoding="utf-8", newline="\n")

    args, cwd, _ = _prepare_child_pytest(single_file, tmp_path)
    root_idx = args.index("--rootdir") + 1
    conf_idx = args.index("--confcutdir") + 1
    assert Path(args[root_idx]) == target_dir.resolve()
    assert Path(args[conf_idx]) == target_dir.resolve()
    assert cwd == tmp_path.resolve()


def test_fast_unit_prepare_child_pytest_env_color_and_temp_rules(tmp_path, monkeypatch):
    tests = tmp_path / "sample"
    tests.mkdir()
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k nope")
    monkeypatch.setenv("HHAI_GATE_DURATIONS_PREFIX", "bad")

    _, _, env_none = _prepare_child_pytest(tests, tmp_path, env=None)
    for k in ("FORCE_COLOR", "PYTEST_ADDOPTS", "HHAI_GATE_DURATIONS_PREFIX"):
        assert k not in env_none
    expected_child_tmp = str((tmp_path / "_child_tmp").resolve())
    assert env_none["TEMP"] == expected_child_tmp
    assert env_none["TMP"] == expected_child_tmp

    custom_long = tmp_path / "custom_long_tmp"
    custom_long.mkdir()
    explicit = {
        "force_color": "1",
        "PY_COLORS": "1",
        "CLICOLOR": "1",
        "CLICOLOR_FORCE": "1",
        "PYTEST_ADDOPTS": "-p scripts.gate_durations",
        "TEMP": str(custom_long),
        "TMP": str(custom_long),
    }
    _, _, env_exp = _prepare_child_pytest(tests, tmp_path, env=explicit)
    for dropped in ("force_color", "PY_COLORS", "CLICOLOR", "CLICOLOR_FORCE"):
        assert dropped not in env_exp
    assert env_exp["PYTEST_ADDOPTS"] == "-p scripts.gate_durations"
    assert env_exp["TEMP"] == str(custom_long.resolve())
    assert env_exp["TMP"] == str(custom_long.resolve())

    _, _, env_keep = _prepare_child_pytest(tests, tmp_path, env={"FORCE_COLOR": "1"}, keep_color_env=True)
    assert env_keep["FORCE_COLOR"] == "1"
    assert env_keep["TEMP"] == expected_child_tmp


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
    assert "test_batch_sim.py" not in actual
    assert "test_gate_report.py" not in actual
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
        "test_gate_report.py",
        "test_anchor.py",
        "test_bounded_process.py",
        "test_bundle_after_push.py",
        "test_check_17_18.py",
        "test_draft_precheck.py",
        "test_gate_runner.py",
        "test_governance_preflight.py",
        "test_history_guard.py",
        "test_prompt_builder.py",
        "test_prompt_manifest.py",
        "test_s1_recover.py",
        "test_secret_hardening.py",
        "test_secret_scan_fail_closed.py",
        "test_verification_primitives.py",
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


_REAL_CLOCK_MOD_METHODS: dict[str, frozenset[str]] = {
    "datetime": frozenset({"now", "utcnow"}),
    "date": frozenset({"today"}),
    "time": frozenset({"time", "localtime", "gmtime"}),
}


def find_real_clock_calls(source: str, filename: str = "<mem>") -> list[str]:
    """AST guard catching real-clock calls (including import aliases & module attributes)."""
    tree = ast.parse(source, filename=filename)
    mod_aliases: dict[str, str] = {}
    sym_aliases: dict[str, tuple[str, str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.asname or alias.name.split(".", 1)[0]
                if alias.name in ("datetime", "time"):
                    mod_aliases[name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module in ("datetime", "time"):
            for alias in node.names:
                name = alias.asname or alias.name
                if node.module == "datetime" and alias.name in ("datetime", "date"):
                    sym_aliases[name] = ("datetime_cls", alias.name)
                elif node.module == "time" and alias.name in _REAL_CLOCK_MOD_METHODS["time"]:
                    sym_aliases[name] = ("time_fn", alias.name)
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if isinstance(fn, ast.Name) and fn.id in sym_aliases and sym_aliases[fn.id][0] == "time_fn":
            hits.append(f"{filename}:{node.lineno}: {fn.id}()")
        elif isinstance(fn, ast.Attribute):
            attr = fn.attr
            val = fn.value
            if isinstance(val, ast.Name):
                if val.id in sym_aliases and sym_aliases[val.id][0] == "datetime_cls":
                    cls_name = sym_aliases[val.id][1]
                    if attr in _REAL_CLOCK_MOD_METHODS.get(cls_name, frozenset()):
                        hits.append(f"{filename}:{node.lineno}: {val.id}.{attr}()")
                elif val.id in mod_aliases and mod_aliases[val.id] == "time" and attr in _REAL_CLOCK_MOD_METHODS["time"]:
                    hits.append(f"{filename}:{node.lineno}: {val.id}.{attr}()")
            elif isinstance(val, ast.Attribute):
                if val.attr in _REAL_CLOCK_MOD_METHODS and attr in _REAL_CLOCK_MOD_METHODS[val.attr]:
                    hits.append(f"{filename}:{node.lineno}: {val.attr}.{attr}()")
    return hits


def test_fast_unit_ast_guard_no_real_clock_in_tests():
    # Synthetic negative controls (alias & module-attribute forms)
    assert find_real_clock_calls("from datetime import datetime as dt\nx = dt.now()\n", "neg1.py")
    assert find_real_clock_calls("import time as t\nx = t.time()\n", "neg2.py")
    assert find_real_clock_calls("x = ap.datetime.now()\n", "neg3.py")
    assert find_real_clock_calls("from datetime import date\nx = date.today()\n", "neg4.py")
    assert find_real_clock_calls("from time import time as tt\nx = tt()\n", "neg5.py")
    # Allowed deterministic / monotonic forms
    assert find_real_clock_calls("import time, datetime\nx = time.monotonic()\ny = datetime.datetime(2026, 12, 30)\nz = time.perf_counter()\n", "pos.py") == []

    tests_dir = Path(__file__).resolve().parent
    violations: list[str] = []
    for py in sorted(tests_dir.glob("test_*.py")):
        violations.extend(find_real_clock_calls(py.read_text(encoding="utf-8"), py.name))
    assert not violations, f"Real-clock calls disallowed in tests (use fixed clock / monkeypatch): {violations}"


# ---- Integration / negative control tests ---------------------------------------------------------------------------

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


def test_child_pytest_helper_single_file_target_runs_cleanly(tmp_path):
    tests = tmp_path / "pkg"
    tests.mkdir()
    target = tests / "test_single_probe.py"
    target.write_text(
        "def test_ok():\n    assert True\n",
        encoding="utf-8",
        newline="\n",
    )
    cp = run_child_pytest(target, tmp_path, extra=("-q",), timeout=120)
    assert_child_returncode(cp, 0, context="single file target")
    assert "1 passed" in _decode_stream(cp.stdout)


def test_child_pytest_helper_windows_83_short_long_mixes(tmp_path, monkeypatch):
    long_base = (tmp_path / "very_long_directory_name_alpha_beta").resolve()
    tests_dir = (long_base / "sample_tests_long_dir").resolve()
    wd_dir = (long_base / "work_dir_long_name").resolve()
    host_short_base = (long_base / "host_temp_long_dir").resolve()
    tests_dir.mkdir(parents=True)
    wd_dir.mkdir(parents=True)
    host_short_base.mkdir(parents=True)

    probe_file = tests_dir / "test_long_single_file_name.py"
    probe_file.write_text(
        (
            "import os, tempfile\n"
            "from pathlib import Path\n\n"
            "def test_probe_paths():\n"
            "    temp_v = os.environ.get('TEMP', '')\n"
            "    tmp_v = os.environ.get('TMP', '')\n"
            "    gtd = tempfile.gettempdir()\n"
            "    assert temp_v and '~' not in Path(temp_v).parts, temp_v\n"
            "    assert tmp_v and '~' not in Path(tmp_v).parts, tmp_v\n"
            "    assert '~' not in Path(gtd).parts, gtd\n"
        ),
        encoding="utf-8",
        newline="\n",
    )

    if os.name == "nt":
        tests_short = _win_short_path(tests_dir)
        wd_short = _win_short_path(wd_dir)
        file_short = _win_short_path(probe_file)
        host_short_temp = _win_short_path(host_short_base)
    else:
        tests_short = tmp_path / "alias_tests"
        wd_short = tmp_path / "alias_wd"
        file_short = tmp_path / "alias_test_file.py"
        host_short_temp = tmp_path / "alias_host_tmp"
        tests_short.symlink_to(tests_dir)
        wd_short.symlink_to(wd_dir)
        file_short.symlink_to(probe_file)
        host_short_temp.symlink_to(host_short_base)

    monkeypatch.setenv("TEMP", str(host_short_temp))
    monkeypatch.setenv("TMP", str(host_short_temp))
    monkeypatch.setenv("TMPDIR", str(host_short_temp))

    combos = [
        ("short_dir_long_wd", tests_short, wd_dir, tests_dir),
        ("long_dir_short_wd", tests_dir, wd_short, tests_dir),
        ("short_file_long_wd", file_short, wd_dir, tests_dir),
    ]
    for label, tgt, cwd_dir, expected_root in combos:
        cp = run_child_pytest(tgt, cwd_dir, env=None, extra=("-v",), timeout=120)
        assert_child_returncode(cp, 0, context=f"mix {label} env=None")
        stdout = _decode_stream(cp.stdout)
        m = re.search(r"^rootdir:\s*(.+)$", stdout, flags=re.M)
        assert m is not None, stdout
        assert Path(m.group(1).strip()).resolve() == expected_root.resolve()
        if os.name == "nt":
            assert "~" not in m.group(1)

    explicit_inherited = dict(os.environ)
    explicit_inherited["TEMP"] = str(host_short_temp)
    explicit_inherited["TMP"] = str(host_short_temp)
    cp_exp = run_child_pytest(file_short, wd_dir, env=explicit_inherited, extra=("-v",), timeout=120)
    assert_child_returncode(cp_exp, 0, context="mix explicit_inherited_83_temp")


def test_child_pytest_helper_unset_temp_isolates_child_temp(tmp_path, monkeypatch):
    tests = tmp_path / "sample"
    tests.mkdir()
    (tests / "test_temp_iso.py").write_text(
        (
            "import os, tempfile\n"
            "from pathlib import Path\n\n"
            "def test_temp_isolated():\n"
            f"    expected_child_tmp = Path({str((tmp_path / '_child_tmp').resolve())!r}).resolve()\n"
            "    assert Path(os.environ['TEMP']).resolve() == expected_child_tmp\n"
            "    assert Path(os.environ['TMP']).resolve() == expected_child_tmp\n"
            "    assert Path(tempfile.gettempdir()).resolve() == expected_child_tmp\n"
        ),
        encoding="utf-8",
        newline="\n",
    )

    clean_explicit = {
        k: v for k, v in os.environ.items() if k.upper() not in ("TEMP", "TMP", "TMPDIR", "PYTEST_ADDOPTS")
    }
    cp_exp = run_child_pytest(tests, tmp_path, env=clean_explicit, extra=("-q",), timeout=120)
    assert_child_returncode(cp_exp, 0, context="explicit env without TEMP/TMP/TMPDIR")

    monkeypatch.delenv("TEMP", raising=False)
    monkeypatch.delenv("TMP", raising=False)
    monkeypatch.delenv("TMPDIR", raising=False)
    cp_none = run_child_pytest(tests, tmp_path, env=None, extra=("-q",), timeout=120)
    assert_child_returncode(cp_none, 0, context="env=None without TEMP/TMP/TMPDIR")


def test_child_pytest_helper_strips_color_env_for_none_and_explicit_env_with_opt_out(tmp_path, monkeypatch):
    tests = tmp_path / "sample"
    tests.mkdir()
    (tests / "test_color_probe.py").write_text(
        (
            "import os\n\n"
            "def test_ok_and_env():\n"
            "    assert os.environ.get('FORCE_COLOR') is None\n"
            "    assert os.environ.get('PY_COLORS') is None\n"
        ),
        encoding="utf-8",
        newline="\n",
    )

    # 1. env=None with host FORCE_COLOR=1 and PYTEST_ADDOPTS=-k nope
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("PY_COLORS", "1")
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k nope")
    cp_none = run_child_pytest(tests, tmp_path, env=None, extra=("-v",), timeout=120)
    assert_child_returncode(cp_none, 0, context="env=None color scrub")
    assert "\x1b[" not in _decode_stream(cp_none.stdout)

    # 2. Explicit env containing FORCE_COLOR=1 / PY_COLORS=1 MUST also scrub color vars by default (B-1)
    exp_env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() not in ("PYTEST_ADDOPTS", "HHAI_GATE_DURATIONS_PREFIX")
    }
    exp_env["FORCE_COLOR"] = "1"
    exp_env["force_color"] = "0"
    exp_env["PY_COLORS"] = "1"
    cp_exp = run_child_pytest(tests, tmp_path, env=exp_env, extra=("-v",), timeout=120)
    assert_child_returncode(cp_exp, 0, context="explicit env color scrub")
    assert "\x1b[" not in _decode_stream(cp_exp.stdout)

    # 3. keep_color_env=True on explicit env preserves FORCE_COLOR=1 (B-1 opt-out proof)
    color_tests = tmp_path / "color_opt_out"
    color_tests.mkdir()
    (color_tests / "test_emit_color.py").write_text("def test_emit():\n    assert True\n", encoding="utf-8", newline="\n")
    exp_keep = {k: v for k, v in exp_env.items() if k != "force_color"}
    exp_keep["FORCE_COLOR"] = "1"
    cp_keep = run_child_pytest(color_tests, tmp_path, env=exp_keep, extra=("-v",), timeout=120, keep_color_env=True)
    assert_child_returncode(cp_keep, 0, context="explicit env keep_color_env=True")
    assert "\x1b[" in _decode_stream(cp_keep.stdout)


def test_child_pytest_helper_popen_isolates_and_terminates_cleanly(tmp_path):
    (tmp_path / "conftest.py").write_text(
        "raise RuntimeError('ancestor conftest leaked past --confcutdir')\n",
        encoding="utf-8",
        newline="\n",
    )
    tests = tmp_path / "popen_pkg"
    tests.mkdir()
    marker = tmp_path / "started.txt"
    (tests / "test_popen_sample.py").write_text(
        (
            "import os, time\n"
            "from pathlib import Path\n\n"
            "def test_wait_then_pass():\n"
            f"    assert os.environ.get('FORCE_COLOR') is None\n"
            f"    Path({str(marker)!r}).write_bytes(b'ok')\n"
            "    time.sleep(0.2)\n"
        ),
        encoding="utf-8",
        newline="\n",
    )
    env = dict(os.environ)
    env["FORCE_COLOR"] = "1"
    proc = popen_child_pytest(
        tests / "test_popen_sample.py",
        tmp_path,
        env=env,
        extra=("-v",),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        out_b, err_b = proc.communicate(timeout=120)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=30)
        raise AssertionError("popen_child_pytest timed out")
    assert proc.returncode == 0, f"popen failed rc={proc.returncode}\n{_decode_stream(out_b)}\n{_decode_stream(err_b)}"
    assert marker.is_file()
    out_s = _decode_stream(out_b)
    assert "\x1b[" not in out_s
    assert str(tests.resolve()).lower() in out_s.lower() if os.name == "nt" else str(tests.resolve()) in out_s


def test_child_pytest_helper_non_ascii_paths_run_cleanly(tmp_path):
    base = tmp_path / "測試路徑_αβ"
    tests = base / "sample"
    wd = base / "wd_non_ascii_測試"
    tests.mkdir(parents=True)
    wd.mkdir(parents=True)
    (tests / "test_non_ascii.py").write_text(
        "def test_unicode():\n    assert True\n",
        encoding="utf-8",
        newline="\n",
    )
    cp = run_child_pytest(tests, wd, extra=("-q",), timeout=120)
    assert_child_returncode(cp, 0, context="non-ascii path")
    assert "1 passed" in _decode_stream(cp.stdout)


def test_child_pytest_helper_parallel_threads_and_stress_smoke(tmp_path):
    # TD-156 #3/#4 fast smoke (10 concurrent runs = 2 rounds x 5 threads); full 100-run stress runs in D-SO audit.
    def _one_run(idx: int) -> tuple[int, str]:
        run_root = tmp_path / f"smoke_{idx}"
        tests = run_root / "sample"
        tests.mkdir(parents=True)
        single = tests / "test_s.py"
        single.write_text(
            (
                "import os, tempfile\n"
                "from pathlib import Path\n\n"
                "def test_s():\n"
                "    t = os.environ.get('TEMP', '')\n"
                "    assert t and '~' not in Path(t).parts\n"
                "    assert os.environ.get('FORCE_COLOR') is None\n"
                "    assert Path(tempfile.gettempdir()).resolve() == Path(t).resolve()\n"
            ),
            encoding="utf-8",
            newline="\n",
        )
        mode = idx % 5
        if mode == 0:
            cp = run_child_pytest(tests, run_root, env=None, extra=("-q",), timeout=120)
            return cp.returncode, _decode_stream(cp.stdout)
        if mode == 1:
            cp = run_child_pytest(single, run_root, env=None, extra=("-q",), timeout=120)
            return cp.returncode, _decode_stream(cp.stdout)
        if mode == 2:
            exp = {k: v for k, v in os.environ.items() if k.upper() not in ("TEMP", "TMP", "TMPDIR", "PYTEST_ADDOPTS")}
            exp["FORCE_COLOR"] = "1"
            cp = run_child_pytest(tests, run_root, env=exp, extra=("-q",), timeout=120)
            return cp.returncode, _decode_stream(cp.stdout)
        if mode == 3:
            tgt = _win_short_path(single) if os.name == "nt" else single
            cp = run_child_pytest(tgt, run_root, env=None, extra=("-v",), timeout=120)
            return cp.returncode, _decode_stream(cp.stdout)
        exp_popen = {k: v for k, v in os.environ.items() if k.upper() != "PYTEST_ADDOPTS"}
        exp_popen["FORCE_COLOR"] = "1"
        proc = popen_child_pytest(single, run_root, env=exp_popen, extra=("-q",), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out_b, _ = proc.communicate(timeout=120)
        return proc.returncode, _decode_stream(out_b)

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(_one_run, range(10)))
    for idx, (rc, out) in enumerate(results):
        assert rc == 0, f"smoke idx={idx} rc={rc}\n{out}"
        assert "\x1b[" not in out, f"smoke idx={idx} ANSI leaked"

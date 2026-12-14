#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TD-190/TD-191/N3/N4: Deterministic first-layer affected-test selector, literal AST guard, and bounded runner."""

from __future__ import annotations

import ast
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from typing import Any, Callable, Mapping

try:
    import bounded_process  # noqa: E402
    import gate4_groups  # noqa: E402
except ImportError:  # pragma: no cover
    from scripts import bounded_process, gate4_groups  # type: ignore[no-redef]

DEFAULT_AFFECTED_TIMEOUT_SEC = 300.0
_SCHEMA_VERSION = 1
TIMEOUT_RC = 124
LAUNCH_ERR_RC = 127
MIN_LITERAL_COUNT = 2
CAUSES_COUNT_RE = re.compile(r"\bcauses=\d+\b")

REQUIRED_REAL_REPO_GOV_PROBES = (
    "scripts/tests/test_s1_registry.py::test_real_repo_registry_passes_check_and_summary",
    "scripts/tests/test_check_consistency.py::test_check_31_real_repo_passes",
    "scripts/tests/test_draft_precheck.py::test_beta1_s1_registry_summary_printed_when_present_and_omitted_when_absent",
)

GLOBAL_AFFECTED_BYPASS_PATHS = (
    "conftest.py",
    "scripts/tests/conftest.py",
    "scripts/tests/test_child_pytest_helper.py",
    "pyproject.toml",
    "uv.lock",
    "requirements.txt",
)

DOC_TO_REAL_REPO_TESTS = {
    "docs/TASKBOARD.md": ("scripts/tests/test_check_consistency.py", "scripts/tests/test_cap_count.py"),
    "docs/AUDIT-LOG.md": ("scripts/tests/test_check_consistency.py", "scripts/tests/test_cap_count.py"),
    "docs/EXEC-LOG.md": ("scripts/tests/test_check_consistency.py", "scripts/tests/test_execution_record.py"),
    "docs/TODO-LEDGER.md": ("scripts/tests/test_check_consistency.py", "scripts/tests/test_draft_precheck.py"),
}

SCRUB_ENV_KEYS = frozenset({
    "FORCE_COLOR", "PY_COLORS", "CLICOLOR", "CLICOLOR_FORCE",
    "PYTEST_ADDOPTS", "PYTHONPATH", "HHAI_GATE_DURATIONS_PREFIX",
})
GOV_COUNT_KEYS = ("total", "confirmed_true", "by_status", "by_class", "causes", "incidents")


class AffectedSelectError(RuntimeError):
    """Fail-closed selection or probe verification error."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        super().__init__(f"{code}: {detail}")


def _sel_result(status: str, reason: str, files: list[str]) -> dict[str, Any]:
    return {"schema_version": _SCHEMA_VERSION, "status": status, "reason": reason, "selected_files": files}


def _norm_rel(path_str: str) -> str:
    return path_str.replace("\\", "/").lstrip("./")


def _parse_test_files(repo_root: Path) -> list[tuple[str, ast.Module]]:
    out: list[tuple[str, ast.Module]] = []
    for tf in sorted((repo_root / "scripts" / "tests").glob("test_*.py")):
        rel = tf.relative_to(repo_root).as_posix()
        try:
            out.append((rel, ast.parse(tf.read_text(encoding="utf-8"), filename=rel)))
        except SyntaxError as exc:
            raise AffectedSelectError("AFFECTED_SELECT_SYNTAX_ERROR", f"{rel}:{exc.lineno}") from exc
    return out


def _path_root(node: ast.AST) -> ast.AST | None:
    root: ast.AST | None = None
    while True:
        if type(getattr(node, "op", None)) is ast.Div:
            node = root = node.left  # type: ignore[attr-defined]
        elif getattr(getattr(node, "func", None), "attr", "") == "join" and getattr(node, "args", ()):
            node = root = node.args[0]  # type: ignore[attr-defined]
        else:
            return root


def _id_tokens(src: str) -> set[str]:
    return set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", src))


def _scan_gov_readers(parsed: list[tuple[str, ast.Module]], *, require_probes: bool) -> dict[str, Any]:
    all_gov: set[str] = set()
    s1_reg: set[str] = set()
    fn_nodes: dict[str, ast.FunctionDef] = {}
    root_markers = {"__file__", "parents"}
    for rel, tree in parsed:
        mod_real = {"REPO_ROOT"}
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign) and (_id_tokens(ast.unparse(stmt.value)) & (root_markers | mod_real)):
                mod_real.update(t.id for t in stmt.targets if isinstance(t, ast.Name))
        for node in [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]:
            real_vars = set(mod_real)
            tmp_vars = {"tmp_path"}
            for sub in ast.walk(node):
                if isinstance(sub, ast.Assign):
                    rhs_toks = _id_tokens(ast.unparse(sub.value))
                    names = [t.id for t in sub.targets if isinstance(t, ast.Name)]
                    if rhs_toks & tmp_vars:
                        tmp_vars.update(names)
                    elif rhs_toks & (root_markers | real_vars):
                        real_vars.update(names)
            for sub in ast.walk(node):
                base = _path_root(sub)
                if base is None:
                    continue
                base_toks = _id_tokens(ast.unparse(base))
                if (base_toks & tmp_vars) or not (base_toks & (root_markers | real_vars)):
                    continue
                strs = {c.value for c in ast.walk(sub) if type(getattr(c, "value", None)) is str}
                if "EXEC-LOG.md" not in strs and "governance" in strs and any(s.endswith(".json") for s in strs):
                    nid = f"{rel}::{node.name}"
                    all_gov.add(nid)
                    fn_nodes[nid] = node
                    if "s1-registry.json" in strs:
                        s1_reg.add(nid)
    missing = sorted(set(REQUIRED_REAL_REPO_GOV_PROBES) - s1_reg)
    if require_probes and missing:
        raise AffectedSelectError("PROBE_KNOWN_TARGET_MISSING", ",".join(missing))
    return {"all_gov": sorted(all_gov), "s1_registry": sorted(s1_reg), "_nodes": fn_nodes}


def find_real_repo_governance_readers(repo_root: str | Path, *, require_probes: bool = True) -> dict[str, list[str]]:
    """Return sorted nodeids of real-repo docs/governance/*.json test readers."""
    res = _scan_gov_readers(_parse_test_files(Path(repo_root)), require_probes=require_probes)
    return {"all_gov": res["all_gov"], "s1_registry": res["s1_registry"]}


def _is_lit_int(node: ast.AST | None) -> bool:
    v = getattr(node, "value", None)
    return type(v) is int and v >= MIN_LITERAL_COUNT


def _is_lit_count(node: ast.AST) -> bool:
    return _is_lit_int(node) or (isinstance(node, ast.Dict) and any(_is_lit_int(v) for v in node.values))


def find_real_repo_governance_literal_asserts(repo_root: str | Path) -> list[dict[str, Any]]:
    """Detect forbidden literal count assertions in real-repo governance JSON readers."""
    res = _scan_gov_readers(_parse_test_files(Path(repo_root)), require_probes=True)
    violations: list[dict[str, Any]] = []
    for nid, fnode in sorted(res["_nodes"].items()):
        rel, fn_name = nid.split("::", 1)
        for sub in ast.walk(fnode):
            if isinstance(sub, ast.Compare) and type(sub.ops[0]) in (ast.Eq, ast.NotEq):
                pairs = ((ast.unparse(sub.left), sub.comparators[0]), (ast.unparse(sub.comparators[0]), sub.left))
                if any(any(k in side_s for k in GOV_COUNT_KEYS) and _is_lit_count(other) for side_s, other in pairs):
                    violations.append({"file": rel, "func": fn_name, "line": sub.lineno, "reason": "LITERAL_COUNT_EQ"})
            elif type(getattr(sub, "value", None)) is str and CAUSES_COUNT_RE.search(sub.value):
                violations.append({"file": rel, "func": fn_name, "line": sub.lineno, "reason": "CAUSES_LITERAL"})
    return violations


def _imported_stems(tree: ast.AST) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.name.split(".")[-1] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            out.add(mod.split(".")[-1])
            if mod in ("scripts", "scripts.tests"):
                out.update(a.name for a in node.names)
    return out


def select_affected_tests(repo_root: str | Path, changed_paths: list[str]) -> dict[str, Any]:
    """Deterministic first-layer (1-hop) affected test selector with N4 test-importer support."""
    root = Path(repo_root)
    norm = sorted({_norm_rel(p) for p in changed_paths if p.strip()})
    bypass = [p for p in norm if p in GLOBAL_AFFECTED_BYPASS_PATHS]
    if bypass:
        return _sel_result("NOT_APPLICABLE_GLOBAL", bypass[0], [])

    parsed = _parse_test_files(root)
    parsed_map = dict(parsed)
    selected: set[str] = set()
    target_stems: set[str] = set()
    s_stems: set[str] = set()
    docs: list[str] = []

    for p in norm:
        if p in parsed_map:
            selected.add(p)
            target_stems.add(Path(p).stem)
        elif re.fullmatch(r"scripts/(?!tests/).+\.py", p):
            stem = Path(p).stem
            target_stems.add(stem)
            s_stems.add(stem)
        elif p.startswith("docs/"):
            docs.append(p)

    s_rx = re.compile(rf"(?:^|[^A-Za-z0-9_])(?:{'|'.join(re.escape(s) for s in sorted(s_stems))})\.py(?:[^A-Za-z0-9_]|$)") if s_stems else None
    for rel, tree in parsed:
        if target_stems & _imported_stems(tree):
            selected.add(rel)
        if s_rx and any(s_rx.search(c.value) for c in ast.walk(tree) if type(getattr(c, "value", None)) is str):
            selected.add(rel)

    gov_docs = [d for d in docs if re.fullmatch(r"docs/governance/.+\.json", d)]
    if gov_docs:
        gov_res = _scan_gov_readers(parsed, require_probes=True)
        for d in gov_docs:
            nids = gov_res["s1_registry" if d == "docs/governance/s1-registry.json" else "all_gov"]
            selected.update(nid.split("::", 1)[0] for nid in nids)
    for d in docs:
        selected.update(DOC_TO_REAL_REPO_TESTS.get(d, ()))

    if not selected:
        return _sel_result("NOT_APPLICABLE_NO_AFFECTED", "no_selected_tests", [])
    return _sel_result("APPLICABLE", "selected", sorted(selected))


def build_affected_pytest_cmd_and_env(
    py_exe: str,
    selected_files: list[str],
    *,
    temp_dir: Path,
    base_env: Mapping[str, str] | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Build deterministic child pytest cmd/env aligned with verify_all and gate4_groups."""
    flags = ["-p", "no:cacheprovider", "-q", "-x"]
    cmd = [py_exe, "-m", "pytest", *flags, *gate4_groups.output_form_args(flags), *sorted(selected_files)]
    run_env = {k: v for k, v in (os.environ if base_env is None else base_env).items() if k.upper() not in SCRUB_ENV_KEYS}
    run_env.update({"PYTHONDONTWRITEBYTECODE": "1", "TEMP": str(temp_dir), "TMP": str(temp_dir), "PYTHONPYCACHEPREFIX": str(temp_dir / "pyc")})
    return cmd, run_env


def _default_cleanup(path: Path) -> None:
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        pass


def run_affected_tests(
    repo_root: str | Path,
    changed_paths: list[str],
    *,
    timeout: float = DEFAULT_AFFECTED_TIMEOUT_SEC,
    py_exe: str | None = None,
    temp_parent: str | Path | None = None,
    log_path: str | Path | None = None,
    cleanup_fn: Callable[[Path], None] | None = None,
) -> dict[str, Any]:
    """Run first-layer selected pytest suite with process-tree timeout and single-shot temp cleanup."""
    root = Path(repo_root)
    sel = select_affected_tests(root, changed_paths)
    if sel["status"] != "APPLICABLE":
        return {"status": sel["status"], "reason_code": sel["status"], "rc": 0, "timed_out": False, "selected_files": []}

    td = Path(tempfile.mkdtemp(prefix="hhai-af-", dir=temp_parent))
    try:
        cmd, run_env = build_affected_pytest_cmd_and_env(py_exe or sys.executable, sel["selected_files"], temp_dir=td)
        res = bounded_process.run_bounded(cmd, str(root), timeout, env=run_env, merge_stderr=True)
    finally:
        (_default_cleanup if cleanup_fn is None else cleanup_fn)(td)

    if log_path is not None:
        lp = Path(log_path)
        lp.parent.mkdir(parents=True, exist_ok=True)
        lp.write_bytes(res.stdout)

    if res.timed_out:
        status, reason, rc = "FAIL", "AFFECTED_TESTS_TIMEOUT", TIMEOUT_RC
    elif res.launch_error is not None:
        status, reason, rc = "FAIL", "AFFECTED_TESTS_LAUNCH_ERROR", LAUNCH_ERR_RC
    elif res.returncode == 0:
        status, reason, rc = "PASS", "OK", 0
    else:
        status, reason, rc = "FAIL", "AFFECTED_TESTS_FAILED", res.returncode

    return {"status": status, "reason_code": reason, "rc": rc, "timed_out": res.timed_out, "selected_files": sel["selected_files"]}

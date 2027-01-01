#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TD-190/TD-191/N3/N4: Deterministic first-layer affected-test selector, literal AST guard, and bounded runner."""

from __future__ import annotations

import ast
import collections
import concurrent.futures
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Mapping
import xml.etree.ElementTree as ET

try:
    import bounded_process  # noqa: E402
    import gate4_groups  # noqa: E402
except ImportError:  # pragma: no cover
    from scripts import bounded_process, gate4_groups  # type: ignore[no-redef]

DEFAULT_TIMEOUT_FACTOR = 2.0
DEFAULT_TIMEOUT_CONSTANT_SEC = 30.0
DEFAULT_TIMEOUT_CAP_SEC = 3300.0
DEFAULT_FULL_TIMEOUT_CAP_SEC = 3300.0
DEFAULT_AFFECTED_TIMEOUT_SEC = DEFAULT_TIMEOUT_CAP_SEC
_SCHEMA_VERSION = 1
RECEIPT_SCHEMA_VERSION = 2
LAST_FAILED_SCHEMA_VERSION = 1
STAGE_NAMES = ("ast_guards", "changed_and_last_failed", "remaining_affected")
RECEIPT_FILENAME = "affected-receipt.json"
WINEMU_RECEIPT_FILENAME = "winemu-candidate-receipt.json"
GENERATED_PATHS = ("docs/fingerprints/exec-latest.json", "docs/governance/execution-record.json")
FULL_REPO_AST_GUARD_SPECS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "gate_runner_ast",
        "scripts/tests/test_gate_runner.py",
        (
            "scripts/tests/test_gate_runner.py::test_g3_f_r3_tree_signal_deadline_guard",
            "scripts/tests/test_gate_runner.py::test_g3_f_r3_tree_signal_deadline_guard_mutations",
            "scripts/tests/test_gate_runner.py::test_g7_b3a2_encoded_exit_code_guard_catches_the_real_s1_writing_and_its_variants",
            "scripts/tests/test_gate_runner.py::test_g7_b3a2_encoded_wrapper_guard_covers_keyword_only_cmd_and_string_claims",
        ),
    ),
    (
        "child_pytest_ast",
        "scripts/tests/test_child_pytest_helper.py",
        (
            "scripts/tests/test_child_pytest_helper.py::test_fast_unit_ast_guards_reject_real_r2_patterns",
            "scripts/tests/test_child_pytest_helper.py::test_fast_unit_ast_guard_no_new_direct_subprocess_m_pytest",
            "scripts/tests/test_child_pytest_helper.py::test_fast_unit_ast_guard_no_new_bare_returncode_asserts",
            "scripts/tests/test_child_pytest_helper.py::test_fast_unit_ast_guard_no_real_clock_in_tests",
        ),
    ),
    (
        "gov_literal_ast",
        "scripts/tests/test_td190_td191_affected_fast.py",
        (
            "scripts/tests/test_td190_td191_affected_fast.py::test_a3_a4_ast_literal_count_guard_and_real_repo_clean",
        ),
    ),
    (
        "ps1_pure_ascii",
        "scripts/tests/test_channel_gateway_core.py",
        (
            "scripts/tests/test_channel_gateway_core.py::test_gateway_powershell_scripts_are_pure_ascii",
        ),
    ),
)
ALL_AST_GUARD_NODEIDS: tuple[str, ...] = tuple(n for _, _, ns in FULL_REPO_AST_GUARD_SPECS for n in ns)
_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_GENERATED_SET = frozenset(GENERATED_PATHS)
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
SELECT_ERR_RC = 2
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

EXACT_NO_EFFECT_PATHS = frozenset({"docs/HANDOVER.md", "README.md"})
_CC_C27 = ("scripts/tests/test_check_27_secret_guidance.py", "scripts/tests/test_check_consistency.py")
_RULE_TESTS = (*_CC_C27, "scripts/tests/test_rule_loadability.py", "scripts/tests/test_rule_traceability.py")
_GW = ("scripts/tests/test_channel_gateway_core.py",)

DOC_TO_REAL_REPO_TESTS = {
    "docs/TASKBOARD.md": ("scripts/tests/test_check_consistency.py", "scripts/tests/test_cap_count.py"),
    "docs/AUDIT-LOG.md": ("scripts/tests/test_check_consistency.py", "scripts/tests/test_cap_count.py"),
    "docs/EXEC-LOG.md": ("scripts/tests/test_check_consistency.py", "scripts/tests/test_execution_record.py"),
    "docs/TODO-LEDGER.md": ("scripts/tests/test_check_consistency.py", "scripts/tests/test_draft_precheck.py"),
    "docs/governance/execution-record.json": ("scripts/tests/test_check_consistency.py", "scripts/tests/test_execution_record.py"),
    "docs/fingerprints/exec-latest.json": ("scripts/tests/test_check_consistency.py", "scripts/tests/test_fingerprint.py"),
    "docs/refactor-backlog.md": ("scripts/tests/test_b3b3_2_guards.py", "scripts/tests/test_check_consistency.py", "scripts/tests/test_history_guard.py", "scripts/tests/test_taskboard_records.py"),
    "docs/archive/TASKBOARD-ARCHIVE-MANIFEST.json": ("scripts/tests/test_b3b3_2_guards.py", "scripts/tests/test_check_consistency.py", "scripts/tests/test_taskboard_archive.py", "scripts/tests/test_taskboard_records.py"),
    "docs/generated/rule-traceability.md": ("scripts/tests/test_check_consistency.py", "scripts/tests/test_rule_traceability.py"),
    "docs/governance/mcp-registry.json": ("scripts/tests/test_check_27_secret_guidance.py", "scripts/tests/test_mcp_registry.py"),
    "docs/governance/secret-inventory.json": ("scripts/tests/test_check_27_secret_guidance.py", "scripts/tests/test_mcp_registry.py", "scripts/tests/test_secret_detection_matrix.py"),
    "docs/governance/secret-guidance-exceptions.json": ("scripts/tests/test_check_27_secret_guidance.py",),
    "setup-gateway.ps1": _GW,
    "setup-mcp.ps1": (*_GW, "scripts/tests/test_check_27_secret_guidance.py"),
    ".github/workflows/verify.yml": ("scripts/tests/test_b119_ci_run.py", "scripts/tests/test_check_consistency.py", "scripts/tests/test_verify_all.py"),
    ".github/workflows/windows-full.yml": ("scripts/tests/test_aud_pipeline.py", "scripts/tests/test_check_consistency.py", "scripts/tests/test_ci_windows_shard.py"),
    "scripts/gate4_timings.json": ("scripts/tests/test_affected_tests.py", "scripts/tests/test_draft_precheck.py", "scripts/tests/test_gate4_groups.py"),
    "runtime/channel-gateway/AGENTS.md": (*_GW, "scripts/tests/test_check_consistency.py", "scripts/tests/test_rule_traceability.py", "scripts/tests/test_validate_skills.py"),
    "AGENTS.md": _RULE_TESTS, "PRINCIPLES.md": _RULE_TESTS, "CLAUDE.md": _RULE_TESTS,
}
EXPLICIT_FAMILY_RULES = (
    (re.compile(r"^docs/archive/TASKBOARD-RECORDS-\d{4}\.md$"), ("scripts/tests/test_check_consistency.py", "scripts/tests/test_taskboard_archive.py", "scripts/tests/test_taskboard_records.py")),
    (re.compile(r"^docs/archive/TASKBOARD-ARCHIVE-\d{4}\.md$"), ("scripts/tests/test_check_consistency.py", "scripts/tests/test_taskboard_archive.py")),
    (re.compile(r"^docs/(?:ops|adr)/[A-Za-z0-9._-]+\.md$"), _CC_C27),
    (re.compile(r"^docs/generated/[A-Za-z0-9._-]+\.md$"), ("scripts/tests/test_check_consistency.py", "scripts/tests/test_rule_traceability.py")),
    (re.compile(r"^docs/[A-Za-z0-9._-]+\.md$"), _CC_C27),
    (re.compile(r"^runtime/channel-gateway/bin/[A-Za-z0-9._-]+\.ps1$"), _GW),
    (re.compile(r"^runtime/channel-gateway/.+\.(?:js|json)$"), _GW),
    (re.compile(r"^SOP/.+\.(?:md|json)$"), _CC_C27),
    (re.compile(r"^skills/.+\.(?:md|json|ya?ml)$"), (*_CC_C27, "scripts/tests/test_validate_skills.py")),
    (re.compile(r"^\.(?:claude|agents)/.+\.md$"), _RULE_TESTS),
)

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


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize_author_paths(paths: list[str] | tuple[str, ...] | set[str]) -> list[str]:
    return sorted({n for p in paths if isinstance(p, str) for n in (_norm_rel(p.strip()),) if n and n not in _GENERATED_SET})


def changed_paths_sha256(author_paths: list[str] | tuple[str, ...]) -> str:
    return _sha256_bytes("\n".join(normalize_author_paths(list(author_paths))).encode("utf-8"))


def _git_ro(repo_p: Path, args: list[str], env: dict[str, str], *, input_bytes: bytes | None = None) -> bytes:
    res = subprocess.run(["git", "-C", str(repo_p), *args], input=input_bytes, capture_output=True, env=env, check=False, timeout=60)
    if res.returncode != 0:
        raise AffectedSelectError("AUTHOR_TREE_GIT_FAILED", res.stderr.decode("utf-8", errors="replace").strip()[:200])
    return res.stdout


def compute_author_tree_oid(repo_root: str | Path, base_oid: str, changed_paths: list[str] | tuple[str, ...] | set[str], *, worktree_root: str | Path | None = None) -> str:
    if not isinstance(base_oid, str) or not _HEX40_RE.fullmatch(base_oid):
        raise AffectedSelectError("AUTHOR_TREE_BASE_INVALID", str(base_oid))
    repo_p, wt_p = Path(repo_root).resolve(), Path(worktree_root or repo_root).resolve()
    author_paths = normalize_author_paths(list(changed_paths))
    real_objects = Path(_git_ro(repo_p, ["rev-parse", "--path-format=absolute", "--git-common-dir"], dict(os.environ)).decode("utf-8").strip()) / "objects"
    with tempfile.TemporaryDirectory(prefix="hhai-tree-") as td:
        tmp_obj = Path(td) / "objects"
        tmp_obj.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update({"GIT_INDEX_FILE": str(Path(td) / "index"), "GIT_OBJECT_DIRECTORY": str(tmp_obj), "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(real_objects), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
        base_tree = _git_ro(repo_p, ["rev-parse", f"{base_oid}^{{tree}}"], env).decode("ascii").strip()
        _git_ro(repo_p, ["read-tree", base_tree], env)
        ls_raw = _git_ro(repo_p, ["ls-tree", "-z", base_oid, "--", *author_paths], env) if author_paths else b""
        modes = {rec.partition(b"\t")[2].decode("utf-8"): rec.partition(b"\t")[0].decode("ascii").split()[0] for rec in ls_raw.split(b"\x00") if rec and rec.partition(b"\t")[0].decode("ascii").split()[1] == "blob"}
        for rel in author_paths:
            if any(part in ("", ".", "..") for part in rel.split("/")):
                raise AffectedSelectError("AUTHOR_TREE_PATH_INVALID", rel)
            fp = wt_p / rel
            if not os.path.lexists(fp):
                _git_ro(repo_p, ["update-index", "--force-remove", "--", rel], env)
                continue
            st = os.lstat(fp)
            raw, mode = (os.readlink(fp).encode("utf-8"), "120000") if stat.S_ISLNK(st.st_mode) else (fp.read_bytes(), modes.get(rel, "100755" if (os.name != "nt" and (st.st_mode & 0o111)) else "100644"))
            blob_oid = _git_ro(repo_p, ["hash-object", "-w", "--stdin"], env, input_bytes=raw).decode("ascii").strip()
            _git_ro(repo_p, ["update-index", "--add", "--cacheinfo", f"{mode},{blob_oid},{rel}"], env)
        tree_oid = _git_ro(repo_p, ["write-tree"], env).decode("ascii").strip()
    if author_paths and tree_oid == base_tree:
        raise AffectedSelectError("AUTHOR_TREE_UNCHANGED_FROM_BASE", base_tree)
    return tree_oid


def _sel_result(status: str, reason: str, files: list[str], *, scope: str = "AFFECTED", escalation_reason: str | None = None) -> dict[str, Any]:
    return {"schema_version": _SCHEMA_VERSION, "status": status, "scope": scope, "reason": reason, "escalation_reason": escalation_reason, "selected_files": files}


def _norm_rel(path_str: str) -> str:
    s = path_str.replace("\\", "/")
    while s.startswith(("/", "./")):
        s = s[1:].lstrip("/")
    return s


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
    exec_rec: set[str] = set()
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
                    if "execution-record.json" in strs:
                        exec_rec.add(nid)
    missing = sorted(set(REQUIRED_REAL_REPO_GOV_PROBES) - s1_reg)
    if require_probes and missing:
        raise AffectedSelectError("PROBE_KNOWN_TARGET_MISSING", ",".join(missing))
    return {"all_gov": sorted(all_gov), "s1_registry": sorted(s1_reg), "execution_record": sorted(exec_rec), "_nodes": fn_nodes}


def find_real_repo_governance_readers(repo_root: str | Path, *, require_probes: bool = True) -> dict[str, list[str]]:
    """Return sorted nodeids of real-repo docs/governance/*.json test readers."""
    res = _scan_gov_readers(_parse_test_files(Path(repo_root)), require_probes=require_probes)
    return {"all_gov": res["all_gov"], "s1_registry": res["s1_registry"], "execution_record": res["execution_record"]}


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


def _parse_script_files(repo_root: Path) -> list[tuple[str, ast.Module]]:
    sd = repo_root / "scripts"
    out: list[tuple[str, ast.Module]] = []
    for sf in (sorted(p for p in sd.glob("*.py") if p.is_file()) if sd.is_dir() else ()):
        rel = sf.relative_to(repo_root).as_posix()
        try:
            out.append((rel, ast.parse(sf.read_text(encoding="utf-8"), filename=rel)))
        except SyntaxError as exc:
            raise AffectedSelectError("AFFECTED_SELECT_SYNTAX_ERROR", f"{rel}:{exc.lineno}") from exc
    return out


def select_affected_tests(repo_root: str | Path, changed_paths: list[str]) -> dict[str, Any]:
    """Deterministic Opt1 selector: multi-hop script imports -> test imports/str-refs, 1-hop N4 test importers (B1/NB6)."""
    root = Path(repo_root)
    parsed = _parse_test_files(root)
    all_tests = sorted(rel for rel, _ in parsed)
    test_set = set(all_tests)
    author_paths = normalize_author_paths(changed_paths)
    if not author_paths:
        return _sel_result("NO_EFFECT", "no_author_paths", [], scope="NO_EFFECT")
    for p in author_paths:
        if p in GLOBAL_AFFECTED_BYPASS_PATHS:
            return _sel_result("ESCALATE_FULL_SUITE", f"GLOBAL_PATH:{p}", all_tests, scope="FULL", escalation_reason=f"GLOBAL_PATH:{p}")

    selected: set[str] = set()
    script_seeds: set[str] = set()
    test_seeds: set[str] = set()
    gov_docs: list[str] = []
    unmapped: list[str] = []
    only_no_effect = True
    for p in author_paths:
        if p in EXACT_NO_EFFECT_PATHS:
            continue
        only_no_effect = False
        matched = False
        if re.fullmatch(r"scripts/tests/test_[^/]+\.py", p):
            if p in test_set:
                selected.add(p)
            test_seeds.add(Path(p).stem)
            matched = True
        elif re.fullmatch(r"scripts/tests/[^/]+\.py", p):
            test_seeds.add(Path(p).stem)
            matched = True
        elif re.fullmatch(r"scripts/(?!tests/)[^/]+\.py", p):
            script_seeds.add(Path(p).stem)
            matched = True
        if p in DOC_TO_REAL_REPO_TESTS:
            selected.update(t for t in DOC_TO_REAL_REPO_TESTS[p] if t in test_set)
            matched = True
        if re.fullmatch(r"docs/governance/.+\.json", p):
            gov_docs.append(p)
            matched = True
        for rx, targets in EXPLICIT_FAMILY_RULES:
            if rx.fullmatch(p):
                selected.update(t for t in targets if t in test_set)
                matched = True
        if not matched:
            unmapped.append(p)

    if unmapped:
        return _sel_result("ESCALATE_FULL_SUITE", f"UNMAPPED_PATH:{unmapped[0]}", all_tests, scope="FULL", escalation_reason=f"UNMAPPED_PATH:{','.join(unmapped[:5])}")
    if only_no_effect:
        return _sel_result("NO_EFFECT", "exact_no_effect_allowlist", [], scope="NO_EFFECT")

    all_s_stems = set(script_seeds)
    if script_seeds:
        p_scripts = _parse_script_files(root)
        s_names = {Path(rel).stem for rel, _ in p_scripts}
        s_rev: dict[str, set[str]] = collections.defaultdict(set)
        for rel, tree in p_scripts:
            for st in _imported_stems(tree):
                if st in s_names:
                    s_rev[st].add(Path(rel).stem)
        q = collections.deque(script_seeds)
        while q:
            cur = q.popleft()
            for nxt in s_rev.get(cur, ()):
                if nxt not in all_s_stems:
                    all_s_stems.add(nxt)
                    q.append(nxt)

    s_rx = re.compile(rf"(?:^|[^A-Za-z0-9_])(?:{'|'.join(re.escape(s) for s in sorted(all_s_stems))})\.py(?:[^A-Za-z0-9_]|$)") if all_s_stems else None
    t_targets = all_s_stems | test_seeds
    for rel, tree in parsed:
        if t_targets & _imported_stems(tree):
            selected.add(rel)
        if s_rx and any(s_rx.search(c.value) for c in ast.walk(tree) if type(getattr(c, "value", None)) is str):
            selected.add(rel)
    if gov_docs:
        gov_res = _scan_gov_readers(parsed, require_probes=True)
        for d in gov_docs:
            nids = gov_res["s1_registry" if d == "docs/governance/s1-registry.json" else "all_gov"]
            selected.update(nid.split("::", 1)[0] for nid in nids if nid.split("::", 1)[0] in test_set)
    if any(re.fullmatch(r"scripts/tests/test_[^/]+\.py", p) for p in author_paths):
        selected.update(t for t in ("scripts/tests/test_td190_td191_affected_fast.py", "scripts/tests/test_affected_tests.py") if t in test_set)
    if not selected:
        return _sel_result("ESCALATE_FULL_SUITE", "NO_TESTS_SELECTED", all_tests, scope="FULL", escalation_reason="NO_TESTS_SELECTED")
    return _sel_result("APPLICABLE", "selected", sorted(selected), scope="AFFECTED")


def build_affected_pytest_cmd_and_env(
    py_exe: str,
    selected_files: list[str],
    *,
    temp_dir: Path,
    junit_path: Path | None = None,
    base_env: Mapping[str, str] | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Build deterministic child pytest cmd/env aligned with verify_all and gate4_groups."""
    flags = ["-p", "no:cacheprovider", "-q"]
    flags.extend(["--basetemp", str(temp_dir / "bt"), "--junitxml", str(junit_path), "-o", "junit_family=xunit2"] if junit_path is not None else ["-x"])
    cmd = [py_exe, "-m", "pytest", *flags, *gate4_groups.output_form_args(flags), *sorted(selected_files)]
    run_env = {k: v for k, v in (os.environ if base_env is None else base_env).items() if k.upper() not in SCRUB_ENV_KEYS}
    run_env.update({"PYTHONDONTWRITEBYTECODE": "1", "TEMP": str(temp_dir), "TMP": str(temp_dir), "PYTHONPYCACHEPREFIX": str(temp_dir / "pyc")})
    return cmd, run_env


def estimate_affected_duration_sec(repo_root: str | Path, selected_files: list[str]) -> dict[str, Any]:
    """Estimate selected-suite runtime from gate4_timings.json (median default for uncalibrated files; fail-closed if corrupt)."""
    tp = Path(repo_root) / "scripts" / "gate4_timings.json"
    if not tp.exists():
        return {
            "timings_source": "missing",
            "estimated_sec": None,
            "uncalibrated_default_sec": None,
            "uncalibrated_count": len(selected_files),
        }
    try:
        doc = json.loads(tp.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AffectedSelectError("TIMINGS_FILE_INVALID", str(exc)) from exc
    files_map = doc.get("files") if isinstance(doc, dict) else None
    if not isinstance(files_map, dict) or not files_map:
        raise AffectedSelectError("TIMINGS_FILE_INVALID", "missing or empty 'files' mapping")
    calibrated_vals: list[float] = []
    for k, v in files_map.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) or float(v) < 0.0:
            raise AffectedSelectError("TIMINGS_FILE_INVALID", f"invalid duration for {k}")
        calibrated_vals.append(float(v))
    uncal_default = round(float(statistics.median(calibrated_vals)), 3)
    uncal_cnt = sum(1 for f in selected_files if f not in files_map)
    est_sec = round(sum(float(files_map[f]) if f in files_map else uncal_default for f in selected_files), 3)
    return {
        "timings_source": "gate4_timings.json",
        "estimated_sec": est_sec,
        "uncalibrated_default_sec": uncal_default,
        "uncalibrated_count": uncal_cnt,
    }


def _remove_readonly(func: Any, path: str, exc: BaseException) -> None:
    """Clear Windows read-only bit only on PermissionError and retry delete (S2)."""
    if not isinstance(exc, PermissionError):
        raise exc
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _default_cleanup(path: Path) -> None:
    try:
        shutil.rmtree(path, onexc=_remove_readonly)
    except FileNotFoundError:
        pass


def compute_dynamic_timeout_sec(estimated_sec: float | None, *, scope: str = "AFFECTED", factor: float = DEFAULT_TIMEOUT_FACTOR, constant_sec: float = DEFAULT_TIMEOUT_CONSTANT_SEC, cap_sec: float | None = None) -> float:
    eff_cap = cap_sec if cap_sec is not None else (DEFAULT_FULL_TIMEOUT_CAP_SEC if scope == "FULL" else DEFAULT_TIMEOUT_CAP_SEC)
    return round(float(eff_cap), 3) if estimated_sec is None else round(min(float(eff_cap), max(float(constant_sec), float(estimated_sec) * float(factor) + float(constant_sec))), 3)


def parse_and_check_junit_strict(path: Path, expected_files: list[str]) -> dict[str, Any]:
    if not path.is_file():
        raise AffectedSelectError("JUNIT_MISSING", path.name)
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        raise AffectedSelectError("JUNIT_UNREADABLE", str(exc)) from exc
    suites = list(root.iter("testsuite"))
    if not suites:
        raise AffectedSelectError("JUNIT_NO_SUITE", path.name)
    counts = {k: sum(int(s.attrib[k]) for s in suites) for k in ("tests", "failures", "errors", "skipped")}
    seen, file_counts = set(), {}
    for tc in (t for s in suites for t in s.iter("testcase")):
        key = (tc.attrib.get("classname", ""), tc.attrib.get("name", ""))
        if not key[1] or key in seen:
            raise AffectedSelectError("JUNIT_DUPLICATE_OR_INVALID_CASE", key[1])
        seen.add(key)
        matched = gate4_groups.classname_file(key[0], expected_files)
        if matched is None:
            raise AffectedSelectError("JUNIT_UNMAPPED_CASE", key[0])
        file_counts[matched] = file_counts.get(matched, 0) + 1
    if counts["tests"] != len(seen) or set(expected_files) - set(file_counts):
        raise AffectedSelectError("JUNIT_COUNT_MISMATCH", path.name)
    return {**counts, "case_keys": seen, "file_counts": file_counts}


def _load_receipt_common(receipt_path: str | Path, *, kind: str, expected_base_oid: str, expected_author_tree_oid: str, expected_author_paths: list[str], prefix: str) -> dict[str, Any]:
    rp = Path(receipt_path)
    if not rp.is_file():
        raise AffectedSelectError(f"{prefix}_MISSING", str(rp))
    try:
        doc = json.loads(rp.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AffectedSelectError(f"{prefix}_INVALID", str(exc)) from exc
    if not isinstance(doc, dict):
        raise AffectedSelectError(f"{prefix}_INVALID", type(doc).__name__)
    want_paths = normalize_author_paths(expected_author_paths)
    want = {
        "schema_version": RECEIPT_SCHEMA_VERSION, "kind": kind, "status": "PASS",
        "base_oid": expected_base_oid, "author_tree_oid": expected_author_tree_oid,
        "author_paths": want_paths, "changed_paths_sha256": changed_paths_sha256(want_paths),
    }
    for k, v in want.items():
        if doc.get(k) != v:
            raise AffectedSelectError(f"{prefix}_{k.upper()}_MISMATCH", str(doc.get(k)))
    return doc


def _write_json_receipt(path: str | Path, receipt: dict[str, Any]) -> Path:
    out_p = Path(path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_bytes((json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return out_p


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc_iso(val: Any) -> datetime | None:
    if not isinstance(val, str) or not _ISO_UTC_RE.fullmatch(val):
        return None
    try:
        return datetime.strptime(val, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def load_last_failed_tests(path: str | Path | None, *, repo_root: Path | None = None) -> tuple[list[str], str]:
    """Load persisted last-failed test files fail-closed."""
    if path is None:
        return [], "NOT_CONFIGURED"
    lp = Path(path)
    if not lp.exists():
        return [], "NOT_PRESENT"
    try:
        doc = json.loads(lp.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AffectedSelectError("LAST_FAILED_FILE_INVALID", str(exc)) from exc
    raw = doc.get("failed_files") if isinstance(doc, dict) and doc.get("schema_version") == LAST_FAILED_SCHEMA_VERSION else None
    if not isinstance(raw, list) or not all(isinstance(x, str) and re.fullmatch(r"scripts/tests/test_[^/]+\.py", x) for x in raw):
        raise AffectedSelectError("LAST_FAILED_FILE_INVALID", "schema")
    return sorted({x for x in raw if repo_root is None or (repo_root / x).is_file()}), "LOADED"


def save_last_failed_tests(path: str | Path | None, failed_files: list[str], *, task_id: str | None = None, updated_at_utc: str | None = None) -> None:
    """Atomically persist failed test files for next run's Stage 2 prioritization."""
    if path is None:
        return
    lp = Path(path)
    lp.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps({"schema_version": LAST_FAILED_SCHEMA_VERSION, "task_id": task_id, "updated_at_utc": updated_at_utc or _utc_now_iso(), "failed_files": sorted(set(failed_files))}, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix="lf-", suffix=".tmp", dir=str(lp.parent))
    with os.fdopen(fd, "wb") as fh:
        fh.write(raw)
    os.replace(tmp_name, lp)


def build_affected_receipt(*, base_oid: str, author_tree_oid: str, author_paths: list[str], result: dict[str, Any], author_patch_sha256: str | None = None) -> dict[str, Any]:
    norm = normalize_author_paths(author_paths)
    return {
        "schema_version": RECEIPT_SCHEMA_VERSION, "kind": "affected", "status": result["status"],
        "scope": result["scope"], "escalation_reason": result.get("escalation_reason"),
        "base_oid": base_oid, "author_tree_oid": author_tree_oid,
        "author_patch_sha256": author_patch_sha256,
        "author_paths": norm, "changed_paths_sha256": changed_paths_sha256(norm),
        "started_at_utc": result.get("started_at_utc", _utc_now_iso()),
        "ended_at_utc": result.get("ended_at_utc", _utc_now_iso()),
        "last_failed_load_status": result.get("last_failed_load_status", "NOT_CONFIGURED"),
        "extra_last_failed": list(result.get("extra_last_failed", [])),
        "stages": list(result.get("stages", [])),
        "selected_files": list(result.get("selected_files", [])), "executed_files": list(result.get("executed_files", [])),
        "groups": list(result.get("groups", [])), "tests_total": int(result.get("tests_total", 0)),
        "failures": int(result.get("failures", 0)), "errors": int(result.get("errors", 0)),
        "skipped": int(result.get("skipped", 0)), "elapsed_sec": float(result.get("elapsed_sec", 0.0)),
        "timeout_sec": float(result.get("timeout_sec", 0.0)),
        "workers": int(result.get("workers", 0)),
        "python_version": platform.python_version(), "platform": sys.platform,
    }


write_affected_receipt = _write_json_receipt
write_winemu_receipt = _write_json_receipt


def _is_zero_int(value: Any) -> bool:
    return type(value) is int and value == 0


def _check_ts_pair(start: Any, end: Any, label: str) -> None:
    t0, t1 = _parse_utc_iso(start), _parse_utc_iso(end)
    if t0 is None or t1 is None or t1 < t0:
        raise AffectedSelectError("AFFECTED_RECEIPT_INVALID", label)


def _verify_stages_v2(doc: dict[str, Any], *, sel_files: list[str], scope: str) -> None:
    _check_ts_pair(doc.get("started_at_utc"), doc.get("ended_at_utc"), "timestamps")
    extra_lf, stages = doc.get("extra_last_failed"), doc.get("stages")
    if doc.get("last_failed_load_status") not in ("NOT_CONFIGURED", "NOT_PRESENT", "LOADED"):
        raise AffectedSelectError("AFFECTED_RECEIPT_INVALID", "last_failed_load_status")
    if not isinstance(extra_lf, list) or len(extra_lf) != len(set(extra_lf)) or not all(isinstance(x, str) for x in extra_lf):
        raise AffectedSelectError("AFFECTED_RECEIPT_INVALID", "extra_last_failed")
    if not isinstance(stages, list) or len(stages) != 3:
        raise AffectedSelectError("AFFECTED_RECEIPT_INVALID", "stages")
    sel_set, extra_set = set(sel_files), set(extra_lf)
    if sel_set & extra_set:
        raise AffectedSelectError("AFFECTED_RECEIPT_INVALID", "extra_last_failed_overlap")
    for idx, (st, want_name) in enumerate(zip(stages, STAGE_NAMES), 1):
        if not isinstance(st, dict) or (st.get("name"), st.get("order"), st.get("status"), type(st.get("rc")) is int, st.get("rc")) != (want_name, idx, "PASS", True, 0):
            raise AffectedSelectError("AFFECTED_RECEIPT_INVALID", f"stage_{idx}")
        items = st.get("files_or_nodeids")
        if not isinstance(items, list) or not all(isinstance(x, str) for x in items):
            raise AffectedSelectError("AFFECTED_RECEIPT_INVALID", f"stage_{idx}_items")
        _check_ts_pair(st.get("started_at_utc"), st.get("ended_at_utc"), f"stage_{idx}_ts")
    s1, s2, s3 = (set(st["files_or_nodeids"]) for st in stages)
    if not set(ALL_AST_GUARD_NODEIDS).issubset(s1):
        raise AffectedSelectError("AFFECTED_RECEIPT_INVALID", "stage_1_ast_guards")
    if scope == "NO_EFFECT":
        if s2 | s3 | extra_set:
            raise AffectedSelectError("AFFECTED_RECEIPT_INVALID", "no_effect_stage_nonempty")
        return
    if not extra_set.issubset(s2) or ((s2 - extra_set) ^ s3) != sel_set:
        raise AffectedSelectError("AFFECTED_RECEIPT_INVALID", "stage2_stage3_partition")


def verify_affected_receipt(
    receipt_path: str | Path,
    *,
    expected_base_oid: str,
    expected_author_tree_oid: str,
    expected_author_paths: list[str],
    repo_root: str | Path | None = None,
) -> dict[str, Any]:
    doc = _load_receipt_common(receipt_path, kind="affected", expected_base_oid=expected_base_oid, expected_author_tree_oid=expected_author_tree_oid, expected_author_paths=expected_author_paths, prefix="AFFECTED_RECEIPT")
    scope = doc.get("scope")
    if scope not in ("AFFECTED", "FULL", "NO_EFFECT"):
        raise AffectedSelectError("AFFECTED_RECEIPT_INVALID", str(scope))
    sel_files = doc.get("selected_files")
    exec_files = doc.get("executed_files")
    if not (isinstance(sel_files, list) and all(isinstance(x, str) for x in sel_files) and len(sel_files) == len(set(sel_files))):
        raise AffectedSelectError("AFFECTED_RECEIPT_INVALID", "selected_files")
    if not (isinstance(exec_files, list) and all(isinstance(x, str) for x in exec_files) and len(exec_files) == len(set(exec_files))):
        raise AffectedSelectError("AFFECTED_RECEIPT_INVALID", "executed_files")
    if repo_root is not None:
        sel = select_affected_tests(repo_root, normalize_author_paths(expected_author_paths))
        if scope != sel["scope"]:
            raise AffectedSelectError("AFFECTED_RECEIPT_SCOPE_MISMATCH", f"{scope}!={sel['scope']}")
        if sorted(sel_files) != sorted(sel["selected_files"]):
            raise AffectedSelectError("AFFECTED_RECEIPT_SELECTED_MISMATCH", str(len(sel_files)))
    _verify_stages_v2(doc, sel_files=sel_files, scope=scope)
    groups = doc.get("groups")
    if not isinstance(groups, list) or not all(isinstance(g, dict) for g in groups):
        raise AffectedSelectError("AFFECTED_RECEIPT_INVALID", "groups")
    if scope == "NO_EFFECT":
        if sel_files or exec_files or groups or not all(_is_zero_int(doc.get(k)) for k in ("tests_total", "failures", "errors", "skipped")):
            raise AffectedSelectError("AFFECTED_RECEIPT_INVALID", "no_effect_nonempty")
        return doc
    if sorted(exec_files) != sorted(sel_files):
        raise AffectedSelectError("AFFECTED_RECEIPT_EXECUTED_MISMATCH", f"{len(exec_files)}!={len(sel_files)}")
    if any(not all(_is_zero_int(g.get(k)) for k in ("rc", "failures", "errors")) for g in groups):
        raise AffectedSelectError("AFFECTED_RECEIPT_EMPTY_OR_FAILED", "group_rc_or_count_nonzero")
    tests_total = doc.get("tests_total")
    skipped = doc.get("skipped")
    if not (
        type(tests_total) is int and tests_total > 0
        and _is_zero_int(doc.get("failures")) and _is_zero_int(doc.get("errors"))
        and type(skipped) is int and skipped >= 0
        and bool(exec_files) and bool(groups)
    ):
        raise AffectedSelectError("AFFECTED_RECEIPT_EMPTY_OR_FAILED", str(scope))
    if skipped >= tests_total:
        raise AffectedSelectError("AFFECTED_RECEIPT_ALL_SKIPPED", f"{skipped}/{tests_total}")
    if not all(type(g.get("tests")) is int and g["tests"] > 0 for g in groups):
        raise AffectedSelectError("AFFECTED_RECEIPT_GROUPS_TOTAL_MISMATCH", "group_tests_invalid")
    if sum(g["tests"] for g in groups) != doc["tests_total"]:
        raise AffectedSelectError("AFFECTED_RECEIPT_GROUPS_TOTAL_MISMATCH", "sum_mismatch")
    all_gf: list[str] = []
    for g in groups:
        gf = g.get("files")
        if not isinstance(gf, list) or not gf or not all(isinstance(x, str) for x in gf):
            raise AffectedSelectError("AFFECTED_RECEIPT_GROUPS_FILES_MISMATCH", "group_files_invalid")
        all_gf.extend(gf)
    if sorted(all_gf) != sorted(sel_files):
        raise AffectedSelectError("AFFECTED_RECEIPT_GROUPS_FILES_MISMATCH", "group_files_mismatch")
    return doc


def build_winemu_receipt(*, base_oid: str, author_tree_oid: str, author_paths: list[str], pytest_args: list[str], parsed_candidate: dict[str, Any], git_profile: str = "windows") -> dict[str, Any]:
    norm = normalize_author_paths(author_paths)
    return {
        "schema_version": RECEIPT_SCHEMA_VERSION, "kind": "winemu", "git_profile": git_profile,
        "status": "PASS", "scope": "FOCUSED", "base_oid": base_oid, "author_tree_oid": author_tree_oid,
        "author_paths": norm, "changed_paths_sha256": changed_paths_sha256(norm),
        "pytest_args": list(pytest_args), "python_version": platform.python_version(), "platform": sys.platform,
        "tests_count": int(parsed_candidate["tests"]), "failures": int(parsed_candidate["failures"]),
        "errors": int(parsed_candidate["errors"]), "junit_sha256": str(parsed_candidate["junit_sha256"]),
        "elapsed_sec": float(parsed_candidate.get("elapsed_sec", 0.0)),
    }


def verify_winemu_receipt(receipt_path: str | Path, *, expected_base_oid: str, expected_author_tree_oid: str, expected_author_paths: list[str], expected_pytest_args: list[str]) -> dict[str, Any]:
    doc = _load_receipt_common(receipt_path, kind="winemu", expected_base_oid=expected_base_oid, expected_author_tree_oid=expected_author_tree_oid, expected_author_paths=expected_author_paths, prefix="WINEMU_RECEIPT")
    want_env = {
        "git_profile": "windows", "scope": "FOCUSED", "pytest_args": list(expected_pytest_args),
        "python_version": platform.python_version(), "platform": sys.platform,
    }
    for k, v in want_env.items():
        if doc.get(k) != v:
            raise AffectedSelectError("WINEMU_RECEIPT_ENV_MISMATCH", k)
    if not (type(doc.get("tests_count")) is int and doc["tests_count"] > 0 and all(doc.get(k) == 0 for k in ("failures", "errors")) and bool(_HEX64_RE.fullmatch(str(doc.get("junit_sha256"))))):
        raise AffectedSelectError("WINEMU_RECEIPT_COUNTS_INVALID", "counts/junit")
    return doc


_EMPTY_RUN_OUT: dict[str, Any] = {
    "status": "FAIL", "scope": "UNKNOWN", "reason_code": "", "escalation_reason": None,
    "rc": 0, "timed_out": False, "selected_files": [], "executed_files": [], "groups": [],
    "stages": [], "extra_last_failed": [], "last_failed_load_status": "NOT_CONFIGURED",
    "started_at_utc": "", "ended_at_utc": "",
    "tests_total": 0, "failures": 0, "errors": 0, "skipped": 0,
    "estimated_sec": None, "timeout_sec": 0.0, "elapsed_sec": 0.0, "workers": 0,
    "uncalibrated_default_sec": None, "uncalibrated_count": 0, "cleanup_error": None,
}
_EMPTY_GMETA: dict[str, Any] = {"name": "", "files": [], "rc": None, "sec": 0.0, "tests": 0, "failures": 0, "errors": 0}


def _make_run_out(**over: Any) -> dict[str, Any]:
    return {**_EMPTY_RUN_OUT, "selected_files": [], "executed_files": [], "groups": [], **over}


def _make_stage_rec(name: str, order: int, items: list[str], started_at: str, ended_at: str, elapsed_sec: float, status: str, rc: int | None) -> dict[str, Any]:
    return {
        "name": name, "order": order, "files_or_nodeids": list(items),
        "started_at_utc": started_at, "ended_at_utc": ended_at,
        "elapsed_sec": round(float(elapsed_sec), 3), "status": status, "rc": rc,
    }


def _run_stage1_ast_guards(root: Path, *, py_exe: str, temp_dir: Path, timeout_sec: float) -> tuple[dict[str, Any], bytes]:
    s_iso, s_t0 = _utc_now_iso(), time.monotonic()
    nodeids = [n for _, rf, ns in FULL_REPO_AST_GUARD_SPECS if (root / rf).is_file() for n in ns]
    if not nodeids:
        return _make_stage_rec("ast_guards", 1, [], s_iso, _utc_now_iso(), 0.0, "PASS", 0), b""
    gd = temp_dir / "s1"
    gd.mkdir(parents=True, exist_ok=True)
    flags = ["-p", "no:cacheprovider", "-q", "--basetemp", str(gd / "bt")]
    env = {**{k: v for k, v in os.environ.items() if k.upper() not in SCRUB_ENV_KEYS}, "PYTHONDONTWRITEBYTECODE": "1", "TEMP": str(gd), "TMP": str(gd), "PYTHONPYCACHEPREFIX": str(gd / "pyc")}
    r = bounded_process.run_bounded([py_exe, "-m", "pytest", *flags, *gate4_groups.output_form_args(flags), *nodeids], str(root), max(1.0, timeout_sec), env=env, merge_stderr=True)
    rc = TIMEOUT_RC if r.timed_out else (LAUNCH_ERR_RC if r.launch_error is not None else int(r.returncode))
    return _make_stage_rec("ast_guards", 1, nodeids, s_iso, _utc_now_iso(), time.monotonic() - s_t0, "PASS" if rc == 0 else "FAIL", rc), f"\n=== STAGE 1 rc={rc} ===\n".encode("utf-8") + (r.stdout or b"")


def _run_job_batch(
    root: Path,
    jobs: list[tuple[str, list[str]]],
    *,
    py_exe: str,
    td: Path,
    tag: str,
    eff_timeout: float,
    t_start: float,
    workers: int,
    par_from: int = 0,
) -> dict[str, Any]:
    g_res: dict[str, tuple[Any, Path, float]] = {}
    def _one(name: str, files: list[str]) -> tuple[str, Any, Path, float]:
        gd = td / f"{tag}_{name}"
        gd.mkdir(parents=True, exist_ok=True)
        jp = gd / f"{name}.xml"
        cmd, env = build_affected_pytest_cmd_and_env(py_exe, files, temp_dir=gd, junit_path=jp)
        gt0 = time.monotonic()
        return name, bounded_process.run_bounded(cmd, str(root), max(1.0, eff_timeout - (gt0 - t_start)), env=env, merge_stderr=True), jp, round(time.monotonic() - gt0, 3)

    for name, files in jobs[:par_from]:
        k, r, jp, sec = _one(name, files)
        g_res[k] = (r, jp, sec)
    par = jobs[par_from:]
    if par and all(not r.timed_out and r.launch_error is None and r.returncode == 0 for r, _, _ in g_res.values()):
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(len(par), workers))) as pool:
            for fut in concurrent.futures.as_completed([pool.submit(_one, n, f) for n, f in par]):
                k, r, jp, sec = fut.result()
                g_res[k] = (r, jp, sec)
    status, reason, rc, timed_out = "PASS", "OK", 0, False
    totals = dict.fromkeys(("tests", "failures", "errors", "skipped"), 0)
    keys, exec_f, meta, failed, logs = set(), set(), [], set(), []
    for name, files in jobs:
        gm = {**_EMPTY_GMETA, "name": name, "files": files}
        if name not in g_res:
            meta.append({**gm, "skip_reason": "AFFECTED_GROUP_SKIPPED_AFTER_FAILURE"})
            continue
        r, jp, sec = g_res[name]
        gm["sec"], gm["rc"] = sec, r.returncode
        logs.append(f"\n=== GROUP {tag}:{name} rc={r.returncode} sec={sec} ===\n".encode("utf-8") + (r.stdout or b""))
        err: tuple[str, int] | None = None
        if r.timed_out or r.launch_error is not None:
            timed_out = timed_out or r.timed_out
            gm["rc"] = TIMEOUT_RC if r.timed_out else LAUNCH_ERR_RC
            err = ("AFFECTED_TESTS_TIMEOUT" if r.timed_out else "AFFECTED_TESTS_LAUNCH_ERROR", gm["rc"])
        else:
            try:
                parsed = parse_and_check_junit_strict(jp, files)
            except AffectedSelectError as exc:
                err = (exc.code, r.returncode or 1)
            else:
                if keys & parsed["case_keys"]:
                    err = ("JUNIT_DUPLICATE_ACROSS_GROUPS", 1)
                elif r.returncode != 0 or parsed["failures"] or parsed["errors"]:
                    err = ("AFFECTED_TESTS_FAILED", r.returncode or 1)
                keys.update(parsed["case_keys"])
                exec_f.update(parsed["file_counts"])
                for k in totals:
                    totals[k] += parsed[k]
                gm.update({k: parsed[k] for k in ("tests", "failures", "errors")})
        if err:
            failed.update(files)
            if status == "PASS":
                status, reason, rc = "FAIL", err[0], err[1]
        meta.append(gm)
    return {"status": status, "reason": reason, "rc": rc, "timed_out": timed_out, "totals": totals, "keys": keys, "exec_f": exec_f, "meta": meta, "failed": failed, "logs": logs}


def run_affected_tests(
    repo_root: str | Path,
    changed_paths: list[str],
    *,
    timeout: float | None = None,
    timeout_factor: float = DEFAULT_TIMEOUT_FACTOR,
    timeout_constant_sec: float = DEFAULT_TIMEOUT_CONSTANT_SEC,
    timeout_cap_sec: float | None = None,
    py_exe: str | None = None,
    temp_parent: str | Path | None = None,
    log_path: str | Path | None = None,
    cleanup_fn: Callable[[Path], None] | None = None,
    cpu_count: int | None = None,
    base_oid: str | None = None,
    author_tree_oid: str | None = None,
    receipt_path: str | Path | None = None,
    author_patch_sha256: str | None = None,
    last_failed_path: str | Path | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    if timeout is not None and (isinstance(timeout, bool) or not math.isfinite(float(timeout)) or float(timeout) <= 0.0):
        raise ValueError(f"timeout must be finite > 0, got {timeout}")
    started_iso, t_start, root, norm_paths = _utc_now_iso(), time.monotonic(), Path(repo_root), normalize_author_paths(changed_paths)
    try:
        sel = select_affected_tests(root, norm_paths)
        last_failed, lf_status = load_last_failed_tests(last_failed_path, repo_root=root)
        scope, sel_files = sel["scope"], list(sel["selected_files"])
        est = {"estimated_sec": 0.0, "uncalibrated_default_sec": 0.0, "uncalibrated_count": 0} if scope == "NO_EFFECT" else estimate_affected_duration_sec(root, sel_files)
        timings_map = {} if scope == "NO_EFFECT" else gate4_groups.load_timings(str(root / "scripts" / "gate4_timings.json"))[0]
    except AffectedSelectError as exc:
        return _make_run_out(reason_code=exc.code, rc=SELECT_ERR_RC, started_at_utc=started_iso, ended_at_utc=_utc_now_iso(), elapsed_sec=round(time.monotonic() - t_start, 3))

    eff_timeout = float(timeout) if timeout is not None else compute_dynamic_timeout_sec(est["estimated_sec"], scope=scope, factor=timeout_factor, constant_sec=timeout_constant_sec, cap_sec=timeout_cap_sec)
    eff_workers = 0 if scope == "NO_EFFECT" else max(1, gate4_groups.group_count(os.cpu_count() if cpu_count is None else cpu_count))
    sel_set, py_bin = set(sel_files), py_exe or sys.executable
    extra_lf: list[str] = []
    s2_sel: list[str] = []
    s2_all: list[str] = []
    s3_files: list[str] = []
    if scope != "NO_EFFECT":
        extra_lf = sorted(p for p in last_failed if p not in sel_set)
        s2_sel = sorted((set(norm_paths) | set(last_failed)) & sel_set)
        s2_all = sorted(set(s2_sel) | set(extra_lf))
        s3_files = sorted(sel_set - set(s2_sel))

    td, cleanup_error, primary_exc = Path(tempfile.mkdtemp(prefix="hhai-af-", dir=temp_parent)), None, None
    status, reason, rc, timed_out = "PASS", ("NO_EFFECT" if scope == "NO_EFFECT" else "OK"), 0, False
    totals = dict.fromkeys(("tests", "failures", "errors", "skipped"), 0)
    exec_f, all_gm, keys, failed, logs, stages = set(), [], set(), set(), [], []
    try:
        s1, s1_log = _run_stage1_ast_guards(root, py_exe=py_bin, temp_dir=td, timeout_sec=eff_timeout)
        stages.append(s1)
        logs.append(s1_log)
        if s1["status"] != "PASS":
            status, reason, rc = "FAIL", "AST_GUARDS_FAILED", s1["rc"]
        elif scope != "NO_EFFECT":
            p1, grp, _ = gate4_groups.plan_groups(s3_files, timings_map, eff_workers, sequential=gate4_groups.SEQUENTIAL_FILES)
            def _s2_jobs(tag: str, fls: list[str]) -> list[tuple[str, list[str]]]:
                seq_f = [f for f in fls if f in gate4_groups.SEQUENTIAL_FILES]
                par_f = [f for f in fls if f not in gate4_groups.SEQUENTIAL_FILES]
                return [(f"{tag}seq{i}", [f]) for i, f in enumerate(seq_f, 1)] + ([(f"{tag}par", par_f)] if par_f else [])
            s2_sel_jobs = _s2_jobs("sel_", s2_sel)
            s2_ext_jobs = _s2_jobs("ext_", extra_lf)
            s2_sel_pfrom = sum(1 for f in s2_sel if f in gate4_groups.SEQUENTIAL_FILES)
            s2_ext_pfrom = sum(1 for f in extra_lf if f in gate4_groups.SEQUENTIAL_FILES)
            si2, st2 = _utc_now_iso(), time.monotonic()
            s2_st, s2_rc = "PASS", 0
            for sub_jobs, sub_pfrom, in_sel in ((s2_sel_jobs, s2_sel_pfrom, True), (s2_ext_jobs, s2_ext_pfrom, False)):
                if not sub_jobs or status != "PASS":
                    continue
                br = _run_job_batch(root, sub_jobs, py_exe=py_bin, td=td, tag="s2", eff_timeout=eff_timeout, t_start=t_start, workers=1, par_from=sub_pfrom)
                logs.extend(br["logs"])
                timed_out = br["timed_out"]
                if keys & br["keys"]:
                    br.update(status="FAIL", reason="JUNIT_DUPLICATE_ACROSS_GROUPS", rc=1)
                keys.update(br["keys"])
                failed.update(br["failed"])
                if in_sel:
                    exec_f.update(br["exec_f"])
                    all_gm.extend({**gm, "name": f"s2_{gm['name']}"} for gm in br["meta"])
                    for k in ("tests", "failures", "errors", "skipped"):
                        totals[k] += br["totals"][k]
                if br["status"] != "PASS":
                    status, reason, rc, s2_st, s2_rc = "FAIL", br["reason"], br["rc"], br["status"], br["rc"]
            stages.append(_make_stage_rec("changed_and_last_failed", 2, s2_all, si2, _utc_now_iso(), time.monotonic() - st2, s2_st, s2_rc))
            if status == "PASS":
                si3, st3 = _utc_now_iso(), time.monotonic()
                s3_jobs = ([("seq", p1)] if p1 else []) + [(f"g{i}", g) for i, g in enumerate(grp, 1) if g]
                if s3_jobs:
                    br = _run_job_batch(root, s3_jobs, py_exe=py_bin, td=td, tag="s3", eff_timeout=eff_timeout, t_start=t_start, workers=eff_workers, par_from=int(bool(p1)))
                    logs.extend(br["logs"])
                    timed_out = br["timed_out"]
                    if keys & br["keys"]:
                        br.update(status="FAIL", reason="JUNIT_DUPLICATE_ACROSS_GROUPS", rc=1)
                    exec_f.update(br["exec_f"])
                    all_gm.extend(br["meta"])
                    for k in ("tests", "failures", "errors", "skipped"):
                        totals[k] += br["totals"][k]
                    failed.update(br["failed"])
                    if br["status"] != "PASS":
                        status, reason, rc = "FAIL", br["reason"], br["rc"]
                    stages.append(_make_stage_rec("remaining_affected", 3, s3_files, si3, _utc_now_iso(), time.monotonic() - st3, br["status"], br["rc"]))
        t_pad = _utc_now_iso()
        pad_st, pad_rc = ("PASS", 0) if status == "PASS" else ("NOT_RUN", None)
        stages.extend(_make_stage_rec(n, i, it, t_pad, t_pad, 0.0, pad_st, pad_rc) for i, n, it in ((2, "changed_and_last_failed", s2_all), (3, "remaining_affected", s3_files)) if len(stages) < i)
        if scope != "NO_EFFECT" and status == "PASS" and (sorted(exec_f) != sorted(sel_files) or totals["skipped"] >= totals["tests"]):
            status, reason, rc = "FAIL", ("AFFECTED_TESTS_ALL_SKIPPED" if totals["skipped"] >= totals["tests"] and totals["tests"] > 0 else "JUNIT_COVERAGE_INCOMPLETE"), 1
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        try:
            (_default_cleanup if cleanup_fn is None else cleanup_fn)(td)
        except Exception as exc:  # noqa: BLE001
            cleanup_error = f"{type(exc).__name__}: {exc}"
            if primary_exc is not None:
                primary_exc.add_note(f"cleanup_error: {cleanup_error}")
    if log_path is not None:
        lp = Path(log_path)
        lp.parent.mkdir(parents=True, exist_ok=True)
        lp.write_bytes(b"".join(logs))
    ended_iso = _utc_now_iso()
    if status == "PASS" or failed:
        save_last_failed_tests(last_failed_path, sorted(failed), task_id=task_id, updated_at_utc=ended_iso)
    out = _make_run_out(
        status=status, scope=scope, reason_code=reason, escalation_reason=sel.get("escalation_reason"),
        rc=rc, timed_out=timed_out, selected_files=sel_files, executed_files=sorted(exec_f),
        groups=all_gm, stages=stages, extra_last_failed=extra_lf, last_failed_load_status=lf_status,
        started_at_utc=started_iso, ended_at_utc=ended_iso,
        tests_total=totals["tests"], **{k: totals[k] for k in ("failures", "errors", "skipped")},
        estimated_sec=est["estimated_sec"], timeout_sec=eff_timeout, elapsed_sec=round(time.monotonic() - t_start, 3),
        workers=eff_workers, uncalibrated_default_sec=est["uncalibrated_default_sec"], uncalibrated_count=est["uncalibrated_count"],
        cleanup_error=cleanup_error,
    )
    if status == "PASS" and receipt_path is not None and base_oid and author_tree_oid:
        write_affected_receipt(receipt_path, build_affected_receipt(base_oid=base_oid, author_tree_oid=author_tree_oid, author_paths=norm_paths, result=out, author_patch_sha256=author_patch_sha256))
    return out

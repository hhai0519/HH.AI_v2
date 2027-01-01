#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/diff_ast_mutate.py

Deterministic diff-line AST mutation testing tool (TD-134, TD-136a, TD-137, TD-144a).
Pure Python 3.14 standard library + sibling bounded_process.run_bounded.

Exit codes:
  0  PASS (or PASS_NO_MUTANTS, or --list dry-run succeeded)
  1  FAIL (one or more SURVIVED mutants remain after --accept exemptions)
  2  ERROR / FAIL-CLOSED (baseline failed, cap exceeded, stale/invalid accept file,
     test-map error, timeout, syntax-invalid mutant, restore mismatch, git/patch/args error,
     survived source invalid)
"""

from __future__ import annotations

import argparse
import ast
import copy
import fnmatch
import hashlib
import importlib.metadata
import json
import locale
import math
import os
import platform
import queue
import re
import shlex
import shutil
import socket
import stat
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import bounded_process  # noqa: E402

TOOL_NAME = "diff_ast_mutate.py"
TOOL_VERSION = "1.4.0"
SCHEMA_VERSION = 1

DEFAULT_MAX_MUTANTS = 120
DEFAULT_PER_MUTANT_TIMEOUT = 300.0
DEFAULT_TOTAL_TIMEOUT = 900.0
DEFAULT_BASELINE_TIMEOUT = 120.0
DEFAULT_MUTANT_MEMORY_LIMIT_MB = 1024
DEFAULT_TIMEOUT_MODE = "dynamic"
VALID_TIMEOUT_MODES: frozenset[str] = frozenset({"dynamic", "fixed"})
DEFAULT_TIMEOUT_FACTOR = 1.5
DEFAULT_TIMEOUT_CONSTANT = 15.0
CONFIRM_MULTIPLIER = 2.0
ENV_SLOW_RATIO_THRESHOLD = 2.5
MAX_WORKERS_HARD_CAP = 8
_DEFAULT_MONOTONIC: Callable[[], float] = time.monotonic


def _validate_finite_float(name: str, value: float, *, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ToolError("INVALID_ARGS", f"{name} must be a finite number")
    fval = float(value)
    if not math.isfinite(fval):
        raise ToolError("INVALID_ARGS", f"{name} must be finite")
    if allow_zero:
        if fval < 0.0:
            raise ToolError("INVALID_ARGS", f"{name} must be >= 0")
    elif fval <= 0.0:
        raise ToolError("INVALID_ARGS", f"{name} must be > 0")
    return fval


def resolve_memory_limit_mb(raw: int = DEFAULT_MUTANT_MEMORY_LIMIT_MB) -> int:
    """Validate --mutant-memory-limit-mb (int >= 0; 0 disables) fail-closed."""
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ToolError("INVALID_ARGS", "--mutant-memory-limit-mb must be an integer >= 0")
    return raw


def resolve_timeout_policy(
    mode: str = DEFAULT_TIMEOUT_MODE,
    factor: float = DEFAULT_TIMEOUT_FACTOR,
    constant: float = DEFAULT_TIMEOUT_CONSTANT,
    cap_sec: float = DEFAULT_PER_MUTANT_TIMEOUT,
) -> dict[str, Any]:
    """Validate and normalize timeout policy parameters fail-closed (TD-206)."""
    if not isinstance(mode, str):
        raise ToolError("INVALID_ARGS", "--timeout-mode must be 'dynamic' or 'fixed'")
    norm_mode = mode.strip().lower()
    if norm_mode not in VALID_TIMEOUT_MODES:
        raise ToolError("INVALID_ARGS", f"invalid --timeout-mode: {mode!r}")
    return {
        "mode": norm_mode,
        "factor": _validate_finite_float("--timeout-factor", factor, allow_zero=False),
        "constant": _validate_finite_float("--timeout-constant", constant, allow_zero=True),
        "cap_sec": _validate_finite_float("--per-mutant-timeout", cap_sec, allow_zero=False),
    }


def compute_dynamic_mutant_timeout(
    baseline_net_sec: float,
    *,
    mode: str = DEFAULT_TIMEOUT_MODE,
    factor: float = DEFAULT_TIMEOUT_FACTOR,
    constant: float = DEFAULT_TIMEOUT_CONSTANT,
    cap_sec: float = DEFAULT_PER_MUTANT_TIMEOUT,
) -> float:
    """Compute round-1 per-mutant timeout (Stryker formula with hard cap; TD-206)."""
    pol = resolve_timeout_policy(mode=mode, factor=factor, constant=constant, cap_sec=cap_sec)
    net = _validate_finite_float("baseline_net_sec", baseline_net_sec, allow_zero=True)
    if pol["mode"] == "fixed":
        return float(pol["cap_sec"])
    return float(min(pol["cap_sec"], pol["factor"] * net + pol["constant"]))


def compute_confirm_timeout(
    m_timeout: float,
    fresh_baseline_sec: float,
    *,
    mode: str = DEFAULT_TIMEOUT_MODE,
    factor: float = DEFAULT_TIMEOUT_FACTOR,
    constant: float = DEFAULT_TIMEOUT_CONSTANT,
    cap_sec: float = DEFAULT_PER_MUTANT_TIMEOUT,
) -> float:
    """Compute timeout-confirmation rerun budget (M-261220-1650-SO-1 N1)."""
    pol = resolve_timeout_policy(mode=mode, factor=factor, constant=constant, cap_sec=cap_sec)
    mt = _validate_finite_float("m_timeout", m_timeout, allow_zero=False)
    fresh = _validate_finite_float("fresh_baseline_sec", fresh_baseline_sec, allow_zero=True)
    if pol["mode"] == "fixed":
        return float(pol["cap_sec"])
    fresh_dyn = pol["factor"] * fresh + pol["constant"]
    return float(min(pol["cap_sec"], CONFIRM_MULTIPLIER * max(mt, fresh_dyn)))

HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
LOCKFILE_NAMES: tuple[str, ...] = ("uv.lock", "requirements.txt", "pyproject.toml")


def _matches_qualname(qualname: str, patterns: list[str]) -> bool:
    """Return True if qualname matches any case-sensitive fnmatchcase glob pattern."""
    return any(fnmatch.fnmatchcase(qualname, pat) for pat in patterns)


HUNK_RE = re.compile(r"^@@\s+-\d+(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@")
DIFF_PLUS_RE = re.compile(r"^\+\+\+\s+(?:b/)?(.+)$")

NOISE_CALL_NAMES = frozenset({"print", "warn"})
NOISE_CALL_ATTRS = frozenset({
    "logging.debug", "logging.info", "logging.warning", "logging.warn",
    "logging.error", "logging.critical", "logging.exception",
    "logger.debug", "logger.info", "logger.warning", "logger.warn",
    "logger.error", "logger.critical", "logger.exception",
    "log.debug", "log.info", "log.warning", "log.warn",
    "log.error", "log.critical", "log.exception",
    "warnings.warn", "pprint.pprint", "pprint.pformat",
    "sys.stdout.write", "sys.stderr.write",
})

CMP_EQ_RE = re.compile(r"(!=|==)")
CMP_BND_RE = re.compile(r"(<=|>=|<|>)")
CMP_IN_RE = re.compile(r"\b(not\s+in|in)\b")
CMP_IS_RE = re.compile(r"\b(is\s+not|is)\b")
BOOL_OP_RE = re.compile(r"\b(and|or)\b")
ARITH_BIN_RE = re.compile(r"(\+|-)")
ARITH_AUG_RE = re.compile(r"(\+=|-=)")


class ToolError(Exception):
    """Fail-closed operational error mapped to exit code 2."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class MutantCandidate:
    id: str
    display_id: str
    file: str
    qualname: str
    lineno: int
    end_lineno: int
    col_offset: int
    op: str
    original: str
    mutated: str
    start_byte: int
    end_byte: int
    replacement_bytes: bytes
    risk_flags: tuple[str, ...] = ()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _tool_sha256() -> str:
    try:
        return _sha256_bytes(Path(__file__).read_bytes().replace(b"\r\n", b"\n"))
    except OSError:
        return ""


def _force_rmtree(path: Path) -> None:
    if not path.exists():
        return

    def _on_err(func: Any, p: str, _exc: Any) -> None:
        try:
            os.chmod(p, stat.S_IWRITE)
        except OSError:
            pass
        func(p)

    shutil.rmtree(path, onexc=_on_err)


def _clean_git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _run_git(repo: Path, args: list[str], *, env: dict[str, str] | None = None, timeout: float = 120.0) -> bytes:
    git_env = env if env is not None else _clean_git_env()
    res = bounded_process.run_bounded(
        ["git", "--no-optional-locks", "--no-replace-objects", "-C", str(repo), *args],
        str(repo),
        timeout,
        env=git_env,
        merge_stderr=False,
    )
    if res.launch_error is not None:
        raise ToolError("GIT_ERROR", f"git launch failed: {res.launch_error}")
    if res.timed_out:
        raise ToolError("GIT_ERROR", f"git timed out: {' '.join(args)}")
    if res.returncode != 0:
        err_txt = res.stderr.decode("utf-8", errors="replace").strip()
        raise ToolError("GIT_ERROR", f"git {' '.join(args)} failed (rc={res.returncode}): {err_txt}")
    return res.stdout


def _posix_rel(path_str: str) -> str:
    norm = path_str.replace("\\", "/").lstrip("./")
    while "//" in norm:
        norm = norm.replace("//", "/")
    return norm


def resolve_workers(raw: str | int | None) -> int:
    """Parse and bound --workers (<int|auto>); fail-closed INVALID_ARGS outside 1..8."""
    if raw is None:
        return 1
    if isinstance(raw, bool):
        raise ToolError("INVALID_ARGS", "--workers cannot be bool")
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        txt = raw.strip()
        if txt.lower() == "auto":
            cpus = os.cpu_count()
            val = 1 if cpus is None else min(4, max(1, cpus // 2))
        else:
            try:
                val = int(txt)
            except ValueError:
                raise ToolError("INVALID_ARGS", f"invalid --workers value: {raw!r}") from None
    else:
        raise ToolError("INVALID_ARGS", f"invalid --workers type: {type(raw).__name__}")
    if val < 1 or val > MAX_WORKERS_HARD_CAP:
        raise ToolError("INVALID_ARGS", f"--workers must be in 1..{MAX_WORKERS_HARD_CAP}, got {val}")
    return val


def discover_changed_qualnames(mutants: list[MutantCandidate]) -> tuple[list[str], dict[str, int]]:
    """Return sorted unique qualnames and occurrence counts across full un-filtered mutant catalog."""
    counts: dict[str, int] = {}
    for m in mutants:
        counts[m.qualname] = counts.get(m.qualname, 0) + 1
    ordered = sorted(counts)
    return ordered, {q: counts[q] for q in ordered}


def validate_cache_dir(cache_dir: Path, repo: Path) -> Path:
    """Validate --cache-dir is a directory (or creatable) strictly outside repo (M3)."""
    c = cache_dir.resolve()
    r = repo.resolve()
    if c.is_relative_to(r):
        raise ToolError("INVALID_ARGS", f"--cache-dir must be strictly outside --repo: {c}")
    if c.exists() and not c.is_dir():
        raise ToolError("INVALID_ARGS", f"--cache-dir exists and is not a directory: {c}")
    return c


def _is_default_excluded_test(rel: str) -> bool:
    parts = rel.split("/")
    name = parts[-1]
    return "tests" in parts or name.startswith("test_") or name.endswith("_test.py")


def _filter_rel_paths(
    candidates: dict[str, set[int] | None],
    *,
    include_globs: list[str],
    exclude_globs: list[str],
    explicit_files: bool,
) -> dict[str, set[int] | None]:
    out: dict[str, set[int] | None] = {}
    for raw_rel, lines in sorted(candidates.items()):
        rel = _posix_rel(raw_rel)
        if not rel.endswith(".py"):
            continue
        if include_globs:
            if not any(fnmatch.fnmatch(rel, g) for g in include_globs):
                continue
        elif not explicit_files and _is_default_excluded_test(rel):
            continue
        if exclude_globs and any(fnmatch.fnmatch(rel, g) for g in exclude_globs):
            continue
        out[rel] = lines
    return out


def _flush_diff_run(target_set: set[int], cur_new: int, del_run: int, add_run: int) -> None:
    """Emit anchor lines adjacent to pure deletions so B-M4 single/multi-line deletions never yield 0 mutants."""
    if del_run > 0 and add_run == 0:
        if cur_new > 1:
            target_set.add(cur_new - 1)
        if cur_new >= 1:
            target_set.add(cur_new)


def _clamp_file_lines(lines: set[int] | None, content: bytes) -> set[int] | None:
    """Clamp 1-based line numbers to [1, max(1, line_count)] for actual post-patch file bytes."""
    if lines is None:
        return None
    nlines = max(1, len(content.splitlines()))
    return {ln for ln in lines if 1 <= ln <= nlines}


def parse_unified_diff(diff_text: str) -> dict[str, set[int]]:
    """Parse unified diff (`-U0` or `-U3`+) into {posix_rel_path: set_of_1based_changed_lines}.

    Only `+` lines are recorded inside hunks (unchanged `-U3` context lines ` ` are ignored).
    Pure deletion hunks (minus lines without adjacent plus lines) record surrounding anchor lines
    `cur_new - 1` and `cur_new` identically under both `-U3` and `-U0` (A2 + B-M4).
    """
    file_lines: dict[str, set[int]] = {}
    cur_file: str | None = None
    hunk: dict[str, int | bool] | None = None

    def _finish_hunk() -> None:
        nonlocal hunk
        if hunk is not None and cur_file is not None:
            if not hunk["saw_body"] and int(hunk["new_count"]) > 0:
                ns = int(hunk["new_start"])
                file_lines[cur_file].update(range(ns, ns + int(hunk["new_count"])))
            else:
                _flush_diff_run(file_lines[cur_file], int(hunk["cur_new"]), int(hunk["del_run"]), int(hunk["add_run"]))
        hunk = None

    for raw_line in diff_text.splitlines():
        if raw_line.startswith("diff --git "):
            _finish_hunk()
            cur_file = None
            continue
        in_hunk_body = hunk is not None and (int(hunk["rem_old"]) > 0 or int(hunk["rem_new"]) > 0)
        if not in_hunk_body:
            if raw_line.startswith("--- "):
                continue
            m_plus = DIFF_PLUS_RE.match(raw_line)
            if m_plus:
                _finish_hunk()
                target = m_plus.group(1).strip()
                if target == "/dev/null":
                    cur_file = None
                else:
                    if target.startswith('"') and target.endswith('"'):
                        target = target[1:-1]
                    cur_file = _posix_rel(target)
                    file_lines.setdefault(cur_file, set())
                continue
        m_hunk = HUNK_RE.match(raw_line)
        if m_hunk and cur_file is not None:
            _finish_hunk()
            old_count = int(m_hunk.group(1)) if m_hunk.group(1) is not None else 1
            new_start = int(m_hunk.group(2))
            new_count = int(m_hunk.group(3)) if m_hunk.group(3) is not None else 1
            cur_new = new_start + 1 if new_count == 0 else new_start
            hunk = {
                "new_start": new_start,
                "new_count": new_count,
                "rem_old": old_count,
                "rem_new": new_count,
                "cur_new": cur_new,
                "del_run": 0,
                "add_run": 0,
                "saw_body": False,
            }
            continue
        if hunk is not None:
            if raw_line.startswith("+"):
                hunk["saw_body"] = True
                hunk["rem_new"] = max(0, int(hunk["rem_new"]) - 1)
                cur_n = int(hunk["cur_new"])
                if cur_n >= 1:
                    file_lines[cur_file].add(cur_n)
                hunk["cur_new"] = cur_n + 1
                hunk["add_run"] = int(hunk["add_run"]) + 1
            elif raw_line.startswith("-"):
                hunk["saw_body"] = True
                hunk["rem_old"] = max(0, int(hunk["rem_old"]) - 1)
                hunk["del_run"] = int(hunk["del_run"]) + 1
            elif raw_line.startswith(" ") or raw_line == "":
                hunk["saw_body"] = True
                hunk["rem_old"] = max(0, int(hunk["rem_old"]) - 1)
                hunk["rem_new"] = max(0, int(hunk["rem_new"]) - 1)
                _flush_diff_run(file_lines[cur_file], int(hunk["cur_new"]), int(hunk["del_run"]), int(hunk["add_run"]))
                hunk["del_run"] = 0
                hunk["add_run"] = 0
                hunk["cur_new"] = int(hunk["cur_new"]) + 1
    _finish_hunk()
    return {k: v for k, v in file_lines.items() if v}


def _parse_diff_touched_paths(diff_text: str) -> tuple[set[str], set[str]]:
    """Return (non_deleted_paths, deleted_paths) referenced by unified diff headers."""
    present: set[str] = set()
    deleted: set[str] = set()
    minus_path: str | None = None
    rem_old = 0
    rem_new = 0
    for raw_line in diff_text.splitlines():
        if raw_line.startswith("diff --git "):
            minus_path = None
            rem_old = 0
            rem_new = 0
            continue
        if rem_old > 0 or rem_new > 0:
            if raw_line.startswith("+"):
                rem_new = max(0, rem_new - 1)
                continue
            if raw_line.startswith("-"):
                rem_old = max(0, rem_old - 1)
                continue
            if raw_line.startswith(" ") or raw_line == "":
                rem_old = max(0, rem_old - 1)
                rem_new = max(0, rem_new - 1)
                continue
        m_hunk = HUNK_RE.match(raw_line)
        if m_hunk:
            rem_old = int(m_hunk.group(1)) if m_hunk.group(1) is not None else 1
            rem_new = int(m_hunk.group(3)) if m_hunk.group(3) is not None else 1
            continue
        if raw_line.startswith("--- "):
            t = raw_line[4:].strip()
            if t == "/dev/null":
                minus_path = None
            else:
                if t.startswith('"') and t.endswith('"'):
                    t = t[1:-1]
                minus_path = _posix_rel(t[2:] if t.startswith("a/") else t)
        elif raw_line.startswith("+++ "):
            t = raw_line[4:].strip()
            if t == "/dev/null":
                if minus_path:
                    deleted.add(minus_path)
                    present.discard(minus_path)
            else:
                if t.startswith('"') and t.endswith('"'):
                    t = t[1:-1]
                rel = _posix_rel(t[2:] if t.startswith("b/") else t)
                present.add(rel)
                deleted.discard(rel)
    return present, deleted


def _line_offsets(raw_bytes: bytes) -> list[int]:
    starts: list[int] = []
    pos = 0
    for ln in raw_bytes.splitlines(keepends=True):
        starts.append(pos)
        pos += len(ln)
    if not starts:
        starts.append(0)
    return starts


def _byte_pos(starts: list[int], lineno: int, col_offset: int) -> int:
    return starts[lineno - 1] + col_offset


def _node_span(starts: list[int], node: ast.AST) -> tuple[int, int] | None:
    lineno = getattr(node, "lineno", None)
    col = getattr(node, "col_offset", None)
    end_lineno = getattr(node, "end_lineno", None)
    end_col = getattr(node, "end_col_offset", None)
    if lineno is None or col is None or end_lineno is None or end_col is None:
        return None
    return _byte_pos(starts, lineno, col), _byte_pos(starts, end_lineno, end_col)


def _dotted_name(expr: ast.AST) -> str:
    parts: list[str] = []
    cur: ast.AST | None = expr
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return ""


def _is_noise_call(call: ast.Call) -> bool:
    dn = _dotted_name(call.func)
    if not dn:
        return False
    return dn in NOISE_CALL_NAMES or dn in NOISE_CALL_ATTRS


def _is_docstring_stmt(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and isinstance(stmt.value.value, str)
    )


def _is_main_guard(node: ast.If) -> bool:
    test = node.test
    if not isinstance(test, ast.Compare) or len(test.ops) != 1 or len(test.comparators) != 1:
        return False
    if not isinstance(test.ops[0], ast.Eq):
        return False
    left, right = test.left, test.comparators[0]
    pairs = ((left, right), (right, left))
    return any(
        isinstance(a, ast.Name) and a.id == "__name__"
        and isinstance(b, ast.Constant) and b.value == "__main__"
        for a, b in pairs
    )


def _is_type_checking_guard(node: ast.If) -> bool:
    dn = _dotted_name(node.test)
    return dn in ("TYPE_CHECKING", "typing.TYPE_CHECKING")


def _contains_str_or_bytes(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.JoinedStr):
            return True
        if isinstance(sub, ast.Constant) and isinstance(sub.value, (str, bytes)):
            return True
    return False


def _canonical_unparse(node_or_code: ast.AST | str) -> str:
    if isinstance(node_or_code, ast.AST):
        return ast.unparse(node_or_code)
    try:
        parsed = ast.parse(node_or_code, mode="eval")
        return ast.unparse(parsed.body)
    except SyntaxError:
        try:
            parsed = ast.parse(node_or_code, mode="exec")
            return ast.unparse(parsed)
        except SyntaxError:
            return node_or_code.strip()


def _make_mutant_id(
    rel_path: str,
    qualname: str,
    op_name: str,
    norm_orig: str,
    norm_mut: str,
    occ_idx: int,
) -> tuple[str, str]:
    payload = f"{rel_path}\n{qualname}\n{op_name}\n{norm_orig}\n{norm_mut}\n{occ_idx}".encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:10]
    return f"M-{digest}", f"{rel_path}::{qualname}::{op_name}#{occ_idx}"


def _find_gap_operator(
    raw_bytes: bytes,
    left_end: int,
    right_start: int,
    pattern: re.Pattern[str],
) -> tuple[int, int, str] | None:
    if left_end >= right_start:
        return None
    gap_bytes = raw_bytes[left_end:right_start]
    gap_text = gap_bytes.decode("utf-8", errors="replace")
    m = pattern.search(gap_text)
    if m is None:
        return None
    op_start = left_end + len(gap_text[:m.start()].encode("utf-8"))
    op_end = left_end + len(gap_text[:m.end()].encode("utf-8"))
    return op_start, op_end, m.group(1)


def _collect_while_control_names(while_node: ast.While) -> frozenset[str]:
    """NB3: Collect names in while.test plus direct break-guard if.test inside while.body."""
    names = _expr_name_ids(while_node.test)

    def _walk(stmts: list[ast.stmt]) -> bool:
        has_brk = False
        for st in stmts:
            if isinstance(st, ast.Break):
                has_brk = True
            elif isinstance(st, ast.If):
                hit = _walk(st.body) | _walk(st.orelse)
                if hit:
                    names.update(_expr_name_ids(st.test))
                    has_brk = True
            elif isinstance(st, (ast.Try, ast.With, ast.AsyncWith)):
                has_brk = _walk(list(st.body)) or has_brk
        return has_brk

    _walk(while_node.body)
    return frozenset(names)


def _expr_name_ids(expr: ast.expr) -> set[str]:
    return {n.id for n in ast.walk(expr) if isinstance(n, ast.Name)}


def _target_name_ids(target: ast.expr) -> set[str]:
    return {n.id for n in ast.walk(target) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}


class _FileMutantCollector:
    """Deterministic AST scanner with scope-local occurrence numbering & diff-line filtering."""

    def __init__(self, rel_path: str, raw_bytes: bytes, changed_lines: set[int] | None) -> None:
        self.rel_path = rel_path
        self.raw_bytes = raw_bytes
        self.starts = _line_offsets(raw_bytes)
        self.changed_lines = changed_lines
        self.scope_stack: list[str] = []
        self.occ_counts: dict[tuple[str, str, str], int] = {}
        self.mutants: list[MutantCandidate] = []
        self.skipped_nodes = 0
        self.invalid_count = 0
        self._while_names_stack: list[frozenset[str]] = []
        self._in_while_step = False

    def _qualname(self) -> str:
        return ".".join(self.scope_stack) if self.scope_stack else "<module>"

    def _next_occ(self, qualname: str, op_name: str, norm_orig: str) -> int:
        key = (qualname, op_name, norm_orig)
        val = self.occ_counts.get(key, 0) + 1
        self.occ_counts[key] = val
        return val

    def _in_diff_scope(self, lineno: int, end_lineno: int) -> bool:
        if self.changed_lines is None:
            return True
        return any(ln in self.changed_lines for ln in range(lineno, end_lineno + 1))

    def _emit_span(
        self,
        *,
        qualname: str,
        op_name: str,
        lineno: int,
        end_lineno: int,
        col_offset: int,
        start_byte: int,
        end_byte: int,
        replacement_bytes: bytes,
        norm_orig: str,
        norm_mut: str,
    ) -> None:
        occ_idx = self._next_occ(qualname, op_name, norm_orig)
        if not self._in_diff_scope(lineno, end_lineno):
            return
        mutated_full = self.raw_bytes[:start_byte] + replacement_bytes + self.raw_bytes[end_byte:]
        try:
            ast.parse(mutated_full.decode("utf-8"), filename=self.rel_path)
        except (SyntaxError, UnicodeDecodeError):
            self.invalid_count += 1
            return
        mid, disp = _make_mutant_id(self.rel_path, qualname, op_name, norm_orig, norm_mut, occ_idx)
        self.mutants.append(
            MutantCandidate(
                id=mid,
                display_id=disp,
                file=self.rel_path,
                qualname=qualname,
                lineno=lineno,
                end_lineno=end_lineno,
                col_offset=col_offset,
                op=op_name,
                original=norm_orig,
                mutated=norm_mut,
                start_byte=start_byte,
                end_byte=end_byte,
                replacement_bytes=replacement_bytes,
                risk_flags=("while_loop_step",) if self._in_while_step else (),
            )
        )

    def collect(self, tree: ast.Module) -> None:
        self._visit_block(tree.body)

    def _is_while_step_stmt(self, stmt: ast.stmt) -> bool:
        active = set().union(*self._while_names_stack)
        if isinstance(stmt, (ast.AugAssign, ast.AnnAssign)):
            return bool(_target_name_ids(stmt.target) & active)
        if isinstance(stmt, ast.Assign):
            return any(_target_name_ids(t) & active for t in stmt.targets)
        return False

    def _visit_block(self, stmts: list[ast.stmt]) -> None:
        for idx, stmt in enumerate(stmts):
            if idx == 0 and _is_docstring_stmt(stmt):
                self.skipped_nodes += 1
                continue
            prev = self._in_while_step
            self._in_while_step = self._is_while_step_stmt(stmt)
            try:
                self._visit_stmt(stmt)
            finally:
                self._in_while_step = prev

    def _visit_stmt(self, stmt: ast.stmt) -> None:
        qual = self._qualname()
        if isinstance(stmt, ast.ClassDef):
            for dec in stmt.decorator_list:
                self._visit_expr(dec)
            for base in stmt.bases:
                self._visit_expr(base)
            self.scope_stack.append(stmt.name)
            saved_wn = self._while_names_stack
            self._while_names_stack = []
            try:
                self._visit_block(stmt.body)
            finally:
                self._while_names_stack = saved_wn
                self.scope_stack.pop()
            return

        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in stmt.decorator_list:
                self._visit_expr(dec)
            for dflt in stmt.args.defaults:
                self._visit_expr(dflt)
            for dflt in stmt.args.kw_defaults:
                if dflt is not None:
                    self._visit_expr(dflt)
            self.scope_stack.append(stmt.name)
            saved_wn = self._while_names_stack
            self._while_names_stack = []
            try:
                self._visit_block(stmt.body)
            finally:
                self._while_names_stack = saved_wn
                self.scope_stack.pop()
            return

        if isinstance(stmt, ast.If):
            if _is_main_guard(stmt) or _is_type_checking_guard(stmt):
                self.skipped_nodes += 1
                return
            self._emit_branch_test_mutants(stmt.test, allow_negate=True)
            self._visit_expr(
                stmt.test,
                skip_const_bool=(isinstance(stmt.test, ast.Constant) and isinstance(stmt.test.value, bool)),
            )
            self._visit_block(stmt.body)
            self._visit_block(stmt.orelse)
            return

        if isinstance(stmt, ast.While):
            self._emit_branch_test_mutants(stmt.test, allow_negate=False)
            self._visit_expr(
                stmt.test,
                skip_const_bool=(isinstance(stmt.test, ast.Constant) and isinstance(stmt.test.value, bool)),
            )
            self._while_names_stack.append(_collect_while_control_names(stmt))
            try:
                self._visit_block(stmt.body)
            finally:
                self._while_names_stack.pop()
            self._visit_block(stmt.orelse)
            return

        if isinstance(stmt, ast.Return):
            if stmt.value is not None and not (isinstance(stmt.value, ast.Constant) and stmt.value.value is None):
                span = _node_span(self.starts, stmt)
                if span is not None:
                    norm_orig = _canonical_unparse(stmt)
                    self._emit_span(
                        qualname=qual,
                        op_name="RET_NONE_OR_EMPTY",
                        lineno=stmt.lineno,
                        end_lineno=stmt.end_lineno or stmt.lineno,
                        col_offset=stmt.col_offset,
                        start_byte=span[0],
                        end_byte=span[1],
                        replacement_bytes=b"return None",
                        norm_orig=norm_orig,
                        norm_mut="return None",
                    )
                self._visit_expr(stmt.value)
            return

        if isinstance(stmt, ast.AugAssign):
            if isinstance(stmt.op, (ast.Add, ast.Sub)) and not _contains_str_or_bytes(stmt.value):
                ts = _node_span(self.starts, stmt.target)
                vs = _node_span(self.starts, stmt.value)
                full_s = _node_span(self.starts, stmt)
                if ts is not None and vs is not None and full_s is not None:
                    found = _find_gap_operator(self.raw_bytes, ts[1], vs[0], ARITH_AUG_RE)
                    if found is not None:
                        op_s, op_e, op_txt = found
                        new_op = "-=" if op_txt == "+=" else "+="
                        mut_snippet = (
                            self.raw_bytes[full_s[0]:op_s]
                            + new_op.encode("utf-8")
                            + self.raw_bytes[op_e:full_s[1]]
                        ).decode("utf-8", errors="replace")
                        self._emit_span(
                            qualname=qual,
                            op_name="AUG_OR_BIN_ARITH",
                            lineno=stmt.lineno,
                            end_lineno=stmt.end_lineno or stmt.lineno,
                            col_offset=stmt.col_offset,
                            start_byte=op_s,
                            end_byte=op_e,
                            replacement_bytes=new_op.encode("utf-8"),
                            norm_orig=_canonical_unparse(stmt),
                            norm_mut=_canonical_unparse(mut_snippet),
                        )
            self._visit_expr(stmt.value)
            return

        if isinstance(stmt, ast.AnnAssign):
            if stmt.value is not None:
                self._visit_expr(stmt.value)
            return

        if isinstance(stmt, ast.Assign):
            self._visit_expr(stmt.value)
            return

        if isinstance(stmt, ast.Raise):
            self.skipped_nodes += 1
            return

        if isinstance(stmt, ast.Expr):
            if isinstance(stmt.value, ast.Call):
                if _is_noise_call(stmt.value):
                    self.skipped_nodes += 1
                    return
                span = _node_span(self.starts, stmt)
                if span is not None:
                    self._emit_span(
                        qualname=qual,
                        op_name="STMT_CALL_DELETE",
                        lineno=stmt.lineno,
                        end_lineno=stmt.end_lineno or stmt.lineno,
                        col_offset=stmt.col_offset,
                        start_byte=span[0],
                        end_byte=span[1],
                        replacement_bytes=b"pass",
                        norm_orig=_canonical_unparse(stmt),
                        norm_mut="pass",
                    )
            self._visit_expr(stmt.value)
            return

        for child in ast.iter_child_nodes(stmt):
            if isinstance(child, ast.stmt):
                self._visit_stmt(child)
            elif isinstance(child, ast.expr):
                self._visit_expr(child)

    def _emit_branch_test_mutants(self, test: ast.expr, *, allow_negate: bool) -> None:
        qual = self._qualname()
        span = _node_span(self.starts, test)
        if span is None:
            return
        t_lineno = test.lineno
        t_end = test.end_lineno or test.lineno
        t_col = test.col_offset
        norm_orig = _canonical_unparse(test)
        if not (isinstance(test, ast.Constant) and test.value is False):
            self._emit_span(
                qualname=qual,
                op_name="IF_COND_FALSE",
                lineno=t_lineno,
                end_lineno=t_end,
                col_offset=t_col,
                start_byte=span[0],
                end_byte=span[1],
                replacement_bytes=b"False",
                norm_orig=norm_orig,
                norm_mut="False",
            )
        if allow_negate:
            skip_negate = (
                isinstance(test, ast.Compare)
                or (isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not))
                or (isinstance(test, ast.Constant) and isinstance(test.value, bool))
            )
            if not skip_negate:
                orig_src = self.raw_bytes[span[0]:span[1]].decode("utf-8", errors="replace")
                rep_src = f"not ({orig_src})"
                self._emit_span(
                    qualname=qual,
                    op_name="IF_NEGATE_COND",
                    lineno=t_lineno,
                    end_lineno=t_end,
                    col_offset=t_col,
                    start_byte=span[0],
                    end_byte=span[1],
                    replacement_bytes=rep_src.encode("utf-8"),
                    norm_orig=norm_orig,
                    norm_mut=_canonical_unparse(rep_src),
                )

    def _visit_expr(self, expr: ast.expr, *, skip_const_bool: bool = False) -> None:
        qual = self._qualname()
        if isinstance(expr, ast.IfExp):
            self._emit_branch_test_mutants(expr.test, allow_negate=True)
            self._visit_expr(expr.test, skip_const_bool=(isinstance(expr.test, ast.Constant) and isinstance(expr.test.value, bool)))
            self._visit_expr(expr.body)
            self._visit_expr(expr.orelse)
            return

        if isinstance(expr, ast.Call):
            if _is_noise_call(expr):
                self.skipped_nodes += 1
                return
            for arg in expr.args:
                self._visit_expr(arg)
            for kw in expr.keywords:
                self._visit_expr(kw.value)
            if not isinstance(expr.func, (ast.Name, ast.Attribute)):
                self._visit_expr(expr.func)
            return

        if isinstance(expr, ast.Compare):
            full_s = _node_span(self.starts, expr)
            if full_s is not None:
                prev_expr: ast.expr = expr.left
                for op, comp in zip(expr.ops, expr.comparators):
                    p_span = _node_span(self.starts, prev_expr)
                    c_span = _node_span(self.starts, comp)
                    if p_span is not None and c_span is not None:
                        self._emit_compare_op(qual, expr, full_s, p_span[1], c_span[0], op)
                    prev_expr = comp
            self._visit_expr(expr.left)
            for comp in expr.comparators:
                self._visit_expr(comp)
            return

        if isinstance(expr, ast.BoolOp):
            full_s = _node_span(self.starts, expr)
            if full_s is not None:
                is_and = isinstance(expr.op, ast.And)
                new_kw = "or" if is_and else "and"
                spans = [_node_span(self.starts, v) for v in expr.values]
                if all(s is not None for s in spans):
                    pieces: list[bytes] = []
                    cur_pos = full_s[0]
                    ok = True
                    for idx in range(len(expr.values) - 1):
                        s_cur = spans[idx]
                        s_nxt = spans[idx + 1]
                        assert s_cur is not None and s_nxt is not None
                        found = _find_gap_operator(self.raw_bytes, s_cur[1], s_nxt[0], BOOL_OP_RE)
                        if found is None:
                            ok = False
                            break
                        pieces.append(self.raw_bytes[cur_pos:found[0]])
                        pieces.append(new_kw.encode("utf-8"))
                        cur_pos = found[1]
                    if ok:
                        pieces.append(self.raw_bytes[cur_pos:full_s[1]])
                        raw_rep = b"(" + b"".join(pieces) + b")"
                        self._emit_span(
                            qualname=qual,
                            op_name="BOOL_AND_OR",
                            lineno=expr.lineno,
                            end_lineno=expr.end_lineno or expr.lineno,
                            col_offset=expr.col_offset,
                            start_byte=full_s[0],
                            end_byte=full_s[1],
                            replacement_bytes=raw_rep,
                            norm_orig=_canonical_unparse(expr),
                            norm_mut=_canonical_unparse(raw_rep.decode("utf-8", errors="replace")),
                        )
                    drop_val_str = "True" if is_and else "False"
                    drop_val_bool = True if is_and else False
                    for val_node in expr.values:
                        if isinstance(val_node, ast.Constant) and val_node.value is drop_val_bool:
                            continue
                        vs = _node_span(self.starts, val_node)
                        if vs is not None:
                            mut_full = (
                                self.raw_bytes[full_s[0]:vs[0]]
                                + drop_val_str.encode("utf-8")
                                + self.raw_bytes[vs[1]:full_s[1]]
                            ).decode("utf-8", errors="replace")
                            self._emit_span(
                                qualname=qual,
                                op_name="BOOL_DROP_OPERAND",
                                lineno=val_node.lineno,
                                end_lineno=val_node.end_lineno or val_node.lineno,
                                col_offset=val_node.col_offset,
                                start_byte=vs[0],
                                end_byte=vs[1],
                                replacement_bytes=drop_val_str.encode("utf-8"),
                                norm_orig=_canonical_unparse(expr),
                                norm_mut=_canonical_unparse(mut_full),
                            )
            for val in expr.values:
                self._visit_expr(val)
            return

        if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
            full_s = _node_span(self.starts, expr)
            op_s = _node_span(self.starts, expr.operand)
            if full_s is not None and op_s is not None:
                inner = self.raw_bytes[op_s[0]:op_s[1]].decode("utf-8", errors="replace")
                rep_src = f"({inner})" if isinstance(expr.operand, (ast.BoolOp, ast.BinOp, ast.Compare, ast.IfExp, ast.UnaryOp)) else inner
                self._emit_span(
                    qualname=qual,
                    op_name="UNARY_DROP_NOT",
                    lineno=expr.lineno,
                    end_lineno=expr.end_lineno or expr.lineno,
                    col_offset=expr.col_offset,
                    start_byte=full_s[0],
                    end_byte=full_s[1],
                    replacement_bytes=rep_src.encode("utf-8"),
                    norm_orig=_canonical_unparse(expr),
                    norm_mut=_canonical_unparse(rep_src),
                )
            self._visit_expr(expr.operand)
            return

        if isinstance(expr, ast.BinOp):
            if isinstance(expr.op, (ast.Add, ast.Sub)) and not (
                _contains_str_or_bytes(expr.left) or _contains_str_or_bytes(expr.right)
            ):
                full_s = _node_span(self.starts, expr)
                ls = _node_span(self.starts, expr.left)
                rs = _node_span(self.starts, expr.right)
                if full_s is not None and ls is not None and rs is not None:
                    found = _find_gap_operator(self.raw_bytes, ls[1], rs[0], ARITH_BIN_RE)
                    if found is not None:
                        op_s, op_e, op_txt = found
                        new_op = "-" if op_txt == "+" else "+"
                        mut_expr = (
                            self.raw_bytes[full_s[0]:op_s]
                            + new_op.encode("utf-8")
                            + self.raw_bytes[op_e:full_s[1]]
                        ).decode("utf-8", errors="replace")
                        self._emit_span(
                            qualname=qual,
                            op_name="AUG_OR_BIN_ARITH",
                            lineno=expr.lineno,
                            end_lineno=expr.end_lineno or expr.lineno,
                            col_offset=expr.col_offset,
                            start_byte=op_s,
                            end_byte=op_e,
                            replacement_bytes=new_op.encode("utf-8"),
                            norm_orig=_canonical_unparse(expr),
                            norm_mut=_canonical_unparse(mut_expr),
                        )
            self._visit_expr(expr.left)
            self._visit_expr(expr.right)
            return

        if isinstance(expr, ast.Constant):
            if type(expr.value) is bool and not skip_const_bool:
                span = _node_span(self.starts, expr)
                if span is not None:
                    new_txt = "False" if expr.value else "True"
                    self._emit_span(
                        qualname=qual,
                        op_name="CONST_BOOL_FLIP",
                        lineno=expr.lineno,
                        end_lineno=expr.end_lineno or expr.lineno,
                        col_offset=expr.col_offset,
                        start_byte=span[0],
                        end_byte=span[1],
                        replacement_bytes=new_txt.encode("utf-8"),
                        norm_orig=_canonical_unparse(expr),
                        norm_mut=new_txt,
                    )
            elif type(expr.value) is int:
                span = _node_span(self.starts, expr)
                if span is not None:
                    val = expr.value
                    new_val = 1 if val == 0 else (0 if val == 1 else val + 1)
                    self._emit_span(
                        qualname=qual,
                        op_name="CONST_INT_DELTA",
                        lineno=expr.lineno,
                        end_lineno=expr.end_lineno or expr.lineno,
                        col_offset=expr.col_offset,
                        start_byte=span[0],
                        end_byte=span[1],
                        replacement_bytes=str(new_val).encode("utf-8"),
                        norm_orig=str(val),
                        norm_mut=str(new_val),
                    )
            return

        if isinstance(expr, ast.Lambda):
            self.scope_stack.append("<lambda>")
            try:
                self._visit_expr(expr.body)
            finally:
                self.scope_stack.pop()
            return

        for child in ast.iter_child_nodes(expr):
            if isinstance(child, ast.expr):
                self._visit_expr(child)
            elif isinstance(child, ast.comprehension):
                self._visit_expr(child.iter)
                for if_c in child.ifs:
                    self._visit_expr(if_c)

    def _emit_compare_op(
        self,
        qual: str,
        full_expr: ast.Compare,
        full_span: tuple[int, int],
        left_end: int,
        right_start: int,
        op: ast.cmpop,
    ) -> None:
        if isinstance(op, (ast.Eq, ast.NotEq)):
            op_name, pat = "CMP_EQ_NE", CMP_EQ_RE
            new_tok = "!=" if isinstance(op, ast.Eq) else "=="
        elif isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
            op_name, pat = "CMP_BOUNDARY", CMP_BND_RE
            if isinstance(op, ast.Lt):
                new_tok = "<="
            elif isinstance(op, ast.LtE):
                new_tok = "<"
            elif isinstance(op, ast.Gt):
                new_tok = ">="
            else:
                new_tok = ">"
        elif isinstance(op, (ast.In, ast.NotIn)):
            op_name, pat = "CMP_IN_NOTIN", CMP_IN_RE
            new_tok = "not in" if isinstance(op, ast.In) else "in"
        elif isinstance(op, (ast.Is, ast.IsNot)):
            op_name, pat = "CMP_IS_ISNOT", CMP_IS_RE
            new_tok = "is not" if isinstance(op, ast.Is) else "is"
        else:
            return

        found = _find_gap_operator(self.raw_bytes, left_end, right_start, pat)
        if found is None:
            return
        op_s, op_e, _ = found
        mut_expr = (
            self.raw_bytes[full_span[0]:op_s]
            + new_tok.encode("utf-8")
            + self.raw_bytes[op_e:full_span[1]]
        ).decode("utf-8", errors="replace")
        self._emit_span(
            qualname=qual,
            op_name=op_name,
            lineno=full_expr.lineno,
            end_lineno=full_expr.end_lineno or full_expr.lineno,
            col_offset=full_expr.col_offset,
            start_byte=op_s,
            end_byte=op_e,
            replacement_bytes=new_tok.encode("utf-8"),
            norm_orig=_canonical_unparse(full_expr),
            norm_mut=_canonical_unparse(mut_expr),
        )


def collect_mutants_for_file(
    rel_path: str,
    raw_bytes: bytes,
    changed_lines: set[int] | None,
) -> tuple[list[MutantCandidate], int, int]:
    """Return (mutants, skipped_nodes, invalid_count) for one Python source file."""
    try:
        text = raw_bytes.decode("utf-8")
        tree = ast.parse(text, filename=rel_path)
    except (UnicodeDecodeError, SyntaxError) as exc:
        raise ToolError("TARGET_PARSE_ERROR", f"{rel_path}: {exc}") from None
    collector = _FileMutantCollector(rel_path, raw_bytes, changed_lines)
    collector.collect(tree)
    return collector.mutants, collector.skipped_nodes, collector.invalid_count


def load_accept_file(path: Path | None) -> dict[str, tuple[str, str]]:
    """Validate and return {mutant_id: (reason, batch)} from --accept JSON file."""
    if path is None:
        return {}
    try:
        raw = path.read_bytes().decode("utf-8")
        doc = json.loads(raw)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ToolError("ACCEPT_FILE_INVALID", f"cannot read {path}: {exc}") from None
    if not isinstance(doc, dict) or doc.get("schema_version") != 1 or not isinstance(doc.get("accepted"), list):
        raise ToolError("ACCEPT_FILE_INVALID", "expected object with schema_version=1 and accepted list")
    out: dict[str, tuple[str, str]] = {}
    for entry in doc["accepted"]:
        if not isinstance(entry, dict):
            raise ToolError("ACCEPT_FILE_INVALID", "accepted entry must be an object")
        mid = entry.get("id")
        reason = entry.get("reason")
        batch = entry.get("batch")
        if not (isinstance(mid, str) and mid.strip() and isinstance(reason, str) and reason.strip() and isinstance(batch, str) and batch.strip()):
            raise ToolError("ACCEPT_FILE_INVALID", "accepted entry requires non-empty id, reason, batch")
        mid = mid.strip()
        if mid in out:
            raise ToolError("ACCEPT_FILE_INVALID", f"duplicate accepted id: {mid}")
        out[mid] = (reason.strip(), batch.strip())
    return out


def load_survived_from_file(
    path: Path,
    *,
    expected_base_oid: str | None,
    expected_scope_kind: str,
    expected_changed_files: list[str],
    expected_qualname_filter: list[str],
    expected_tool_sha: str,
    full_catalog_ids: set[str],
) -> set[str]:
    """Validate --only-survived-from report (S5 strict checks) and return survived mutant IDs."""
    try:
        doc = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ToolError("SURVIVED_SOURCE_INVALID", f"cannot read {path}: {exc}") from None

    if not isinstance(doc, dict) or doc.get("schema_version") != SCHEMA_VERSION or doc.get("tool") != TOOL_NAME:
        raise ToolError("SURVIVED_SOURCE_INVALID", "unexpected schema_version or tool")
    if doc.get("mode") != "run":
        raise ToolError("SURVIVED_SOURCE_INVALID", f"source mode must be 'run', got {doc.get('mode')!r}")
    if doc.get("tool_sha256") != expected_tool_sha:
        raise ToolError("SURVIVED_SOURCE_INVALID", "source tool_sha256 does not match current tool")

    src_scope = doc.get("scope")
    if not isinstance(src_scope, dict):
        raise ToolError("SURVIVED_SOURCE_INVALID", "source missing scope object")
    if src_scope.get("kind") != expected_scope_kind:
        raise ToolError("SURVIVED_SOURCE_INVALID", "source scope.kind mismatch")
    if src_scope.get("base_oid") != expected_base_oid:
        raise ToolError("SURVIVED_SOURCE_INVALID", "source scope.base_oid mismatch")
    src_files = src_scope.get("changed_files")
    src_qn = src_scope.get("qualname_filter")
    if not isinstance(src_files, list) or sorted(src_files) != sorted(expected_changed_files):
        raise ToolError("SURVIVED_SOURCE_INVALID", "source scope.changed_files mismatch")
    if not isinstance(src_qn, list) or sorted(src_qn) != sorted(expected_qualname_filter):
        raise ToolError("SURVIVED_SOURCE_INVALID", "source scope.qualname_filter mismatch")

    raw_mutants = doc.get("mutants")
    if not isinstance(raw_mutants, list):
        raise ToolError("SURVIVED_SOURCE_INVALID", "source missing mutants list")

    survived_ids: set[str] = set()
    for entry in raw_mutants:
        if not isinstance(entry, dict):
            raise ToolError("SURVIVED_SOURCE_INVALID", "mutant entry must be an object")
        mid = entry.get("id")
        st = entry.get("status")
        if not isinstance(mid, str) or not isinstance(st, str):
            raise ToolError("SURVIVED_SOURCE_INVALID", "mutant entry missing string id or status")
        if mid not in full_catalog_ids:
            raise ToolError("SURVIVED_SOURCE_INVALID", f"unknown mutant id in source: {mid}")
        if st == "SURVIVED":
            survived_ids.add(mid)
    return survived_ids


def load_test_map(path: Path | None) -> tuple[dict[str, list[str]], list[str] | None]:
    """Validate and return (mapping, default_tests) from --test-map JSON file."""
    if path is None:
        return {}, None
    try:
        doc = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ToolError("TEST_MAP_INVALID", f"cannot read {path}: {exc}") from None
    if not isinstance(doc, dict) or doc.get("schema_version") != 1 or not isinstance(doc.get("map"), dict):
        raise ToolError("TEST_MAP_INVALID", "expected object with schema_version=1 and map object")
    mapping: dict[str, list[str]] = {}
    for pat, tests in doc["map"].items():
        if not isinstance(pat, str) or not pat.strip() or not isinstance(tests, list) or not tests or not all(isinstance(t, str) and t.strip() for t in tests):
            raise ToolError("TEST_MAP_INVALID", f"invalid mapping entry for {pat!r}")
        mapping[_posix_rel(pat.strip())] = [t.strip() for t in tests]
    default = doc.get("default")
    if default is not None:
        if not isinstance(default, list) or not default or not all(isinstance(t, str) and t.strip() for t in default):
            raise ToolError("TEST_MAP_INVALID", "invalid default test list")
        default = [t.strip() for t in default]
    return mapping, default


def resolve_tests_for_file(
    rel_path: str,
    mapping: dict[str, list[str]],
    default_tests: list[str] | None,
) -> list[str]:
    if rel_path in mapping:
        return list(mapping[rel_path])
    for pat in sorted(mapping):
        if fnmatch.fnmatch(rel_path, pat):
            return list(mapping[pat])
    if default_tests is not None:
        return list(default_tests)
    raise ToolError("TEST_MAP_UNMAPPED", f"no mapped tests for {rel_path}")


def _split_cmd_template(test_cmd: str) -> list[str]:
    try:
        tokens = shlex.split(test_cmd, posix=(os.name != "nt"))
    except ValueError as exc:
        raise ToolError("INVALID_ARGS", f"invalid --test-cmd: {exc}") from None
    cleaned: list[str] = []
    for tok in tokens:
        if len(tok) >= 2 and ((tok[0] == '"' and tok[-1] == '"') or (tok[0] == "'" and tok[-1] == "'")):
            tok = tok[1:-1]
        if tok == "{python}":
            tok = sys.executable
        cleaned.append(tok)
    if not cleaned:
        raise ToolError("INVALID_ARGS", "empty --test-cmd")
    return cleaned


def _build_cmd_argv(template: list[str], tests: list[str] | None) -> list[str]:
    if tests is None:
        return [t for t in template if t != "{tests}"]
    if "{tests}" in template:
        argv: list[str] = []
        for tok in template:
            if tok == "{tests}":
                argv.extend(tests)
            else:
                argv.append(tok)
        return argv
    return [*template, *tests]


def _inject_pytest_basetemp(argv: list[str], basetemp_dir: Path) -> list[str]:
    """Inject `--basetemp <dir>` for both sequential and parallel worker pytest runs unless caller already sets it."""
    if any(t == "--basetemp" or t.startswith("--basetemp=") for t in argv):
        return list(argv)
    for idx, tok in enumerate(argv):
        base = os.path.basename(tok).lower()
        if base in ("pytest", "pytest.exe") or (idx > 0 and argv[idx - 1] == "-m" and tok == "pytest"):
            out = list(argv)
            out[idx + 1:idx + 1] = ["--basetemp", str(basetemp_dir)]
            return out
    return list(argv)


def _installed_packages_sha256() -> str:
    """Hash sorted installed distribution names & versions (covers pytest & plugins, M3(a))."""
    items: list[str] = []
    for dist in importlib.metadata.distributions():
        raw_name = ""
        try:
            raw_name = str(dist.metadata["Name"] or "")
        except KeyError:
            raw_name = ""
        items.append(f"{raw_name.strip().lower()}=={dist.version}")
    items.sort()
    return _sha256_bytes("\n".join(items).encode("utf-8"))


def _encoding_env_fingerprint() -> dict[str, Any]:
    """Capture encoding/locale/hash-seed factors affecting test outcomes (M3(b))."""
    return {
        "PYTHONUTF8": os.environ.get("PYTHONUTF8"),
        "PYTHONIOENCODING": os.environ.get("PYTHONIOENCODING"),
        "PYTHONHASHSEED": os.environ.get("PYTHONHASHSEED"),
        "PYTEST_ADDOPTS": os.environ.get("PYTEST_ADDOPTS"),
        "preferred_encoding": locale.getpreferredencoding(False),
        "filesystem_encoding": sys.getfilesystemencoding(),
    }


def compute_cache_key(
    *,
    base_oid: str | None,
    scope_kind: str,
    author_bytes: dict[str, bytes],
    related_files_sha: dict[str, str],
    qualnames: list[str],
    test_map_bytes: bytes,
    accept_bytes: bytes,
    cmd_template: list[str],
    max_mutants: int,
    per_mutant_timeout: float,
    include_globs: list[str],
    timeout_mode: str = DEFAULT_TIMEOUT_MODE,
    timeout_factor: float = DEFAULT_TIMEOUT_FACTOR,
    timeout_constant: float = DEFAULT_TIMEOUT_CONSTANT,
    memory_limit_mb: int = DEFAULT_MUTANT_MEMORY_LIMIT_MB,
    allow_timeout_dev: bool = False,
    exclude_globs: list[str],
    tool_sha: str,
    caller_tool_sha: str,
    lockfiles_sha: dict[str, str],
    installed_pkgs_sha: str,
    encoding_env: dict[str, Any],
) -> str:
    """Compute full content-addressed cache key covering all inputs & M3 environment dimensions."""
    norm_cmd = ["{python}" if tok == sys.executable else tok for tok in cmd_template]
    author_hashes = {
        rel: _sha256_bytes(author_bytes[rel].replace(b"\r\n", b"\n"))
        for rel in sorted(author_bytes)
    }
    payload = {
        "schema_version": SCHEMA_VERSION,
        "scope_kind": scope_kind,
        "base_oid": base_oid,
        "author_files_lf_sha256": author_hashes,
        "related_files_sha256": {k: related_files_sha[k] for k in sorted(related_files_sha)},
        "qualnames": sorted(qualnames),
        "test_map_lf_sha256": _sha256_bytes(test_map_bytes.replace(b"\r\n", b"\n")) if test_map_bytes else "",
        "accept_lf_sha256": _sha256_bytes(accept_bytes.replace(b"\r\n", b"\n")) if accept_bytes else "",
        "test_cmd": norm_cmd,
        "max_mutants": max_mutants,
        "per_mutant_timeout": float(per_mutant_timeout),
        "timeout_mode": str(timeout_mode),
        "timeout_factor": float(timeout_factor),
        "timeout_constant": float(timeout_constant),
        "memory_limit_mb": int(memory_limit_mb),
        "allow_timeout_dev": bool(allow_timeout_dev),
        "include_globs": sorted(include_globs),
        "exclude_globs": sorted(exclude_globs),
        "tool_sha256": tool_sha,
        "caller_tool_sha256": caller_tool_sha,
        "python_version": platform.python_version(),
        "sys_platform": sys.platform,
        "lockfiles_sha256": {k: lockfiles_sha[k] for k in sorted(lockfiles_sha)},
        "installed_packages_sha256": installed_pkgs_sha,
        "encoding_env": encoding_env,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return _sha256_bytes(raw)


def _conftest_candidates(test_rels: set[str]) -> set[str]:
    out: set[str] = {"conftest.py"}
    for rel in test_rels:
        parts = _posix_rel(rel).split("/")
        for depth in range(1, len(parts)):
            out.add("/".join([*parts[:depth], "conftest.py"]))
    return out


def _collect_cache_context_hashes(
    *,
    repo: Path,
    scope_kind: str,
    target_ref: str | None,
    overlay_bytes: dict[str, bytes],
    deleted_paths: set[str],
    touched_all_paths: set[str],
    file_tests: dict[str, list[str]],
    cmd_template: list[str],
) -> tuple[dict[str, str], dict[str, str]]:
    """Collect LF-normalized SHA-256 digests for related tests/conftest/other-py & lockfiles."""
    git_env = _clean_git_env()

    def _read_rel(rel: str) -> bytes | None:
        norm = _posix_rel(rel)
        if scope_kind == "patch":
            if norm in deleted_paths:
                return None
            if norm in overlay_bytes:
                return overlay_bytes[norm]
            p = repo / norm
            return p.read_bytes() if p.is_file() else None
        if scope_kind == "git_diff" and target_ref is not None:
            res = bounded_process.run_bounded(
                ["git", "--no-optional-locks", "--no-replace-objects", "-C", str(repo), "show", f"{target_ref}:{norm}"],
                str(repo),
                30.0,
                env=git_env,
                merge_stderr=False,
            )
            if res.launch_error is None and not res.timed_out and res.returncode == 0:
                return res.stdout
            return None
        p = repo / norm
        return p.read_bytes() if p.is_file() else None

    rel_paths: set[str] = set()
    for tests in file_tests.values():
        for t in tests:
            rel_paths.add(_posix_rel(t))
    for tok in cmd_template:
        if tok.endswith(".py") and not tok.startswith("-"):
            rel_paths.add(_posix_rel(tok))
    for p in touched_all_paths:
        if p.endswith(".py"):
            rel_paths.add(p)
    rel_paths |= _conftest_candidates(rel_paths)

    related_sha: dict[str, str] = {}
    for rel in sorted(rel_paths):
        data = _read_rel(rel)
        if data is not None:
            related_sha[rel] = _sha256_bytes(data.replace(b"\r\n", b"\n"))

    lock_sha: dict[str, str] = {}
    for lfn in LOCKFILE_NAMES:
        data = _read_rel(lfn)
        if data is not None:
            lock_sha[lfn] = _sha256_bytes(data.replace(b"\r\n", b"\n"))
    return related_sha, lock_sha


def _report_digest(report: dict[str, Any]) -> str:
    raw = json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return _sha256_bytes(raw)


def _try_load_cache(
    cache_dir: Path,
    cache_key: str,
    *,
    allow_timeout_dev: bool = False,
) -> tuple[int, dict[str, Any], str] | None:
    """Load cache entry fail-closed; return None on any corruption or digest mismatch."""
    cpath = cache_dir / f"{cache_key}.json"
    try:
        envelope = json.loads(cpath.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(envelope, dict) or envelope.get("schema_version") != SCHEMA_VERSION:
        return None
    if envelope.get("cache_key") != cache_key:
        return None
    src_sha = envelope.get("source_report_sha256")
    report = envelope.get("report")
    if not isinstance(report, dict) or _report_digest(report) != src_sha:
        return None
    if report.get("full_run") is not True:
        return None
    summary = report.get("summary")
    if not isinstance(summary, dict) or summary.get("exit_code") not in (0, 1):
        return None
    if not allow_timeout_dev and (summary.get("caught_timeout", 0) != 0 or summary.get("verdict") != "PASS"):
        return None
    assert isinstance(src_sha, str)
    out = copy.deepcopy(report)
    out["cache"] = {
        "enabled": True,
        "hit": True,
        "cache_key": cache_key,
        "source_report_sha256": src_sha,
    }
    return int(summary["exit_code"]), out, src_sha


def _store_cache(cache_dir: Path, cache_key: str, report: dict[str, Any]) -> str:
    """Atomically store neutral report copy into cache_dir/<cache_key>.json and return src_sha."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    stored = copy.deepcopy(report)
    stored.pop("cache", None)
    src_sha = _report_digest(stored)
    envelope = {
        "schema_version": SCHEMA_VERSION,
        "cache_key": cache_key,
        "source_report_sha256": src_sha,
        "report": stored,
    }
    payload = (json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix="tmp-", suffix=".tmp", dir=str(cache_dir))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
        os.replace(tmp_path, cache_dir / f"{cache_key}.json")
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return src_sha


def compute_checkpoint_key(cache_key: str, tool_sha: str, mutant_ids: list[str]) -> str:
    """Compute A3/N-3 checkpoint key binding full cache key, tool_sha256, and ordered mutant IDs."""
    payload = {
        "schema_version": SCHEMA_VERSION,
        "cache_key": cache_key,
        "tool_sha256": tool_sha,
        "mutant_ids_sha256": _sha256_bytes("\n".join(mutant_ids).encode("utf-8")),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return _sha256_bytes(raw)


def _is_pid_alive(pid: int) -> bool:
    """Best-effort local OS check whether a process ID is currently alive."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            err = ctypes.GetLastError()
            return err == 5  # ERROR_ACCESS_DENIED means process exists
        try:
            exit_code = ctypes.c_ulong(0)
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            if not ok:
                return True
            return int(exit_code.value) == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def acquire_checkpoint_lock(cp_dir: Path, ck_key: str, *, stale_sec: float = 1800.0) -> Path:
    """Acquire exclusive O_EXCL checkpoint lock; reclaim via unique tombstone rename if stale AND dead local PID (N-3/NB-3)."""
    cp_dir.mkdir(parents=True, exist_ok=True)
    lock_path = cp_dir / f"{ck_key}.lock"
    host = socket.gethostname()
    now_wall = time.time()
    lock_payload = (
        json.dumps(
            {"pid": os.getpid(), "host": host, "started_at": now_wall},
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")

    for first_try in (True, False):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            if not first_try:
                raise ToolError("CHECKPOINT_LOCKED", f"checkpoint lock active: {lock_path.name}") from None
            try:
                raw_before = lock_path.read_bytes()
                existing = json.loads(raw_before.decode("utf-8"))
            except (OSError, UnicodeDecodeError, ValueError):
                raise ToolError("CHECKPOINT_LOCKED", f"checkpoint lock unreadable: {lock_path.name}") from None
            other_host = existing.get("host")
            started_val = existing.get("started_at")
            if other_host != host:
                raise ToolError(
                    "CHECKPOINT_LOCKED",
                    f"checkpoint lock held by remote host {other_host!r} (pid={existing.get('pid')}, "
                    f"started_at={started_val}); remove lock manually only if remote run is finished/dead: "
                    f"{lock_path}",
                ) from None
            is_stale = isinstance(started_val, (int, float)) and (now_wall - float(started_val)) > stale_sec
            dead_pid = isinstance(existing.get("pid"), int) and not _is_pid_alive(int(existing["pid"]))
            if is_stale and dead_pid:
                tombstone = cp_dir / f"{lock_path.name}.tomb-{os.getpid()}-{uuid.uuid4().hex}"
                try:
                    os.rename(str(lock_path), str(tombstone))
                except (FileNotFoundError, OSError):
                    raise ToolError("CHECKPOINT_LOCKED", f"checkpoint lock active: {lock_path.name}") from None
                try:
                    tomb_bytes = tombstone.read_bytes()
                    if tomb_bytes == raw_before:
                        continue
                    try:
                        os.link(str(tombstone), str(lock_path))
                    except OSError:
                        pass
                except OSError:
                    pass
                finally:
                    tombstone.unlink(missing_ok=True)
                raise ToolError("CHECKPOINT_LOCKED", f"checkpoint lock changed during reclaim: {lock_path.name}") from None
            raise ToolError("CHECKPOINT_LOCKED", f"checkpoint held by active/recent PID {existing.get('pid')}") from None
        else:
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(lock_payload)
                    fh.flush()
                    os.fsync(fh.fileno())
            except Exception:
                lock_path.unlink(missing_ok=True)
                raise
            return lock_path
    raise ToolError("CHECKPOINT_LOCKED", f"cannot lock {lock_path.name}")


def _write_checkpoint_meta(cp_dir: Path, ck_key: str, tool_sha: str, mutant_ids: list[str]) -> None:
    meta_path = cp_dir / f"{ck_key}.meta.json"
    meta = {
        "schema_version": SCHEMA_VERSION,
        "checkpoint_key": ck_key,
        "tool_sha256": tool_sha,
        "mutant_ids_sha256": _sha256_bytes("\n".join(mutant_ids).encode("utf-8")),
    }
    payload = (json.dumps(meta, sort_keys=True, indent=2) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix="cpmeta-", suffix=".tmp", dir=str(cp_dir))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, meta_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def load_checkpoint_records(
    cp_dir: Path,
    ck_key: str,
    tool_sha: str,
    expected_mutants: dict[str, tuple[str, str]],
) -> dict[str, dict[str, Any]]:
    """Load verified per-mutant checkpoint records fail-closed; reset/truncate on meta or line corruption."""
    meta_path = cp_dir / f"{ck_key}.meta.json"
    jsonl_path = cp_dir / f"{ck_key}.jsonl"
    ids_sha = _sha256_bytes("\n".join(sorted(expected_mutants)).encode("utf-8"))
    # expected_mutants may be insertion-ordered in mutant execution order; compute exact list digest too:
    ordered_ids_sha = _sha256_bytes("\n".join(expected_mutants.keys()).encode("utf-8"))

    if not jsonl_path.is_file():
        jsonl_path.write_bytes(b"")
        _write_checkpoint_meta(cp_dir, ck_key, tool_sha, list(expected_mutants.keys()))
        return {}

    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        jsonl_path.write_bytes(b"")
        _write_checkpoint_meta(cp_dir, ck_key, tool_sha, list(expected_mutants.keys()))
        return {}

    if (
        meta.get("schema_version") != SCHEMA_VERSION
        or meta.get("checkpoint_key") != ck_key
        or meta.get("tool_sha256") != tool_sha
        or meta.get("mutant_ids_sha256") not in (ordered_ids_sha, ids_sha)
    ):
        jsonl_path.write_bytes(b"")
        _write_checkpoint_meta(cp_dir, ck_key, tool_sha, list(expected_mutants.keys()))
        return {}

    valid: dict[str, dict[str, Any]] = {}
    kept_lines: list[bytes] = []
    truncated = False
    for raw_line in jsonl_path.read_bytes().splitlines():
        if not raw_line.strip():
            continue
        try:
            entry = json.loads(raw_line.decode("utf-8"))
            if not isinstance(entry, dict):
                raise ValueError("not dict")
            rec_sha = entry.get("record_sha256")
            check_copy = dict(entry)
            check_copy.pop("record_sha256", None)
            calc_sha = _sha256_bytes(
                json.dumps(check_copy, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            )
            mid = entry.get("mutant_id")
            if not isinstance(mid, str) or rec_sha != calc_sha or mid not in expected_mutants:
                raise ValueError("digest or id mismatch")
            want_orig, want_mut = expected_mutants[mid]
            if entry.get("original_sha256") != want_orig or entry.get("mutated_sha256") != want_mut:
                raise ValueError("byte hash mismatch")
            rec_obj = entry.get("record")
            if not isinstance(rec_obj, dict) or rec_obj.get("status") not in ("CAUGHT", "CAUGHT_TIMEOUT", "SURVIVED", "ACCEPTED"):
                raise ValueError("invalid record")
        except (UnicodeDecodeError, ValueError):
            truncated = True
            break
        valid[mid] = rec_obj
        kept_lines.append(raw_line)

    if truncated:
        jsonl_path.write_bytes(b"\n".join(kept_lines) + (b"\n" if kept_lines else b""))
    return valid


def append_checkpoint_record(
    cp_dir: Path,
    ck_key: str,
    *,
    mutant_id: str,
    original_sha256: str,
    mutated_sha256: str,
    record: dict[str, Any],
) -> None:
    """Atomically append & fsync one completed mutant record to JSONL checkpoint log."""
    body = {
        "mutant_id": mutant_id,
        "original_sha256": original_sha256,
        "mutated_sha256": mutated_sha256,
        "record": record,
    }
    rec_sha = _sha256_bytes(
        json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    )
    body["record_sha256"] = rec_sha
    line = (json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
    jsonl_path = cp_dir / f"{ck_key}.jsonl"
    with open(jsonl_path, "ab") as fh:
        fh.write(line)
        fh.flush()
        os.fsync(fh.fileno())


def prepare_isolated_copy(
    repo: Path,
    work_parent: Path,
    *,
    scope_kind: str,
    base_ref: str | None,
    target_ref: str | None,
    patch_path: Path | None,
    preserve_git: bool = True,
) -> Path:
    """Create a disposable isolated copy preserving .git (unless preserve_git=False)."""
    iso_dir = Path(tempfile.mkdtemp(prefix="hhai-mutate-", dir=str(work_parent)))
    try:
        has_git = (repo / ".git").exists()
        if preserve_git and has_git:
            _force_rmtree(iso_dir)
            git_env = _clean_git_env()
            res = bounded_process.run_bounded(
                ["git", "--no-optional-locks", "--no-replace-objects", "clone", "-q", "--no-local", "--template=", str(repo), str(iso_dir)],
                str(work_parent),
                300.0,
                env=git_env,
                merge_stderr=True,
            )
            if res.launch_error or res.timed_out or res.returncode != 0:
                raise ToolError("GIT_ERROR", f"isolated clone failed: {res.stdout.decode('utf-8', errors='replace')}")
            if scope_kind == "git_diff" and target_ref is not None:
                _run_git(iso_dir, ["checkout", "-q", target_ref])
            elif scope_kind == "patch" and patch_path is not None:
                if base_ref is not None:
                    _run_git(iso_dir, ["checkout", "-q", base_ref])
                p_res = bounded_process.run_bounded(
                    ["git", "--no-optional-locks", "-C", str(iso_dir), "apply", str(patch_path.resolve())],
                    str(iso_dir),
                    60.0,
                    env=git_env,
                    merge_stderr=True,
                )
                if p_res.launch_error or p_res.timed_out or p_res.returncode != 0:
                    raise ToolError("PATCH_ERROR", f"git apply failed: {p_res.stdout.decode('utf-8', errors='replace')}")
            else:
                mod_out = _run_git(repo, ["diff", "--name-only", "-z", "HEAD"]).split(b"\x00")
                unt_out = _run_git(repo, ["ls-files", "--others", "--exclude-standard", "-z"]).split(b"\x00")
                del_out = _run_git(repo, ["diff", "--name-only", "--diff-filter=D", "-z", "HEAD"]).split(b"\x00")
                for bpath in del_out:
                    if not bpath:
                        continue
                    rel = _posix_rel(bpath.decode("utf-8"))
                    (iso_dir / rel).unlink(missing_ok=True)
                for bpath in (*mod_out, *unt_out):
                    if not bpath:
                        continue
                    rel = _posix_rel(bpath.decode("utf-8"))
                    src = repo / rel
                    if src.is_file():
                        dst = iso_dir / rel
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        dst.write_bytes(src.read_bytes())
        else:
            _force_rmtree(iso_dir)
            shutil.copytree(
                repo,
                iso_dir,
                ignore=shutil.ignore_patterns(".git", "__pycache__", ".venv"),
            )
        return iso_dir
    except Exception:
        _force_rmtree(iso_dir)
        raise


def _discover_scope(
    repo: Path,
    *,
    scope_kind: str,
    base_ref: str | None,
    target_ref: str | None,
    patch_path: Path | None,
    explicit_files: list[str] | None,
    include_globs: list[str],
    exclude_globs: list[str],
    include_untracked: bool,
) -> tuple[dict[str, set[int] | None], dict[str, bytes], dict[str, Any], dict[str, Any]]:
    """Return (filtered_file_lines, file_bytes_map, scope_metadata, cache_context_bundle)."""
    file_bytes: dict[str, bytes] = {}
    has_git = (repo / ".git").exists()
    if scope_kind == "patch":
        assert patch_path is not None
        try:
            patch_text = patch_path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ToolError("PATCH_ERROR", f"cannot read patch {patch_path}: {exc}") from None
        raw_lines = parse_unified_diff(patch_text)
        touched_all, deleted_paths = _parse_diff_touched_paths(patch_text)
        filtered = _filter_rel_paths(
            raw_lines, include_globs=include_globs, exclude_globs=exclude_globs, explicit_files=False
        )
        overlay_bytes: dict[str, bytes] = {}
        resolved_base_oid: str | None = None
        scope_crosscheck = "match"
        scope_crosscheck_diff: dict[str, list[int]] = {}
        with tempfile.TemporaryDirectory(prefix="hhai-mutate-src-", dir=tempfile.gettempdir()) as td:
            src_clone = Path(td) / "src"
            if has_git:
                resolved_base_oid = _run_git(repo, ["rev-parse", f"{base_ref or 'HEAD'}^{{commit}}"]).decode("utf-8").strip()
                git_env = _clean_git_env()
                res = bounded_process.run_bounded(
                    ["git", "--no-optional-locks", "-C", str(repo), "clone", "-q", "--no-local", "--template=", str(repo), str(src_clone)],
                    td, 120.0, env=git_env, merge_stderr=True,
                )
                if res.returncode != 0:
                    raise ToolError("GIT_ERROR", "patch read clone failed")
                if base_ref is not None:
                    _run_git(src_clone, ["checkout", "-q", base_ref])
                p_res = bounded_process.run_bounded(
                    ["git", "--no-optional-locks", "-C", str(src_clone), "apply", str(patch_path.resolve())],
                    str(src_clone), 60.0, env=git_env, merge_stderr=True,
                )
                if p_res.returncode != 0:
                    raise ToolError("PATCH_ERROR", f"git apply failed: {p_res.stdout.decode('utf-8', errors='replace')}")
                # N-1: Cross-check patch-parsed scope lines against git diff -U0 myers in src_clone;
                # take union conservatively on mismatch and record mismatch diff lines.
                u0_raw = _run_git(
                    src_clone,
                    ["diff", "-U0", "--no-ext-diff", "--no-color", "--no-renames", "--diff-algorithm=myers"],
                    env=git_env,
                ).decode("utf-8", errors="replace")
                u0_map: dict[str, set[int] | None] = dict(parse_unified_diff(u0_raw))
                unt_raw = _run_git(src_clone, ["ls-files", "--others", "--exclude-standard", "-z"], env=git_env).split(b"\x00")
                for bpath in unt_raw:
                    if not bpath:
                        continue
                    u_rel = _posix_rel(bpath.decode("utf-8"))
                    u_fpath = src_clone / u_rel
                    if u_rel.endswith(".py") and u_fpath.is_file():
                        n_u = len(u_fpath.read_bytes().splitlines())
                        if n_u > 0:
                            u0_map.setdefault(u_rel, set(range(1, n_u + 1)))
                u0_filtered = _filter_rel_paths(
                    u0_map, include_globs=include_globs, exclude_globs=exclude_globs, explicit_files=False
                )
                all_cand_rels = sorted(set(filtered) | set(u0_filtered))
                for rel in all_cand_rels:
                    fpath = src_clone / rel
                    if not fpath.is_file():
                        continue
                    fbytes = fpath.read_bytes()
                    file_bytes[rel] = fbytes
                    a_set = _clamp_file_lines(filtered.get(rel), fbytes)
                    b_set = _clamp_file_lines(u0_filtered.get(rel), fbytes)
                    if a_set is None or b_set is None:
                        if a_set != b_set:
                            scope_crosscheck = "mismatch"
                            sym = (a_set or set()) ^ (b_set or set())
                            if sym:
                                scope_crosscheck_diff[rel] = sorted(sym)
                        filtered[rel] = None
                    else:
                        if a_set != b_set:
                            scope_crosscheck = "mismatch"
                            scope_crosscheck_diff[rel] = sorted(a_set ^ b_set)
                        merged = a_set | b_set
                        if merged:
                            filtered[rel] = merged
                        else:
                            file_bytes.pop(rel, None)
                            filtered.pop(rel, None)
                for rel in sorted(touched_all):
                    fpath = src_clone / rel
                    if fpath.is_file():
                        overlay_bytes[rel] = fpath.read_bytes()
            else:
                raise ToolError("GIT_ERROR", "--patch requires a git repository")
        meta = {
            "kind": "patch",
            "base": base_ref or "HEAD",
            "base_oid": resolved_base_oid,
            "target": None,
            "patch": str(patch_path),
            "files": [],
            "include_glob": include_globs,
            "changed_files": sorted(file_bytes),
            "scope_crosscheck": scope_crosscheck,
            "scope_crosscheck_diff": scope_crosscheck_diff,
        }
        ctx = {"overlay_bytes": overlay_bytes, "deleted_paths": deleted_paths, "touched_all": touched_all}
        return {k: filtered[k] for k in sorted(file_bytes)}, file_bytes, meta, ctx

    if scope_kind == "files":
        assert explicit_files
        resolved_base_oid = None
        raw_map: dict[str, set[int] | None] = {}
        for item in explicit_files:
            rel = _posix_rel(item)
            fpath = repo / rel
            if not fpath.is_file():
                raise ToolError("INVALID_ARGS", f"missing --files target: {rel}")
            raw_map[rel] = None
        filtered = _filter_rel_paths(
            raw_map, include_globs=include_globs, exclude_globs=exclude_globs, explicit_files=True
        )
        for rel in sorted(filtered):
            file_bytes[rel] = (repo / rel).read_bytes()
        meta = {
            "kind": "files",
            "base": None,
            "base_oid": resolved_base_oid,
            "target": None,
            "patch": None,
            "files": sorted(filtered),
            "include_glob": include_globs,
            "changed_files": sorted(file_bytes),
        }
        ctx = {"overlay_bytes": {}, "deleted_paths": set(), "touched_all": set(filtered)}
        return filtered, file_bytes, meta, ctx

    # scope_kind == "git_diff"
    assert base_ref is not None
    resolved_base_oid = _run_git(repo, ["rev-parse", f"{base_ref}^{{commit}}"]).decode("utf-8").strip()
    diff_args = ["diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames", "--diff-algorithm=myers", base_ref]
    if target_ref is not None:
        diff_args.append(target_ref)
    diff_bytes = _run_git(repo, diff_args)
    diff_text = diff_bytes.decode("utf-8", errors="replace")
    raw_lines = parse_unified_diff(diff_text)
    touched_all, deleted_paths = _parse_diff_touched_paths(diff_text)
    raw_map_g: dict[str, set[int] | None] = dict(raw_lines)
    if target_ref is None and include_untracked:
        unt = _run_git(repo, ["ls-files", "--others", "--exclude-standard", "-z"]).split(b"\x00")
        for bpath in unt:
            if not bpath:
                continue
            rel = _posix_rel(bpath.decode("utf-8"))
            if rel.endswith(".py") and (repo / rel).is_file():
                raw_map_g.setdefault(rel, None)
                touched_all.add(rel)
    filtered = _filter_rel_paths(
        raw_map_g, include_globs=include_globs, exclude_globs=exclude_globs, explicit_files=False
    )
    for rel in sorted(filtered):
        if target_ref is not None:
            fbytes = _run_git(repo, ["show", f"{target_ref}:{rel}"])
            file_bytes[rel] = fbytes
            filtered[rel] = _clamp_file_lines(filtered[rel], fbytes)
        else:
            fpath = repo / rel
            if fpath.is_file():
                fbytes = fpath.read_bytes()
                file_bytes[rel] = fbytes
                filtered[rel] = _clamp_file_lines(filtered[rel], fbytes)
    meta = {
        "kind": "git_diff",
        "base": base_ref,
        "base_oid": resolved_base_oid,
        "target": target_ref,
        "patch": None,
        "files": [],
        "include_glob": include_globs,
        "changed_files": sorted(file_bytes),
    }
    ctx = {"overlay_bytes": {}, "deleted_paths": deleted_paths, "touched_all": touched_all}
    return {k: filtered[k] for k in sorted(file_bytes)}, file_bytes, meta, ctx


def _mutant_record(
    m: MutantCandidate,
    m_res: bounded_process.BoundedResult,
    m_elapsed: float,
    accept_map: dict[str, tuple[str, str]],
    unnecessary_accepted: list[str],
    *,
    retried_single_threaded: bool = False,
    effective_timeout_sec: float | None = None,
    timeout_confirmed: bool = False,
    confirm_timeout_sec: float | None = None,
    fresh_baseline_sec: float | None = None,
) -> dict[str, Any]:
    accept_entry = accept_map.get(m.id)
    if m_res.timed_out:
        status = "CAUGHT_TIMEOUT"
        if accept_entry is not None:
            unnecessary_accepted.append(m.id)
    elif m_res.returncode != 0:
        status = "CAUGHT"
        if accept_entry is not None:
            unnecessary_accepted.append(m.id)
    elif accept_entry is not None:
        status = "ACCEPTED"
    else:
        status = "SURVIVED"

    rec: dict[str, Any] = {
        "id": m.id,
        "display_id": m.display_id,
        "file": m.file,
        "qualname": m.qualname,
        "lineno": m.lineno,
        "end_lineno": m.end_lineno,
        "col_offset": m.col_offset,
        "op": m.op,
        "original": m.original,
        "mutated": m.mutated,
        "status": status,
        "rc": m_res.returncode,
        "elapsed_sec": m_elapsed,
        "retried_single_threaded": retried_single_threaded,
        "effective_timeout_sec": effective_timeout_sec,
        "timeout_confirmed": bool(timeout_confirmed),
        "confirm_timeout_sec": confirm_timeout_sec,
        "risk_flags": list(m.risk_flags),
        "fresh_baseline_sec": fresh_baseline_sec,
        "memory_limit_exceeded": m_res.memory_limit_exceeded,
        "peak_memory_bytes": m_res.peak_memory_bytes,
        "accept_reason": accept_entry[0] if status == "ACCEPTED" and accept_entry else None,
        "accept_batch": accept_entry[1] if status == "ACCEPTED" and accept_entry else None,
    }
    return rec


def execute_mutation_run(
    *,
    mutant_memory_limit_mb: int = DEFAULT_MUTANT_MEMORY_LIMIT_MB,
    **kwargs: Any,
) -> tuple[int, dict[str, Any]]:
    """Core orchestrator wrapper enforcing B2 memory_limit_mb across all reports."""
    resolved_mem_mb = resolve_memory_limit_mb(mutant_memory_limit_mb)
    rc, rep = _execute_mutation_run_core(mutant_memory_limit_mb=resolved_mem_mb, **kwargs)
    rep["memory_limit_mb"] = resolved_mem_mb
    return rc, rep


def _execute_mutation_run_core(
    *,
    repo: Path,
    scope_kind: str,
    base_ref: str | None = None,
    target_ref: str | None = None,
    patch_path: Path | None = None,
    explicit_files: list[str] | None = None,
    include_globs: list[str] | None = None,
    exclude_globs: list[str] | None = None,
    include_untracked: bool = True,
    list_only: bool = False,
    test_cmd: str | None = None,
    test_map_path: Path | None = None,
    accept_path: Path | None = None,
    max_mutants: int = DEFAULT_MAX_MUTANTS,
    per_mutant_timeout: float = DEFAULT_PER_MUTANT_TIMEOUT,
    total_timeout: float = DEFAULT_TOTAL_TIMEOUT,
    baseline_timeout: float = DEFAULT_BASELINE_TIMEOUT,
    work_parent: Path | None = None,
    preserve_git: bool = True,
    qualnames: list[str] | None = None,
    monotonic_fn: Callable[[], float] | None = None,
    workers: int | str = 1,
    only_survived_from: Path | None = None,
    cache_dir: Path | None = None,
    checkpoint_dir: Path | None = None,
    caller_tool_sha256: str | None = None,
    timeout_mode: str = DEFAULT_TIMEOUT_MODE,
    timeout_factor: float = DEFAULT_TIMEOUT_FACTOR,
    timeout_constant: float = DEFAULT_TIMEOUT_CONSTANT,
    mutant_memory_limit_mb: int = DEFAULT_MUTANT_MEMORY_LIMIT_MB,
    allow_timeout_dev: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Core orchestrator returning (exit_code, report_dict)."""
    q_filters: list[str] = []
    for raw_q in (qualnames or []):
        if not isinstance(raw_q, str) or not raw_q.strip():
            raise ToolError("INVALID_ARGS", "--qualname pattern must be non-empty")
        q_filters.append(raw_q.strip())

    resolved_workers = resolve_workers(workers)
    resolved_mem_mb = mutant_memory_limit_mb
    mem_limit_bytes: int | None = (resolved_mem_mb * 1024 * 1024) if resolved_mem_mb > 0 else None
    timeout_policy = resolve_timeout_policy(
        mode=timeout_mode,
        factor=timeout_factor,
        constant=timeout_constant,
        cap_sec=per_mutant_timeout,
    )
    caller_sha_norm = ""
    if caller_tool_sha256 is not None:
        caller_sha_norm = str(caller_tool_sha256).strip().lower()
        if not HEX64_RE.fullmatch(caller_sha_norm):
            raise ToolError("INVALID_ARGS", "--caller-tool-sha256 must be 64 lowercase/uppercase hex chars")

    if only_survived_from is not None and list_only:
        raise ToolError("INVALID_ARGS", "--only-survived-from cannot be combined with --list")
    if only_survived_from is not None and cache_dir is not None:
        raise ToolError("INVALID_ARGS", "--only-survived-from cannot be combined with --cache-dir")
    if checkpoint_dir is not None and list_only:
        raise ToolError("INVALID_ARGS", "--checkpoint-dir cannot be combined with --list")
    if checkpoint_dir is not None and only_survived_from is not None:
        raise ToolError("INVALID_ARGS", "--checkpoint-dir cannot be combined with --only-survived-from")

    resolved_cache_dir = validate_cache_dir(cache_dir, repo) if cache_dir is not None else None
    resolved_cp_dir = validate_cache_dir(checkpoint_dir, repo) if checkpoint_dir is not None else None
    full_run = only_survived_from is None
    cache_meta_default: dict[str, Any] = {
        "enabled": resolved_cache_dir is not None,
        "hit": False,
        "cache_key": None,
        "source_report_sha256": None,
    }

    clock = monotonic_fn if monotonic_fn is not None else _DEFAULT_MONOTONIC
    inc = list(include_globs or [])
    exc = list(exclude_globs or [])
    wp = work_parent or Path(tempfile.gettempdir())
    wp.mkdir(parents=True, exist_ok=True)
    tool_sha = _tool_sha256()

    accept_map = load_accept_file(accept_path)
    test_map, test_default = load_test_map(test_map_path)
    if not list_only and not test_cmd:
        raise ToolError("INVALID_ARGS", "--test-cmd is required unless --list is used")
    cmd_template = _split_cmd_template(test_cmd) if test_cmd else []

    file_lines, file_bytes, scope_meta, ctx_bundle = _discover_scope(
        repo,
        scope_kind=scope_kind,
        base_ref=base_ref,
        target_ref=target_ref,
        patch_path=patch_path,
        explicit_files=explicit_files,
        include_globs=inc,
        exclude_globs=exc,
        include_untracked=include_untracked,
    )
    scope_meta["qualname_filter"] = list(q_filters)

    all_mutants: list[MutantCandidate] = []
    skipped_nodes = 0
    invalid_count = 0
    for rel in sorted(file_lines):
        m_list, sk, inv = collect_mutants_for_file(rel, file_bytes[rel], file_lines[rel])
        all_mutants.extend(m_list)
        skipped_nodes += sk
        invalid_count += inv

    touched_qn, qn_counts = discover_changed_qualnames(all_mutants)
    scope_meta["touched_qualnames"] = touched_qn
    scope_meta["qualname_counts"] = qn_counts

    full_catalog_ids = {m.id for m in all_mutants}
    if q_filters:
        selected_mutants = [m for m in all_mutants if _matches_qualname(m.qualname, q_filters)]
        if not selected_mutants:
            return 2, _build_report(
                tool_sha=tool_sha,
                mode=("list" if list_only else "run"),
                scope=scope_meta,
                baseline={"executed": False, "rc": None, "elapsed_sec": 0.0, "timed_out": False, "cmd": []},
                mutants_records=[],
                skipped_nodes=skipped_nodes,
                invalid_count=invalid_count,
                stale_accepted=[],
                unnecessary_accepted=[],
                out_of_scope_accepted=[],
                exit_code=2,
                verdict="ERROR",
                reason="QUALNAME_UNMATCHED",
                full_run=full_run,
                workers=resolved_workers,
                cache=cache_meta_default,
            )
    else:
        selected_mutants = all_mutants

    selected_ids = {m.id for m in selected_mutants}
    stale_accepted = sorted(mid for mid in accept_map if mid not in full_catalog_ids)
    out_of_scope_accepted = sorted(mid for mid in accept_map if mid in full_catalog_ids and mid not in selected_ids)
    if stale_accepted:
        return 2, _build_report(
            tool_sha=tool_sha,
            mode=("list" if list_only else "run"),
            scope=scope_meta,
            baseline={"executed": False, "rc": None, "elapsed_sec": 0.0, "timed_out": False, "cmd": []},
            mutants_records=[_listed_record(m, accept_map) for m in selected_mutants],
            skipped_nodes=skipped_nodes,
            invalid_count=invalid_count,
            stale_accepted=stale_accepted,
            unnecessary_accepted=[],
            out_of_scope_accepted=out_of_scope_accepted,
            exit_code=2,
            verdict="ERROR",
            reason="ACCEPT_STALE_ENTRIES",
            full_run=full_run,
            workers=resolved_workers,
            cache=cache_meta_default,
        )

    # Resolve --test-map early so unmapped files fail closed before executing baseline
    file_tests: dict[str, list[str]] = {}
    if test_map_path is not None:
        for rel in sorted({m.file for m in selected_mutants}):
            file_tests[rel] = resolve_tests_for_file(rel, test_map, test_default)

    if len(selected_mutants) > max_mutants:
        return 2, _build_report(
            tool_sha=tool_sha,
            mode=("list" if list_only else "run"),
            scope=scope_meta,
            baseline={"executed": False, "rc": None, "elapsed_sec": 0.0, "timed_out": False, "cmd": []},
            mutants_records=[_listed_record(m, accept_map) for m in selected_mutants],
            skipped_nodes=skipped_nodes,
            invalid_count=invalid_count,
            stale_accepted=[],
            unnecessary_accepted=[],
            out_of_scope_accepted=out_of_scope_accepted,
            exit_code=2,
            verdict="ERROR",
            reason="MUTANT_CAP_EXCEEDED",
            full_run=full_run,
            workers=resolved_workers,
            cache=cache_meta_default,
        )

    if invalid_count > 0:
        return 2, _build_report(
            tool_sha=tool_sha,
            mode=("list" if list_only else "run"),
            scope=scope_meta,
            baseline={"executed": False, "rc": None, "elapsed_sec": 0.0, "timed_out": False, "cmd": []},
            mutants_records=[_listed_record(m, accept_map) for m in selected_mutants],
            skipped_nodes=skipped_nodes,
            invalid_count=invalid_count,
            stale_accepted=[],
            unnecessary_accepted=[],
            out_of_scope_accepted=out_of_scope_accepted,
            exit_code=2,
            verdict="ERROR",
            reason="MUTANT_SYNTAX_INVALID",
            full_run=full_run,
            workers=resolved_workers,
            cache=cache_meta_default,
        )

    if list_only:
        records = [_listed_record(m, accept_map) for m in selected_mutants]
        return 0, _build_report(
            tool_sha=tool_sha,
            mode="list",
            scope=scope_meta,
            baseline={"executed": False, "rc": None, "elapsed_sec": 0.0, "timed_out": False, "cmd": []},
            mutants_records=records,
            skipped_nodes=skipped_nodes,
            invalid_count=0,
            stale_accepted=[],
            unnecessary_accepted=[],
            out_of_scope_accepted=out_of_scope_accepted,
            exit_code=0,
            verdict="PASS",
            reason="LIST_OK",
            full_run=full_run,
            workers=resolved_workers,
            cache=cache_meta_default,
        )

    if only_survived_from is not None:
        survived_filter = load_survived_from_file(
            only_survived_from,
            expected_base_oid=scope_meta["base_oid"],
            expected_scope_kind=scope_kind,
            expected_changed_files=scope_meta["changed_files"],
            expected_qualname_filter=q_filters,
            expected_tool_sha=tool_sha,
            full_catalog_ids=full_catalog_ids,
        )
        selected_mutants = [m for m in selected_mutants if m.id in survived_filter]

    if not selected_mutants:
        return 0, _build_report(
            tool_sha=tool_sha,
            mode="run",
            scope=scope_meta,
            baseline={"executed": False, "rc": None, "elapsed_sec": 0.0, "timed_out": False, "cmd": []},
            mutants_records=[],
            skipped_nodes=skipped_nodes,
            invalid_count=0,
            stale_accepted=[],
            unnecessary_accepted=[],
            out_of_scope_accepted=out_of_scope_accepted,
            exit_code=0,
            verdict="PASS_NO_MUTANTS",
            reason="NO_MUTANTS",
            full_run=full_run,
            workers=resolved_workers,
            cache=cache_meta_default,
        )

    cache_key: str | None = None
    if resolved_cache_dir is not None or resolved_cp_dir is not None:
        related_sha, lock_sha = _collect_cache_context_hashes(
            repo=repo,
            scope_kind=scope_kind,
            target_ref=target_ref,
            overlay_bytes=ctx_bundle["overlay_bytes"],
            deleted_paths=ctx_bundle["deleted_paths"],
            touched_all_paths=ctx_bundle["touched_all"],
            file_tests=file_tests,
            cmd_template=cmd_template,
        )
        tmap_bytes = test_map_path.read_bytes() if test_map_path is not None else b""
        acc_bytes = accept_path.read_bytes() if accept_path is not None else b""
        cache_key = compute_cache_key(
            base_oid=scope_meta["base_oid"],
            scope_kind=scope_kind,
            author_bytes=file_bytes,
            related_files_sha=related_sha,
            qualnames=q_filters,
            test_map_bytes=tmap_bytes,
            accept_bytes=acc_bytes,
            cmd_template=cmd_template,
            max_mutants=max_mutants,
            per_mutant_timeout=per_mutant_timeout,
            timeout_mode=timeout_policy["mode"],
            timeout_factor=timeout_policy["factor"],
            timeout_constant=timeout_policy["constant"],
            memory_limit_mb=resolved_mem_mb,
            allow_timeout_dev=bool(allow_timeout_dev),
            include_globs=inc,
            exclude_globs=exc,
            tool_sha=tool_sha,
            caller_tool_sha=caller_sha_norm,
            lockfiles_sha=lock_sha,
            installed_pkgs_sha=_installed_packages_sha256(),
            encoding_env=_encoding_env_fingerprint(),
        )
    if resolved_cache_dir is not None:
        assert cache_key is not None
        cache_meta_default = {
            "enabled": True,
            "hit": False,
            "cache_key": cache_key,
            "source_report_sha256": None,
        }
        cached = _try_load_cache(resolved_cache_dir, cache_key, allow_timeout_dev=bool(allow_timeout_dev))
        if cached is not None:
            return cached[0], cached[1]

    cp_key: str | None = None
    cp_lock_path: Path | None = None
    cp_records: dict[str, dict[str, Any]] = {}
    cp_hashes: dict[str, tuple[str, str]] = {}
    if resolved_cp_dir is not None:
        assert cache_key is not None
        cp_key = compute_checkpoint_key(cache_key, tool_sha, [m.id for m in selected_mutants])
        for m in selected_mutants:
            ob = file_bytes[m.file]
            mb = ob[:m.start_byte] + m.replacement_bytes + ob[m.end_byte:]
            cp_hashes[m.id] = (_sha256_bytes(ob), _sha256_bytes(mb))
        cp_lock_path = acquire_checkpoint_lock(resolved_cp_dir, cp_key)
        cp_records = load_checkpoint_records(resolved_cp_dir, cp_key, tool_sha, cp_hashes)
    cp_meta = {
        "enabled": resolved_cp_dir is not None,
        "checkpoint_key": cp_key,
        "resumed": bool(cp_records),
        "reused_mutants": len(cp_records),
        "total_mutants": len(selected_mutants),
    }

    target_files_sorted = sorted({m.file for m in selected_mutants})
    base_tests = sorted({t for tl in file_tests.values() for t in tl}) if test_map_path is not None else None
    base_argv = _build_cmd_argv(cmd_template, base_tests)

    tuple_for_file: dict[str, tuple[str, ...]] = {
        rel: (tuple(file_tests[rel]) if test_map_path is not None else ())
        for rel in target_files_sorted
    }
    unique_tuples = sorted(set(tuple_for_file.values()))

    def _measure_baselines(
        work_dir: Path, bt_dir: Path, env_b: dict[str, str], run_start: float,
    ) -> tuple[dict[str, Any], dict[str, float], dict[tuple[str, ...], float], str | None]:
        tnet: dict[tuple[str, ...], float] = {}
        raw_els: list[float] = []
        last_rc: int | None = None
        for t_idx, tup in enumerate(unique_tuples):
            if t_idx > 0 and (clock() - run_start) > total_timeout:
                return (
                    {"executed": True, "rc": last_rc, "elapsed_sec": round(sum(raw_els), 3), "timed_out": False, "cmd": base_argv, "per_file_elapsed_sec": {}, "per_file_timeout_sec": {}},
                    {}, tnet, "TOTAL_TIMEOUT_EXCEEDED",
                )
            argv_t = _build_cmd_argv(cmd_template, list(tup))
            t0 = clock()
            br = bounded_process.run_bounded(_inject_pytest_basetemp(argv_t, bt_dir), str(work_dir), baseline_timeout, env=env_b, merge_stderr=True, memory_limit_bytes=mem_limit_bytes)
            dt = clock() - t0
            raw_els.append(dt)
            tnet[tup] = round(dt, 3)
            last_rc, last_to = br.returncode, br.timed_out
            if br.launch_error is not None or br.timed_out or br.returncode != 0:
                p_el = {rel: tnet[tuple_for_file[rel]] for rel in target_files_sorted if tuple_for_file[rel] in tnet}
                return (
                    {"executed": True, "rc": last_rc, "elapsed_sec": round(sum(raw_els), 3), "timed_out": last_to, "cmd": base_argv, "per_file_elapsed_sec": p_el, "per_file_timeout_sec": {}},
                    {}, tnet, "BASELINE_FAILED",
                )
        f_el = {rel: tnet[tuple_for_file[rel]] for rel in target_files_sorted}
        f_to = {rel: compute_dynamic_mutant_timeout(f_el[rel], **timeout_policy) for rel in target_files_sorted}
        return (
            {"executed": True, "rc": last_rc, "elapsed_sec": round(sum(raw_els), 3), "timed_out": False, "cmd": base_argv, "per_file_elapsed_sec": f_el, "per_file_timeout_sec": f_to},
            f_to, tnet, None,
        )

    def _confirm_timed_out(
        work_dir: Path, bt_dir: Path, env_c: dict[str, str], run_start: float,
        b_info: dict[str, Any], indices: list[int],
        raw_res: list[tuple[bounded_process.BoundedResult, float] | None],
        c_flags: list[bool], c_tos: list[float | None], c_fbs: list[float | None],
        f_to: dict[str, float], tnet: dict[tuple[str, ...], float], orig_shas: dict[str, str],
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        fresh_net: dict[tuple[str, ...], float] = {}
        slow: list[dict[str, Any]] = []

        def _es() -> dict[str, Any]:
            return {"detected": bool(slow), "threshold": ENV_SLOW_RATIO_THRESHOLD, "triggered_tuples": slow}

        def _perr(cutoff: int, reason_c: str, mark_nr: bool) -> dict[str, Any]:
            recs: list[dict[str, Any]] = []
            unnec: list[str] = []
            for j, mj in enumerate(selected_mutants):
                cj = cp_records.get(mj.id)
                if cj is not None:
                    recs.append(cj)
                    if cj["status"] in ("CAUGHT", "CAUGHT_TIMEOUT") and mj.id in accept_map:
                        unnec.append(mj.id)
                elif j < cutoff:
                    rj = raw_res[j]
                    assert rj is not None
                    recs.append(_mutant_record(mj, rj[0], rj[1], accept_map, unnec, retried_single_threaded=c_flags[j], effective_timeout_sec=f_to[mj.file], timeout_confirmed=c_flags[j], confirm_timeout_sec=c_tos[j], fresh_baseline_sec=c_fbs[j]))
                elif mark_nr:
                    recs.append(_listed_record(mj, accept_map, status="NOT_RUN"))
            return _build_report(
                tool_sha=tool_sha, mode="run", scope=scope_meta, baseline=b_info,
                mutants_records=recs, skipped_nodes=skipped_nodes, invalid_count=0,
                stale_accepted=[], unnecessary_accepted=sorted(unnec),
                out_of_scope_accepted=out_of_scope_accepted, exit_code=2, verdict="ERROR",
                reason=reason_c, full_run=full_run, workers=resolved_workers,
                cache=cache_meta_default, checkpoint=cp_meta, timeout_policy=timeout_policy, env_slow=_es(),
            )

        for idx in indices:
            m = selected_mutants[idx]
            item = raw_res[idx]
            assert item is not None
            if not item[0].timed_out:
                continue
            if (clock() - run_start) > total_timeout:
                return _es(), _perr(idx, "TOTAL_TIMEOUT_EXCEEDED", True)
            tup = tuple_for_file[m.file]
            if tup not in fresh_net:
                fb_argv = _build_cmd_argv(cmd_template, list(tup))
                fb0 = clock()
                fb_res = bounded_process.run_bounded(_inject_pytest_basetemp(fb_argv, bt_dir), str(work_dir), baseline_timeout, env=env_c, merge_stderr=True, memory_limit_bytes=mem_limit_bytes)
                fb_el = round(clock() - fb0, 3)
                if fb_res.launch_error is not None or fb_res.timed_out or fb_res.returncode != 0:
                    return _es(), _perr(idx, "BASELINE_FAILED", True)
                fresh_net[tup] = fb_el
                o_net = tnet[tup]
                if o_net > 0.0 and (fb_el / o_net) >= ENV_SLOW_RATIO_THRESHOLD:
                    slow.append({"tests": list(tup), "initial_sec": o_net, "fresh_sec": fb_el, "ratio": round(fb_el / o_net, 3)})
                if (clock() - run_start) > total_timeout:
                    return _es(), _perr(idx, "TOTAL_TIMEOUT_EXCEEDED", True)
            c_to = compute_confirm_timeout(f_to[m.file], fresh_net[tup], **timeout_policy)
            tp = work_dir / m.file
            ob = file_bytes[m.file]
            m_argv = _inject_pytest_basetemp(_build_cmd_argv(cmd_template, file_tests[m.file] if test_map_path is not None else None), bt_dir)
            r0 = clock()
            try:
                tp.write_bytes(ob[:m.start_byte] + m.replacement_bytes + ob[m.end_byte:])
                r_res = bounded_process.run_bounded(m_argv, str(work_dir), c_to, env=env_c, merge_stderr=True, memory_limit_bytes=mem_limit_bytes)
            finally:
                tp.write_bytes(ob)
                if _sha256_bytes(tp.read_bytes()) != orig_shas[m.file]:
                    raise ToolError("RESTORE_FAILED", f"failed to restore {m.file} during timeout recheck")
            r_el = round(clock() - r0, 3)
            if r_res.launch_error is not None:
                return _es(), _perr(idx, "TEST_LAUNCH_ERROR", False)
            raw_res[idx], c_flags[idx], c_tos[idx], c_fbs[idx] = (r_res, r_el), True, c_to, fresh_net[tup]
            if resolved_cp_dir is not None:
                assert cp_key is not None
                rec_c = _mutant_record(m, r_res, r_el, accept_map, [], retried_single_threaded=True, effective_timeout_sec=f_to[m.file], timeout_confirmed=True, confirm_timeout_sec=c_to, fresh_baseline_sec=fresh_net[tup])
                append_checkpoint_record(resolved_cp_dir, cp_key, mutant_id=m.id, original_sha256=cp_hashes[m.id][0], mutated_sha256=cp_hashes[m.id][1], record=rec_c)
        return _es(), None

    try:
        # Sequential fast path (workers == 1 or 1 mutant) keeps identical clock() call counts
        if resolved_workers == 1 or len(selected_mutants) == 1:
            iso_dir: Path | None = None
            seq_tmp_dir: Path | None = None
            try:
                iso_dir = prepare_isolated_copy(
                    repo, wp,
                    scope_kind=scope_kind,
                    base_ref=base_ref,
                    target_ref=target_ref,
                    patch_path=patch_path,
                    preserve_git=preserve_git,
                )
                seq_tmp_dir = Path(tempfile.mkdtemp(prefix="hhai-mutate-tmp-", dir=str(wp)))
                run_env = os.environ.copy()
                run_env["TEMP"] = str(seq_tmp_dir)
                run_env["TMP"] = str(seq_tmp_dir)
                run_env["TMPDIR"] = str(seq_tmp_dir)
                run_env["PYTHONDONTWRITEBYTECODE"] = "1"
                seq_bt_dir = seq_tmp_dir / "bt"
                seq_bt_dir.mkdir(parents=True, exist_ok=True)
                base_argv_seq = _inject_pytest_basetemp(base_argv, seq_bt_dir)
                run_start = clock()
                orig_shas = {rel: _sha256_bytes((iso_dir / rel).read_bytes()) for rel in target_files_sorted}
                baseline_info, file_timeout, tuple_net, base_err = _measure_baselines(iso_dir, seq_bt_dir, run_env, run_start)
                if base_err is not None:
                    records = [_listed_record(m, accept_map, status="NOT_RUN") for m in selected_mutants]
                    return 2, _build_report(
                        tool_sha=tool_sha,
                        mode="run",
                        scope=scope_meta,
                        baseline=baseline_info,
                        mutants_records=records,
                        skipped_nodes=skipped_nodes,
                        invalid_count=0,
                        stale_accepted=[],
                        unnecessary_accepted=[],
                        out_of_scope_accepted=out_of_scope_accepted,
                        exit_code=2,
                        verdict="ERROR",
                        reason=base_err,
                        full_run=full_run,
                        workers=resolved_workers,
                        cache=cache_meta_default,
                        checkpoint=cp_meta,
                        timeout_policy=timeout_policy,
                    )

                records = []
                unnecessary_accepted: list[str] = []
                seq_raw: list[tuple[bounded_process.BoundedResult, float] | None] = [None] * len(selected_mutants)
                seq_timed_out: list[int] = []
                for idx, m in enumerate(selected_mutants):
                    cached_rec = cp_records.get(m.id)
                    if cached_rec is not None:
                        records.append(cached_rec)
                        if cached_rec["status"] in ("CAUGHT", "CAUGHT_TIMEOUT") and m.id in accept_map:
                            unnecessary_accepted.append(m.id)
                        continue
                    if (clock() - run_start) > total_timeout:
                        for rem in selected_mutants[idx:]:
                            records.append(_listed_record(rem, accept_map, status="NOT_RUN"))
                        return 2, _build_report(
                            tool_sha=tool_sha,
                            mode="run",
                            scope=scope_meta,
                            baseline=baseline_info,
                            mutants_records=records,
                            skipped_nodes=skipped_nodes,
                            invalid_count=0,
                            stale_accepted=[],
                            unnecessary_accepted=sorted(unnecessary_accepted),
                            out_of_scope_accepted=out_of_scope_accepted,
                            exit_code=2,
                            verdict="ERROR",
                            reason="TOTAL_TIMEOUT_EXCEEDED",
                            full_run=full_run,
                            workers=resolved_workers,
                            cache=cache_meta_default,
                            checkpoint=cp_meta,
                        )

                    target_path = iso_dir / m.file
                    orig_bytes = file_bytes[m.file]
                    mut_bytes = orig_bytes[:m.start_byte] + m.replacement_bytes + orig_bytes[m.end_byte:]
                    m_tests = file_tests[m.file] if test_map_path is not None else None
                    m_argv = _inject_pytest_basetemp(_build_cmd_argv(cmd_template, m_tests), seq_bt_dir)
                    m0 = clock()
                    try:
                        target_path.write_bytes(mut_bytes)
                        m_res = bounded_process.run_bounded(m_argv, str(iso_dir), file_timeout[m.file], env=run_env, merge_stderr=True, memory_limit_bytes=mem_limit_bytes)
                    finally:
                        target_path.write_bytes(orig_bytes)
                        if _sha256_bytes(target_path.read_bytes()) != orig_shas[m.file]:
                            raise ToolError("RESTORE_FAILED", f"failed to restore {m.file} in isolated copy")
                    m_elapsed = round(clock() - m0, 3)

                    if m_res.launch_error is not None:
                        return 2, _build_report(
                            tool_sha=tool_sha,
                            mode="run",
                            scope=scope_meta,
                            baseline=baseline_info,
                            mutants_records=records,
                            skipped_nodes=skipped_nodes,
                            invalid_count=0,
                            stale_accepted=[],
                            unnecessary_accepted=sorted(unnecessary_accepted),
                            out_of_scope_accepted=out_of_scope_accepted,
                            exit_code=2,
                            verdict="ERROR",
                            reason="TEST_LAUNCH_ERROR",
                            full_run=full_run,
                            workers=resolved_workers,
                            cache=cache_meta_default,
                            checkpoint=cp_meta,
                        )
                    seq_raw[idx] = (m_res, m_elapsed)
                    if m_res.timed_out:
                        seq_timed_out.append(idx)
                    rec = _mutant_record(m, m_res, m_elapsed, accept_map, unnecessary_accepted, effective_timeout_sec=file_timeout[m.file])
                    records.append(rec)
                    if resolved_cp_dir is not None and not m_res.timed_out:
                        assert cp_key is not None
                        append_checkpoint_record(
                            resolved_cp_dir,
                            cp_key,
                            mutant_id=m.id,
                            original_sha256=cp_hashes[m.id][0],
                            mutated_sha256=cp_hashes[m.id][1],
                            record=rec,
                        )

                seq_env_slow: dict[str, Any] | None = None
                if seq_timed_out:
                    seq_cf, seq_ct, seq_fb = [False] * len(selected_mutants), [None] * len(selected_mutants), [None] * len(selected_mutants)
                    seq_env_slow, seq_cerr = _confirm_timed_out(iso_dir, seq_bt_dir, run_env, run_start, baseline_info, seq_timed_out, seq_raw, seq_cf, seq_ct, seq_fb, file_timeout, tuple_net, orig_shas)
                    if seq_cerr is not None:
                        return 2, seq_cerr
                    unnecessary_accepted = []
                    for ci, cm in enumerate(selected_mutants):
                        cr = seq_raw[ci]
                        if cr is None:
                            if records[ci]["status"] in ("CAUGHT", "CAUGHT_TIMEOUT") and cm.id in accept_map:
                                unnecessary_accepted.append(cm.id)
                            continue
                        records[ci] = _mutant_record(cm, cr[0], cr[1], accept_map, unnecessary_accepted, retried_single_threaded=seq_cf[ci], effective_timeout_sec=file_timeout[cm.file], timeout_confirmed=seq_cf[ci], confirm_timeout_sec=seq_ct[ci], fresh_baseline_sec=seq_fb[ci])

                survived_cnt = sum(1 for r in records if r["status"] == "SURVIVED")
                timeout_cnt = sum(1 for r in records if r["status"] == "CAUGHT_TIMEOUT")
                exit_code, verdict, reason = _resolve_mutation_outcome(
                    survived_cnt=survived_cnt,
                    timeout_cnt=timeout_cnt,
                    allow_timeout_dev=bool(allow_timeout_dev),
                )
                rep = _build_report(
                    tool_sha=tool_sha,
                    mode="run",
                    scope=scope_meta,
                    baseline=baseline_info,
                    mutants_records=records,
                    skipped_nodes=skipped_nodes,
                    invalid_count=0,
                    stale_accepted=[],
                    unnecessary_accepted=sorted(unnecessary_accepted),
                    out_of_scope_accepted=out_of_scope_accepted,
                    exit_code=exit_code,
                    verdict=verdict,
                    reason=reason,
                    full_run=full_run,
                    workers=resolved_workers,
                    cache=cache_meta_default,
                    checkpoint=cp_meta,
                    timeout_policy=timeout_policy,
                    memory_limit_mb=resolved_mem_mb,
                    env_slow=seq_env_slow,
                )
                if resolved_cache_dir is not None and cache_key is not None:
                    src_sha = _store_cache(resolved_cache_dir, cache_key, rep)
                    rep["cache"] = {"enabled": True, "hit": False, "cache_key": cache_key, "source_report_sha256": src_sha}
                return exit_code, rep
            finally:
                if iso_dir is not None:
                    _force_rmtree(iso_dir)
                if seq_tmp_dir is not None:
                    _force_rmtree(seq_tmp_dir)

        # Parallel worker pool (workers > 1 and len(selected_mutants) > 1)
        pending_indices = [idx for idx, m in enumerate(selected_mutants) if m.id not in cp_records]
        num_workers = min(resolved_workers, max(1, len(pending_indices)))
        pool_root = Path(tempfile.mkdtemp(prefix="hhai-mutate-pool-", dir=str(wp)))
        run_start = clock()
        state_lock = threading.Lock()
        try:
            work_dirs: list[Path] = []
            tmp_dirs: list[Path] = []
            slot_envs: list[dict[str, str]] = []

            def _make_slot(idx: int) -> None:
                t_dir = pool_root / f"tmp_w{idx}"
                t_dir.mkdir(parents=True, exist_ok=True)
                bt_dir = t_dir / "bt"
                bt_dir.mkdir(parents=True, exist_ok=True)
                w_dir = prepare_isolated_copy(
                    repo, pool_root,
                    scope_kind=scope_kind,
                    base_ref=base_ref,
                    target_ref=target_ref,
                    patch_path=patch_path,
                    preserve_git=preserve_git,
                )
                env_s = os.environ.copy()
                env_s["TEMP"] = str(t_dir)
                env_s["TMP"] = str(t_dir)
                env_s["TMPDIR"] = str(t_dir)
                env_s["PYTHONDONTWRITEBYTECODE"] = "1"
                work_dirs.append(w_dir)
                tmp_dirs.append(t_dir)
                slot_envs.append(env_s)

            _make_slot(0)
            orig_shas = {rel: _sha256_bytes((work_dirs[0] / rel).read_bytes()) for rel in target_files_sorted}
            baseline_info, file_timeout, tuple_net, base_err = _measure_baselines(work_dirs[0], tmp_dirs[0] / "bt", slot_envs[0], run_start)
            if base_err is not None:
                records = [_listed_record(m, accept_map, status="NOT_RUN") for m in selected_mutants]
                return 2, _build_report(
                    tool_sha=tool_sha,
                    mode="run",
                    scope=scope_meta,
                    baseline=baseline_info,
                    mutants_records=records,
                    skipped_nodes=skipped_nodes,
                    invalid_count=0,
                    stale_accepted=[],
                    unnecessary_accepted=[],
                    out_of_scope_accepted=out_of_scope_accepted,
                    exit_code=2,
                    verdict="ERROR",
                    reason=base_err,
                    full_run=full_run,
                    workers=resolved_workers,
                    cache=cache_meta_default,
                    checkpoint=cp_meta,
                    timeout_policy=timeout_policy,
                )

            raw_results: list[tuple[bounded_process.BoundedResult, float] | None] = [None] * len(selected_mutants)
            retried_flags: list[bool] = [False] * len(selected_mutants)
            confirm_timeouts: list[float | None] = [None] * len(selected_mutants)
            fresh_baselines: list[float | None] = [None] * len(selected_mutants)
            abort_errors: list[tuple[str, str]] = []
            abort_event = threading.Event()

            if pending_indices:
                for slot_idx in range(1, num_workers):
                    _make_slot(slot_idx)

                slot_queue: queue.Queue[int] = queue.Queue()
                for slot_idx in range(num_workers):
                    slot_queue.put(slot_idx)

                def _now_locked() -> float:
                    with state_lock:
                        return clock()

                def _run_slot(idx: int, m: MutantCandidate) -> None:
                    if abort_event.is_set():
                        return
                    if (_now_locked() - run_start) > total_timeout:
                        with state_lock:
                            abort_errors.append(("TOTAL_TIMEOUT_EXCEEDED", "total timeout exceeded"))
                            abort_event.set()
                        return
                    slot_id = slot_queue.get()
                    try:
                        if abort_event.is_set():
                            return
                        if (_now_locked() - run_start) > total_timeout:
                            with state_lock:
                                abort_errors.append(("TOTAL_TIMEOUT_EXCEEDED", "total timeout exceeded"))
                                abort_event.set()
                            return
                        w_dir = work_dirs[slot_id]
                        target_path = w_dir / m.file
                        orig_bytes = file_bytes[m.file]
                        mut_bytes = orig_bytes[:m.start_byte] + m.replacement_bytes + orig_bytes[m.end_byte:]
                        m_tests = file_tests[m.file] if test_map_path is not None else None
                        m_argv = _inject_pytest_basetemp(_build_cmd_argv(cmd_template, m_tests), tmp_dirs[slot_id] / "bt")
                        m0 = _now_locked()
                        restore_failed = False
                        try:
                            target_path.write_bytes(mut_bytes)
                            m_res = bounded_process.run_bounded(
                                m_argv, str(w_dir), file_timeout[m.file], env=slot_envs[slot_id], merge_stderr=True, memory_limit_bytes=mem_limit_bytes
                            )
                        finally:
                            target_path.write_bytes(orig_bytes)
                            if _sha256_bytes(target_path.read_bytes()) != orig_shas[m.file]:
                                with state_lock:
                                    abort_errors.append(("RESTORE_FAILED", f"failed to restore {m.file} in worker {slot_id}"))
                                    abort_event.set()
                                restore_failed = True
                        if restore_failed:
                            return
                        m_elapsed = round(_now_locked() - m0, 3)
                        if m_res.launch_error is not None:
                            with state_lock:
                                abort_errors.append(("TEST_LAUNCH_ERROR", f"launch failed for {m.id}: {m_res.launch_error}"))
                                abort_event.set()
                            return
                        with state_lock:
                            raw_results[idx] = (m_res, m_elapsed)
                            if resolved_cp_dir is not None and cp_key is not None and not m_res.timed_out:
                                dummy_unnec: list[str] = []
                                rec_now = _mutant_record(m, m_res, m_elapsed, accept_map, dummy_unnec, effective_timeout_sec=file_timeout[m.file])
                                append_checkpoint_record(
                                    resolved_cp_dir,
                                    cp_key,
                                    mutant_id=m.id,
                                    original_sha256=cp_hashes[m.id][0],
                                    mutated_sha256=cp_hashes[m.id][1],
                                    record=rec_now,
                                )
                    finally:
                        slot_queue.put(slot_id)

                with ThreadPoolExecutor(max_workers=num_workers) as pool:
                    futs = [pool.submit(_run_slot, idx, selected_mutants[idx]) for idx in pending_indices]
                    for fut in futs:
                        fut.result()

            if abort_errors:
                codes = {c for c, _ in abort_errors}
                if "RESTORE_FAILED" in codes:
                    detail = next(d for c, d in abort_errors if c == "RESTORE_FAILED")
                    raise ToolError("RESTORE_FAILED", detail)
                reason_err = "TOTAL_TIMEOUT_EXCEEDED" if "TOTAL_TIMEOUT_EXCEEDED" in codes else "TEST_LAUNCH_ERROR"
                partial_records: list[dict[str, Any]] = []
                partial_unnec: list[str] = []
                for idx, m in enumerate(selected_mutants):
                    cached_rec = cp_records.get(m.id)
                    if cached_rec is not None:
                        partial_records.append(cached_rec)
                        if cached_rec["status"] in ("CAUGHT", "CAUGHT_TIMEOUT") and m.id in accept_map:
                            partial_unnec.append(m.id)
                        continue
                    item = raw_results[idx]
                    if item is None:
                        if reason_err == "TOTAL_TIMEOUT_EXCEEDED":
                            partial_records.append(_listed_record(m, accept_map, status="NOT_RUN"))
                    else:
                        partial_records.append(_mutant_record(m, item[0], item[1], accept_map, partial_unnec))
                return 2, _build_report(
                    tool_sha=tool_sha,
                    mode="run",
                    scope=scope_meta,
                    baseline=baseline_info,
                    mutants_records=partial_records,
                    skipped_nodes=skipped_nodes,
                    invalid_count=0,
                    stale_accepted=[],
                    unnecessary_accepted=sorted(partial_unnec),
                    out_of_scope_accepted=out_of_scope_accepted,
                    exit_code=2,
                    verdict="ERROR",
                    reason=reason_err,
                    full_run=full_run,
                    workers=resolved_workers,
                    cache=cache_meta_default,
                    checkpoint=cp_meta,
                )

            # N1: Unified single-threaded timeout confirmation phase
            pool_env_slow, pool_cerr = _confirm_timed_out(work_dirs[0], tmp_dirs[0] / "bt", slot_envs[0], run_start, baseline_info, pending_indices, raw_results, retried_flags, confirm_timeouts, fresh_baselines, file_timeout, tuple_net, orig_shas)
            if pool_cerr is not None:
                return 2, pool_cerr

            records = []
            unnecessary_accepted = []
            for idx, m in enumerate(selected_mutants):
                cached_rec = cp_records.get(m.id)
                if cached_rec is not None:
                    records.append(cached_rec)
                    if cached_rec["status"] in ("CAUGHT", "CAUGHT_TIMEOUT") and m.id in accept_map:
                        unnecessary_accepted.append(m.id)
                    continue
                item = raw_results[idx]
                assert item is not None
                records.append(
                    _mutant_record(m, item[0], item[1], accept_map, unnecessary_accepted, retried_single_threaded=retried_flags[idx], effective_timeout_sec=file_timeout[m.file], timeout_confirmed=retried_flags[idx], confirm_timeout_sec=confirm_timeouts[idx], fresh_baseline_sec=fresh_baselines[idx])
                )

            survived_cnt = sum(1 for r in records if r["status"] == "SURVIVED")
            timeout_cnt = sum(1 for r in records if r["status"] == "CAUGHT_TIMEOUT")
            exit_code, verdict, reason = _resolve_mutation_outcome(
                survived_cnt=survived_cnt,
                timeout_cnt=timeout_cnt,
                allow_timeout_dev=bool(allow_timeout_dev),
            )
            rep = _build_report(
                tool_sha=tool_sha,
                mode="run",
                scope=scope_meta,
                baseline=baseline_info,
                mutants_records=records,
                skipped_nodes=skipped_nodes,
                invalid_count=0,
                stale_accepted=[],
                unnecessary_accepted=sorted(unnecessary_accepted),
                out_of_scope_accepted=out_of_scope_accepted,
                exit_code=exit_code,
                verdict=verdict,
                reason=reason,
                full_run=full_run,
                workers=resolved_workers,
                cache=cache_meta_default,
                checkpoint=cp_meta,
                timeout_policy=timeout_policy,
                memory_limit_mb=resolved_mem_mb,
                env_slow=pool_env_slow,
            )
            if resolved_cache_dir is not None and cache_key is not None:
                src_sha = _store_cache(resolved_cache_dir, cache_key, rep)
                rep["cache"] = {"enabled": True, "hit": False, "cache_key": cache_key, "source_report_sha256": src_sha}
            return exit_code, rep
        finally:
            _force_rmtree(pool_root)
    finally:
        if cp_lock_path is not None:
            cp_lock_path.unlink(missing_ok=True)


def _resolve_mutation_outcome(
    *,
    survived_cnt: int,
    timeout_cnt: int,
    allow_timeout_dev: bool,
) -> tuple[int, str, str]:
    """Fail closed on any caught_timeout by default (C2); dev flag never prints PASS."""
    if survived_cnt > 0 and timeout_cnt > 0:
        return 1, "FAIL", "MUTANTS_SURVIVED_AND_TIMEOUT"
    if survived_cnt > 0:
        return 1, "FAIL", "MUTANTS_SURVIVED"
    if timeout_cnt > 0:
        if allow_timeout_dev:
            return 0, "TIMEOUT_ALLOWED_DEV", "TIMEOUT_ALLOWED_DEV"
        return 1, "FAIL", "MUTANTS_CAUGHT_TIMEOUT"
    return 0, "PASS", "OK"


def _listed_record(
    m: MutantCandidate,
    accept_map: dict[str, tuple[str, str]],
    *,
    status: str = "LISTED",
) -> dict[str, Any]:
    acc = accept_map.get(m.id)
    return {
        "id": m.id,
        "display_id": m.display_id,
        "file": m.file,
        "qualname": m.qualname,
        "lineno": m.lineno,
        "end_lineno": m.end_lineno,
        "col_offset": m.col_offset,
        "op": m.op,
        "original": m.original,
        "mutated": m.mutated,
        "status": status,
        "rc": None,
        "elapsed_sec": None,
        "retried_single_threaded": False,
        "effective_timeout_sec": None,
        "timeout_confirmed": False,
        "confirm_timeout_sec": None,
        "risk_flags": list(m.risk_flags),
        "fresh_baseline_sec": None,
        "memory_limit_exceeded": None,
        "peak_memory_bytes": None,
        "accept_reason": acc[0] if acc else None,
        "accept_batch": acc[1] if acc else None,
    }


def _build_report(
    *,
    tool_sha: str,
    mode: str,
    scope: dict[str, Any],
    baseline: dict[str, Any],
    mutants_records: list[dict[str, Any]],
    skipped_nodes: int,
    invalid_count: int,
    stale_accepted: list[str],
    unnecessary_accepted: list[str],
    out_of_scope_accepted: list[str] | None = None,
    exit_code: int,
    verdict: str,
    reason: str,
    full_run: bool = True,
    workers: int = 1,
    cache: dict[str, Any] | None = None,
    checkpoint: dict[str, Any] | None = None,
    timeout_policy: dict[str, Any] | None = None,
    env_slow: dict[str, Any] | None = None,
    memory_limit_mb: int = DEFAULT_MUTANT_MEMORY_LIMIT_MB,
) -> dict[str, Any]:
    caught = sum(1 for r in mutants_records if r["status"] == "CAUGHT")
    caught_timeout = sum(1 for r in mutants_records if r["status"] == "CAUGHT_TIMEOUT")
    survived = sum(1 for r in mutants_records if r["status"] == "SURVIVED")
    accepted = sum(1 for r in mutants_records if r["status"] == "ACCEPTED")
    mem_exc_ids = [r["id"] for r in mutants_records if r.get("memory_limit_exceeded") is True]
    while_step_ids = [r["id"] for r in mutants_records if "while_loop_step" in (r.get("risk_flags") or ())]
    oos = list(out_of_scope_accepted or [])
    cache_block = cache if cache is not None else {
        "enabled": False,
        "hit": False,
        "cache_key": None,
        "source_report_sha256": None,
    }
    cp_block = checkpoint if checkpoint is not None else {
        "enabled": False,
        "checkpoint_key": None,
        "resumed": False,
        "reused_mutants": 0,
        "total_mutants": 0,
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": TOOL_NAME,
        "tool_version": TOOL_VERSION,
        "tool_sha256": tool_sha,
        "mode": mode,
        "full_run": bool(full_run),
        "workers": int(workers),
        "cache": cache_block,
        "checkpoint": cp_block,
        "memory_limit_mb": int(memory_limit_mb),
        "timeout_policy": timeout_policy if timeout_policy is not None else resolve_timeout_policy(),
        "env_slow": env_slow if env_slow is not None else {
            "detected": False,
            "threshold": ENV_SLOW_RATIO_THRESHOLD,
            "triggered_tuples": [],
        },
        "scope": scope,
        "baseline": baseline,
        "summary": {
            "total": len(mutants_records),
            "caught": caught,
            "caught_timeout": caught_timeout,
            "survived": survived,
            "accepted": accepted,
            "invalid": invalid_count,
            "memory_limit_exceeded_count": len(mem_exc_ids),
            "memory_limit_exceeded_ids": mem_exc_ids,
            "while_loop_step_count": len(while_step_ids),
            "while_loop_step_ids": while_step_ids,
            "skipped_nodes": skipped_nodes,
            "stale_accepted_count": len(stale_accepted),
            "unnecessary_accepted_count": len(unnecessary_accepted),
            "out_of_scope_accepted_count": len(oos),
            "full_run": bool(full_run),
            "exit_code": exit_code,
            "verdict": verdict,
            "reason": reason,
        },
        "stale_accepted": stale_accepted,
        "unnecessary_accepted": unnecessary_accepted,
        "out_of_scope_accepted": oos,
        "mutants": mutants_records,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Deterministic diff-line AST mutation tool (TD-134/TD-144a)")
    ap.add_argument("--repo", default=".", help="Repository root path (default: .)")
    scope_grp = ap.add_mutually_exclusive_group()
    scope_grp.add_argument("--base", help="Base git ref/commit for diff scope")
    scope_grp.add_argument("--patch", help="Unified diff patch file for scope")
    scope_grp.add_argument("--files", nargs="+", help="Explicit Python source file paths")
    ap.add_argument("--target", help="Target git ref/commit when using --base (default: working tree)")
    ap.add_argument("--include-glob", action="append", default=[], help="Glob pattern(s) of Python files to include")
    ap.add_argument("--exclude-glob", action="append", default=[], help="Glob pattern(s) of Python files to exclude")
    ap.add_argument("--qualname", action="append", default=[], help="Glob pattern(s) of qualnames to filter (case-sensitive)")
    ap.add_argument("--no-untracked", action="store_true", help="Do not include untracked .py files in working-tree diff")
    ap.add_argument("--list", action="store_true", dest="list_only", help="Dry-run: list mutants without running tests")
    ap.add_argument("--test-cmd", help="Test command template (supports {python} and {tests})")
    ap.add_argument("--test-map", help="JSON mapping changed source paths/globs to pytest test paths")
    ap.add_argument("--accept", help="JSON file of accepted/exempt survived mutant IDs")
    ap.add_argument("--max-mutants", type=int, default=DEFAULT_MAX_MUTANTS, help="Fail-closed cap (default: 120)")
    ap.add_argument("--per-mutant-timeout", type=float, default=DEFAULT_PER_MUTANT_TIMEOUT)
    ap.add_argument("--timeout-mode", default=DEFAULT_TIMEOUT_MODE, help="Per-mutant timeout mode: dynamic or fixed (default: dynamic)")
    ap.add_argument("--timeout-factor", type=float, default=DEFAULT_TIMEOUT_FACTOR, help="Dynamic timeout multiplier on baseline net time (default: 1.5)")
    ap.add_argument("--timeout-constant", type=float, default=DEFAULT_TIMEOUT_CONSTANT, help="Dynamic timeout additive constant seconds (default: 15.0)")
    ap.add_argument("--total-timeout", type=float, default=DEFAULT_TOTAL_TIMEOUT)
    ap.add_argument("--baseline-timeout", type=float, default=DEFAULT_BASELINE_TIMEOUT)
    ap.add_argument("--mutant-memory-limit-mb", type=int, default=DEFAULT_MUTANT_MEMORY_LIMIT_MB, help="Per-process/job memory limit in MB (0 disables; default: 1024)")
    ap.add_argument("--allow-timeout-dev", action="store_true", help="Dev-only: allow caught_timeout>0 with exit 0 and verdict TIMEOUT_ALLOWED_DEV (never PASS)")
    ap.add_argument("--workers", default="1", help="Parallel worker count 1..8 or 'auto' (default: 1)")
    ap.add_argument("--only-survived-from", help="Dev-only rerun of SURVIVED mutant IDs from a prior report (sets full_run=false)")
    ap.add_argument("--cache-dir", help="External content-addressed cache directory strictly outside --repo")
    ap.add_argument("--checkpoint-dir", help="External per-mutant JSONL checkpoint/resume directory strictly outside --repo (A3)")
    ap.add_argument("--caller-tool-sha256", help="Optional 64-hex caller verifier LF SHA-256 bound into cache key")
    ap.add_argument("--json-out", help="Write schema v1 JSON report to this path")
    ap.add_argument("--work-parent", help="Directory for disposable isolated copy (default: TEMP)")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    ns = parse_args(argv)
    try:
        repo = Path(ns.repo).resolve()
        if ns.target and not ns.base:
            ns.base = "HEAD"
        if ns.patch:
            scope_kind = "patch"
        elif ns.files:
            scope_kind = "files"
        elif ns.base:
            scope_kind = "git_diff"
        else:
            raise ToolError("INVALID_ARGS", "must supply --base, --patch, or --files")

        if ns.max_mutants < 0:
            raise ToolError("INVALID_ARGS", "--max-mutants must be >= 0")

        rc, report = execute_mutation_run(
            repo=repo,
            scope_kind=scope_kind,
            base_ref=ns.base,
            target_ref=ns.target,
            patch_path=Path(ns.patch).resolve() if ns.patch else None,
            explicit_files=ns.files,
            include_globs=ns.include_glob,
            exclude_globs=ns.exclude_glob,
            include_untracked=not ns.no_untracked,
            list_only=ns.list_only,
            test_cmd=ns.test_cmd,
            test_map_path=Path(ns.test_map).resolve() if ns.test_map else None,
            accept_path=Path(ns.accept).resolve() if ns.accept else None,
            max_mutants=ns.max_mutants,
            per_mutant_timeout=ns.per_mutant_timeout,
            timeout_mode=ns.timeout_mode,
            timeout_factor=ns.timeout_factor,
            timeout_constant=ns.timeout_constant,
            total_timeout=ns.total_timeout,
            baseline_timeout=ns.baseline_timeout,
            mutant_memory_limit_mb=ns.mutant_memory_limit_mb,
            allow_timeout_dev=bool(ns.allow_timeout_dev),
            work_parent=Path(ns.work_parent).resolve() if ns.work_parent else None,
            qualnames=ns.qualname,
            workers=ns.workers,
            only_survived_from=Path(ns.only_survived_from).resolve() if ns.only_survived_from else None,
            cache_dir=Path(ns.cache_dir) if ns.cache_dir else None,
            checkpoint_dir=Path(ns.checkpoint_dir) if ns.checkpoint_dir else None,
            caller_tool_sha256=ns.caller_tool_sha256,
        )
    except ToolError as exc:
        err_report = _build_report(
            tool_sha=_tool_sha256(),
            mode=("list" if ns.list_only else "run"),
            scope={"kind": "error"},
            baseline={"executed": False, "rc": None, "elapsed_sec": 0.0, "timed_out": False, "cmd": []},
            mutants_records=[],
            skipped_nodes=0,
            invalid_count=0,
            stale_accepted=[],
            unnecessary_accepted=[],
            exit_code=2,
            verdict="ERROR",
            reason=exc.code,
            full_run=(ns.only_survived_from is None),
        )
        if ns.json_out:
            out_p = Path(ns.json_out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_bytes((json.dumps(err_report, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        print(f"DIFF_AST_MUTATE ERROR mode={'list' if ns.list_only else 'run'} total=0 caught=0 timeout=0 survived=0 accepted=0 invalid=0 reason={exc.code}")
        return 2

    if ns.json_out:
        out_p = Path(ns.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes((json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    s = report["summary"]
    label = s["verdict"] if s.get("verdict") == "TIMEOUT_ALLOWED_DEV" else ("PASS" if rc == 0 else ("FAIL" if rc == 1 else "ERROR"))
    extras = ""
    if not report.get("full_run", True):
        extras += " full_run=false"
    if (report.get("cache") or {}).get("hit"):
        extras += " cache_hit=true"
    print(
        f"DIFF_AST_MUTATE {label} mode={report['mode']} total={s['total']} "
        f"caught={s['caught']} timeout={s['caught_timeout']} survived={s['survived']} "
        f"accepted={s['accepted']} invalid={s['invalid']} reason={s['reason']}{extras}"
    )
    if s["survived"] > 0:
        for m in report["mutants"]:
            if m["status"] == "SURVIVED":
                print(
                    f"SURVIVED {m['id']} {m['display_id']} {m['file']}:{m['lineno']} "
                    f"[{m['op']}] {m['original']!r} -> {m['mutated']!r}"
                )
    if s["accepted"] > 0:
        for m in report["mutants"]:
            if m["status"] == "ACCEPTED":
                print(
                    f"ACCEPTED {m['id']} {m['display_id']} {m['file']}:{m['lineno']} "
                    f"batch={m['accept_batch']} reason={m['accept_reason']}"
                )
    if report["stale_accepted"]:
        print("STALE_ACCEPTED " + " ".join(report["stale_accepted"]))
    if report.get("out_of_scope_accepted"):
        print("OUT_OF_SCOPE_ACCEPTED " + " ".join(report["out_of_scope_accepted"]))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/rewrite_bare_returncode.py
Stdlib-only deterministic AST rewriter & checker for bare `assert *.returncode == N` (TD-161).
Outside aud_pipeline.VERIFIER_TOOLS; imports nothing from scripts/tests/ (N2).
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

_NON_PROC_CALLS: frozenset[str] = frozenset({"SimpleNamespace", "Mock", "MagicMock", "dict", "object"})
_INJECT_LINES: tuple[str, ...] = (
    "import os as _td161_os",
    "import sys as _td161_sys",
    "if _td161_os.path.dirname(_td161_os.path.abspath(__file__)) not in _td161_sys.path:",
    "    _td161_sys.path.insert(0, _td161_os.path.dirname(_td161_os.path.abspath(__file__)))",
    "from test_child_pytest_helper import assert_child_returncode  # noqa: E402",
)


class ToolError(Exception):
    """Fixed error code raised fail-closed."""


def _require(cond: bool, code: str) -> None:
    if not cond:
        raise ToolError(code)


def _has_reparse_or_symlink(path_obj: Path) -> bool:
    for cur in (path_obj, *path_obj.parents):
        try:
            st = cur.lstat()
        except OSError:
            return False
        attrs = getattr(st, "st_file_attributes", None)
        if stat.S_ISLNK(st.st_mode) or (attrs is not None and bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT)):
            return True
    return False


def _read_safe_lf_utf8(path: str | os.PathLike[str]) -> tuple[Path, str]:
    p = Path(os.fspath(path))
    _require(not _has_reparse_or_symlink(p), "INPUT_UNREADABLE")
    try:
        st = p.lstat()
    except OSError:
        raise ToolError("INPUT_MISSING") from None
    _require(stat.S_ISREG(st.st_mode), "INPUT_UNREADABLE")
    try:
        raw = p.read_bytes()
    except OSError:
        raise ToolError("INPUT_UNREADABLE") from None
    _require(not raw.startswith(b"\xef\xbb\xbf"), "INPUT_BOM")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError("INPUT_UNREADABLE") from None
    _require("\r" not in text, "INPUT_CR")
    return p, text


def find_bare_returncode_asserts(source: str, filename: str = "<input>") -> list[int]:
    """Return sorted line numbers of `assert ...returncode...` statements without a diagnostic message."""
    tree = ast.parse(source, filename=filename)
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert) and node.msg is None:
            if any(isinstance(sub, ast.Attribute) and sub.attr == "returncode" for sub in ast.walk(node.test)):
                lines.append(node.lineno)
    return sorted(set(lines))


def _is_non_proc_expr(expr: ast.AST) -> bool:
    if isinstance(expr, (ast.Dict, ast.List, ast.Tuple, ast.Set, ast.Constant)):
        return True
    if isinstance(expr, ast.Call):
        fn = expr.func
        name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
        return name in _NON_PROC_CALLS
    return False


def _collect_non_proc_vars(stmts: list[ast.stmt]) -> set[str]:
    out: set[str] = set()
    for stmt in stmts:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for node in ast.walk(stmt):
            if isinstance(node, ast.Assign) and _is_non_proc_expr(node.value):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        out.add(tgt.id)
            elif isinstance(node, ast.AnnAssign) and _is_non_proc_expr(node.value):
                if isinstance(node.target, ast.Name):
                    out.add(node.target.id)
    return out


def _classify_assert(node: ast.Assert, non_proc: set[str]) -> tuple[str, str, int | None]:
    if node.msg is not None:
        return "SKIP", "HAS_ASSERT_MSG", None
    if node.lineno != node.end_lineno:
        return "REJECT", "MULTILINE_ASSERT", None
    test = node.test
    if isinstance(test, ast.BoolOp):
        return "REJECT", "COMPOUND_BOOL_OP", None
    if not isinstance(test, ast.Compare) or len(test.ops) != 1:
        return "REJECT", "UNSUPPORTED_ASSERT_SHAPE", None
    op, right = test.ops[0], test.comparators[0]
    if isinstance(op, (ast.Is, ast.IsNot)):
        return "REJECT", "NON_INT_EXPECTED", None
    if not isinstance(op, ast.Eq):
        return "REJECT", "UNSUPPORTED_OP_NOT_EQ", None
    left = test.left
    if not (isinstance(left, ast.Attribute) and left.attr == "returncode" and isinstance(left.value, ast.Name)):
        return "REJECT", "NON_NAME_RECEIVER", None
    if not (isinstance(right, ast.Constant) and type(right.value) is int):
        return "REJECT", "NON_INT_EXPECTED", None
    if left.value.id in non_proc:
        return "REJECT", "NON_COMPLETED_PROCESS_RECEIVER", None
    return "REWRITE", left.value.id, right.value


def _has_helper_import(tree: ast.Module) -> bool:
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "test_child_pytest_helper":
            if any(a.name == "assert_child_returncode" for a in node.names):
                return True
    return False


def _import_insert_index(tree: ast.Module) -> int:
    last_imp = 0
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            break
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            last_imp = stmt.end_lineno
    if last_imp:
        return last_imp
    if tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Constant):
        return tree.body[0].end_lineno
    return 0


def rewrite_source(source: str, filename: str = "<input>") -> dict[str, Any]:
    """Deterministically rewrite single-line `assert <name>.returncode == <int>` calls."""
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError:
        raise ToolError("INPUT_SYNTAX_ERROR") from None

    lines = source.split("\n")
    mod_non_proc = _collect_non_proc_vars(tree.body)
    asserts: list[tuple[ast.Assert, set[str]]] = []

    def _visit(node: ast.AST, non_proc: set[str]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn_np = non_proc | _collect_non_proc_vars(node.body)
            for sub in node.body:
                _visit(sub, fn_np)
            return
        if isinstance(node, ast.Assert):
            if any(isinstance(sub, ast.Attribute) and sub.attr == "returncode" for sub in ast.walk(node.test)):
                asserts.append((node, non_proc))
            return
        for child in ast.iter_child_nodes(node):
            _visit(child, non_proc)

    for top in tree.body:
        _visit(top, mod_non_proc)

    rewritten: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    replacements: list[tuple[int, str]] = []

    for node, scope_np in sorted(asserts, key=lambda item: item[0].lineno):
        action, detail, expected = _classify_assert(node, scope_np)
        src_seg = lines[node.lineno - 1].strip()
        if action == "REWRITE":
            raw_line = lines[node.lineno - 1].encode("utf-8")
            repl_expr = f"assert_child_returncode({detail}, {expected})"
            new_line = (
                raw_line[:node.col_offset].decode("utf-8")
                + repl_expr
                + raw_line[node.end_col_offset:].decode("utf-8")
            )
            replacements.append((node.lineno - 1, new_line))
            rewritten.append({
                "file": filename,
                "lineno": node.lineno,
                "original": src_seg,
                "replacement": repl_expr,
            })
        elif action == "SKIP":
            skipped.append({"file": filename, "lineno": node.lineno, "reason_code": detail, "source": src_seg})
        else:
            rejected.append({"file": filename, "lineno": node.lineno, "reason_code": detail, "source": src_seg})

    for idx, new_line in replacements:
        lines[idx] = new_line

    import_injected = False
    if rewritten and not _has_helper_import(tree):
        ins_at = _import_insert_index(tree)
        lines[ins_at:ins_at] = list(_INJECT_LINES)
        import_injected = True

    new_source = "\n".join(lines)
    remaining = find_bare_returncode_asserts(new_source, filename)
    return {
        "new_source": new_source,
        "changed": new_source != source,
        "import_injected": import_injected,
        "rewritten": rewritten,
        "rejected": rejected,
        "skipped": skipped,
        "remaining_bare_lines": remaining,
    }


def process_files(paths: list[str | os.PathLike[str]], *, apply: bool) -> dict[str, Any]:
    files_modified = 0
    all_rewritten: list[dict[str, Any]] = []
    all_rejected: list[dict[str, Any]] = []
    all_skipped: list[dict[str, Any]] = []
    remaining_bare_count = 0

    for raw_path in paths:
        p, source = _read_safe_lf_utf8(raw_path)
        res = rewrite_source(source, str(p))
        all_rewritten.extend(res["rewritten"])
        all_rejected.extend(res["rejected"])
        all_skipped.extend(res["skipped"])
        if apply:
            remaining_bare_count += len(res["remaining_bare_lines"])
            if res["changed"]:
                p.write_bytes(res["new_source"].encode("utf-8"))
                files_modified += 1
        else:
            remaining_bare_count += len(find_bare_returncode_asserts(source, str(p)))

    return {
        "files_scanned": len(paths),
        "files_modified": files_modified,
        "rewritten_count": len(all_rewritten),
        "rewritten": all_rewritten,
        "rejected": all_rejected,
        "skipped": all_skipped,
        "remaining_bare_count": remaining_bare_count,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic AST rewriter for bare `assert *.returncode == N`.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--apply", action="store_true", help="Rewrite eligible assertions in place.")
    mode.add_argument("--check", action="store_true", help="Verify zero bare `assert *.returncode` remain.")
    parser.add_argument("--json-out", help="Write structured JSON report (UTF-8 LF).")
    parser.add_argument("files", nargs="+", help="Python test file paths.")
    ns = parser.parse_args(argv)

    try:
        report = process_files(ns.files, apply=ns.apply)
    except ToolError as exc:
        print(f"REWRITE_BARE_RETURNCODE FAIL {exc}")
        return 1

    if ns.json_out:
        Path(ns.json_out).write_bytes((json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    if ns.check and report["remaining_bare_count"] > 0:
        print(f"REWRITE_BARE_RETURNCODE FAIL CHECK_FAILED remaining={report['remaining_bare_count']}")
        return 1

    print(
        f"REWRITE_BARE_RETURNCODE PASS mode={'apply' if ns.apply else 'check'} "
        f"files={report['files_scanned']} rewritten={report['rewritten_count']} remaining={report['remaining_bare_count']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

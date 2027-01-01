#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified auditor pipeline CLI (TD-144b / TD-138 / TD-092 / TD-147 / TD-150 / TD-153 / TD-127 / TD-157).

Six subcommands:
  - preflight-lint : cheapest-first MAX_PATH, hygiene/Tab lint, static AST guard, --fast gate
  - env-matrix     : min-env (Linux env -i / Windows analogue), docker-linux (git archive), output-form
  - dso-pack       : SPEC_TABLES gate, --list & fast-first & --test-map guard, reproducible pack, dual Step D
  - ablate         : declarative single-point ablation runner with per-case env & closed-set verdict
  - ci-parse       : pure GitHub Actions REST JSON + raw logs parser -> ci_input.json + ci_extract.json
  - template-init  : scaffold definition.json, plan.json, author_checklist.json outside --repo

Four-state exit codes:
  0 = PASS (also NOT_RUN_PLATFORM only when --allow-not-run-platform without --require-linux)
  1 = CHECK_FAIL
  2 = INVALID_ARGS_OR_UNSAFE_INPUT
  3 = INTERNAL_ERROR_OR_TIMEOUT
"""

from __future__ import annotations

import argparse
import ast
from collections import Counter
import concurrent.futures
import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.metadata
import io
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import stat
import sys
import tempfile
import time
import tokenize
import zipfile
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))
try:
    import affected_tests  # noqa: E402
    import audit_packet  # noqa: E402
    import batch_runner  # noqa: E402
    import bounded_process  # noqa: E402
    import diff_ast_mutate  # noqa: E402
    import draft_precheck  # noqa: E402
    import docker_verify  # noqa: E402
    import dso_verify  # noqa: E402
    import reply_check  # noqa: E402
finally:
    sys.path.pop(0)

TOOL_NAME = "aud_pipeline.py"
TOOL_VERSION = "1.0.0"
SCHEMA_VERSION = 1

EXIT_PASS = 0
EXIT_CHECK_FAIL = 1
EXIT_INVALID_ARGS = 2
EXIT_INTERNAL = 3

MAX_PATH_LIMIT = 240
PYTEST_MAXVAL = 30  # pytest 9.1.1 _pytest/tmpdir.py MAXVAL
DEFAULT_GIT_TIMEOUT = 120.0
DEFAULT_AST_GUARD_TIMEOUT = 120.0
FULL_REPO_AST_GUARD_SPECS = affected_tests.FULL_REPO_AST_GUARD_SPECS
_PYTEST_SUMMARY_LINE_RE = re.compile(r"\bin\s+[0-9.]+s\b")
_PYTEST_PASSED_ANY_RE = re.compile(r"\b(\d+)\s+passed\b")
DEFAULT_PYTEST_TIMEOUT = 600.0
DEFAULT_MATRIX_TOTAL_TIMEOUT = 2400.0
DEFAULT_DOCKER_TIMEOUT = 900.0
DEFAULT_DSO_VERIFY_TIMEOUT = 4500.0

STRICT_TEXT_TAB_SUFFIXES = frozenset({".md", ".json", ".yml", ".yaml", ".toml"})
BINARY_SKIP_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".zip", ".gz", ".exe", ".dll", ".pyc", ".db", ".sqlite"})
FIXED_ZIP_DATETIME = (1980, 1, 1, 0, 0, 0)
WIN_RESERVED_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

HEX40_RE = re.compile(r"^[0-9a-f]{40}$", re.IGNORECASE)
HEX64_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)
SPEC_REF_RE = re.compile(r"^M-\d{6}-\d{4}-[A-Z0-9-]+$")
DOCKER_DIGEST_RE = re.compile(r"^([a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9._-]+)?)@sha256:([0-9a-f]{64})$")
DOCKER_ID_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
TASKBOARD_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
PYTEST_PASSED_RE = re.compile(r"\b(\d+)\s+passed\s+in\s+[0-9.]+s\b")
CI_TS_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T[0-9:.]+Z\s+")
PYTEST_FAIL_LINE_RE = re.compile(r"^(?:FAILED|ERROR)\s+\S|\b[1-9]\d*\s+(?:failed|errors?)\b", re.MULTILINE)


def _ci_fail_scan_text(txt: str) -> str:
    """R1: Strip optional UTC timestamps and exclude SKIPPED summary lines before failure regex scanning."""
    kept: list[str] = []
    for raw in txt.splitlines():
        ln = CI_TS_PREFIX_RE.sub("", raw)
        if ln.startswith("SKIPPED "):
            continue
        kept.append(ln)
    return "\n".join(kept)
NODE_VER_LINE_RE = re.compile(r"(?:NODE_VERSION_ACTUAL=|node:\s+)(v\d+\.\d+\.\d+)\b")

LINUX_ENV_WHITELIST_KEYS = ("PATH", "HOME", "LANG", "CI", "GITHUB_ACTIONS")
WIN_STRIP_KEYS = frozenset({"TEMP", "TMP", "TMPDIR", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOMEDRIVE", "HOMEPATH"})
NO_CACHE_STATUSES = frozenset({"NOT_RUN_PLATFORM", "PASS_WITH_PARALLEL_INTERFERENCE", "SCREEN_PASS_NOT_DELIVERY_READY"})
FAST_NAME_HINTS = ("fast", "unit")
SLOW_NAME_HINTS = ("slow", "e2e", "integration", "full")
DEFAULT_BASELINE_MAX_SEC = 120.0
DEFAULT_BASELINE_PROBE_TIMEOUT = 180.0
DEFAULT_ABLATE_CASE_TIMEOUT = 180.0
DEFAULT_ABLATE_BASELINE_TIMEOUT = 300.0
ABLATE_MAX_CASES = 64
ABLATE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
ABLATE_SCRUB_ENV_KEYS = frozenset({
    "CI", "GITHUB_ACTIONS", "FORCE_COLOR", "PY_COLORS", "CLICOLOR",
    "CLICOLOR_FORCE", "NO_COLOR", "PYTEST_ADDOPTS", "HHAI_GATE_DURATIONS_PREFIX",
    "HHAI_BATCH_SIM_ROOT", "BUILD_NUMBER", "PYTHONPATH",
})
ABLATE_FORBIDDEN_ENV_KEYS = frozenset({"TEMP", "TMP"})
PYTEST_DURATION_LINE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)s\s+(?:call|setup|teardown)\s+(\S+)")
PYTEST_SKIPPED_RE = re.compile(r"\b([1-9]\d*)\s+skipped\b")
EMX_PATCH_MAX_REL_LEN = 146
DEFAULT_POSTMAIN_AUDIT_TIMEOUT = 3000.0
DEFAULT_MUTATE_TOTAL_TIMEOUT = dso_verify.DEFAULT_STEP_TIMEOUTS["diff_ast_mutate_total"]
DEFAULT_DSO_OVERALL_BUDGET = dso_verify.DEFAULT_OVERALL_BUDGET_SEC
DEFAULT_MUTATE_WORKERS = "2"
DEFAULT_MUTANT_MEMORY_LIMIT_MB = diff_ast_mutate.DEFAULT_MUTANT_MEMORY_LIMIT_MB
DEFAULT_POSTMAIN_TOOL_TIMEOUT = 120.0
DEFAULT_POSTMAIN_CLEANUP_MIN_AGE_SEC = 3600.0
POSTMAIN_WORKFLOW_NAME = "Verify"
POSTMAIN_WORKFLOW_PATH = ".github/workflows/verify.yml"
WF_WORKFLOW_NAME = "Windows Full Tests"
WF_WORKFLOW_PATH = ".github/workflows/windows-full.yml"
_WF_TS_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T[0-9:.]+Z ")
_WF_RECONCILE_RE = re.compile(
    r"^CI_WINDOWS_RECONCILE status=(PASS|FAIL) shards=(\d+)/(\d+) collected=(\S+) "
    r"executed=(\d+) skipped=(\d+) failures=(\d+) errors=(\d+) reasons=(\S+)$"
)
_WF_FAILED_HDR_RE = re.compile(
    r"^CI_WINDOWS_RECONCILE_FAILED total=(\d+) raw=(\d+) truncated=(true|false) shards=(\S+)$"
)
_WF_TEST_FAILURE_SUFFIXES = ("JOB_RESULT_failure", "NONZERO_RC", "FAILED_TESTS")
POSTMAIN_CLEANUP_PREFIX_RE = re.compile(r"^hhai-postmain-[A-Za-z0-9_-]{6,64}$")
REPLY_POSTMAIN_CI_RE = re.compile(
    r"^CI_RUN phase=postmain run_id=([1-9][0-9]*) attempt=([1-9][0-9]*) "
    r"event=push branch=(\S+) head_sha=([0-9a-f]{40}) verify=success gateway-windows=success$"
)
_LOG_TS_OPT = r"(?:\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\s+)?"
_LOG_GIT_CMD = r'(?:\[command\](?:"[^"\r\n]*git(?:\.exe)?"|\S*git(?:\.exe)?)\s+)'
_DEFAULT_MONOTONIC = time.monotonic
_STAGE_COLLECT_MONOTONIC = time.monotonic

VERIFIER_TOOL_ROOTS: tuple[str, ...] = (
    "scripts/dso_verify.py",
    "scripts/diff_ast_mutate.py",
    "scripts/aud_pipeline.py",
    "scripts/draft_precheck.py",
    "scripts/prompt_builder.py",
    "scripts/batch_runner.py",
    "scripts/impact_scan.py",
)
D5_PROVENANCE_INPUT_FILES: tuple[tuple[str, str], ...] = (
    ("patch", "author.patch"),
    ("plan", "plan.json"),
    ("definition", "definition.json"),
)
D5_INTEGRITY_REASON_MAP: dict[str, str] = {
    "SHA256SUMS_MISSING": "SHA256SUMS_INVALID",
    "SHA256SUMS_SET_MISMATCH": "SHA256_MISMATCH",
    "PACK_METADATA_MISSING": "MANIFEST_INVALID",
    "METADATA_CONSISTENCY_MISMATCH": "MANIFEST_INVALID",
    "PROMPT_FILE_MISSING": "MANIFEST_INVALID",
    "MANIFEST_MISMATCH": "MANIFEST_INVALID",
}


def _is_windows() -> bool:
    return os.name == "nt"


class PipelineError(Exception):
    """Structured error mapped deterministically to exit code 1, 2, or 3."""

    def __init__(self, exit_code: int, reason_code: str, detail: str = "") -> None:
        super().__init__(detail or reason_code)
        self.exit_code = int(exit_code)
        self.reason_code = reason_code
        self.detail = detail or reason_code


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _lf_sha256(path: Path) -> str:
    return _sha256_bytes(path.read_bytes().replace(b"\r\n", b"\n"))


def _canonical_sha256(obj: Any) -> str:
    encoded = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return _sha256_bytes(encoded)


def _norm_key(p: Path) -> str:
    resolved = os.path.realpath(str(p), strict=False)
    return resolved.casefold() if os.name == "nt" else resolved


def _has_reparse_or_symlink_ancestor(path: Path) -> bool:
    cur = path
    seen: set[str] = set()
    while True:
        s = str(cur)
        if s in seen:
            break
        seen.add(s)
        try:
            st = os.lstat(cur)
        except OSError:
            pass
        else:
            if stat.S_ISLNK(st.st_mode):
                return True
            attrs = getattr(st, "st_file_attributes", 0)
            if attrs & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
                return True
        if cur.parent == cur:
            break
        cur = cur.parent
    return False


def validate_external_dir(path: str | Path, forbidden_roots: list[str | Path] | tuple[str | Path, ...], label: str = "dir") -> Path:
    """Reject directory if regular file, reparse/symlink, or inside/equal to any forbidden root (exit 2)."""
    p = Path(path)
    if p.exists() and not p.is_dir():
        raise PipelineError(EXIT_INVALID_ARGS, "INVALID_EXTERNAL_DIR", f"{label} is not a directory: {p}")
    if _has_reparse_or_symlink_ancestor(p):
        raise PipelineError(EXIT_INVALID_ARGS, "REPARSE_OR_SYMLINK_FORBIDDEN", f"{label} traverses symlink/reparse point: {p}")
    cand_norm = _norm_key(p)
    for root in forbidden_roots:
        root_norm = _norm_key(Path(root))
        try:
            common = os.path.commonpath([cand_norm, root_norm])
        except ValueError:
            continue
        if common == root_norm:
            raise PipelineError(EXIT_INVALID_ARGS, "DIR_INSIDE_FORBIDDEN_ROOT", f"{label} lies inside forbidden root {root}: {p}")
    return Path(os.path.realpath(str(p), strict=False))


def validate_temp_dir_max_path(temp_dir: str | Path, max_rel_len: int) -> dict[str, int]:
    """Validate ASCII-only temp path and 3-layer nested MAX_PATH <= 240 with MAXVAL=30 (exit 2 on fail)."""
    if max_rel_len < 0:
        raise PipelineError(EXIT_INVALID_ARGS, "INVALID_MAX_REL_LEN", f"negative max_rel_len: {max_rel_len}")
    raw_str = str(temp_dir)
    if not raw_str or not raw_str.isascii():
        raise PipelineError(EXIT_INVALID_ARGS, "TEMP_NON_ASCII", f"--temp-dir must be non-empty ASCII: {raw_str!r}")
    base_str = raw_str.rstrip("/\\")
    if not os.path.isabs(base_str):
        raise PipelineError(EXIT_INVALID_ARGS, "TEMP_NOT_ABSOLUTE", f"--temp-dir must be absolute: {raw_str!r}")
    outer_prefix = "/hhai-dso-verify-XXXXXXXX/hhai-mutate-XXXXXXXX/"
    inner_prefix = f"/hhai-dso-verify-XXXXXXXX/hhai-mutate-pool-XXXXXXXX/tmp_w0/bt/test_{'x' * PYTEST_MAXVAL}0/"
    outer_len = len(base_str) + len(outer_prefix) + max_rel_len
    inner_len = len(base_str) + len(inner_prefix) + 48
    max_len = max(outer_len, inner_len)
    if max_len > MAX_PATH_LIMIT:
        raise PipelineError(
            EXIT_INVALID_ARGS,
            "MAX_PATH_EXCEEDED",
            f"temp={base_str!r} outer={outer_len} inner={inner_len} exceeds MAX_PATH={MAX_PATH_LIMIT}",
        )
    return {"base_len": len(base_str), "outer_len": outer_len, "inner_len": inner_len, "limit": MAX_PATH_LIMIT}


def ensure_safe_temp_dir(
    temp_dir: str | Path | None,
    forbidden_roots: list[str | Path] | tuple[str | Path, ...],
    *,
    max_rel_len: int = 146,
    label: str = "--temp-dir",
) -> tuple[Path, dict[str, int]]:
    """TD-157 R2a: Validate C0/ASCII/MAX_PATH/external/reparse before mkdir, then re-check reparse (N1)."""
    raw_str = str(temp_dir) if temp_dir is not None else (os.environ.get("TEMP") or tempfile.gettempdir())
    if any(ord(ch) < 32 for ch in raw_str):
        raise PipelineError(EXIT_INVALID_ARGS, "TEMP_INVALID_CHARS", f"{label} contains C0 control chars: {raw_str!r}")
    if not os.path.isabs(raw_str):
        validate_temp_dir_max_path(raw_str, max_rel_len)
    resolved = validate_external_dir(raw_str, forbidden_roots, label)
    mp_info = validate_temp_dir_max_path(resolved, max_rel_len)
    try:
        resolved.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PipelineError(EXIT_INVALID_ARGS, "TEMP_DIR_CREATE_FAILED", f"cannot create {label} {resolved}: {exc}") from None
    if _has_reparse_or_symlink_ancestor(resolved):
        raise PipelineError(EXIT_INVALID_ARGS, "REPARSE_OR_SYMLINK_FORBIDDEN", f"{label} traverses symlink/reparse point: {resolved}")
    return resolved, mp_info


def validate_docker_image_ref(image_ref: str) -> dict[str, str | None]:
    """N-2/NB-5: Accept repo@sha256:<64hex> (image_id=None) or local sha256:<64hex> (image_id=ref); reject bare tags."""
    ref = (image_ref or "").strip()
    if not ref:
        raise PipelineError(EXIT_INVALID_ARGS, "DOCKER_IMAGE_EMPTY", "--docker-image must be specified")
    m_dig = DOCKER_DIGEST_RE.match(ref)
    if m_dig:
        return {"ref": ref, "kind": "repo_digest", "repo_digest": ref, "image_id": None}
    m_id = DOCKER_ID_RE.match(ref)
    if m_id:
        return {"ref": ref, "kind": "image_id", "repo_digest": None, "image_id": ref}
    raise PipelineError(
        EXIT_INVALID_ARGS,
        "DOCKER_IMAGE_NOT_PINNED",
        f"--docker-image must be repo@sha256:<64hex> or sha256:<64hex>, got: {ref!r}",
    )


def resolve_docker_image_id(image_ref: str, *, work_dir: Path | str | None = None, timeout: float = 30.0) -> str | None:
    """NB-5: Resolve actual local config digest (`sha256:<64hex>`) via `docker image inspect --format {{.Id}}`."""
    ref = (image_ref or "").strip()
    if not ref:
        return None
    if DOCKER_ID_RE.match(ref):
        return ref
    cwd = str(work_dir) if work_dir is not None else os.getcwd()
    res = bounded_process.run_bounded(
        ["docker", "image", "inspect", "--format", "{{.Id}}", ref],
        cwd,
        timeout,
        merge_stderr=True,
    )
    if res.launch_error is not None or res.timed_out or res.returncode != 0:
        return None
    out = res.stdout.decode("utf-8", errors="replace").strip()
    if DOCKER_ID_RE.match(out):
        return out
    return None


def parse_git_status_z_paths(status_raw: bytes) -> list[str]:
    """NB-2: Parse `git status --porcelain=v1 -z` bytes, skipping R/C source path tokens."""
    paths: list[str] = []
    skip_next = False
    for ent in status_raw.split(b"\x00"):
        if skip_next:
            skip_next = False
            continue
        if len(ent) < 4:
            continue
        xy = ent[:2].decode("ascii", errors="replace")
        paths.append(ent[3:].decode("utf-8", errors="replace"))
        if "R" in xy or "C" in xy:
            skip_next = True
    return paths


def lint_file_hygiene(
    rel: str,
    raw_bytes: bytes,
    *,
    tab_allowlist: tuple[str, ...] | list[str] = (),
    baseline_bytes: bytes | None = None,
) -> list[str]:
    """Check UTF-8 no BOM, pure LF, no new/ESC C0 control chars, extension-scoped Tabs, and TASKBOARD single-line format."""
    issues: list[str] = []
    norm_rel = rel.replace("\\", "/")
    p = Path(norm_rel)
    if p.suffix.lower() in BINARY_SKIP_SUFFIXES:
        return []
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        issues.append(f"{norm_rel}:utf8_bom")
    if b"\r" in raw_bytes:
        issues.append(f"{norm_rel}:crlf_or_cr")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        issues.append(f"{norm_rel}:invalid_utf8")
        return issues
    if baseline_bytes is None:
        for idx, ch in enumerate(text):
            o = ord(ch)
            if o < 32 and ch not in ("\n", "\t"):
                issues.append(f"{norm_rel}:c0_control_{o}_at_{idx}")
                break
    else:
        esc_idx = text.find("\x1b")
        if esc_idx != -1:
            issues.append(f"{norm_rel}:c0_control_27_at_{esc_idx}")
        else:
            base_text = baseline_bytes.decode("utf-8", errors="ignore")
            base_c0_lines: Counter[str] = Counter(base_text.split("\n"))
            cand_seen: Counter[str] = Counter()
            offset = 0
            for ln in text.split("\n"):
                first_c0 = next(((col, ord(ch)) for col, ch in enumerate(ln) if ord(ch) < 32 and ch != "\t"), None)
                if first_c0 is not None:
                    cand_seen[ln] += 1
                    if cand_seen[ln] > base_c0_lines[ln]:
                        col, first_ord = first_c0
                        issues.append(f"{norm_rel}:c0_control_{first_ord}_at_{offset + col}")
                        break
                offset += len(ln) + 1
    if norm_rel not in tab_allowlist:
        if p.suffix.lower() in STRICT_TEXT_TAB_SUFFIXES and "\t" in text:
            issues.append(f"{norm_rel}:tab_in_strict_text")
        elif p.suffix.lower() == ".py" and "\t" in text:
            try:
                toks = tokenize.generate_tokens(io.StringIO(text).readline)
                for tok in toks:
                    if tok.type in (tokenize.INDENT, tokenize.COMMENT, tokenize.NL) and "\t" in tok.string:
                        issues.append(f"{norm_rel}:tab_in_python_indent_or_comment_line_{tok.start[0]}")
                        break
            except tokenize.TokenError:
                issues.append(f"{norm_rel}:python_tokenize_error")
    if norm_rel == "docs/TASKBOARD.md":
        for lno, line in enumerate(text.splitlines(), 1):
            if "\t" in line:
                issues.append(f"{norm_rel}:tab_line_{lno}")
            if line.startswith("**最後更新**") and not TASKBOARD_DATE_RE.search(line):
                issues.append(f"{norm_rel}:missing_last_updated_date")
    return issues


def _run_git_bounded(repo: Path, args: list[str], *, timeout: float = DEFAULT_GIT_TIMEOUT) -> bytes:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    res = bounded_process.run_bounded(
        ["git", "--no-optional-locks", "-c", "core.autocrlf=false", "-C", str(repo), *args],
        str(repo),
        timeout,
        env=env,
        merge_stderr=True,
    )
    if res.launch_error is not None or res.timed_out:
        raise PipelineError(EXIT_INTERNAL, "GIT_TIMEOUT_OR_LAUNCH", f"git {' '.join(args)} failed/timed out")
    if res.returncode != 0:
        out_txt = res.stdout.decode("utf-8", errors="replace").strip()
        raise PipelineError(EXIT_INVALID_ARGS, "GIT_COMMAND_FAILED", f"git {' '.join(args)} rc={res.returncode}: {out_txt}")
    return res.stdout


def _clone_isolated(
    repo_p: Path,
    dst_dir: Path,
    cwd: str,
    fail_code: str,
    detail: str,
    *,
    extra_args: tuple[str, ...] = (),
) -> None:
    git_env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    git_env["GIT_TERMINAL_PROMPT"] = "0"
    res = bounded_process.run_bounded(
        ["git", "--no-optional-locks", "-c", "core.autocrlf=false", "-c", "core.symlinks=true", "-C", str(repo_p), "clone", "-q", "--no-local", "--template=", *extra_args, str(repo_p), str(dst_dir)],
        cwd,
        DEFAULT_GIT_TIMEOUT,
        env=git_env,
        merge_stderr=True,
    )
    if res.launch_error is not None or res.timed_out:
        raise PipelineError(EXIT_INTERNAL, fail_code, detail)
    if res.returncode != 0:
        raise PipelineError(EXIT_INVALID_ARGS, fail_code, res.stdout.decode("utf-8", errors="replace"))


def compute_tested_tree_oid(repo: str | Path, base_oid: str, patch_path: str | Path | None = None) -> tuple[str, str]:
    """B-M3/B-M5: Apply patch into isolated clone (--index / git add -A) and return (base_tree_oid, tested_tree_oid)."""
    repo_p = Path(repo).resolve()
    resolved_base = _run_git_bounded(repo_p, ["rev-parse", f"{base_oid}^{{commit}}"]).decode("utf-8").strip()
    base_tree_oid = _run_git_bounded(repo_p, ["rev-parse", f"{resolved_base}^{{tree}}"]).decode("utf-8").strip()
    if patch_path is None:
        return base_tree_oid, base_tree_oid
    patch_p = Path(patch_path).resolve()
    if not patch_p.is_file():
        raise PipelineError(EXIT_INVALID_ARGS, "PATCH_NOT_FOUND", f"patch not found: {patch_p}")
    patch_bytes = patch_p.read_bytes()
    with tempfile.TemporaryDirectory(prefix="hhai-treeoid-") as td:
        clone_dir = Path(td) / "c"
        _clone_isolated(repo_p, clone_dir, td, "GIT_CLONE_FAILED", "clone timed out or failed to launch")
        _run_git_bounded(clone_dir, ["checkout", "-q", resolved_base])
        if patch_bytes.strip():
            # Apply + stage ALL modified and newly added files so write-tree captures complete tested tree (B-M5)
            _run_git_bounded(clone_dir, ["apply", "--index", str(patch_p)])
            _run_git_bounded(clone_dir, ["add", "-A"])
        tested_tree_oid = _run_git_bounded(clone_dir, ["write-tree"]).decode("utf-8").strip()
        if patch_bytes.strip() and tested_tree_oid == base_tree_oid:
            raise PipelineError(EXIT_CHECK_FAIL, "EMPTY_PATCH_TREE_UNCHANGED", "non-empty patch yielded unchanged tree OID")
        return base_tree_oid, tested_tree_oid


def _collect_env_signature() -> dict[str, Any]:
    pkgs = sorted(
        f"{(dist.metadata.get('Name') or dist.name)}=={dist.version}"
        for dist in importlib.metadata.distributions()
    )
    return {
        "python": platform.python_version(),
        "platform": sys.platform,
        "installed_packages_sha256": _sha256_bytes("\n".join(pkgs).encode("utf-8")),
    }


def compute_stage_cache_key(
    subcommand: str,
    *,
    tested_tree_oid: str,
    tool_shas: dict[str, str],
    env_sig: dict[str, Any],
    flags: dict[str, Any],
    docker_image_digest: str | None = None,
) -> str:
    """TD-150/B-M3: Bind full tested_tree_oid, tool SHAs, installed package fingerprint, env, docker digest, and flags."""
    if not isinstance(tested_tree_oid, str) or not HEX40_RE.match(tested_tree_oid):
        raise PipelineError(EXIT_INVALID_ARGS, "INVALID_TESTED_TREE_OID", f"tested_tree_oid must be 40-hex: {tested_tree_oid!r}")
    payload = {
        "schema_version": SCHEMA_VERSION,
        "subcommand": subcommand,
        "tested_tree_oid": tested_tree_oid.lower(),
        "tool_shas": dict(sorted(tool_shas.items())),
        "env_sig": env_sig,
        "flags": flags,
        "docker_image_digest": docker_image_digest,
    }
    return _canonical_sha256(payload)


def try_load_stage_cache(cache_dir: Path, subcommand: str, cache_key: str, *, tested_tree_oid: str) -> dict[str, Any] | None:
    """Load Unified Cache Contract v1 entry; return None fail-closed on any mismatch or corruption."""
    p = cache_dir / f"{cache_key}.json"
    try:
        if not p.is_file(follow_symlinks=False):
            return None
        doc = json.loads(p.read_bytes().decode("utf-8"))
        payload = doc["payload"]
        if (
            doc.get("schema_version") != SCHEMA_VERSION
            or doc.get("cache_kind") != f"aud_pipeline:{subcommand}"
            or doc.get("cache_key") != cache_key
            or doc.get("source_payload_sha256") != _canonical_sha256(payload)
            or payload.get("tested_tree_oid") != tested_tree_oid
            or payload.get("exit_code") != EXIT_PASS
            or payload.get("overall_status") in NO_CACHE_STATUSES
        ):
            return None
        return payload
    except (OSError, UnicodeDecodeError, ValueError, TypeError, KeyError):
        return None


def store_stage_cache(cache_dir: Path, subcommand: str, cache_key: str, payload: dict[str, Any]) -> None:
    """Atomically store Unified Cache Contract v1 entry; refuses forbidden subcommands or non-PASS states."""
    if subcommand in ("dso-pack", "d5-check", "template-init", "ablate", "gate1", "postmain-verify"):
        return
    if payload.get("exit_code") != EXIT_PASS or payload.get("overall_status") in NO_CACHE_STATUSES:
        return
    src_sha = _canonical_sha256(payload)
    envelope = {
        "schema_version": SCHEMA_VERSION,
        "cache_kind": f"aud_pipeline:{subcommand}",
        "cache_key": cache_key,
        "source_payload_sha256": src_sha,
        "created_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "payload": payload,
    }
    raw = (json.dumps(envelope, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    cache_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="tmp-cache-", suffix=".tmp", dir=str(cache_dir))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, cache_dir / f"{cache_key}.json")
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass


def check_test_order_fast_first(py_path: Path, fast_names: list[str] | tuple[str, ...] | None = None) -> list[str]:
    """TD-153/TD-157: Ensure fast/unit tests appear before slow/integration/e2e tests via underscore tokens."""
    src = py_path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(py_path))
    test_fns = [
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    ]
    explicit_fast = set(fast_names) if fast_names is not None else set()
    seen_slow: str | None = None
    violations: list[str] = []
    for name in test_fns:
        tokens = frozenset(name.lower().split("_"))
        is_fast = (name in explicit_fast) or any(h in tokens for h in FAST_NAME_HINTS)
        is_slow = (name not in explicit_fast) and any(h in tokens for h in SLOW_NAME_HINTS)
        if is_slow and seen_slow is None:
            seen_slow = name
        elif is_fast and seen_slow is not None:
            violations.append(f"{py_path.name}:{name}_after_{seen_slow}")
    return violations


def check_spec_review_gate(
    changed_paths: list[str] | tuple[str, ...],
    *,
    spec_review_ref: str | None,
    spec_file_sha256: str | None,
    closed_loop_exempt: str | None,
) -> dict[str, Any]:
    """TD-153 (3): Changes touching scripts/ require valid --spec-review-ref & 64-hex --spec-file-sha256 unless exempt."""
    norm = [p.replace("\\", "/") for p in changed_paths]
    touches_scripts = any(p.startswith("scripts/") for p in norm)
    if not touches_scripts:
        return {"required": False, "status": "NOT_APPLICABLE", "touches_scripts": False}
    if closed_loop_exempt and closed_loop_exempt.strip():
        return {"required": True, "status": "EXEMPT", "reason": closed_loop_exempt.strip(), "touches_scripts": True}
    ref = (spec_review_ref or "").strip()
    sha = (spec_file_sha256 or "").strip().lower()
    if not SPEC_REF_RE.match(ref) or not HEX64_RE.match(sha):
        raise PipelineError(
            EXIT_CHECK_FAIL,
            "MISSING_SPEC_REVIEW_GATE",
            f"scripts/ touched without valid --spec-review-ref ({ref!r}) and 64-hex --spec-file-sha256",
        )
    return {"required": True, "status": "VERIFIED", "spec_review_ref": ref, "spec_file_sha256": sha, "touches_scripts": True}


def _normalize_repo_relpath(path: str) -> str:
    """Normalize repo-relative paths to forward slashes without leading ./ segments."""
    norm = path.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


_SCRIPT_REF_RE = re.compile(r"^(?:scripts/)?([A-Za-z0-9_]+)\.py$")


def _collect_verifier_deps(
    tree: ast.AST, available: dict[str, str], *, include_dso_subprocs: bool = False, include_string_refs: bool = False,
) -> set[str]:
    """Extract local scripts/*.py imports (and string/Path scripts/*.py or bare <name>.py targets)."""
    mods: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.extend(a.name.removeprefix("scripts.").split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.extend(a.name for a in node.names) if node.module == "scripts" else mods.append(node.module.removeprefix("scripts.").split(".")[0])
        elif include_string_refs and isinstance(node, ast.Constant) and isinstance(node.value, str):
            m = _SCRIPT_REF_RE.fullmatch(node.value.replace("\\", "/"))
            if m:
                mods.append(m.group(1))
        elif include_dso_subprocs and isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            val = getattr(node.right, "value", None)
            if isinstance(val, str):
                norm_v = val.replace("\\", "/")
                name = norm_v.rsplit("/", 1)[-1]
                if name.endswith(".py") and (norm_v.startswith("scripts/") or "/" not in norm_v):
                    mods.append(name[:-3])
    return {available[m] for m in mods if m in available}


def compute_verifier_tools(
    repo_root: str | Path | None = None,
    *,
    roots: tuple[str, ...] = VERIFIER_TOOL_ROOTS,
) -> frozenset[str]:
    """Mechanically compute local AST import + subprocess/string closure + FINGERPRINT_TOOLS from verifier entrypoints."""
    root_p = Path(repo_root).resolve() if repo_root is not None else SCRIPTS_DIR.parent
    scripts_dir = root_p / "scripts"
    available = {p.stem: f"scripts/{p.name}" for p in sorted(scripts_dir.glob("*.py"))} if scripts_dir.is_dir() else {}
    fp_tools = {f"scripts/{Path(x).name}" for x in getattr(draft_precheck, "FINGERPRINT_TOOLS", ())} & set(available.values())
    frontier: set[str] = {_normalize_repo_relpath(r) for r in roots} | fp_tools
    seen: set[str] = set()
    for _ in range(len(available) + 1):
        seen.update(frontier)
        next_frontier: set[str] = set()
        for rel in sorted(frontier):
            fp = root_p / rel
            if not fp.is_file():
                continue
            tree = ast.parse(fp.read_text(encoding="utf-8"), filename=rel)
            next_frontier.update(_collect_verifier_deps(tree, available, include_string_refs=True))
        frontier = next_frontier - seen
    return frozenset(seen)


VERIFIER_TOOLS: frozenset[str] = compute_verifier_tools(SCRIPTS_DIR.parent)


def check_verifier_tools_closure(
    repo_root: str | Path | None = None,
    declared_tools: frozenset[str] | set[str] | tuple[str, ...] = VERIFIER_TOOLS,
) -> list[str]:
    """Return any verifier closure or FINGERPRINT_TOOLS entries missing from declared_tools (empty list == complete)."""
    computed = compute_verifier_tools(repo_root)
    fp_required = {f"scripts/{Path(x).name}" for x in getattr(draft_precheck, "FINGERPRINT_TOOLS", ())}
    declared = {_normalize_repo_relpath(p) for p in declared_tools}
    return sorted((computed | fp_required) - declared)


def evaluate_d5_eligibility(
    changed_paths: list[str] | tuple[str, ...],
    definition_doc: dict[str, Any] | None = None,
    *,
    linux_evidence: str = "VERIFIED",
    spec_review_gate: dict[str, Any] | None = None,
    verifier_tools: frozenset[str] | set[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Mechanical D5 hash-sampling eligibility check (does not replace SO 5th-run / suspicion full rerun)."""
    norm_changed = sorted({_normalize_repo_relpath(p) for p in changed_paths if isinstance(p, str)})
    tools = VERIFIER_TOOLS if verifier_tools is None else frozenset(_normalize_repo_relpath(p) for p in verifier_tools)
    touched = [p for p in norm_changed if p in tools]
    gate_status = (spec_review_gate or {}).get("status")
    reasons = [
        code
        for cond, code in (
            (bool(touched), "TOUCHES_VERIFIER_TOOL"),
            (isinstance(definition_doc, dict) and definition_doc.get("runner_update") is True, "RUNNER_UPDATE"),
            (linux_evidence != "VERIFIED", "LINUX_EVIDENCE_NOT_VERIFIED"),
            (gate_status not in ("VERIFIED", "EXEMPT", "NOT_APPLICABLE"), "SPEC_REVIEW_NOT_VERIFIED"),
        )
        if cond
    ]
    return {
        "eligible": not reasons,
        "reasons": reasons,
        "touched_verifier_tools": touched,
        "so_cadence_check": "SO_RESPONSIBILITY_EVERY_5TH",
        "verifier_tools_checked": sorted(tools),
    }


def _build_d5_provenance(files_meta: dict[str, dict[str, Any]], task_id: str) -> dict[str, Any]:
    """Build deterministic D5 provenance anchored on staged inputs and canonical hash of files_meta."""
    input_shas = {k: files_meta.get(fn, {}).get("sha256") for k, fn in D5_PROVENANCE_INPUT_FILES}
    input_shas["prompt"] = files_meta.get(f"{task_id}-prompt.txt", {}).get("sha256")
    return {
        "command": [f"scripts/{TOOL_NAME}", "dso-pack"],
        "tool": TOOL_NAME,
        "tool_version": TOOL_VERSION,
        "tool_sha256": _lf_sha256(Path(__file__).resolve()),
        "input_shas": input_shas,
        "output_sha256": _canonical_sha256(files_meta),
        "result": "PASS",
    }


def _validate_pack_relpath(rel: str) -> None:
    if not rel or rel.startswith("/") or "\\" in rel or ":" in rel or "\x00" in rel:
        raise PipelineError(EXIT_INVALID_ARGS, "UNSAFE_PACK_ENTRY", f"unsafe entry name: {rel!r}")
    parts = rel.split("/")
    for seg in parts:
        if not seg or seg in (".", "..") or seg.endswith(" ") or seg.endswith("."):
            raise PipelineError(EXIT_INVALID_ARGS, "UNSAFE_PACK_ENTRY", f"unsafe path segment in {rel!r}")
        if seg.upper().split(".")[0] in WIN_RESERVED_STEMS:
            raise PipelineError(EXIT_INVALID_ARGS, "UNSAFE_PACK_ENTRY", f"reserved Windows name in {rel!r}")


def build_reproducible_pack(source_dir: str | Path, out_zip: str | Path, *, zip_entry_time: str = "fixed") -> dict[str, Any]:
    """Build deterministic reproducible ZIP (POSIX sorted, 0o644, fixed 1980-01-01 or explicit 'taiwan' timestamp)."""
    if zip_entry_time not in ("fixed", "taiwan"):
        raise PipelineError(EXIT_INVALID_ARGS, "INVALID_ZIP_ENTRY_TIME", f"zip_entry_time must be fixed|taiwan: {zip_entry_time!r}")
    src = Path(source_dir).resolve()
    if not src.is_dir():
        raise PipelineError(EXIT_INVALID_ARGS, "SOURCE_DIR_MISSING", f"source_dir not found: {src}")
    entries: list[tuple[str, Path]] = []
    seen_cf: set[str] = set()
    for root, dirs, files in os.walk(src, followlinks=False):
        dirs.sort()
        files.sort()
        root_p = Path(root)
        for d in dirs:
            if (root_p / d).is_symlink():
                raise PipelineError(EXIT_INVALID_ARGS, "SYMLINK_FORBIDDEN", f"symlink directory forbidden: {root_p / d}")
        for fn in files:
            fpath = root_p / fn
            st = os.lstat(fpath)
            if not stat.S_ISREG(st.st_mode):
                raise PipelineError(EXIT_INVALID_ARGS, "UNSAFE_FILE_TYPE", f"non-regular or symlink file: {fpath}")
            rel = fpath.relative_to(src).as_posix()
            _validate_pack_relpath(rel)
            cf = rel.casefold()
            if cf in seen_cf:
                raise PipelineError(EXIT_INVALID_ARGS, "CASEFOLD_COLLISION", f"casefold duplicate: {rel}")
            seen_cf.add(cf)
            entries.append((rel, fpath))
    entries.sort(key=lambda item: item[0])
    if zip_entry_time == "fixed":
        ts = FIXED_ZIP_DATETIME
    else:
        tw = datetime.now(timezone(timedelta(hours=8)))
        ts = (tw.year, tw.month, tw.day, tw.hour, tw.minute, tw.second)

    out_p = Path(out_zip).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_zip = tempfile.mkstemp(prefix="tmp-pack-", suffix=".zip", dir=str(out_p.parent))
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel, fpath in entries:
                zi = zipfile.ZipInfo(filename=rel, date_time=ts)
                zi.create_system = 3
                zi.external_attr = (0o644 & 0xFFFF) << 16
                zf.writestr(zi, fpath.read_bytes())
        os.replace(tmp_zip, out_p)
    except Exception:
        try:
            os.unlink(tmp_zip)
        except OSError:
            pass
        raise
    zip_bytes = out_p.read_bytes()
    return {"zip_path": str(out_p), "zip_sha256": _sha256_bytes(zip_bytes), "zip_bytes": len(zip_bytes), "entry_count": len(entries)}


def _extract_gateway_passed(text: str) -> list[int]:
    return [int(m.group(1)) for m in PYTEST_PASSED_RE.finditer(text)]


def parse_ci_artifacts(
    run_json_bytes: bytes,
    jobs_json_bytes: bytes,
    verify_log_bytes: bytes,
    gateway_log_bytes: bytes,
    *,
    expected_nodes: tuple[str, str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """B-5: Parse GitHub REST run+jobs JSON and raw job logs, emitting ci_input & ci_extract dicts."""
    try:
        run_obj = json.loads(run_json_bytes.decode("utf-8"))
        jobs_obj = json.loads(jobs_json_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PipelineError(EXIT_CHECK_FAIL, "CI_JSON_INVALID", f"invalid REST JSON: {exc}") from None

    head_sha = run_obj.get("head_sha")
    run_id = run_obj.get("id")
    run_attempt = run_obj.get("run_attempt")
    if (
        not isinstance(run_id, int)
        or not isinstance(run_attempt, int)
        or run_attempt < 1
        or not isinstance(head_sha, str)
        or not HEX40_RE.match(head_sha)
        or run_obj.get("status") != "completed"
        or run_obj.get("conclusion") != "success"
    ):
        raise PipelineError(EXIT_CHECK_FAIL, "CI_RUN_NOT_SUCCESS", f"run status/conclusion invalid: {run_obj.get('status')}/{run_obj.get('conclusion')}")

    jobs_raw = jobs_obj.get("jobs") if isinstance(jobs_obj, dict) else jobs_obj
    if not isinstance(jobs_raw, list):
        raise PipelineError(EXIT_CHECK_FAIL, "CI_JOBS_INVALID", "jobs JSON missing list")

    req_jobs = ("verify", "gateway-windows")
    norm_jobs: list[dict[str, Any]] = []
    for jname in req_jobs:
        matches = [j for j in jobs_raw if isinstance(j, dict) and j.get("name") == jname]
        if len(matches) != 1 or matches[0].get("status") != "completed" or matches[0].get("conclusion") != "success":
            raise PipelineError(EXIT_CHECK_FAIL, "CI_JOB_NOT_SUCCESS", f"required job {jname} not completed/success")
        norm_jobs.append({"name": jname, "status": "completed", "conclusion": "success"})

    want_nodes = [v if v.startswith("v") else f"v{v}" for v in expected_nodes]
    v_text = ANSI_RE.sub("", verify_log_bytes.decode("utf-8", errors="replace"))
    g_text = ANSI_RE.sub("", gateway_log_bytes.decode("utf-8", errors="replace"))

    for label, txt in (("verify", v_text), ("gateway-windows", g_text)):
        if PYTEST_FAIL_LINE_RE.search(_ci_fail_scan_text(txt)):
            raise PipelineError(EXIT_CHECK_FAIL, "CI_LOG_HAS_FAILURE", f"{label} raw log contains FAILED/ERROR")
        found_nodes = set(NODE_VER_LINE_RE.findall(txt))
        for wn in want_nodes:
            if wn not in found_nodes:
                raise PipelineError(EXIT_CHECK_FAIL, "CI_NODE_VERSION_MISSING", f"{label} log missing Node {wn} (found {sorted(found_nodes)})")

    verify_gates = v_text.count("ALL 5 GATES PASSED")
    if verify_gates != 2:
        raise PipelineError(EXIT_CHECK_FAIL, "CI_VERIFY_GATES_MISMATCH", f"expected 2 ALL 5 GATES PASSED, got {verify_gates}")
    gw_counts = _extract_gateway_passed(g_text)
    if len(gw_counts) != 2 or any(c < 1 for c in gw_counts):
        raise PipelineError(EXIT_CHECK_FAIL, "CI_GATEWAY_PASSED_MISMATCH", f"expected 2 gateway-windows passed>=1 counts, got {gw_counts}")

    gw_marker = f"{min(gw_counts)} passed"
    ci_input = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "head_sha": head_sha,
        "head_branch": run_obj.get("head_branch"),
        "event": run_obj.get("event"),
        "workflow_name": run_obj.get("name") or "Verify",
        "status": "completed",
        "conclusion": "success",
        "jobs": norm_jobs,
        "raw_markers": {"verify": "ALL 5 GATES PASSED", "gateway-windows": gw_marker},
    }
    ci_extract = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "head_sha": head_sha,
        "expected_nodes": want_nodes,
        "verify_gates_count": verify_gates,
        "gateway_passed_counts": gw_counts,
        "verify_log_sha256": _sha256_bytes(verify_log_bytes),
        "gateway_log_sha256": _sha256_bytes(gateway_log_bytes),
    }
    return ci_input, ci_extract


def _build_envelope(
    *,
    subcommand: str,
    base_oid: str | None,
    candidate_sha: str | None,
    overall_status: str,
    exit_code: int,
    elapsed_sec: float,
    checks: list[dict[str, Any]],
    cache_block: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tool_sha = _lf_sha256(Path(__file__).resolve())
    failures = sum(1 for c in checks if c.get("status") in ("FAIL", "ERROR"))
    cb = cache_block or {
        "enabled": False,
        "hit": False,
        "cache_kind": None,
        "cache_key": None,
        "source_payload_sha256": None,
        "tested_tree_oid": None,
        "bypass_reason": "NOT_ENABLED",
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": TOOL_NAME,
        "tool_version": TOOL_VERSION,
        "tool_sha256": tool_sha,
        "subcommand": subcommand,
        "base_oid": base_oid,
        "candidate_sha": candidate_sha,
        "platform": sys.platform,
        "python_version": platform.python_version(),
        "overall_status": overall_status,
        "exit_code": int(exit_code),
        "elapsed_sec": round(float(elapsed_sec), 3),
        "failures_count": failures,
        "cache": cb,
        "checks": checks,
    }


def _check_positive_timeout(val: float, name: str) -> float:
    if val <= 0:
        raise PipelineError(EXIT_INVALID_ARGS, "INVALID_TIMEOUT", f"{name} must be > 0, got {val}")
    return float(val)


def _parse_pytest_passed_and_skipped(output_text: str) -> tuple[int, int]:
    """Parse (passed, skipped) counts from pytest's summary line (ANSI stripped)."""
    clean = ANSI_RE.sub("", output_text)
    for raw_ln in reversed(clean.splitlines()):
        ln = raw_ln.strip()
        if _PYTEST_SUMMARY_LINE_RE.search(ln):
            m_pass = _PYTEST_PASSED_ANY_RE.search(ln)
            passed_cnt = int(m_pass.group(1)) if m_pass else 0
            skipped_cnt = _count_pytest_skipped(ln)
            return passed_cnt, skipped_cnt
    return 0, 0


def _list_base_present_files(repo_p: Path, base_oid: str, rel_paths: list[str]) -> set[str]:
    """Return subset of rel_paths present as blobs at base_oid via one git ls-tree call."""
    rels = sorted(set(rel_paths))
    git_env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    git_env["GIT_TERMINAL_PROMPT"] = "0"
    res = bounded_process.run_bounded(
        ["git", "--no-optional-locks", "-C", str(repo_p), "ls-tree", "--name-only", base_oid, "--", *rels],
        str(repo_p), DEFAULT_GIT_TIMEOUT, env=git_env, merge_stderr=True,
    )
    if res.launch_error is not None or res.timed_out or res.returncode != 0:
        return set()
    return {ln.decode("utf-8", errors="replace").replace("\\", "/") for ln in res.stdout.splitlines() if ln.strip()}


def run_full_repo_ast_guards(
    scan_root: Path,
    *,
    base_present_files: set[str] | frozenset[str] | None = None,
    timeout: float = DEFAULT_AST_GUARD_TIMEOUT,
    temp_dir: str | Path | None = None,
    specs: tuple[tuple[str, str, tuple[str, ...]], ...] = FULL_REPO_AST_GUARD_SPECS,
) -> dict[str, Any]:
    """Run exact function-level full-repo AST/ASCII guard nodeids fail-closed (M-261220-1650-SO-1 N2)."""
    per_group_timeout = _check_positive_timeout(timeout, "--ast-guard-timeout")
    base_set = set(base_present_files or ())
    t_all = time.monotonic()
    groups_out: list[dict[str, Any]] = []
    a_env = dict(os.environ)
    if temp_dir is not None:
        a_env["TEMP"] = a_env["TMP"] = str(temp_dir)

    def _fail(lbl: str, rel: str, exp: int, reason: str, g_sec: float, tail: list[str], *, status: str = "FAIL", exit_code: int = EXIT_CHECK_FAIL, executed: int = 0) -> dict[str, Any]:
        groups_out.append({"label": lbl, "file": rel, "status": status, "reason_code": reason, "expected_nodeids_count": exp, "executed_nodeids_count": executed, "elapsed_sec": g_sec})
        return {"status": status, "reason_code": reason, "exit_code": exit_code, "elapsed_sec": round(time.monotonic() - t_all, 3), "timeout_per_group_sec": per_group_timeout, "groups": groups_out, "output_tail": tail}

    for label, rel_file, nodeids in specs:
        norm_rel = _normalize_repo_relpath(rel_file)
        expected_cnt = len(nodeids)
        if not (Path(scan_root) / norm_rel).is_file():
            if norm_rel in base_set:
                return _fail(label, norm_rel, expected_cnt, "AST_GUARD_MISSING", 0.0, [f"missing guard file: {norm_rel}"])
            continue
        t_g = time.monotonic()
        a_res = bounded_process.run_bounded([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "--tb=short", *nodeids], str(scan_root), per_group_timeout, env=a_env, merge_stderr=True)
        g_sec = round(time.monotonic() - t_g, 3)
        out_txt = a_res.stdout.decode("utf-8", errors="replace")
        tail = out_txt.splitlines()[-15:]
        if a_res.launch_error is not None or a_res.timed_out:
            return _fail(label, norm_rel, expected_cnt, "AST_GUARD_TIMEOUT", g_sec, tail, status="ERROR", exit_code=EXIT_INTERNAL)
        if a_res.returncode == 4:
            return _fail(label, norm_rel, expected_cnt, "AST_GUARD_MISSING", g_sec, tail)
        if a_res.returncode == 5:
            return _fail(label, norm_rel, expected_cnt, "AST_GUARD_EMPTY", g_sec, tail)
        if a_res.returncode != 0:
            return _fail(label, norm_rel, expected_cnt, "AST_GUARD_VIOLATION", g_sec, tail)
        passed_cnt, skipped_cnt = _parse_pytest_passed_and_skipped(out_txt)
        if passed_cnt != expected_cnt or skipped_cnt != 0:
            return _fail(label, norm_rel, expected_cnt, "AST_GUARD_COUNT_MISMATCH", g_sec, tail, executed=passed_cnt)
        groups_out.append({"label": label, "file": norm_rel, "status": "PASS", "reason_code": "OK", "expected_nodeids_count": expected_cnt, "executed_nodeids_count": passed_cnt, "elapsed_sec": g_sec})

    return {"status": "PASS", "reason_code": "OK", "exit_code": EXIT_PASS, "elapsed_sec": round(time.monotonic() - t_all, 3), "timeout_per_group_sec": per_group_timeout, "groups": groups_out, "output_tail": []}


def _preflight_lint_exec(ns: argparse.Namespace) -> dict[str, Any]:
    t0 = time.monotonic()
    repo_p = Path(ns.repo).resolve()
    base_oid = _run_git_bounded(repo_p, ["rev-parse", f"{ns.base}^" + "{commit}"]).decode("utf-8").strip()
    ast_timeout = _check_positive_timeout(ns.ast_guard_timeout, "--ast-guard-timeout")
    fast_timeout = _check_positive_timeout(ns.fast_timeout, "--fast-timeout")

    tp0 = time.monotonic()
    td_path, mp_details = ensure_safe_temp_dir(ns.temp_dir, [repo_p], max_rel_len=ns.max_rel_len)
    temp_dir = str(td_path)
    checks: list[dict[str, Any]] = []

    # 1. MAX_PATH 3-layer check (cheapest; computed inside ensure_safe_temp_dir)
    checks.append({"name": "temp_max_path", "status": "PASS", "reason_code": "OK", "elapsed_sec": round(time.monotonic() - tp0, 3), "details": mp_details})

    # Compute tested_tree_oid cleanly (B-M3/B-M5)
    base_tree_oid, tested_tree_oid = compute_tested_tree_oid(repo_p, base_oid, ns.patch)

    # Check cache if enabled (TD-150 opt-in)
    cache_dir_p: Path | None = None
    cache_key: str | None = None
    if ns.cache_dir:
        cache_dir_p = validate_external_dir(ns.cache_dir, [repo_p], "--cache-dir")
        tool_shas = {
            "aud_pipeline.py": _lf_sha256(Path(__file__).resolve()),
            "draft_precheck.py": _lf_sha256(repo_p / "scripts/draft_precheck.py"),
        }
        cache_key = compute_stage_cache_key(
            "preflight-lint",
            tested_tree_oid=tested_tree_oid,
            tool_shas=tool_shas,
            env_sig=_collect_env_signature(),
            flags={"max_rel_len": ns.max_rel_len, "has_fast": bool(ns.patch and ns.plan and ns.definition and ns.prompt)},
        )
        cached = try_load_stage_cache(cache_dir_p, "preflight-lint", cache_key, tested_tree_oid=tested_tree_oid)
        if cached is not None:
            cb = {
                "enabled": True,
                "hit": True,
                "cache_kind": "aud_pipeline:preflight-lint",
                "cache_key": cache_key,
                "source_payload_sha256": _canonical_sha256(cached),
                "tested_tree_oid": tested_tree_oid,
                "bypass_reason": None,
            }
            return _build_envelope(
                subcommand="preflight-lint",
                base_oid=base_oid,
                candidate_sha=None,
                overall_status="PASS",
                exit_code=EXIT_PASS,
                elapsed_sec=time.monotonic() - t0,
                checks=cached["checks"],
                cache_block=cb,
            )

    # Prepare clean worktree if patch given, otherwise scan repo target files
    with tempfile.TemporaryDirectory(prefix="hhai-plint-", dir=temp_dir) as td:
        scan_root = repo_p
        scan_paths: list[str] = list(ns.files or [])
        if ns.patch:
            scan_root = Path(td) / "cand"
            _clone_isolated(repo_p, scan_root, td, "CLONE_FAILED", "preflight-lint clone failed")
            _run_git_bounded(scan_root, ["checkout", "-q", base_oid])
            patch_p = Path(ns.patch).resolve()
            if patch_p.read_bytes().strip():
                _run_git_bounded(scan_root, ["apply", "--index", str(patch_p)])
                _run_git_bounded(scan_root, ["add", "-A"])
            changed_raw = _run_git_bounded(scan_root, ["diff", "--name-only", "--cached", "-z", base_oid])
            scan_paths = [p.decode("utf-8") for p in changed_raw.split(b"\x00") if p]
        elif not scan_paths:
            status_raw = _run_git_bounded(repo_p, ["status", "--porcelain=v1", "--untracked-files=all", "-z"])
            scan_paths = [
                rel
                for rel in parse_git_status_z_paths(status_raw)
                if (repo_p / rel).is_file()
            ]

        # 2. File Hygiene & Extension-scoped Tab Lint
        t_hyg = time.monotonic()
        hyg_issues: list[str] = []
        git_cat_env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        git_cat_env["GIT_TERMINAL_PROMPT"] = "0"
        for rel in sorted(set(scan_paths)):
            fpath = scan_root / rel
            if fpath.is_file():
                cat_res = bounded_process.run_bounded(
                    ["git", "--no-optional-locks", "-C", str(repo_p), "cat-file", "-p", f"{base_oid}:{rel}"],
                    str(repo_p),
                    DEFAULT_GIT_TIMEOUT,
                    env=git_cat_env,
                    merge_stderr=True,
                )
                base_raw = cat_res.stdout if (cat_res.launch_error is None and not cat_res.timed_out and cat_res.returncode == 0) else None
                hyg_issues.extend(
                    lint_file_hygiene(rel, fpath.read_bytes(), tab_allowlist=ns.tab_allowlist or [], baseline_bytes=base_raw)
                )
        if hyg_issues:
            checks.append({"name": "file_hygiene", "status": "FAIL", "reason_code": "HYGIENE_VIOLATION", "elapsed_sec": round(time.monotonic() - t_hyg, 3), "details": {"issues": hyg_issues}})
            return _build_envelope(subcommand="preflight-lint", base_oid=base_oid, candidate_sha=None, overall_status="CHECK_FAIL", exit_code=EXIT_CHECK_FAIL, elapsed_sec=time.monotonic() - t0, checks=checks)
        checks.append({"name": "file_hygiene", "status": "PASS", "reason_code": "OK", "elapsed_sec": round(time.monotonic() - t_hyg, 3), "details": {"scanned": len(set(scan_paths))}})

        # 3. Full-repo exact-nodeid AST/ASCII guard pre-check (mechanizes §5.3 #33)
        base_guards = _list_base_present_files(repo_p, base_oid, [spec[1] for spec in FULL_REPO_AST_GUARD_SPECS])
        ast_res = run_full_repo_ast_guards(scan_root, base_present_files=base_guards, timeout=ast_timeout, temp_dir=temp_dir)
        ast_det: dict[str, Any] = {
            "tested_tree_oid": tested_tree_oid,
            "timeout_per_group_sec": ast_res["timeout_per_group_sec"],
            "groups": ast_res["groups"],
        }
        if ast_res["output_tail"]:
            ast_det["output_tail"] = ast_res["output_tail"]
        checks.append({
            "name": "static_ast_guard",
            "status": ast_res["status"],
            "reason_code": ast_res["reason_code"],
            "elapsed_sec": ast_res["elapsed_sec"],
            "details": ast_det,
        })
        if ast_res["exit_code"] != EXIT_PASS:
            ov = "INTERNAL_ERROR" if ast_res["exit_code"] == EXIT_INTERNAL else "CHECK_FAIL"
            return _build_envelope(subcommand="preflight-lint", base_oid=base_oid, candidate_sha=None, overall_status=ov, exit_code=ast_res["exit_code"], elapsed_sec=time.monotonic() - t0, checks=checks)

        # 4. B-3: Reuse draft_precheck.py --fast when patch + plan + definition + prompt provided
        if ns.patch and ns.plan and ns.definition and ns.prompt:
            t_fast = time.monotonic()
            fast_wd = Path(td) / "fast_wd"
            dp_cmd = [
                sys.executable, str(repo_p / "scripts/draft_precheck.py"),
                "--source", str(repo_p), "--patch", str(Path(ns.patch).resolve()),
                "--plan", str(Path(ns.plan).resolve()), "--definition", str(Path(ns.definition).resolve()),
                "--prompt", str(Path(ns.prompt).resolve()), "--workdir", str(fast_wd), "--fast",
            ]
            f_env = dict(os.environ)
            f_env["TEMP"] = str(temp_dir)
            f_env["TMP"] = str(temp_dir)
            f_res = bounded_process.run_bounded(dp_cmd, str(repo_p), fast_timeout, env=f_env, merge_stderr=True)
            if f_res.launch_error is not None or f_res.timed_out:
                checks.append({"name": "draft_precheck_fast", "status": "ERROR", "reason_code": "FAST_PRECHECK_TIMEOUT", "elapsed_sec": round(time.monotonic() - t_fast, 3), "details": {}})
                return _build_envelope(subcommand="preflight-lint", base_oid=base_oid, candidate_sha=None, overall_status="INTERNAL_ERROR", exit_code=EXIT_INTERNAL, elapsed_sec=time.monotonic() - t0, checks=checks)
            fr_p = fast_wd / "fast-result.json"
            ok_fast = f_res.returncode == 0 and fr_p.is_file() and json.loads(fr_p.read_text(encoding="utf-8")).get("overall") == "FAST_PRECHECK_PASS"
            if not ok_fast:
                checks.append({"name": "draft_precheck_fast", "status": "FAIL", "reason_code": "FAST_PRECHECK_FAIL", "elapsed_sec": round(time.monotonic() - t_fast, 3), "details": {"rc": f_res.returncode}})
                return _build_envelope(subcommand="preflight-lint", base_oid=base_oid, candidate_sha=None, overall_status="CHECK_FAIL", exit_code=EXIT_CHECK_FAIL, elapsed_sec=time.monotonic() - t0, checks=checks)
            checks.append({"name": "draft_precheck_fast", "status": "PASS", "reason_code": "OK", "elapsed_sec": round(time.monotonic() - t_fast, 3), "details": {"overall": "FAST_PRECHECK_PASS"}})

    cb_final = {
        "enabled": bool(cache_dir_p),
        "hit": False,
        "cache_kind": "aud_pipeline:preflight-lint" if cache_dir_p else None,
        "cache_key": cache_key,
        "source_payload_sha256": None,
        "tested_tree_oid": tested_tree_oid,
        "bypass_reason": None if cache_dir_p else "NOT_ENABLED",
    }
    if cache_dir_p and cache_key:
        store_stage_cache(cache_dir_p, "preflight-lint", cache_key, {"exit_code": EXIT_PASS, "overall_status": "PASS", "tested_tree_oid": tested_tree_oid, "checks": checks})
    return _build_envelope(
        subcommand="preflight-lint", base_oid=base_oid, candidate_sha=None,
        overall_status="PASS", exit_code=EXIT_PASS, elapsed_sec=time.monotonic() - t0, checks=checks, cache_block=cb_final,
    )


def _stripped_win_env(basetemp: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() not in WIN_STRIP_KEYS}
    env["TEMP"] = str(basetemp)
    env["TMP"] = str(basetemp)
    return env


def _docker_run_isolated(
    *,
    docker_ref: str,
    sh_cmd: str,
    work_dir: Path,
    timeout: float,
    in_files: list[tuple[Path, str]] = (),
    required_outputs: list[str] = (),
    out_dir_dest: Path | None = None,
    deps_volume: str | None = None,
    name_prefix: str = "hhai-ctr",
    cpus: int = 2,
    expected_image_id: str | None = None,
    host_lock_path: Path | str | None = None,
    proc_list_fn: Any = None,
) -> dict[str, Any]:
    """Run Option A read-only container via single entrypoint docker_verify.run_isolated_container."""
    dinfo = validate_docker_image_ref(docker_ref)
    try:
        return docker_verify.run_isolated_container(
            docker_ref=str(dinfo["ref"]), sh_cmd=sh_cmd, work_dir=work_dir, timeout=timeout,
            in_files=list(in_files), required_outputs=list(required_outputs), out_dir_dest=out_dir_dest,
            deps_volume=deps_volume, name_prefix=name_prefix, cpus=cpus,
            expected_image_id=expected_image_id, host_lock_path=host_lock_path, proc_list_fn=proc_list_fn,
        )
    except docker_verify.DockerVerifyError as exc:
        raise PipelineError(exc.exit_code, exc.reason_code, exc.detail) from None


def _stage_docker_repo_bundle(
    *,
    repo_p: Path,
    base_oid: str,
    patch_path: Path | None,
    work_dir: Path,
    clone_fail_msg: str,
    require_audited_tags: bool,
) -> tuple[Path, Path, list[str], bool]:
    """TD-167: Verify full-history repo, stage optional patch as snapshot commit, and create git bundle."""
    is_shallow = _run_git_bounded(repo_p, ["rev-parse", "--is-shallow-repository"]).decode("utf-8", errors="replace").strip().lower()
    if is_shallow == "true":
        raise PipelineError(EXIT_CHECK_FAIL, "DOCKER_SHALLOW_REPO", f"shallow clone not supported for docker bundle: {repo_p}")
    src_tree = work_dir / "tree"
    _clone_isolated(repo_p, src_tree, str(work_dir), "GIT_CLONE_FAILED", clone_fail_msg)
    _run_git_bounded(src_tree, ["checkout", "-q", "-B", "main", base_oid])
    has_patch = patch_path is not None and bool(patch_path.read_bytes().strip())
    if has_patch:
        _run_git_bounded(src_tree, ["apply", "--index", str(patch_path.resolve())])
        _run_git_bounded(src_tree, ["add", "-A"])
        _run_git_bounded(src_tree, ["-c", "user.name=aud", "-c", "user.email=aud@local", "commit", "-q", "-m", "snapshot"])
    audited_tags = sorted(
        t.strip() for t in _run_git_bounded(src_tree, ["tag", "-l", "audited-*"]).decode("utf-8", errors="replace").splitlines() if t.strip()
    )
    if require_audited_tags and not audited_tags:
        raise PipelineError(EXIT_CHECK_FAIL, "DOCKER_VERIFY_ALL_NO_AUDITED_TAGS", "no audited-* tags found in source repo")
    bundle_p = work_dir / "repo.bundle"
    _run_git_bounded(src_tree, ["bundle", "create", str(bundle_p), "HEAD", "refs/heads/main", *[f"refs/tags/{t}" for t in audited_tags]])
    return src_tree, bundle_p, audited_tags, has_patch


def _docker_archive_and_run(
    *,
    repo_p: Path,
    base_oid: str,
    patch_path: Path | None,
    docker_info: dict[str, str | None],
    test_targets: list[str],
    docker_timeout: float,
    host_tested_tree_oid: str,
    deps_volume: str | None = None,
    uv_lock_sha256: str | None = None,
    docker_artifact_json_out: Path | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="hhai-darchive-") as td:
        src_tree, bundle_p, audited_tags, has_patch = _stage_docker_repo_bundle(
            repo_p=repo_p, base_oid=base_oid, patch_path=patch_path,
            work_dir=Path(td), clone_fail_msg="docker bundle clone failed", require_audited_tags=False,
        )
        host_head_oid = _run_git_bounded(src_tree, ["rev-parse", "HEAD"]).decode("utf-8", errors="replace").strip()
        host_commit_count = _run_git_bounded(src_tree, ["rev-list", "--count", "HEAD"]).decode("utf-8", errors="replace").strip()
        if not re.fullmatch(r"[0-9a-f]{40}", host_head_oid) or not host_commit_count.isdigit() or int(host_commit_count) < 1:
            raise PipelineError(EXIT_INTERNAL, "DOCKER_BUNDLE_META_INVALID", f"invalid bundle metadata: {host_head_oid!r}/{host_commit_count!r}")
        if not has_patch and host_head_oid != base_oid:
            raise PipelineError(EXIT_CHECK_FAIL, "DOCKER_HEAD_MISMATCH", f"clean base head {host_head_oid} != {base_oid}")
        expected_tag_count = len(audited_tags)

        tests_arg = " ".join(shlex.quote(t) for t in test_targets)
        base_env = "env -i PATH=/opt/node-nvmrc/bin:/usr/local/bin:/usr/bin:/bin HOME=/home/tester USER=tester LOGNAME=tester PYTHONPYCACHEPREFIX=/tmp/pyc LANG=C.UTF-8 CI=true GITHUB_ACTIONS=true"
        art_out_dir = (Path(td) / "art_out") if docker_artifact_json_out is not None else None
        req_out = ["env_matrix_result.json"] if docker_artifact_json_out is not None else []
        art_snippet = (
            f"set +e; {base_env} python3 -m pytest -p no:cacheprovider -q --basetemp=/tmp/bt {tests_arg} >/tmp/pytest.out 2>&1; RC=$?; "
            "cat /tmp/pytest.out; python3 -c \"import json,sys; json.dump({'rc':int(sys.argv[1]),'tree_oid':sys.argv[2]}, open('/work_out/env_matrix_result.json','w'))\" $RC \"$OID\"; exit $RC"
            if docker_artifact_json_out is not None else
            f"exec {base_env} python3 -m pytest -p no:cacheprovider -q --basetemp=/tmp/bt {tests_arg}"
        )
        inner_sh = (
            "set -e; mkdir -p /tmp/bt /tmp/pyc; "
            "git clone -q -c core.autocrlf=false -c core.symlinks=true /work_in/repo.bundle /tmp/work; "
            "cd /tmp/work; git config core.autocrlf false; git config core.symlinks true; "
            "OID=$(git rev-parse 'HEAD^{tree}'); echo CONTAINER_TREE_OID=$OID; "
            f"[ \"$OID\" = \"{host_tested_tree_oid}\" ] || {{ echo TREE_OID_MISMATCH; exit 9; }}; "
            "HOID=$(git rev-parse HEAD); echo CONTAINER_HEAD_OID=$HOID; "
            f"[ \"$HOID\" = \"{host_head_oid}\" ] || {{ echo HEAD_OID_MISMATCH; exit 10; }}; "
            "CNT=$(git rev-list --count HEAD); echo CONTAINER_COMMIT_COUNT=$CNT; "
            f"[ \"$CNT\" = \"{host_commit_count}\" ] || {{ echo COMMIT_COUNT_MISMATCH; exit 11; }}; "
            "TCNT=$(git tag -l 'audited-*' | wc -l | tr -d ' '); echo CONTAINER_AUDITED_TAGS=$TCNT; "
            f"[ \"$TCNT\" = \"{expected_tag_count}\" ] || {{ echo AUDITED_TAG_COUNT_MISMATCH; exit 12; }}; "
            + art_snippet
        )
        ctr_res = _docker_run_isolated(
            docker_ref=str(docker_info["ref"]), sh_cmd=inner_sh, work_dir=Path(td), timeout=docker_timeout,
            in_files=[(bundle_p, "repo.bundle")], required_outputs=req_out, out_dir_dest=art_out_dir,
            deps_volume=deps_volume, name_prefix="hhai-envm",
        )
        if docker_artifact_json_out is not None:
            docker_artifact_json_out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(art_out_dir / "env_matrix_result.json", docker_artifact_json_out)
        resolved_image_id = ctr_res["image_id"]
        res_dict: dict[str, Any] = {
            "rc": ctr_res["rc"], "elapsed_sec": round(time.monotonic() - t0, 3),
            "tested_tree_oid": host_tested_tree_oid, "head_oid": host_head_oid,
            "commit_count": int(host_commit_count), "expected_audited_tag_count": expected_tag_count,
            "docker_image_digest": docker_info.get("repo_digest") or resolved_image_id,
            "image_id": resolved_image_id, "uv_lock_sha256": uv_lock_sha256,
            "skipped_count": _count_pytest_skipped(ctr_res["stdout"]), "probe_metrics": ctr_res.get("probe_metrics"),
            "output_tail": ctr_res["stdout"].splitlines()[-10:],
        }
        if docker_artifact_json_out is not None:
            res_dict["env_matrix_result_json"] = str(docker_artifact_json_out)
        return res_dict


def _docker_verify_all_and_run(
    *,
    repo_p: Path,
    base_oid: str,
    patch_path: Path | None,
    docker_image: str | None,
    image_manifest: Path,
    verify_mode: str,
    node_track: str,
    docker_timeout: float,
    host_tested_tree_oid: str,
    host_lock_path: Path | str | None = None,
    docker_artifact_json_out: Path | None = None,
) -> dict[str, Any]:
    """Slip #10: Run full verify_all.py inside Option A verify-runner across selected Node tracks."""
    t0 = time.monotonic()
    try:
        mf = docker_verify.load_image_manifest(image_manifest)
    except docker_verify.DockerVerifyError as exc:
        raise PipelineError(exc.exit_code, exc.reason_code, exc.detail) from None
    expected_id = str(mf["verify_runner"]["image_id"])
    docker_ref = docker_image or expected_id
    with tempfile.TemporaryDirectory(prefix="hhai-dva-") as td:
        src_tree, bundle_p, audited_tags, _ = _stage_docker_repo_bundle(
            repo_p=repo_p, base_oid=base_oid, patch_path=patch_path,
            work_dir=Path(td), clone_fail_msg="docker-verify-all clone failed", require_audited_tags=True,
        )
        nvmrc_ver = (src_tree / ".nvmrc").read_text(encoding="utf-8").strip()
        lts_ver = (src_tree / ".node-lts-version").read_text(encoding="utf-8").strip()
        all_tracks = [("nvmrc", nvmrc_ver, "/opt/node-nvmrc/bin"), ("lts", lts_ver, "/opt/node-lts/bin")]
        tracks = all_tracks if node_track == "both" else [t for t in all_tracks if t[0] == node_track]
        art_dir = Path(td) / "art"
        ctr_res = _docker_run_isolated(
            docker_ref=docker_ref,
            sh_cmd=docker_verify.build_verify_all_sh(
                host_tested_tree_oid=host_tested_tree_oid, tracks=tracks, verify_mode=verify_mode,
                expected_audited_tag_count=len(audited_tags),
            ),
            work_dir=Path(td), timeout=docker_timeout,
            in_files=[(bundle_p, "repo.bundle")], required_outputs=["verify_all_result.json"],
            out_dir_dest=art_dir, name_prefix="hhai-envm", cpus=4,
            expected_image_id=expected_id, host_lock_path=host_lock_path,
        )
        res_file = art_dir / "verify_all_result.json"
        if docker_artifact_json_out is not None:
            docker_artifact_json_out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(res_file, docker_artifact_json_out)
        try:
            vdoc = docker_verify.validate_verify_all_result(
                res_file, expected_tracks=[(t[0], t[1]) for t in tracks], verify_mode=verify_mode,
                expected_audited_tag_count=len(audited_tags),
            )
        except docker_verify.DockerVerifyError as exc:
            raise PipelineError(exc.exit_code, exc.reason_code, exc.detail) from None
        return {
            "rc": ctr_res["rc"], "elapsed_sec": round(time.monotonic() - t0, 3), "tested_tree_oid": host_tested_tree_oid,
            "verify_mode": verify_mode, "node_track": node_track, "image_id": ctr_res["image_id"],
            "expected_audited_tag_count": len(audited_tags),
            "container_audited_tag_count": vdoc.get("container_audited_tag_count"),
            "runs": vdoc["runs"], "probe_metrics": ctr_res.get("probe_metrics"),
            "clock_skew_sec": ctr_res.get("clock_skew_sec"),
            **({"env_matrix_result_json": str(docker_artifact_json_out)} if docker_artifact_json_out is not None else {}),
        }

def _count_pytest_skipped(output_text: str) -> int:
    clean = ANSI_RE.sub("", output_text)
    return max((int(m.group(1)) for m in PYTEST_SKIPPED_RE.finditer(clean)), default=0)


def _scrub_local_pytest_env(base_env: dict[str, str], *, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in base_env.items() if k.upper() not in ABLATE_SCRUB_ENV_KEYS}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update(extra)
    return env


@contextlib.contextmanager
def _prepare_local_env_matrix_exec_dir(
    repo_p: Path,
    base_oid: str,
    patch_path: Path | None,
    temp_dir: str,
):
    """S1/S2/N4: Share one isolated clone for patch+write-tree+pytest, or run read-only clean check."""
    base_tree_oid = _run_git_bounded(repo_p, ["rev-parse", f"{base_oid}^{{tree}}"]).decode("utf-8").strip()
    if patch_path is None:
        head_tree_oid = _run_git_bounded(repo_p, ["rev-parse", "HEAD^{tree}"]).decode("utf-8").strip()
        status_raw = _run_git_bounded(repo_p, ["status", "--porcelain=v1", "--untracked-files=all"])
        if head_tree_oid != base_tree_oid or bool(status_raw.strip()):
            raise PipelineError(
                EXIT_CHECK_FAIL,
                "ENV_MATRIX_TREE_MISMATCH",
                f"head={head_tree_oid} expected={base_tree_oid} dirty={bool(status_raw.strip())}",
            )
        yield repo_p, base_tree_oid, False
        return

    if not patch_path.is_file():
        raise PipelineError(EXIT_INVALID_ARGS, "PATCH_NOT_FOUND", f"patch not found: {patch_path}")
    patch_bytes = patch_path.read_bytes()
    with tempfile.TemporaryDirectory(prefix="hhai-emx-", dir=temp_dir) as td:
        work_clone = Path(td) / "c"
        _clone_isolated(repo_p, work_clone, td, "GIT_CLONE_FAILED", "env-matrix isolated clone failed")
        _run_git_bounded(work_clone, ["checkout", "-q", "--detach", base_oid])
        if patch_bytes.strip():
            try:
                _run_git_bounded(work_clone, ["apply", "--index", str(patch_path)])
            except PipelineError as exc:
                if exc.exit_code == EXIT_INVALID_ARGS:
                    raise PipelineError(EXIT_INVALID_ARGS, "PATCH_APPLY_FAILED", exc.detail) from None
                raise
        actual_tree_oid = _run_git_bounded(work_clone, ["write-tree"]).decode("utf-8").strip()
        if patch_bytes.strip() and actual_tree_oid == base_tree_oid:
            raise PipelineError(EXIT_CHECK_FAIL, "EMPTY_PATCH_TREE_UNCHANGED", "non-empty patch yielded unchanged tree OID")
        yield work_clone, actual_tree_oid, True


def _env_matrix_exec(ns: argparse.Namespace) -> dict[str, Any]:
    t0 = time.monotonic()
    repo_p = Path(ns.repo).resolve()
    base_oid = _run_git_bounded(repo_p, ["rev-parse", f"{ns.base}^" + "{commit}"]).decode("utf-8").strip()
    pytest_to = _check_positive_timeout(ns.pytest_timeout, "--pytest-timeout")
    docker_to = _check_positive_timeout(ns.docker_timeout, "--docker-timeout")
    patch_p = Path(ns.patch).resolve() if ns.patch else None
    td_path, _ = ensure_safe_temp_dir(ns.temp_dir, [repo_p], max_rel_len=EMX_PATCH_MAX_REL_LEN if patch_p is not None else 60)
    temp_dir = str(td_path)

    mode = getattr(ns, "mode", None)
    test_targets = list(ns.tests or [])
    if mode != "docker-verify-all" and not test_targets:
        raise PipelineError(EXIT_INVALID_ARGS, "NO_TESTS_SPECIFIED", "--tests required for env-matrix")

    if mode == "docker-verify-all":
        _, tested_tree_oid = compute_tested_tree_oid(repo_p, base_oid, patch_p)
        mf_p = Path(ns.image_manifest).resolve() if getattr(ns, "image_manifest", None) else (repo_p / "scripts" / "verify-runner-image-manifest.json")
        res = _docker_verify_all_and_run(
            repo_p=repo_p, base_oid=base_oid, patch_path=patch_p, docker_image=ns.docker_image,
            image_manifest=mf_p, verify_mode=getattr(ns, "verify_mode", "sequential"),
            node_track=getattr(ns, "node_track", "both"), docker_timeout=docker_to,
            host_tested_tree_oid=tested_tree_oid, host_lock_path=getattr(ns, "host_lock_path", None),
            docker_artifact_json_out=Path(ns.docker_artifact_json_out).resolve() if ns.docker_artifact_json_out else None,
        )
        checks = [{"name": "docker_verify_all", "status": "PASS", "reason_code": "OK", "elapsed_sec": res["elapsed_sec"], "details": res}]
        return _build_envelope(
            subcommand="env-matrix", base_oid=base_oid, candidate_sha=None,
            overall_status="PASS", exit_code=EXIT_PASS, elapsed_sec=time.monotonic() - t0, checks=checks,
            cache_block={"enabled": False, "hit": False, "cache_kind": None, "cache_key": None, "source_payload_sha256": None, "tested_tree_oid": tested_tree_oid, "bypass_reason": "NOT_ENABLED"},
        )

    if mode == "docker-linux":
        _, tested_tree_oid = compute_tested_tree_oid(repo_p, base_oid, patch_p)
        dinfo = validate_docker_image_ref(ns.docker_image or "")
        uv_p = repo_p / "uv.lock"
        uv_sha = _lf_sha256(uv_p) if uv_p.is_file() else None
        if ns.prepare_deps_volume:
            if not ns.deps_volume:
                raise PipelineError(EXIT_INVALID_ARGS, "MISSING_DEPS_VOLUME", "--deps-volume required with --prepare-deps-volume")
            v_res = bounded_process.run_bounded(
                ["docker", "volume", "create", ns.deps_volume], str(repo_p), 30.0, merge_stderr=True
            )
            if v_res.launch_error is not None or v_res.returncode != 0:
                raise PipelineError(EXIT_INTERNAL, "DOCKER_VOLUME_FAILED", "cannot create deps volume")
        res = _docker_archive_and_run(
            repo_p=repo_p, base_oid=base_oid, patch_path=patch_p, docker_info=dinfo,
            test_targets=test_targets, docker_timeout=docker_to, host_tested_tree_oid=tested_tree_oid,
            deps_volume=ns.deps_volume, uv_lock_sha256=uv_sha,
            docker_artifact_json_out=Path(ns.docker_artifact_json_out).resolve() if ns.docker_artifact_json_out else None,
        )
        ok = res["rc"] == 0
        checks = [{"name": "docker_linux", "status": "PASS" if ok else "FAIL", "reason_code": "OK" if ok else "DOCKER_TESTS_FAILED", "elapsed_sec": res["elapsed_sec"], "details": res}]
        return _build_envelope(
            subcommand="env-matrix", base_oid=base_oid, candidate_sha=None,
            overall_status="PASS" if ok else "CHECK_FAIL", exit_code=EXIT_PASS if ok else EXIT_CHECK_FAIL,
            elapsed_sec=time.monotonic() - t0, checks=checks,
            cache_block={"enabled": False, "hit": False, "cache_kind": None, "cache_key": None, "source_payload_sha256": None, "tested_tree_oid": tested_tree_oid, "bypass_reason": "NOT_ENABLED"},
        )

    if mode == "min-env":
        checks = []
        if _is_windows() and not ns.docker_image:
            # Run Windows analogue explicitly labelled windows_analogue; decide NOT_RUN_PLATFORM exit code via B-M2
            with _prepare_local_env_matrix_exec_dir(repo_p, base_oid, patch_p, temp_dir) as (exec_dir, tested_tree_oid, isolated_clone), tempfile.TemporaryDirectory(prefix="hhai-wanalogue-", dir=temp_dir) as td:
                bt = Path(td) / "bt"
                bt.mkdir()
                w_env = _scrub_local_pytest_env(_stripped_win_env(bt))
                w_cmd = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", f"--basetemp={bt}", *test_targets]
                w_res = bounded_process.run_bounded(w_cmd, str(exec_dir), pytest_to, env=w_env, merge_stderr=True)
                if w_res.launch_error is not None or w_res.timed_out:
                    raise PipelineError(EXIT_INTERNAL, "WIN_ANALOGUE_TIMEOUT", "windows_analogue timed out")
                w_ok = w_res.returncode == 0
                checks.append({
                    "name": "windows_analogue",
                    "status": "PASS" if w_ok else "FAIL",
                    "reason_code": "OK" if w_ok else "WIN_ANALOGUE_FAILED",
                    "elapsed_sec": round(time.monotonic() - t0, 3),
                    "details": {"rc": w_res.returncode, "tested_tree_oid": tested_tree_oid, "exec_tree_oid": tested_tree_oid, "isolated_clone": isolated_clone},
                })
            # B-M2: Non-Linux without Docker defaults to exit 1 CHECK_FAIL unless explicit --allow-not-run-platform (without --require-linux)
            allowed = bool(ns.allow_not_run_platform) and not bool(ns.require_linux)
            checks.append({
                "name": "linux_min_env",
                "status": "SKIPPED" if allowed else "FAIL",
                "reason_code": "NOT_RUN_PLATFORM",
                "elapsed_sec": 0.0,
                "details": {"platform": sys.platform, "allowed_not_run": allowed},
            })
            return _build_envelope(
                subcommand="env-matrix", base_oid=base_oid, candidate_sha=None,
                overall_status="NOT_RUN_PLATFORM" if (allowed and w_ok) else "CHECK_FAIL",
                exit_code=EXIT_PASS if (allowed and w_ok) else EXIT_CHECK_FAIL,
                elapsed_sec=time.monotonic() - t0, checks=checks,
            )

        if not _is_windows():
            # Native Linux strict env -i whitelist
            with _prepare_local_env_matrix_exec_dir(repo_p, base_oid, patch_p, temp_dir) as (exec_dir, tested_tree_oid, isolated_clone), tempfile.TemporaryDirectory(prefix="hhai-linmin-", dir=temp_dir) as td:
                cmd = [
                    "env", "-i",
                    f"PATH={os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin')}",
                    "HOME=/tmp", "LANG=C.UTF-8", "CI=true", "GITHUB_ACTIONS=true", "PYTHONDONTWRITEBYTECODE=1",
                    sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", f"--basetemp={td}", *test_targets,
                ]
                l_res = bounded_process.run_bounded(cmd, str(exec_dir), pytest_to, env=_scrub_local_pytest_env(os.environ), merge_stderr=True)
                if l_res.launch_error is not None or l_res.timed_out:
                    raise PipelineError(EXIT_INTERNAL, "LINUX_MIN_ENV_TIMEOUT", "linux min-env timed out")
                ok = l_res.returncode == 0
                checks = [{"name": "linux_min_env", "status": "PASS" if ok else "FAIL", "reason_code": "OK" if ok else "LINUX_MIN_ENV_FAILED", "elapsed_sec": round(time.monotonic() - t0, 3), "details": {"rc": l_res.returncode, "exec_tree_oid": tested_tree_oid, "isolated_clone": isolated_clone, "skipped_count": _count_pytest_skipped(l_res.stdout.decode("utf-8", errors="replace"))}}]
                return _build_envelope(subcommand="env-matrix", base_oid=base_oid, candidate_sha=None, overall_status="PASS" if ok else "CHECK_FAIL", exit_code=EXIT_PASS if ok else EXIT_CHECK_FAIL, elapsed_sec=time.monotonic() - t0, checks=checks)

        # Windows with --docker-image delegates cleanly to Docker strict env -i
        _, tested_tree_oid = compute_tested_tree_oid(repo_p, base_oid, patch_p)
        dinfo = validate_docker_image_ref(ns.docker_image)
        res = _docker_archive_and_run(
            repo_p=repo_p, base_oid=base_oid, patch_path=patch_p, docker_info=dinfo,
            test_targets=test_targets, docker_timeout=docker_to, host_tested_tree_oid=tested_tree_oid,
        )
        ok = res["rc"] == 0
        checks = [{"name": "linux_min_env_docker", "status": "PASS" if ok else "FAIL", "reason_code": "OK" if ok else "DOCKER_FAILED", "elapsed_sec": res["elapsed_sec"], "details": res}]
        return _build_envelope(subcommand="env-matrix", base_oid=base_oid, candidate_sha=None, overall_status="PASS" if ok else "CHECK_FAIL", exit_code=EXIT_PASS if ok else EXIT_CHECK_FAIL, elapsed_sec=time.monotonic() - t0, checks=checks)

    # output-form mode: CLEAN, CI=true, FORCE_COLOR=1, PY_COLORS=1 (parallel first, sequential fallback on non-timeout failure)
    variants: list[tuple[str, dict[str, str]]] = [
        ("CLEAN", {}),
        ("CI_TRUE", {"CI": "true", "GITHUB_ACTIONS": "true"}),
        ("FORCE_COLOR", {"FORCE_COLOR": "1"}),
        ("PY_COLORS", {"PY_COLORS": "1"}),
    ]
    with _prepare_local_env_matrix_exec_dir(repo_p, base_oid, patch_p, temp_dir) as (exec_dir, tested_tree_oid, isolated_clone), tempfile.TemporaryDirectory(prefix="hhai-oform-", dir=temp_dir) as td:
        def _run_var(name: str, extra: dict[str, str], tag: str) -> dict[str, Any]:
            vt0 = time.monotonic()
            bt = Path(td) / f"{tag}_{name}"
            bt.mkdir(parents=True, exist_ok=True)
            v_env = _scrub_local_pytest_env(os.environ, extra={"TEMP": str(bt), "TMP": str(bt), **extra})
            v_cmd = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", f"--basetemp={bt}", *test_targets]
            r = bounded_process.run_bounded(v_cmd, str(exec_dir), pytest_to, env=v_env, merge_stderr=True)
            is_to = r.timed_out or (r.launch_error is not None)
            entry: dict[str, Any] = {
                "name": name,
                "timed_out": is_to,
                "rc": r.returncode,
                "elapsed_sec": round(time.monotonic() - vt0, 3),
            }
            if r.returncode != 0 and not is_to:
                nids = _parse_pytest_failed_nodeids(r.stdout.decode("utf-8", errors="replace"))
                entry["failed_nodeids"] = nids
                entry["failed_nodeids_unparsed"] = len(nids) == 0
            return entry

        par_results: list[dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(_run_var, vname, vextra, "par") for vname, vextra in variants]
            for f in futs:
                par_results.append(f.result())

        if any(r["timed_out"] for r in par_results):
            checks = [{"name": "output_form_parallel", "status": "ERROR", "reason_code": "OUTPUT_FORM_TIMEOUT", "elapsed_sec": round(time.monotonic() - t0, 3), "details": {"parallel": par_results, "exec_tree_oid": tested_tree_oid, "isolated_clone": isolated_clone}}]
            return _build_envelope(subcommand="env-matrix", base_oid=base_oid, candidate_sha=None, overall_status="INTERNAL_ERROR", exit_code=EXIT_INTERNAL, elapsed_sec=time.monotonic() - t0, checks=checks)

        if all(r["rc"] == 0 for r in par_results):
            checks = [{"name": "output_form", "status": "PASS", "reason_code": "OK", "elapsed_sec": round(time.monotonic() - t0, 3), "details": {"parallel": par_results, "exec_tree_oid": tested_tree_oid, "isolated_clone": isolated_clone}}]
            return _build_envelope(subcommand="env-matrix", base_oid=base_oid, candidate_sha=None, overall_status="PASS", exit_code=EXIT_PASS, elapsed_sec=time.monotonic() - t0, checks=checks)

        # Sequential fallback for non-timeout failure
        seq_results = [_run_var(vname, vextra, "seq") for vname, vextra in variants]
        if any(r["timed_out"] for r in seq_results):
            checks = [{"name": "output_form_sequential", "status": "ERROR", "reason_code": "OUTPUT_FORM_TIMEOUT", "elapsed_sec": round(time.monotonic() - t0, 3), "details": {"parallel": par_results, "sequential": seq_results, "exec_tree_oid": tested_tree_oid, "isolated_clone": isolated_clone}}]
            return _build_envelope(subcommand="env-matrix", base_oid=base_oid, candidate_sha=None, overall_status="INTERNAL_ERROR", exit_code=EXIT_INTERNAL, elapsed_sec=time.monotonic() - t0, checks=checks)

        seq_ok = all(r["rc"] == 0 for r in seq_results)
        status_label = "PASS_WITH_PARALLEL_INTERFERENCE" if seq_ok else "CHECK_FAIL"
        checks = [{
            "name": "output_form",
            "status": "PASS" if seq_ok else "FAIL",
            "reason_code": status_label if seq_ok else "OUTPUT_FORM_FAILED",
            "elapsed_sec": round(time.monotonic() - t0, 3),
            "details": {"parallel": par_results, "sequential": seq_results, "parallel_failed_nodeids": _collect_parallel_failed_summary(par_results), "exec_tree_oid": tested_tree_oid, "isolated_clone": isolated_clone},
        }]
        return _build_envelope(
            subcommand="env-matrix", base_oid=base_oid, candidate_sha=None,
            overall_status=status_label, exit_code=EXIT_PASS if seq_ok else EXIT_CHECK_FAIL,
            elapsed_sec=time.monotonic() - t0, checks=checks,
        )


_PYTEST_FAIL_LINE_RE = re.compile(r"^(FAILED|ERROR)\s+(\S.+)$")


def _parse_pytest_failed_nodeids(output_text: str) -> list[str]:
    """TD-211 / NB2: Extract sorted unique pytest FAILED/ERROR nodeids or collection files."""
    found: set[str] = set()
    for raw in ANSI_RE.sub("", output_text).splitlines():
        m = _PYTEST_FAIL_LINE_RE.match(raw.strip())
        if not m:
            continue
        target = m.group(2).split(" - ", 1)[0].strip()
        if target:
            found.add(target)
    return sorted(found)


def _collect_parallel_failed_summary(par_results: list[dict[str, Any]]) -> dict[str, Any]:
    by_variant: dict[str, list[str]] = {}
    union_set: set[str] = set()
    unparsed: list[str] = []
    for r in par_results:
        if r.get("rc", 0) != 0 and not r.get("timed_out"):
            nids = list(r.get("failed_nodeids") or [])
            by_variant[r["name"]] = nids
            union_set.update(nids)
            if r.get("failed_nodeids_unparsed"):
                unparsed.append(r["name"])
    return {"by_variant": by_variant, "union": sorted(union_set), "unparsed_variants": unparsed}


def _eval_mutate_budget_in_tree(
    *,
    cand_dir: Path,
    td: Path,
    base_tests: list[str],
    elapsed: float,
    mapping: dict[str, list[str]],
    default_tests: list[str],
    file_mutant_counts: dict[str, int],
    mutate_total_timeout: float,
    mutate_workers: str | int,
    probe_to: float,
    clock: Any,
) -> tuple[str | None, dict[str, Any], float]:
    total_to = _check_positive_timeout(mutate_total_timeout, "--mutate-total-timeout")
    if total_to > DEFAULT_DSO_OVERALL_BUDGET:
        raise PipelineError(EXIT_INVALID_ARGS, "INVALID_MUTATE_BUDGET", f"--mutate-total-timeout ({total_to}s) exceeds overall budget ({DEFAULT_DSO_OVERALL_BUDGET}s)")
    try:
        workers_int = diff_ast_mutate.resolve_workers(mutate_workers)
    except diff_ast_mutate.ToolError as exc:
        raise PipelineError(EXIT_INVALID_ARGS, exc.code, exc.detail) from None
    groups_map: dict[tuple[str, ...], int] = {}
    for rel, cnt in sorted(file_mutant_counts.items()):
        if cnt <= 0:
            continue
        try:
            tup = tuple(sorted({t.replace("\\", "/") for t in diff_ast_mutate.resolve_tests_for_file(rel, mapping, default_tests)}))
        except diff_ast_mutate.ToolError as exc:
            raise PipelineError(EXIT_CHECK_FAIL, exc.code, exc.detail) from None
        groups_map[tup] = groups_map.get(tup, 0) + int(cnt)
    rows: list[dict[str, Any]] = []
    if len(groups_map) == 1 and list(next(iter(groups_map))) == base_tests:
        only_tup, only_cnt = next(iter(groups_map.items()))
        rows.append({"tests": list(only_tup), "mutants": only_cnt, "baseline_sec": elapsed, "group_est_sec": round(elapsed * only_cnt / workers_int + elapsed, 3)})
    elif groups_map:
        for g_idx, (tup, m_cnt) in enumerate(sorted(groups_map.items())):
            gbt = td / f"bt_{g_idx}"
            gbt.mkdir()
            gt0 = clock()
            gcmd = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", f"--basetemp={gbt}", *tup]
            gr = bounded_process.run_bounded(gcmd, str(cand_dir), probe_to, env=_build_dso_baseline_env(td), merge_stderr=True)
            gel = round(max(0.0, clock() - gt0), 3)
            if gr.launch_error is not None or gr.timed_out or gr.returncode != 0:
                return "TEST_MAP_BASELINE_FAILED", {"failed_group": {"tests": list(tup), "rc": gr.returncode, "timed_out": gr.timed_out}}, gel
            rows.append({"tests": list(tup), "mutants": m_cnt, "baseline_sec": gel, "group_est_sec": round(gel * m_cnt / workers_int + gel, 3)})
    est_total = round(sum(r["baseline_sec"] * r["mutants"] for r in rows) / workers_int + sum(r["baseline_sec"] for r in rows), 3)
    exceeded = est_total > total_to
    mb: dict[str, Any] = {
        "groups": rows,
        "workers": workers_int,
        "estimated_total_sec": est_total,
        "mutate_total_timeout": total_to,
        "overall_budget_sec": float(DEFAULT_DSO_OVERALL_BUDGET),
        "exceeded": exceeded,
    }
    if exceeded:
        mb["hint"] = "shrink test-map or raise --mutate-total-timeout / --mutate-workers"
        return "MUTATE_BUDGET_EXCEEDED", {"mutate_budget": mb}, elapsed
    return None, {"mutate_budget": mb}, elapsed


def parse_pytest_durations_by_file(output_text: str) -> list[dict[str, Any]]:
    """Aggregate pytest --durations=0 call/setup/teardown seconds by test file sorted slowest-first."""
    clean = ANSI_RE.sub("", output_text)
    totals: dict[str, dict[str, Any]] = {}
    for line in clean.splitlines():
        m = PYTEST_DURATION_LINE_RE.match(line)
        if not m:
            continue
        sec = float(m.group(1))
        nodeid = m.group(2).replace("\\", "/")
        frel = nodeid.split("::", 1)[0]
        rec = totals.setdefault(frel, {"file": frel, "total_sec": 0.0, "phases_count": 0, "top_nodeid": nodeid, "_top_sec": -1.0})
        rec["total_sec"] += sec
        rec["phases_count"] += 1
        if sec > rec["_top_sec"]:
            rec["_top_sec"] = sec
            rec["top_nodeid"] = nodeid
    ranked = [
        {"file": r["file"], "total_sec": round(r["total_sec"], 3), "phases_count": r["phases_count"], "top_nodeid": r["top_nodeid"]}
        for r in totals.values()
    ]
    ranked.sort(key=lambda r: (-r["total_sec"], r["file"]))
    return ranked


def _build_dso_baseline_env(tmp_dir: Path) -> dict[str, str]:
    """Q5 parity: Match dso_verify + diff_ast_mutate baseline slot environment scrubbing."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["TEMP"] = str(tmp_dir)
    env["TMP"] = str(tmp_dir)
    env["TMPDIR"] = str(tmp_dir)
    return env


def check_test_map_baseline_budget(
    *,
    repo_p: Path,
    base_oid: str,
    patch_path: Path | None,
    changed_paths: list[str],
    test_map_path: Path,
    baseline_max_sec: float = DEFAULT_BASELINE_MAX_SEC,
    probe_timeout: float = DEFAULT_BASELINE_PROBE_TIMEOUT,
    temp_dir: str | Path | None = None,
    monotonic_fn: Any = None,
    file_mutant_counts: dict[str, int] | None = None,
    mutate_total_timeout: float | None = None,
    mutate_workers: str | int = DEFAULT_MUTATE_WORKERS,
) -> dict[str, Any]:
    """TD-157 (7): Probe mapped baseline runtime on isolated tree and fail if > baseline_max_sec."""
    max_sec = _check_positive_timeout(baseline_max_sec, "--baseline-max-sec")
    probe_to = _check_positive_timeout(probe_timeout, "--baseline-probe-timeout")
    try:
        mapping, default_tests = diff_ast_mutate.load_test_map(test_map_path)
    except diff_ast_mutate.ToolError as exc:
        raise PipelineError(EXIT_INVALID_ARGS, exc.code, exc.detail) from None

    non_test_py = [
        rel for rel in changed_paths
        if rel.endswith(".py")
        and "tests" not in rel.split("/")
        and not rel.rsplit("/", 1)[-1].startswith("test_")
        and not rel.endswith("_test.py")
    ]
    selected: set[str] = set()
    if non_test_py:
        for rel in non_test_py:
            try:
                selected.update(diff_ast_mutate.resolve_tests_for_file(rel, mapping, default_tests))
            except diff_ast_mutate.ToolError as exc:
                raise PipelineError(EXIT_CHECK_FAIL, exc.code, exc.detail) from None
    else:
        for tl in mapping.values():
            selected.update(tl)
        if default_tests:
            selected.update(default_tests)
    base_tests = sorted({t.replace("\\", "/") for t in selected})
    if not base_tests:
        raise PipelineError(EXIT_INVALID_ARGS, "TEST_MAP_INVALID", "test-map resolved to zero test targets")

    td_path, _ = ensure_safe_temp_dir(temp_dir, [repo_p])
    td_base = str(td_path)
    clock = monotonic_fn or _DEFAULT_MONOTONIC

    with tempfile.TemporaryDirectory(prefix="hhai-tmap-", dir=td_base) as td:
        cand_dir = Path(td) / "cand"
        bt_dir = Path(td) / "bt"
        bt_dir.mkdir(parents=True, exist_ok=True)
        _clone_isolated(repo_p, cand_dir, td, "GIT_CLONE_FAILED", "test-map baseline clone failed")
        _run_git_bounded(cand_dir, ["checkout", "-q", base_oid])
        if patch_path is not None and patch_path.read_bytes().strip():
            _run_git_bounded(cand_dir, ["apply", "--index", str(patch_path.resolve())])
        t0 = clock()
        cmd = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "--durations=0", f"--basetemp={bt_dir}", *base_tests]
        res = bounded_process.run_bounded(cmd, str(cand_dir), probe_to, env=_build_dso_baseline_env(Path(td)), merge_stderr=True)
        elapsed = round(max(0.0, clock() - t0), 3)
        out_txt = res.stdout.decode("utf-8", errors="replace")
        slowest = parse_pytest_durations_by_file(out_txt)[:10]
        details: dict[str, Any] = {
            "mapped_test_files": base_tests,
            "rc": res.returncode,
            "elapsed_sec": elapsed,
            "baseline_max_sec": max_sec,
            "slowest_files": slowest,
        }
        if res.launch_error is not None or res.timed_out:
            details["output_tail"] = out_txt.splitlines()[-10:]
            return {"status": "ERROR", "reason_code": "TEST_MAP_BASELINE_TIMEOUT", "exit_code": EXIT_INTERNAL, "elapsed_sec": elapsed, "details": details}
        if res.returncode != 0:
            details["output_tail"] = out_txt.splitlines()[-15:]
            return {"status": "FAIL", "reason_code": "TEST_MAP_BASELINE_FAILED", "exit_code": EXIT_CHECK_FAIL, "elapsed_sec": elapsed, "details": details}
        if elapsed > max_sec:
            return {"status": "FAIL", "reason_code": "TEST_MAP_BASELINE_EXCEEDED", "exit_code": EXIT_CHECK_FAIL, "elapsed_sec": elapsed, "details": details}
        if file_mutant_counts is not None and mutate_total_timeout is not None:
            b_err, b_patch, b_el = _eval_mutate_budget_in_tree(
                cand_dir=cand_dir, td=Path(td), base_tests=base_tests, elapsed=elapsed,
                mapping=mapping, default_tests=default_tests,
                file_mutant_counts=file_mutant_counts,
                mutate_total_timeout=mutate_total_timeout,
                mutate_workers=mutate_workers, probe_to=probe_to, clock=clock,
            )
            details.update(b_patch)
            if b_err is not None:
                return {"status": "FAIL", "reason_code": b_err, "exit_code": EXIT_CHECK_FAIL, "elapsed_sec": b_el, "details": details}
    return {"status": "PASS", "reason_code": "OK", "exit_code": EXIT_PASS, "elapsed_sec": elapsed, "details": details}


def _run_docker_dso_verify(
    *,
    repo_p: Path,
    base_oid: str,
    out_zip: Path,
    docker_info: dict[str, str | None],
    dso_timeout: float,
    qualnames: list[str] | tuple[str, ...] = (),
    max_mutants: int = 400,
    mutate_workers: str = "2",
    test_map_path: Path | None = None,
    mutate_test_cmd: str | None = None,
    accept_path: Path | None = None,
    out_json_path: Path | None = None,
    mutate_timeout_mode: str | None = None,
    mutate_timeout_factor: float | None = None,
    mutate_timeout_constant: float | None = None,
    mutate_per_mutant_timeout: float | None = None,
    mutate_total_timeout: float | None = None,
    mutant_memory_limit_mb: int | None = None,
) -> dict[str, Any]:
    """Run Base dso_verify inside offline 2-CPU Linux container using git bundle and unconditional finally docker cp."""
    dt0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="hhai-dsod-") as dtd:
        dtd_p = Path(dtd)
        base_bundle = dtd_p / "base.bundle"
        head_oid = _run_git_bounded(repo_p, ["rev-parse", "HEAD"]).decode("utf-8").strip()
        if head_oid == base_oid:
            _run_git_bounded(repo_p, ["bundle", "create", str(base_bundle), "HEAD"])
        else:
            bsrc = dtd_p / "bsrc"
            _clone_isolated(repo_p, bsrc, dtd, "GIT_CLONE_FAILED", "bundle staging clone failed")
            _run_git_bounded(bsrc, ["checkout", "-B", "base_ref", base_oid])
            _run_git_bounded(bsrc, ["bundle", "create", str(base_bundle), "refs/heads/base_ref"])

        in_files: list[tuple[Path, str]] = [
            (base_bundle, "base.bundle"),
            (out_zip, "pack.zip"),
        ]
        extra_args = [
            f"--mutate-workers {shlex.quote(str(mutate_workers))}",
            f"--max-mutants {int(max_mutants)}",
        ]
        if test_map_path is not None:
            in_files.append((test_map_path, "test_map.json"))
            extra_args.append("--test-map /work_in/test_map.json")
        if accept_path is not None:
            in_files.append((accept_path, "accept.json"))
            extra_args.append("--accept /work_in/accept.json")
        if mutate_test_cmd:
            extra_args.append(f"--mutate-test-cmd {shlex.quote(mutate_test_cmd)}")
        for flag, val in (
            ("--mutate-timeout-mode", mutate_timeout_mode),
            ("--mutate-timeout-factor", mutate_timeout_factor),
            ("--mutate-timeout-constant", mutate_timeout_constant),
            ("--mutate-per-mutant-timeout", mutate_per_mutant_timeout),
            ("--mutate-total-timeout", mutate_total_timeout),
            ("--mutant-memory-limit-mb", mutant_memory_limit_mb),
        ):
            if val is not None:
                extra_args.append(f"{flag} {shlex.quote(str(val))}")
        for q in qualnames:
            extra_args.append(f"--qualname {shlex.quote(q)}")

        persist_j = out_json_path if out_json_path is not None else (dtd_p / "docker_dso.json")
        out_stage = dtd_p / "dso_out_stage"
        sh_cmd = (
            "set -e; mkdir -p /tmp/wp; "
            "git clone -q -c core.autocrlf=false /work_in/base.bundle /tmp/base; "
            f"git -C /tmp/base checkout -q {base_oid}; "
            "git -C /tmp/base config core.autocrlf false; "
            "python3 /tmp/base/scripts/dso_verify.py --repo /tmp/base --pack /work_in/pack.zip --work-parent /tmp/wp "
            + " ".join(extra_args)
            + " --json-out /work_out/dso_out.json"
        )
        ctr_res = _docker_run_isolated(
            docker_ref=str(docker_info["ref"]), sh_cmd=sh_cmd, work_dir=dtd_p, timeout=dso_timeout,
            in_files=in_files, required_outputs=["dso_out.json"], out_dir_dest=out_stage, name_prefix="hhai-dso",
        )
        persist_j.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out_stage / "dso_out.json", persist_j)
        doc = json.loads(persist_j.read_text(encoding="utf-8"))
        return _format_dso_result(ctr_res["rc"], doc, time.monotonic() - dt0, out_json_path, extra={"probe_metrics": ctr_res.get("probe_metrics")})


def _extract_survived_ids(doc: dict[str, Any]) -> list[str]:
    mut = doc.get("mutation") or {}
    items = mut.get("survived") if "survived" in mut else [
        m for m in (mut.get("mutants") or []) if m.get("status") == "SURVIVED"
    ]
    return [str(m.get("id", m.get("mutant_id", ""))) for m in (items or ())]


def _is_no_mutants_dso_doc(doc: dict[str, Any]) -> bool:
    """Fail-closed validation that a D-SO report genuinely represents a verified NO_MUTANTS pack."""
    if not isinstance(doc, dict):
        return False
    if doc.get("overall_status") != "VERIFIED" or doc.get("exit_code") != 0:
        return False
    if doc.get("skip_fast") is not False or doc.get("mutation") is not None:
        return False
    checks = doc.get("checks")
    if not isinstance(checks, list):
        return False
    if any(not isinstance(c, dict) or c.get("status") != "PASS" for c in checks):
        return False
    dam = [c for c in checks if c.get("name") == "diff_ast_mutate"]
    if len(dam) != 1 or dam[0].get("reason_code") != "NO_MUTANTS":
        return False
    det = dam[0].get("details")
    if not isinstance(det, dict) or det.get("changed_non_test_py") != []:
        return False
    manifest = doc.get("author_manifest")
    if not isinstance(manifest, list):
        return False
    for item in manifest:
        if not isinstance(item, dict):
            return False
        rel = item.get("path")
        if not isinstance(rel, str) or not rel:
            return False
        if rel.endswith(".py") and not dso_verify._is_test_rel(rel):
            return False
    return True


MUTATE_GATE_RECEIPT_FILENAME = "mutate_gate_receipt.json"
MUTATE_GATE_SCHEMA_VERSION = 1
MUTATE_GATE_TOOLS: tuple[str, ...] = (
    "scripts/dso_verify.py",
    "scripts/diff_ast_mutate.py",
    "scripts/aud_pipeline.py",
)
_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


_PRE_DSO_VERIFY_ARG_SPECS = (
    (("--repo",), {"default": "."}), (("--base",), {"default": "HEAD"}),
    (("--task-id",), {"required": True}), (("--patch",), {"required": True}),
    (("--out-receipt",), {"required": True}), (("--collect-from-pb-out",), {}),
    (("--plan",), {}), (("--definition",), {}), (("--stage-dir",), {}),
    (("--pre-pack-zip",), {}), (("--docker-image",), {}),
    (("--dso-verify-timeout",), {"type": float, "default": DEFAULT_DSO_VERIFY_TIMEOUT}),
    (("--test-map",), {}), (("--mutate-test-cmd",), {}), (("--accept",), {}),
    (("--max-mutants",), {"type": int, "default": 400}),
    (("--qualname",), {"dest": "qualnames", "action": "append", "default": []}),
    (("--mutate-total-timeout",), {"type": float, "default": DEFAULT_MUTATE_TOTAL_TIMEOUT}),
    (("--mutate-workers",), {"default": DEFAULT_MUTATE_WORKERS}),
    (("--mutant-memory-limit-mb",), {"type": int, "default": DEFAULT_MUTANT_MEMORY_LIMIT_MB}),
    (("--zip-entry-time",), {"choices": ["fixed", "taiwan"], "default": "fixed"}),
    (("--last-failed-path",), {}), (("--host-dso-json-out",), {}),
    (("--docker-dso-json-out",), {}), (("--temp-dir",), {}), (("--json-out",), {}),
)
_utc_now_iso = affected_tests._utc_now_iso
_parse_utc_iso = affected_tests._parse_utc_iso


def _compute_tool_shas(repo_p: Path) -> dict[str, str]:
    return {r: _sha256_bytes((repo_p / r).read_bytes().replace(b"\r\n", b"\n")) for r in MUTATE_GATE_TOOLS}


def extract_mutatable_py_from_patch(patch_path: Path | None, changed_paths: list[str] | tuple[str, ...] = ()) -> list[str]:
    """Mechanically derive non-test .py paths from patch diff + changed_paths (C3)."""
    rels = {_normalize_repo_relpath(p) for p in changed_paths if p}
    if patch_path is not None and patch_path.is_file():
        rels.update(
            _normalize_repo_relpath(ln[6:].strip())
            for ln in patch_path.read_bytes().decode("utf-8", errors="replace").split("\n")
            if ln.startswith(("+++ b/", "--- a/"))
        )
    return sorted(r for r in rels if r.endswith(".py") and not dso_verify._is_test_rel(r))


def _d1_pack_file_hashes(stage_dir: Path) -> dict[str, str]:
    skip = {"EVIDENCE_MANIFEST.json", "SHA256SUMS.txt", f"evidence/{MUTATE_GATE_RECEIPT_FILENAME}", f"evidence/{affected_tests.RECEIPT_FILENAME}"}
    return {
        (Path(r) / f).relative_to(stage_dir).as_posix(): _sha256_bytes((Path(r) / f).read_bytes())
        for r, _, fs in os.walk(stage_dir, followlinks=False)
        for f in sorted(fs)
        if (Path(r) / f).relative_to(stage_dir).as_posix() not in skip
    }


def _write_stage_manifest_and_zip(stage_dir: Path, out_zip: Path, *, task_id: str, base_oid: str, zip_entry_time: str = "fixed") -> dict[str, Any]:
    meta = {
        rel: {"sha256": _sha256_bytes((stage_dir / rel).read_bytes()), "bytes": (stage_dir / rel).stat().st_size}
        for rel in sorted(_d1_pack_file_hashes(stage_dir))
    }
    mb = (json.dumps({"schema_version": SCHEMA_VERSION, "task_id": task_id, "base_oid": base_oid, "kind": "PRE_DSO_VERIFY_PACK", "files": meta}, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    (stage_dir / "EVIDENCE_MANIFEST.json").write_bytes(mb)
    lines = [f"{v['sha256']}  {k}" for k, v in meta.items()] + [f"{_sha256_bytes(mb)}  EVIDENCE_MANIFEST.json"]
    (stage_dir / "SHA256SUMS.txt").write_bytes(("\n".join(sorted(lines, key=lambda s: s.split("  ", 1)[1])) + "\n").encode("utf-8"))
    info = build_reproducible_pack(stage_dir, out_zip, zip_entry_time=zip_entry_time)
    return {"pre_pack_sha256": info["zip_sha256"], "pre_pack_files_sha256": {k: v["sha256"] for k, v in meta.items()}}


def build_pre_dso_verify_pack(
    stage_dir: Path, *, pb_out_dir: str | Path | None, plan_path: str | Path,
    definition_path: str | Path, patch_path: str | Path, task_id: str, base_oid: str,
    out_zip: Path, test_map_path: Path | None = None, zip_entry_time: str = "fixed", forbidden_roots: list[Path] = (),
) -> dict[str, Any]:
    """Build D1 verification input pack containing author/plan/definition/prompt/test_map."""
    if pb_out_dir:
        collect_dso_stage(pb_out_dir=pb_out_dir, plan_path=plan_path, definition_path=definition_path, patch_path=patch_path, stage_dir=stage_dir, forbidden_roots=list(forbidden_roots), task_id=task_id, base_oid=base_oid, e24_discover_path=None, evidence_files=[])
    else:
        validate_external_dir(stage_dir, list(forbidden_roots), "--stage-dir")
    if test_map_path is not None:
        ev = stage_dir / "evidence" / "mutate_test_map.json"
        ev.parent.mkdir(exist_ok=True)
        ev.write_bytes(test_map_path.read_bytes())
    return _write_stage_manifest_and_zip(stage_dir, out_zip, task_id=task_id, base_oid=base_oid, zip_entry_time=zip_entry_time)


def _check_dso_env_result_strict(res: Any, label: str) -> None:
    sig = (
        res.get("status"), res.get("rc"), res.get("full_run"),
        type(res.get("survived")) is int, res.get("survived"),
        type(res.get("caught_timeout")) is int, res.get("caught_timeout"),
    ) if isinstance(res, dict) else None
    if sig != ("VERIFIED", 0, True, True, 0, True, 0):
        raise PipelineError(EXIT_CHECK_FAIL, "MUTATE_GATE_RESULT_INVALID", label)


def verify_mutate_gate_receipt(
    receipt_path: str | Path, *, repo_p: Path, base_oid: str, author_tree_oid: str,
    patch_path: Path | None, changed_paths: list[str] | tuple[str, ...] = (), affected_started_at_utc: str | None = None,
) -> dict[str, Any]:
    """Verify C3 pre-long-step zero-timeout mutation gate receipt fail-closed."""
    rp = Path(receipt_path)
    if not rp.is_file():
        raise PipelineError(EXIT_CHECK_FAIL, "MUTATE_GATE_RECEIPT_MISSING", str(rp))
    try:
        doc = json.loads(rp.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PipelineError(EXIT_CHECK_FAIL, "MUTATE_GATE_RECEIPT_INVALID", str(exc)) from None
    if not isinstance(doc, dict) or (doc.get("schema_version"), doc.get("base_oid"), doc.get("author_tree_oid")) != (MUTATE_GATE_SCHEMA_VERSION, base_oid, author_tree_oid):
        raise PipelineError(EXIT_CHECK_FAIL, "MUTATE_GATE_BINDING_MISMATCH", rp.name)
    st = doc.get("status")
    if st == "NOT_REQUIRED":
        if extract_mutatable_py_from_patch(patch_path, changed_paths):
            raise PipelineError(EXIT_CHECK_FAIL, "MUTATE_GATE_FALSE_NOT_REQUIRED", rp.name)
        return doc
    if st != "PASS":
        raise PipelineError(EXIT_CHECK_FAIL, "MUTATE_GATE_NOT_PASS", str(st))
    h_res, d_res = doc.get("host_dso_result"), doc.get("docker_dso_result")
    _check_dso_env_result_strict(h_res, "host")
    _check_dso_env_result_strict(d_res, "docker")
    h_cc = h_res.get("content_canonical_sha256")
    if not (isinstance(h_cc, str) and HEX64_RE.fullmatch(h_cc) and h_cc == d_res.get("content_canonical_sha256")):
        raise PipelineError(EXIT_CHECK_FAIL, "MUTATE_GATE_CANONICAL_MISMATCH", "host!=docker")
    h_end, d_end = _parse_utc_iso(doc.get("host_ended_at_utc")), _parse_utc_iso(doc.get("docker_ended_at_utc"))
    if h_end is None or d_end is None:
        raise PipelineError(EXIT_CHECK_FAIL, "MUTATE_GATE_TIMESTAMP_INVALID", "ended_at_utc")
    if affected_started_at_utc is not None:
        af_dt = _parse_utc_iso(affected_started_at_utc)
        if af_dt is None or max(h_end, d_end) > af_dt:
            raise PipelineError(EXIT_CHECK_FAIL, "MUTATE_GATE_AFTER_AFFECTED_TESTS", str(affected_started_at_utc))
    return doc


def can_reuse_pre_dso_verify(
    mg_doc: dict[str, Any], *, repo_p: Path, base_oid: str, author_tree_oid: str,
    stage_dir: Path, docker_image_digest: str, test_map_path: Path | None, task_id: str | None = None,
) -> tuple[bool, list[str]]:
    """Check all 8 C4 Option 1 conditions + D1 byte-for-byte file matches."""
    cur_tm = _sha256_bytes(test_map_path.read_bytes()) if test_map_path is not None else None
    checks = (
        ("status", mg_doc.get("status") == "PASS"),
        ("base_oid", mg_doc.get("base_oid") == base_oid),
        ("author_tree_oid", mg_doc.get("author_tree_oid") == author_tree_oid),
        ("docker_image_digest", mg_doc.get("docker_image_digest") == docker_image_digest),
        ("tool_shas", mg_doc.get("tool_shas") == _compute_tool_shas(repo_p)),
        ("test_map_sha256", mg_doc.get("test_map_sha256") == cur_tm),
    )
    misses = [k for k, ok in checks if not ok]
    pre_files = mg_doc.get("pre_pack_files_sha256")
    req_d1 = ("plan.json", "definition.json", *((f"{task_id}-prompt.txt",) if task_id else ()))
    if not isinstance(pre_files, dict) or not set(req_d1).issubset(pre_files):
        misses.append("d1_required_missing")
    else:
        misses.extend(
            f"d1:{rel}" for rel, want in sorted(pre_files.items())
            if not (stage_dir / rel).is_file() or _sha256_bytes((stage_dir / rel).read_bytes()) != want
        )
    return not misses, misses


def _pre_dso_verify_exec(ns: argparse.Namespace) -> dict[str, Any]:
    t0, repo_p = time.monotonic(), Path(ns.repo).resolve()
    base_oid = _run_git_bounded(repo_p, ["rev-parse", f"{ns.base}^{{commit}}"]).decode("utf-8").strip()
    patch_p = Path(ns.patch).resolve()
    out_receipt = Path(ns.out_receipt).resolve()
    validate_external_dir(out_receipt.parent, [repo_p], "--out-receipt parent")
    changed = sorted({_normalize_repo_relpath(ln[6:].strip()) for ln in patch_p.read_bytes().decode("utf-8", errors="replace").split("\n") if ln.startswith("+++ b/")})
    author_paths = affected_tests.normalize_author_paths(changed)
    with tempfile.TemporaryDirectory(prefix="hhai-pdso-", dir=ns.temp_dir) as ptd:
        ptd_p, wc = Path(ptd), Path(ptd) / "cand"
        _clone_isolated(repo_p, wc, ptd, "CLONE_FAILED", "pre-dso-verify clone failed")
        _run_git_bounded(wc, ["checkout", "-q", base_oid])
        if patch_p.read_bytes().strip():
            _run_git_bounded(wc, ["apply", str(patch_p)])
        tree_oid = affected_tests.compute_author_tree_oid(repo_p, base_oid, author_paths, worktree_root=wc)
        if ns.last_failed_path:
            lf_files, _ = affected_tests.load_last_failed_tests(ns.last_failed_path, repo_root=wc)
            if lf_files:
                cmd, env = affected_tests.build_affected_pytest_cmd_and_env(sys.executable, lf_files, temp_dir=ptd_p / "lf")
                if bounded_process.run_bounded(cmd, str(wc), 600.0, env=env, merge_stderr=True).returncode != 0:
                    raise PipelineError(EXIT_CHECK_FAIL, "LAST_FAILED_PRERUN_FAILED", "last-failed prerun failed")
        mutatable = extract_mutatable_py_from_patch(patch_p, changed)
        if not mutatable:
            rec = {"schema_version": MUTATE_GATE_SCHEMA_VERSION, "status": "NOT_REQUIRED", "task_id": ns.task_id, "base_oid": base_oid, "author_tree_oid": tree_oid, "changed_non_test_py": [], "ended_at_utc": _utc_now_iso()}
            out_receipt.write_bytes((json.dumps(rec, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            return _build_envelope(subcommand="pre-dso-verify", base_oid=base_oid, candidate_sha=None, overall_status="PASS", exit_code=EXIT_PASS, elapsed_sec=time.monotonic() - t0, checks=[{"name": "pre_dso_verify", "status": "PASS", "reason_code": "NOT_REQUIRED", "elapsed_sec": round(time.monotonic() - t0, 3), "details": rec}])
        if not (ns.plan and ns.definition and ns.docker_image):
            raise PipelineError(EXIT_INVALID_ARGS, "PRE_DSO_ARGS_MISSING", "plan/definition/docker-image")
        dinfo, tmap_p = validate_docker_image_ref(ns.docker_image), (Path(ns.test_map).resolve() if ns.test_map else None)
        pre_zip = Path(ns.pre_pack_zip).resolve() if ns.pre_pack_zip else (ptd_p / "pre_dso_verify_pack.zip")
        d1 = build_pre_dso_verify_pack(Path(ns.stage_dir).resolve() if ns.stage_dir else (ptd_p / "pre_stage"), pb_out_dir=ns.collect_from_pb_out, plan_path=ns.plan, definition_path=ns.definition, patch_path=patch_p, task_id=ns.task_id, base_oid=base_oid, out_zip=pre_zip, test_map_path=tmap_p, zip_entry_time=ns.zip_entry_time, forbidden_roots=[repo_p])
        common = {"repo_p": repo_p, "out_zip": pre_zip, "dso_timeout": _check_positive_timeout(ns.dso_verify_timeout, "--dso-verify-timeout"), "qualnames": ns.qualnames or (), "max_mutants": ns.max_mutants, "test_map_path": tmap_p, "mutate_test_cmd": ns.mutate_test_cmd, "accept_path": Path(ns.accept).resolve() if ns.accept else None, "mutate_total_timeout": ns.mutate_total_timeout, "mutate_workers": str(ns.mutate_workers), "mutant_memory_limit_mb": ns.mutant_memory_limit_mb}
        h_res = _run_host_dso_verify(work_parent=Path(ns.temp_dir).resolve() if ns.temp_dir else None, out_json_path=Path(ns.host_dso_json_out).resolve() if ns.host_dso_json_out else (ptd_p / "h.json"), **common)
        h_end = _utc_now_iso()
        d_res = _run_docker_dso_verify(base_oid=base_oid, docker_info=dinfo, out_json_path=Path(ns.docker_dso_json_out).resolve() if ns.docker_dso_json_out else (ptd_p / "d.json"), **common)
        d_end = _utc_now_iso()
        if not _check_dual_dso_parity(h_res, d_res):
            raise PipelineError(EXIT_CHECK_FAIL, "PRE_DSO_VERIFY_FAILED", "parity")
        _check_dso_env_result_strict(h_res, "host")
        _check_dso_env_result_strict(d_res, "docker")
        rec = {"schema_version": MUTATE_GATE_SCHEMA_VERSION, "status": "PASS", "task_id": ns.task_id, "base_oid": base_oid, "author_tree_oid": tree_oid, "changed_non_test_py": mutatable, "pre_pack_sha256": d1["pre_pack_sha256"], "pre_pack_files_sha256": d1["pre_pack_files_sha256"], "test_map_sha256": _sha256_bytes(tmap_p.read_bytes()) if tmap_p is not None else None, "docker_image_digest": str(dinfo["ref"]), "tool_shas": _compute_tool_shas(repo_p), "host_ended_at_utc": h_end, "docker_ended_at_utc": d_end, "host_dso_result": h_res, "docker_dso_result": d_res}
        out_receipt.write_bytes((json.dumps(rec, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        return _build_envelope(subcommand="pre-dso-verify", base_oid=base_oid, candidate_sha=None, overall_status="PASS", exit_code=EXIT_PASS, elapsed_sec=time.monotonic() - t0, checks=[{"name": "pre_dso_verify", "status": "PASS", "reason_code": "OK", "elapsed_sec": round(time.monotonic() - t0, 3), "details": {"pre_pack_sha256": d1["pre_pack_sha256"], "host": h_res, "docker": d_res}}])


def _format_dso_result(
    rc: int,
    doc: dict[str, Any],
    elapsed_sec: float,
    out_json_path: Path | None,
    *,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ms = (doc.get("mutation") or {}).get("summary") or {}
    res: dict[str, Any] = {
        "rc": rc,
        "status": doc.get("overall_status"),
        "full_run": bool((doc.get("mutation") or {}).get("full_run", _is_no_mutants_dso_doc(doc))),
        "canonical_sha256": doc.get("canonical_sha256"),
        "content_canonical_sha256": doc.get("content_canonical_sha256"),
        "inputs": doc.get("inputs") or {},
        "no_mutants": _is_no_mutants_dso_doc(doc),
        "survived": ms.get("survived"),
        "caught_timeout": ms.get("caught_timeout"),
        "survived_ids": _extract_survived_ids(doc),
        "elapsed_sec": round(elapsed_sec, 3),
        "json_path": str(out_json_path) if out_json_path is not None else None,
    }
    if extra:
        res.update(extra)
    return res


def _run_host_dso_verify(*, proc_list_fn: Any = None, **kwargs: Any) -> dict[str, Any]:
    """Run Base dso_verify under shared OS host heavy lock + C4(a) executor guard (D8)."""
    try:
        with docker_verify.host_heavy_lock():
            docker_verify.check_host_executor_busy(proc_list_fn=proc_list_fn)
            return _run_host_dso_verify_unlocked(**kwargs)
    except docker_verify.DockerVerifyError as exc:
        raise PipelineError(exc.exit_code, exc.reason_code, exc.detail) from None


def _run_host_dso_verify_unlocked(
    *,
    repo_p: Path,
    out_zip: Path,
    dso_timeout: float,
    work_parent: Path | None = None,
    qualnames: list[str] | tuple[str, ...] = (),
    max_mutants: int = 400,
    mutate_workers: str = "2",
    test_map_path: Path | None = None,
    mutate_test_cmd: str | None = None,
    accept_path: Path | None = None,
    out_json_path: Path | None = None,
    mutate_timeout_mode: str | None = None,
    mutate_timeout_factor: float | None = None,
    mutate_timeout_constant: float | None = None,
    mutate_per_mutant_timeout: float | None = None,
    mutate_total_timeout: float | None = None,
    mutant_memory_limit_mb: int | None = None,
) -> dict[str, Any]:
    """Execute Base dso_verify on the host with optional bounded --work-parent."""
    ht0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="hhai-dsoh-") as htd:
        out_j = out_json_path or (Path(htd) / "host_dso.json")
        out_j.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            sys.executable, str(repo_p / "scripts/dso_verify.py"),
            "--repo", str(repo_p), "--pack", str(out_zip),
            "--mutate-workers", str(mutate_workers), "--max-mutants", str(max_mutants), "--json-out", str(out_j),
        ]
        for flag, val in (("--work-parent", work_parent), ("--test-map", test_map_path), ("--accept", accept_path), ("--mutate-test-cmd", mutate_test_cmd)):
            if val:
                cmd.extend([flag, str(val)])
        for flag, val in (
            ("--mutate-timeout-mode", mutate_timeout_mode),
            ("--mutate-timeout-factor", mutate_timeout_factor),
            ("--mutate-timeout-constant", mutate_timeout_constant),
            ("--mutate-per-mutant-timeout", mutate_per_mutant_timeout),
            ("--mutate-total-timeout", mutate_total_timeout),
            ("--mutant-memory-limit-mb", mutant_memory_limit_mb),
        ):
            if val is not None:
                cmd.extend([flag, str(val)])
        for q in qualnames:
            cmd.extend(["--qualname", q])
        r = bounded_process.run_bounded(cmd, str(repo_p), dso_timeout, merge_stderr=True)
        if r.launch_error is not None or r.timed_out:
            raise PipelineError(EXIT_INTERNAL, "HOST_DSO_TIMEOUT", "host dso_verify timed out")
        doc = json.loads(out_j.read_text(encoding="utf-8")) if out_j.is_file() else {}
        return _format_dso_result(r.returncode, doc, time.monotonic() - ht0, out_json_path)


def _check_dual_dso_parity(host_res: dict[str, Any], docker_res: dict[str, Any]) -> bool:
    """Enforce dual-env parity across status, mutation counts, canonical hashes, and inputs dict."""
    if not (_dso_verified_ok(host_res) and _dso_verified_ok(docker_res)):
        return False
    if bool(host_res.get("no_mutants", False)) != bool(docker_res.get("no_mutants", False)):
        return False
    keys = ("canonical_sha256", "content_canonical_sha256", "inputs")
    return isinstance(host_res.get("inputs"), dict) and all(host_res.get(k) and host_res.get(k) == docker_res.get(k) for k in keys)


def _dso_pack_exec(ns: argparse.Namespace, *, stage_collect_monotonic: Any = None) -> dict[str, Any]:
    t0 = time.monotonic()
    sc_clock = stage_collect_monotonic or _STAGE_COLLECT_MONOTONIC
    repo_p = Path(ns.repo).resolve()
    base_oid = _run_git_bounded(repo_p, ["rev-parse", f"{ns.base}^" + "{commit}"]).decode("utf-8").strip()
    out_zip = Path(ns.out_zip).resolve()
    validate_external_dir(out_zip.parent, [repo_p], "--out-zip parent")

    checks: list[dict[str, Any]] = []
    if ns.collect_from_pb_out:
        if not ns.plan or not ns.definition or not ns.patch:
            raise PipelineError(EXIT_INVALID_ARGS, "STAGE_COLLECT_ARGS_MISSING", "--collect-from-pb-out requires --plan, --definition, and --patch")
        t_sc = sc_clock()
        c_info = collect_dso_stage(
            pb_out_dir=ns.collect_from_pb_out,
            plan_path=ns.plan,
            definition_path=ns.definition,
            patch_path=ns.patch,
            stage_dir=ns.stage_dir,
            forbidden_roots=[repo_p],
            task_id=ns.task_id,
            base_oid=base_oid,
            e24_discover_path=ns.e24_discover,
            evidence_files=ns.evidence_files,
        )
        sc_elapsed = round(max(0.0, sc_clock() - t_sc), 3)
        stage_dir = Path(c_info["stage_dir"])
        checks.append({"name": "dso_stage_collect", "status": "PASS", "reason_code": "OK", "elapsed_sec": sc_elapsed, "details": c_info})
    else:
        stage_dir = validate_external_dir(ns.stage_dir, [repo_p], "--stage-dir")
    # Changed paths list (from patch or --changed-files)
    changed_paths: list[str] = list(ns.changed_files or [])
    if ns.patch:
        patch_p = Path(ns.patch).resolve()
        if not patch_p.is_file():
            raise PipelineError(EXIT_INVALID_ARGS, "PATCH_NOT_FOUND", f"patch missing: {patch_p}")
        for ln in patch_p.read_bytes().decode("utf-8", errors="replace").splitlines():
            if ln.startswith("+++ b/"):
                changed_paths.append(ln[6:].strip())
    changed_paths = sorted({_normalize_repo_relpath(p) for p in changed_paths if p.strip()})
    defn_src = Path(ns.definition).resolve() if ns.definition else (stage_dir / "definition.json")
    defn_doc = _load_json_object(defn_src, "definition.json") if defn_src.is_file() else {}

    # 1. TD-153 (3) SPEC_TABLES Gate
    gate_info = check_spec_review_gate(
        changed_paths,
        spec_review_ref=ns.spec_review_ref,
        spec_file_sha256=ns.spec_file_sha256,
        closed_loop_exempt=ns.closed_loop_exempt,
    )
    checks.append({"name": "spec_review_gate", "status": "PASS", "reason_code": gate_info["status"], "elapsed_sec": 0.0, "details": gate_info})

    # 2. TD-153 (1) Test ordering check (fast unit tests before slow/integration tests)
    order_violations: list[str] = []
    for tf in ns.test_files or []:
        tp = Path(tf).resolve()
        if not tp.is_file():
            raise PipelineError(EXIT_INVALID_ARGS, "TEST_FILE_NOT_FOUND", f"test file not found: {tp}")
        order_violations.extend(check_test_order_fast_first(tp, fast_names=ns.fast_tests))
    if order_violations:
        checks.append({"name": "test_order_fast_first", "status": "FAIL", "reason_code": "TEST_ORDER_VIOLATION", "elapsed_sec": 0.0, "details": {"violations": order_violations}})
        return _build_envelope(subcommand="dso-pack", base_oid=base_oid, candidate_sha=None, overall_status="CHECK_FAIL", exit_code=EXIT_CHECK_FAIL, elapsed_sec=time.monotonic() - t0, checks=checks)
    checks.append({"name": "test_order_fast_first", "status": "PASS", "reason_code": "OK", "elapsed_sec": 0.0, "details": {"checked": len(ns.test_files or [])}})

    # 3. TD-127 dual matrix check -> linux_evidence = VERIFIED or PENDING_SO
    linux_evidence = "VERIFIED"
    for lbl, jp in (("base_matrix", ns.base_matrix_json), ("cand_matrix", ns.cand_matrix_json)):
        if jp:
            doc = json.loads(Path(jp).read_text(encoding="utf-8"))
            if doc.get("overall_status") == "NOT_RUN_PLATFORM":
                if not ns.allow_not_run_platform:
                    raise PipelineError(EXIT_CHECK_FAIL, "NOT_RUN_PLATFORM_FORBIDDEN", f"{lbl} had NOT_RUN_PLATFORM")
                linux_evidence = "PENDING_SO"
            elif doc.get("exit_code") != 0:
                raise PipelineError(EXIT_CHECK_FAIL, "MATRIX_NOT_PASS", f"{lbl} failed: {doc.get('overall_status')}")
    checks.append({"name": "matrix_check", "status": "PASS", "reason_code": "OK", "elapsed_sec": 0.0, "details": {"linux_evidence": linux_evidence}})

    # 4. TD-153 (1) Base diff_ast_mutate.py --list pre-check when --patch provided
    mutant_count: int | None = None
    file_mutant_counts: dict[str, int] = {}
    if ns.patch:
        t_ml = time.monotonic()
        ml_out = stage_dir / "_list_precheck.json"
        dam_cmd = [
            sys.executable, str(repo_p / "scripts/diff_ast_mutate.py"),
            "--repo", str(repo_p), "--patch", str(Path(ns.patch).resolve()),
            "--list", "--max-mutants", str(ns.max_mutants), "--json-out", str(ml_out),
        ]
        for q in ns.qualnames or []:
            dam_cmd.extend(["--qualname", q])
        ml_res = bounded_process.run_bounded(dam_cmd, str(repo_p), 120.0, merge_stderr=True)
        if ml_res.launch_error is not None or ml_res.timed_out:
            raise PipelineError(EXIT_INTERNAL, "MUTATE_LIST_TIMEOUT", "diff_ast_mutate --list failed/timed out")
        if ml_res.returncode != 0 or not ml_out.is_file():
            raise PipelineError(EXIT_CHECK_FAIL, "MUTATE_LIST_FAILED", ml_res.stdout.decode("utf-8", errors="replace"))
        ml_doc = json.loads(ml_out.read_text(encoding="utf-8"))
        mutant_count = int(ml_doc["summary"]["total"])
        while_step_count = int(ml_doc["summary"].get("while_loop_step_count", 0))
        for mrec in ml_doc.get("mutants", []):
            mf = mrec.get("file")
            if isinstance(mf, str):
                file_mutant_counts[mf] = file_mutant_counts.get(mf, 0) + 1
        ml_out.unlink(missing_ok=True)
        checks.append({"name": "mutate_list_precheck", "status": "PASS", "reason_code": "OK", "elapsed_sec": round(time.monotonic() - t_ml, 3), "details": {"mutant_list_count": mutant_count, "while_loop_step_count": while_step_count}})

    # 5. TD-157 (7) --test-map baseline runtime guard (> baseline_max_sec => FAIL with slowest_files)
    test_map_p = Path(ns.test_map).resolve() if ns.test_map else None
    accept_p = Path(ns.accept).resolve() if ns.accept else None
    tmap_details: dict[str, Any] | None = None
    eff_mt_total = getattr(ns, "mutate_total_timeout", DEFAULT_MUTATE_TOTAL_TIMEOUT)
    eff_mt_workers = getattr(ns, "mutate_workers", DEFAULT_MUTATE_WORKERS)
    eff_mem_mb = getattr(ns, "mutant_memory_limit_mb", DEFAULT_MUTANT_MEMORY_LIMIT_MB)
    if eff_mt_total is None:
        eff_mt_total = DEFAULT_MUTATE_TOTAL_TIMEOUT
    if eff_mt_total <= 0 or eff_mt_total > DEFAULT_DSO_OVERALL_BUDGET:
        raise PipelineError(EXIT_INVALID_ARGS, "INVALID_MUTATE_BUDGET", f"--mutate-total-timeout must be in (0, {DEFAULT_DSO_OVERALL_BUDGET}]")
    try:
        diff_ast_mutate.resolve_memory_limit_mb(eff_mem_mb)
        diff_ast_mutate.resolve_workers(eff_mt_workers)
    except diff_ast_mutate.ToolError as exc:
        raise PipelineError(EXIT_INVALID_ARGS, exc.code, exc.detail) from None
    if test_map_p is not None:
        tmap_res = check_test_map_baseline_budget(
            repo_p=repo_p,
            base_oid=base_oid,
            patch_path=Path(ns.patch).resolve() if ns.patch else None,
            changed_paths=changed_paths,
            test_map_path=test_map_p,
            baseline_max_sec=ns.baseline_max_sec,
            probe_timeout=ns.baseline_probe_timeout,
            temp_dir=ns.temp_dir,
            file_mutant_counts=file_mutant_counts if ns.patch else None,
            mutate_total_timeout=eff_mt_total if ns.patch else None,
            mutate_workers=eff_mt_workers,
        )
        tmap_details = tmap_res["details"]
        checks.append({"name": "test_map_baseline_guard", "status": tmap_res["status"], "reason_code": tmap_res["reason_code"], "elapsed_sec": tmap_res["elapsed_sec"], "details": tmap_details})
        if tmap_res["exit_code"] != EXIT_PASS:
            return _build_envelope(
                subcommand="dso-pack", base_oid=base_oid, candidate_sha=None,
                overall_status=tmap_res["reason_code"], exit_code=tmap_res["exit_code"],
                elapsed_sec=time.monotonic() - t0, checks=checks,
            )
        ev_map = stage_dir / "evidence" / "mutate_test_map.json"
        ev_map.parent.mkdir(exist_ok=True)
        raw_tm = test_map_p.read_bytes()
        if ev_map.exists() and ev_map.read_bytes() != raw_tm:
            raise PipelineError(EXIT_INVALID_ARGS, "TEST_MAP_CONFLICT", "evidence/mutate_test_map.json conflicts with --test-map")
        ev_map.write_bytes(raw_tm)
        tmap_details["test_map_pack_relpath"] = "evidence/mutate_test_map.json"
        tmap_details["test_map_sha256"] = _sha256_bytes(raw_tm)

    # 5a. B2/B3: Mandatory affected-tests receipt binding (author_paths & author_tree_oid, GENERATED pinned to base)
    author_paths = affected_tests.normalize_author_paths(changed_paths)
    raw_ar_arg = getattr(ns, "affected_receipt", None)
    stage_ar_p = stage_dir / "evidence" / affected_tests.RECEIPT_FILENAME
    ar_source_p: Path | None = Path(raw_ar_arg).resolve() if raw_ar_arg else (stage_ar_p if stage_ar_p.is_file() else None)
    affected_receipt_summary: dict[str, Any] | None = None
    if ns.patch or author_paths or raw_ar_arg:
        if ar_source_p is None or not ar_source_p.is_file():
            checks.append({
                "name": "affected_receipt_guard", "status": "FAIL",
                "reason_code": "AFFECTED_RECEIPT_MISSING", "elapsed_sec": 0.0,
                "details": {"author_paths_count": len(author_paths)},
            })
            return _build_envelope(
                subcommand="dso-pack", base_oid=base_oid, candidate_sha=None,
                overall_status="AFFECTED_RECEIPT_MISSING", exit_code=EXIT_CHECK_FAIL,
                elapsed_sec=time.monotonic() - t0, checks=checks,
            )
        t_ar = time.monotonic()
        try:
            if ns.patch:
                with tempfile.TemporaryDirectory(prefix="hhai-dpar-", dir=ns.temp_dir) as artd:
                    ar_wc = Path(artd) / "cand"
                    _clone_isolated(repo_p, ar_wc, artd, "CLONE_FAILED", "dso-pack affected receipt clone failed")
                    _run_git_bounded(ar_wc, ["checkout", "-q", base_oid])
                    if Path(ns.patch).resolve().read_bytes().strip():
                        _run_git_bounded(ar_wc, ["apply", str(Path(ns.patch).resolve())])
                    want_tree_oid = affected_tests.compute_author_tree_oid(repo_p, base_oid, author_paths, worktree_root=ar_wc)
                    ar_doc = affected_tests.verify_affected_receipt(
                        ar_source_p,
                        expected_base_oid=base_oid,
                        expected_author_tree_oid=want_tree_oid,
                        expected_author_paths=author_paths,
                        repo_root=ar_wc,
                    )
            else:
                want_tree_oid = affected_tests.compute_author_tree_oid(repo_p, base_oid, author_paths, worktree_root=repo_p)
                ar_doc = affected_tests.verify_affected_receipt(
                    ar_source_p,
                    expected_base_oid=base_oid,
                    expected_author_tree_oid=want_tree_oid,
                    expected_author_paths=author_paths,
                    repo_root=repo_p,
                )
        except affected_tests.AffectedSelectError as exc:
            checks.append({
                "name": "affected_receipt_guard", "status": "FAIL",
                "reason_code": exc.code, "elapsed_sec": round(time.monotonic() - t_ar, 3),
                "details": {"detail": str(exc)},
            })
            return _build_envelope(
                subcommand="dso-pack", base_oid=base_oid, candidate_sha=None,
                overall_status=exc.code, exit_code=EXIT_CHECK_FAIL,
                elapsed_sec=time.monotonic() - t0, checks=checks,
            )
        raw_ar = ar_source_p.read_bytes()
        stage_ar_p.parent.mkdir(exist_ok=True)
        if stage_ar_p.exists() and stage_ar_p.read_bytes() != raw_ar:
            raise PipelineError(EXIT_INVALID_ARGS, "AFFECTED_RECEIPT_CONFLICT", "evidence/affected-receipt.json conflicts with --affected-receipt")
        stage_ar_p.write_bytes(raw_ar)
        affected_receipt_summary = {
            "status": ar_doc["status"],
            "scope": ar_doc["scope"],
            "base_oid": ar_doc["base_oid"],
            "author_tree_oid": ar_doc["author_tree_oid"],
            "tests_total": ar_doc["tests_total"],
            "receipt_pack_relpath": f"evidence/{affected_tests.RECEIPT_FILENAME}",
            "receipt_sha256": _sha256_bytes(raw_ar),
        }
        checks.append({
            "name": "affected_receipt_guard", "status": "PASS",
            "reason_code": "OK", "elapsed_sec": round(time.monotonic() - t_ar, 3),
            "details": affected_receipt_summary,
        })

    # 5a-2. C3: Mandatory pre-long-step zero-timeout mutation gate receipt verification
    raw_mg_arg = getattr(ns, "mutate_gate_receipt", None)
    stage_mg_p = stage_dir / "evidence" / MUTATE_GATE_RECEIPT_FILENAME
    mg_source_p: Path | None = Path(raw_mg_arg).resolve() if raw_mg_arg else (stage_mg_p if stage_mg_p.is_file() else None)
    mg_doc: dict[str, Any] | None = None
    mg_summary: dict[str, Any] | None = None
    mutatable_py = extract_mutatable_py_from_patch(Path(ns.patch).resolve() if ns.patch else None, changed_paths)
    if ns.patch or mutatable_py or raw_mg_arg:
        mg_tree_oid = want_tree_oid if affected_receipt_summary is not None else affected_tests.compute_author_tree_oid(repo_p, base_oid, author_paths, worktree_root=repo_p)
        if mg_source_p is None or not mg_source_p.is_file():
            checks.append({"name": "mutate_gate_receipt_guard", "status": "FAIL", "reason_code": "MUTATE_GATE_RECEIPT_MISSING", "elapsed_sec": 0.0, "details": {"mutatable_py_count": len(mutatable_py)}})
            return _build_envelope(subcommand="dso-pack", base_oid=base_oid, candidate_sha=None, overall_status="MUTATE_GATE_RECEIPT_MISSING", exit_code=EXIT_CHECK_FAIL, elapsed_sec=time.monotonic() - t0, checks=checks)
        t_mg = time.monotonic()
        try:
            mg_doc = verify_mutate_gate_receipt(
                mg_source_p, repo_p=repo_p, base_oid=base_oid, author_tree_oid=mg_tree_oid,
                patch_path=Path(ns.patch).resolve() if ns.patch else None, changed_paths=changed_paths,
                affected_started_at_utc=(ar_doc.get("started_at_utc") if affected_receipt_summary is not None else None),
            )
        except PipelineError as exc:
            checks.append({"name": "mutate_gate_receipt_guard", "status": "FAIL", "reason_code": exc.reason_code, "elapsed_sec": round(time.monotonic() - t_mg, 3), "details": {"detail": exc.detail}})
            return _build_envelope(subcommand="dso-pack", base_oid=base_oid, candidate_sha=None, overall_status=exc.reason_code, exit_code=exc.exit_code, elapsed_sec=time.monotonic() - t0, checks=checks)
        raw_mg = mg_source_p.read_bytes()
        stage_mg_p.parent.mkdir(exist_ok=True)
        if stage_mg_p.exists() and stage_mg_p.read_bytes() != raw_mg:
            raise PipelineError(EXIT_INVALID_ARGS, "MUTATE_GATE_RECEIPT_CONFLICT", "mutate_gate_receipt")
        stage_mg_p.write_bytes(raw_mg)
        mg_summary = {"status": mg_doc["status"], "base_oid": mg_doc["base_oid"], "author_tree_oid": mg_doc["author_tree_oid"], "receipt_pack_relpath": f"evidence/{MUTATE_GATE_RECEIPT_FILENAME}", "receipt_sha256": _sha256_bytes(raw_mg)}
        checks.append({"name": "mutate_gate_receipt_guard", "status": "PASS", "reason_code": mg_doc["status"], "elapsed_sec": round(time.monotonic() - t_mg, 3), "details": mg_summary})

    # 5b. Full-repo exact-nodeid AST/ASCII guards before writing pack.zip (mechanizes §5.3 #33)
    needs_ast_guards = any(p.startswith("scripts/") or p.lower().endswith(".ps1") for p in changed_paths)
    if needs_ast_guards:
        base_guards = _list_base_present_files(repo_p, base_oid, [spec[1] for spec in FULL_REPO_AST_GUARD_SPECS])
        ast_to = _check_positive_timeout(getattr(ns, "ast_guard_timeout", DEFAULT_AST_GUARD_TIMEOUT), "--ast-guard-timeout")
        if ns.patch:
            with tempfile.TemporaryDirectory(prefix="hhai-dpg-", dir=ns.temp_dir) as gtd:
                g_root = Path(gtd) / "cand"
                _clone_isolated(repo_p, g_root, gtd, "CLONE_FAILED", "dso-pack ast guard clone failed")
                _run_git_bounded(g_root, ["checkout", "-q", base_oid])
                if Path(ns.patch).resolve().read_bytes().strip():
                    _run_git_bounded(g_root, ["apply", str(Path(ns.patch).resolve())])
                ag_res = run_full_repo_ast_guards(g_root, base_present_files=base_guards, timeout=ast_to, temp_dir=gtd)
        else:
            ag_res = run_full_repo_ast_guards(repo_p, base_present_files=base_guards, timeout=ast_to, temp_dir=ns.temp_dir)
        ast_guard_summary: dict[str, Any] = {
            "triggered": True,
            "status": ag_res["status"],
            "reason_code": ag_res["reason_code"],
            "elapsed_sec": ag_res["elapsed_sec"],
            "timeout_per_group_sec": ag_res["timeout_per_group_sec"],
            "groups": ag_res["groups"],
        }
        if ag_res["output_tail"]:
            ast_guard_summary["output_tail"] = ag_res["output_tail"]
        checks.append({
            "name": "full_repo_ast_guards",
            "status": ag_res["status"],
            "reason_code": ag_res["reason_code"],
            "elapsed_sec": ag_res["elapsed_sec"],
            "details": ast_guard_summary,
        })
        if ag_res["exit_code"] != EXIT_PASS:
            return _build_envelope(
                subcommand="dso-pack", base_oid=base_oid, candidate_sha=None,
                overall_status=ag_res["reason_code"], exit_code=ag_res["exit_code"],
                elapsed_sec=time.monotonic() - t0, checks=checks,
            )
    else:
        ast_guard_summary = {
            "triggered": False,
            "status": "SKIPPED",
            "reason_code": "NO_SCRIPTS_OR_PS1_CHANGED",
            "groups": [],
        }
        checks.append({
            "name": "full_repo_ast_guards",
            "status": "PASS",
            "reason_code": "NO_SCRIPTS_OR_PS1_CHANGED",
            "elapsed_sec": 0.0,
            "details": ast_guard_summary,
        })

    # Build EVIDENCE_MANIFEST.json + SHA256SUMS.txt inside stage_dir
    files_meta: dict[str, dict[str, Any]] = {}
    sha_lines: list[str] = []
    for root, dirs, files in os.walk(stage_dir, followlinks=False):
        dirs.sort()
        files.sort()
        for fn in files:
            if fn in ("EVIDENCE_MANIFEST.json", "SHA256SUMS.txt"):
                continue
            fp = Path(root) / fn
            rel = fp.relative_to(stage_dir).as_posix()
            raw = fp.read_bytes()
            h = _sha256_bytes(raw)
            files_meta[rel] = {"sha256": h, "bytes": len(raw)}
            sha_lines.append(f"{h}  {rel}")

    manifest_doc = {
        "schema_version": SCHEMA_VERSION,
        "task_id": ns.task_id,
        "base_oid": base_oid,
        "linux_evidence": linux_evidence,
        "spec_review_gate": gate_info,
        "mutant_list_count": mutant_count,
        "test_map_baseline_guard": tmap_details,
        "affected_receipt": affected_receipt_summary,
        "mutate_gate_receipt": mg_summary,
        "full_repo_ast_guards": ast_guard_summary,
        "files": files_meta,
        "runs": [
            {
                "step": c["name"],
                "elapsed_sec": c["elapsed_sec"],
                "status": c["status"],
                "tool": TOOL_NAME,
                "tool_version": TOOL_VERSION,
                "result": c["status"],
            }
            for c in checks
        ],
        "d5_provenance": _build_d5_provenance(files_meta, ns.task_id),
        "d5_eligibility": evaluate_d5_eligibility(
            changed_paths,
            defn_doc,
            linux_evidence=linux_evidence,
            spec_review_gate=gate_info,
            verifier_tools=VERIFIER_TOOLS | compute_verifier_tools(repo_p),
        ),
    }
    manifest_bytes = (json.dumps(manifest_doc, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    (stage_dir / "EVIDENCE_MANIFEST.json").write_bytes(manifest_bytes)
    sha_lines.append(f"{_sha256_bytes(manifest_bytes)}  EVIDENCE_MANIFEST.json")
    sha_lines.sort(key=lambda ln: ln.split("  ", 1)[1])
    (stage_dir / "SHA256SUMS.txt").write_bytes(("\n".join(sha_lines) + "\n").encode("utf-8"))

    pack_info = build_reproducible_pack(stage_dir, out_zip, zip_entry_time=ns.zip_entry_time)
    checks.append({"name": "reproducible_zip", "status": "PASS", "reason_code": "OK", "elapsed_sec": round(time.monotonic() - t0, 3), "details": pack_info})

    # 6. Optional TD-153 (2) + A1 dual-env Base dso_verify orchestration (sequential default, --parallel-dual opt-in)
    if ns.run_dual_dso_verify:
        dso_to = _check_positive_timeout(ns.dso_verify_timeout, "--dso-verify-timeout")
        dinfo = validate_docker_image_ref(ns.docker_image or "")
        host_j_out = Path(ns.host_dso_json_out).resolve() if ns.host_dso_json_out else None
        docker_j_out = Path(ns.docker_dso_json_out).resolve() if ns.docker_dso_json_out else None
        wp_path = Path(ns.temp_dir).resolve() if ns.temp_dir else None

        mt_kwargs = {
            "mutate_timeout_mode": getattr(ns, "mutate_timeout_mode", None),
            "mutate_timeout_factor": getattr(ns, "mutate_timeout_factor", None),
            "mutate_timeout_constant": getattr(ns, "mutate_timeout_constant", None),
            "mutate_per_mutant_timeout": getattr(ns, "mutate_per_mutant_timeout", None),
            "mutate_total_timeout": eff_mt_total,
            "mutate_workers": str(eff_mt_workers),
            "mutant_memory_limit_mb": eff_mem_mb,
        }

        def _run_host_dso() -> dict[str, Any]:
            return _run_host_dso_verify(
                repo_p=repo_p, out_zip=out_zip, dso_timeout=dso_to, work_parent=wp_path,
                qualnames=ns.qualnames or (), max_mutants=ns.max_mutants, test_map_path=test_map_p,
                mutate_test_cmd=ns.mutate_test_cmd, accept_path=accept_p, out_json_path=host_j_out,
                **mt_kwargs,
            )

        def _run_docker_dso() -> dict[str, Any]:
            return _run_docker_dso_verify(
                repo_p=repo_p, base_oid=base_oid, out_zip=out_zip, docker_info=dinfo,
                dso_timeout=dso_to, qualnames=ns.qualnames or (), max_mutants=ns.max_mutants,
                test_map_path=test_map_p, mutate_test_cmd=ns.mutate_test_cmd,
                accept_path=accept_p, out_json_path=docker_j_out,
                **mt_kwargs,
            )

        reused_pre_dso = False
        reuse_miss_reasons: list[str] = []
        if mg_doc is not None and mg_doc.get("status") == "PASS":
            reused_pre_dso, reuse_miss_reasons = can_reuse_pre_dso_verify(
                mg_doc,
                repo_p=repo_p,
                base_oid=base_oid,
                author_tree_oid=mg_tree_oid,
                stage_dir=stage_dir,
                docker_image_digest=str(dinfo["ref"]),
                test_map_path=test_map_p,
                task_id=ns.task_id,
            )
        if reused_pre_dso:
            h_res = mg_doc["host_dso_result"]
            d_res = mg_doc["docker_dso_result"]
            for dst_j, src_res in ((host_j_out, h_res), (docker_j_out, d_res)):
                if dst_j is not None and src_res.get("json_path"):
                    src_p = Path(src_res["json_path"])
                    if src_p.is_file() and src_p.resolve() != dst_j.resolve():
                        dst_j.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src_p, dst_j)
        elif ns.parallel_dual:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                f_h = pool.submit(_run_host_dso)
                f_d = pool.submit(_run_docker_dso)
                h_res, d_res = f_h.result(), f_d.result()
        else:
            h_res = _run_host_dso()
            d_res = _run_docker_dso()

        parity = _check_dual_dso_parity(h_res, d_res)
        checks.append({
            "name": "dual_dso_verify",
            "status": "PASS" if parity else "FAIL",
            "reason_code": "OK" if parity else "DUAL_CANONICAL_MISMATCH_OR_FAIL",
            "elapsed_sec": round(time.monotonic() - t0, 3),
            "details": {
                "reused_from_pre_dso_verify": reused_pre_dso,
                "reuse_miss_reasons": reuse_miss_reasons,
                "parallel_dual": bool(ns.parallel_dual),
                "parallel_dual_timings": {"host_sec": h_res["elapsed_sec"], "docker_sec": d_res["elapsed_sec"]},
                "estimated_total_sec": ((tmap_details or {}).get("mutate_budget") or {}).get("estimated_total_sec"),
                "host": h_res, "docker": d_res,
            },
        })
        if not parity:
            return _build_envelope(subcommand="dso-pack", base_oid=base_oid, candidate_sha=None, overall_status="CHECK_FAIL", exit_code=EXIT_CHECK_FAIL, elapsed_sec=time.monotonic() - t0, checks=checks)

    return _build_envelope(subcommand="dso-pack", base_oid=base_oid, candidate_sha=None, overall_status="PASS", exit_code=EXIT_PASS, elapsed_sec=time.monotonic() - t0, checks=checks)


def _opt_path(val: str | Path | None) -> Path | None:
    return Path(val).resolve() if val else None


def _gate1_chk(name: str, ok: bool, ok_code: str, fail_code: str, elapsed_sec: float, details: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": name,
        "status": "PASS" if ok else "FAIL",
        "reason_code": ok_code if ok else fail_code,
        "elapsed_sec": elapsed_sec,
        "details": details,
    }


def _resolve_gate1_plan(ns: argparse.Namespace) -> dict[str, Any]:
    """Validate gate1 mode/CLI invariants (M1, N2 skip flags, S3 conflict check) fail-closed."""
    mode = ns.mode
    allow_reason = ns.allow_linux_skips_reason
    reason_clean = None if allow_reason is None else allow_reason.strip()
    if reason_clean == "":
        raise PipelineError(EXIT_INVALID_ARGS, "INVALID_SKIP_ALLOW_REASON", "--allow-linux-skips-reason must be non-empty")
    if ns.forbid_linux_skips and allow_reason is not None:
        raise PipelineError(EXIT_INVALID_ARGS, "CONFLICTING_LINUX_SKIP_FLAGS", "cannot combine --forbid-linux-skips with --allow-linux-skips-reason")
    out_dir = _opt_path(ns.out_dir)
    target_zip = _opt_path(ns.out_zip)
    if mode == "linux-fast-screen":
        if ns.require_delivery_ready:
            raise PipelineError(EXIT_INVALID_ARGS, "SCREEN_CANNOT_BE_DELIVERY_READY", "linux-fast-screen cannot satisfy --require-delivery-ready")
        if target_zip is not None:
            raise PipelineError(EXIT_INVALID_ARGS, "SCREEN_CANNOT_WRITE_DELIVERY_ZIP", "linux-fast-screen cannot write --out-zip")
        if out_dir is None:
            raise PipelineError(EXIT_INVALID_ARGS, "MISSING_OUT_DIR", "--out-dir required for --mode linux-fast-screen")
        target_zip = out_dir / f"screen-{ns.task_id}.zip"
    else:
        if target_zip is None:
            raise PipelineError(EXIT_INVALID_ARGS, "MISSING_OUT_ZIP", "--out-zip required for --mode full")
        out_dir = out_dir or target_zip.parent
    test_targets = list(ns.tests or ns.test_files or [])
    if not test_targets:
        raise PipelineError(EXIT_INVALID_ARGS, "NO_TESTS_SPECIFIED", "--tests or --test-files required for gate1")
    return {
        "mode": mode, "out_dir": out_dir, "target_zip": target_zip, "test_targets": test_targets,
        "forbid_skips": reason_clean is None,
        "allow_reason": reason_clean,
    }


def _check_linux_skips(linux_rep: dict[str, Any], *, forbid_skips: bool, allow_reason: str | None) -> dict[str, Any]:
    """N2/S6: Enforce zero Linux skipped tests unless explicit non-empty reason provided."""
    skipped = max(
        (
            det["skipped_count"] if isinstance(det.get("skipped_count"), int)
            else _count_pytest_skipped("\n".join(str(ln) for ln in det.get("output_tail", ())))
            for det in ((chk.get("details") or {}) for chk in (linux_rep.get("checks") or ()))
        ),
        default=0,
    )
    bad = skipped > 0 and forbid_skips
    return _gate1_chk("linux_skips_guard", not bad, "OK", "LINUX_SKIPS_FORBIDDEN", 0.0, {"skipped_count": skipped, "allow_linux_skips_reason": allow_reason})


def _dso_verified_ok(res: dict[str, Any]) -> bool:
    if res.get("no_mutants") is True:
        return (res.get("rc"), res.get("status"), res.get("survived"), res.get("caught_timeout")) == (0, "VERIFIED", None, None)
    return (res.get("rc"), res.get("status"), res.get("survived"), res.get("caught_timeout")) == (0, "VERIFIED", 0, 0)


class _Gate1Halt(Exception):
    def __init__(self, status_label: str, code: int) -> None:
        self.status_label = status_label
        self.code = code


_G1_NONE_KEYS = (
    "patch", "plan", "definition", "prompt", "pb_out", "stage_dir", "e24_discover",
    "files", "tab_allowlist", "temp_dir", "cache_dir", "spec_review_ref",
    "spec_file_sha256", "closed_loop_exempt", "test_files", "fast_tests", "changed_files",
    "docker_image", "deps_volume", "test_map", "mutate_test_cmd", "accept", "ablate_spec",
    "base_matrix_json", "host_dso_json_out", "docker_dso_json_out", "docker_artifact_json_out",
    "mutate_timeout_mode", "mutate_timeout_factor", "mutate_timeout_constant", "mutate_per_mutant_timeout",
)


def _run_gate1_affected_fast(
    repo_p: Path,
    base_oid: str,
    patch_path: Path,
    plan_path: Path,
    temp_dir: Path,
    *, timeout: float | None,
    receipt_out: Path | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    changed_paths = json.loads(plan_path.read_text(encoding="utf-8")).get("allowed_paths", [])
    author_paths = affected_tests.normalize_author_paths(changed_paths)
    with tempfile.TemporaryDirectory(prefix="hhai-g1af-", dir=str(temp_dir)) as td:
        wc = Path(td) / "c"
        _clone_isolated(repo_p, wc, td, "GIT_CLONE_FAILED", "gate1 affected_fast clone failed", extra_args=("--no-hardlinks",))
        _run_git_bounded(wc, ["checkout", "-q", "--detach", base_oid])
        if patch_path.read_bytes().strip():
            _run_git_bounded(wc, ["apply", str(patch_path)])
        try:
            author_tree_oid = (
                affected_tests.compute_author_tree_oid(repo_p, base_oid, author_paths, worktree_root=wc)
                if (receipt_out is not None and author_paths) else None
            )
        except affected_tests.AffectedSelectError as exc:
            return {
                "exit_code": EXIT_CHECK_FAIL,
                "overall_status": exc.code,
                "elapsed_sec": round(time.monotonic() - t0, 3),
                "checks": [{"status": "FAIL", "reason_code": exc.code, "detail": str(exc)}],
            }
        af = affected_tests.run_affected_tests(
            wc, author_paths, timeout=timeout, py_exe=sys.executable, temp_parent=Path(td),
            base_oid=base_oid, author_tree_oid=author_tree_oid, receipt_path=receipt_out,
        )
    ok = af["status"] == "PASS"
    status = af["status"] if ok else af["reason_code"]
    return {
        "exit_code": EXIT_PASS if ok else EXIT_CHECK_FAIL,
        "overall_status": status,
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "checks": [af],
    }


def _gate1_exec(ns: argparse.Namespace) -> dict[str, Any]:
    """TD-157 R2b: Integrated Gate 1 entrypoint (--mode full or linux-fast-screen)."""
    t0 = time.monotonic()
    plan = _resolve_gate1_plan(ns)
    repo_p = Path(ns.repo).resolve()
    base_oid = _run_git_bounded(repo_p, ["rev-parse", f"{ns.base}^" + "{commit}"]).decode("utf-8").strip()
    out_dir = validate_external_dir(plan["out_dir"], [repo_p], "--out-dir")
    out_dir.mkdir(parents=True, exist_ok=True)
    base_ns: dict[str, Any] = {k: None for k in _G1_NONE_KEYS}
    base_ns.update({
        "evidence_files": [], "qualnames": (), "max_mutants": 400, "zip_entry_time": "fixed",
        "ast_guard_timeout": DEFAULT_AST_GUARD_TIMEOUT, "affected_timeout": None,
        "pytest_timeout": DEFAULT_PYTEST_TIMEOUT, "docker_timeout": DEFAULT_DOCKER_TIMEOUT,
        "baseline_max_sec": DEFAULT_BASELINE_MAX_SEC, "baseline_probe_timeout": DEFAULT_BASELINE_PROBE_TIMEOUT,
        "dso_verify_timeout": DEFAULT_DSO_VERIFY_TIMEOUT,
        "mutate_total_timeout": DEFAULT_MUTATE_TOTAL_TIMEOUT,
        "mutate_workers": DEFAULT_MUTATE_WORKERS,
        "mutant_memory_limit_mb": DEFAULT_MUTANT_MEMORY_LIMIT_MB,
        "prepare_deps_volume": 0, "allow_not_run_platform": 0, "require_linux": 0,
        "run_dual_dso_verify": 0, "parallel_dual": 0,
    })
    base_ns.update(vars(ns))
    stage_forb = [Path(base_ns["stage_dir"])] if base_ns["stage_dir"] else []
    td_path, _ = ensure_safe_temp_dir(base_ns["temp_dir"], [repo_p, out_dir, *stage_forb], max_rel_len=146)

    checks: list[dict[str, Any]] = []
    mode = plan["mode"]

    def _ret(status_label: str, code: int) -> dict[str, Any]:
        return _build_envelope(
            subcommand="gate1", base_oid=base_oid, candidate_sha=None,
            overall_status=status_label, exit_code=code, elapsed_sec=time.monotonic() - t0, checks=checks,
        )

    def _step(name: str, rep: dict[str, Any], *, details: dict[str, Any] | None = None) -> dict[str, Any]:
        ok = rep["exit_code"] == EXIT_PASS
        checks.append(_gate1_chk(name, ok, rep["overall_status"], rep["overall_status"], rep["elapsed_sec"], details or {"checks": rep["checks"]}))
        if not ok:
            raise _Gate1Halt(rep["overall_status"], rep["exit_code"])
        return rep

    def _sub_ns(**over: Any) -> argparse.Namespace:
        return argparse.Namespace(**{**base_ns, "repo": str(repo_p), "base": base_oid, "temp_dir": str(td_path), **over})

    af_receipt_arg: str | None = base_ns.get("affected_receipt")
    try:
        _step("preflight_lint", _preflight_lint_exec(_sub_ns(max_rel_len=146, fast_timeout=DEFAULT_PYTEST_TIMEOUT)))
        if base_ns["patch"] and base_ns["plan"]:
            raw_af_to = base_ns.get("affected_timeout")
            af_to = None if raw_af_to is None else _check_positive_timeout(raw_af_to, "--affected-timeout")
            af_receipt_p = Path(af_receipt_arg) if af_receipt_arg else (out_dir / affected_tests.RECEIPT_FILENAME)
            _step(
                "affected_fast",
                _run_gate1_affected_fast(
                    repo_p, base_oid, Path(base_ns["patch"]), Path(base_ns["plan"]), td_path,
                    timeout=af_to, receipt_out=af_receipt_p,
                ),
            )
            af_receipt_arg = str(af_receipt_p)
        if base_ns["ablate_spec"]:
            _step("ablate", run_declarative_ablations(repo=repo_p, base_oid=base_oid, spec_path=base_ns["ablate_spec"], patch_path=base_ns["patch"], temp_dir=td_path))

        if mode == "linux-fast-screen":
            linux_rep = _step("docker_linux_matrix", _env_matrix_exec(_sub_ns(mode="docker-linux", tests=plan["test_targets"])))
        else:
            _step("output_form_matrix", _env_matrix_exec(_sub_ns(mode="output-form", tests=plan["test_targets"])))
            if _is_windows():
                min_rep = _env_matrix_exec(_sub_ns(mode="min-env", tests=plan["test_targets"], allow_not_run_platform=1, docker_image=None))
                wa_chk = next((c for c in min_rep["checks"] if c.get("name") == "windows_analogue"), {})
                wa_ok = wa_chk.get("status") == "PASS"
                checks.append(_gate1_chk("windows_analogue", wa_ok, "OK", "WIN_ANALOGUE_FAILED", min_rep["elapsed_sec"], wa_chk))
                if not wa_ok:
                    raise _Gate1Halt("WIN_ANALOGUE_FAILED", EXIT_CHECK_FAIL)
                linux_rep = _step("docker_linux_matrix", _env_matrix_exec(_sub_ns(mode="docker-linux", tests=plan["test_targets"])))
            else:
                linux_rep = _step("linux_min_env_matrix", _env_matrix_exec(_sub_ns(mode="min-env", tests=plan["test_targets"], require_linux=1)))

        skip_chk = _check_linux_skips(linux_rep, forbid_skips=plan["forbid_skips"], allow_reason=plan["allow_reason"])
        checks.append(skip_chk)
        if skip_chk["status"] != "PASS":
            raise _Gate1Halt("LINUX_SKIPS_FORBIDDEN", EXIT_CHECK_FAIL)

        cand_mat_p = out_dir / "cand_matrix.json"
        cand_mat_p.write_bytes((json.dumps(linux_rep, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        stage_dir_arg = base_ns["stage_dir"] or str(out_dir / "dso_stage")
        dp_rep = _step(
            "dso_pack",
            _dso_pack_exec(_sub_ns(stage_dir=stage_dir_arg, out_zip=str(plan["target_zip"]), cand_matrix_json=str(cand_mat_p), collect_from_pb_out=base_ns["pb_out"], run_dual_dso_verify=0, affected_receipt=af_receipt_arg)),
            details={"out_zip": str(plan["target_zip"])},
        )
        dp_tmap = next((c for c in dp_rep.get("checks", []) if c.get("name") == "test_map_baseline_guard"), {})
        est_total = ((dp_tmap.get("details") or {}).get("mutate_budget") or {}).get("estimated_total_sec")
    except _Gate1Halt as halt:
        return _ret(halt.status_label, halt.code)

    dso_common = {
        "repo_p": repo_p, "out_zip": plan["target_zip"],
        "dso_timeout": _check_positive_timeout(base_ns["dso_verify_timeout"], "--dso-verify-timeout"),
        "qualnames": base_ns["qualnames"], "max_mutants": base_ns["max_mutants"],
        "test_map_path": _opt_path(base_ns["test_map"]),
        "mutate_test_cmd": base_ns["mutate_test_cmd"],
        "accept_path": _opt_path(base_ns["accept"]),
        "mutate_timeout_mode": base_ns["mutate_timeout_mode"],
        "mutate_timeout_factor": base_ns["mutate_timeout_factor"],
        "mutate_timeout_constant": base_ns["mutate_timeout_constant"],
        "mutate_per_mutant_timeout": base_ns["mutate_per_mutant_timeout"],
        "mutate_total_timeout": base_ns["mutate_total_timeout"],
        "mutate_workers": str(base_ns["mutate_workers"]),
        "mutant_memory_limit_mb": base_ns["mutant_memory_limit_mb"],
    }
    dinfo = validate_docker_image_ref(base_ns["docker_image"] or "")

    if mode == "linux-fast-screen":
        scr_json = out_dir / "dso_linux_screen.json"
        d_res = _run_docker_dso_verify(**dso_common, base_oid=base_oid, docker_info=dinfo, out_json_path=scr_json)
        scr_ok = _dso_verified_ok(d_res)
        det = {"delivery_ready": bool(), "screen_zip": str(plan["target_zip"]), "json_path": d_res["json_path"], "survived_ids": d_res["survived_ids"], "estimated_total_sec": est_total, "actual_sec": {"docker_sec": d_res["elapsed_sec"]}, "docker": d_res}
        checks.append(_gate1_chk("dso_linux_screen", scr_ok, "SCREEN_PASS_NOT_DELIVERY_READY", "SCREEN_DSO_FAILED", d_res["elapsed_sec"], det))
        return _ret("SCREEN_PASS_NOT_DELIVERY_READY", EXIT_PASS) if scr_ok else _ret("CHECK_FAIL", EXIT_CHECK_FAIL)

    d_res = _run_docker_dso_verify(**dso_common, base_oid=base_oid, docker_info=dinfo, out_json_path=out_dir / "dso_docker.json")
    d_ok = _dso_verified_ok(d_res)
    checks.append(_gate1_chk("docker_dso_verify", d_ok, "OK", "DOCKER_DSO_FAILED", d_res["elapsed_sec"], d_res))
    if not d_ok:
        return _ret("DOCKER_DSO_FAILED", EXIT_CHECK_FAIL)

    h_res = _run_host_dso_verify(**dso_common, work_parent=td_path, out_json_path=out_dir / "dso_host.json")
    parity = _check_dual_dso_parity(h_res, d_res)
    checks.append(_gate1_chk("dual_dso_verify", parity, "OK", "DUAL_CANONICAL_MISMATCH_OR_FAIL", h_res["elapsed_sec"], {"delivery_ready": parity, "estimated_total_sec": est_total, "actual_sec": {"host_sec": h_res["elapsed_sec"], "docker_sec": d_res["elapsed_sec"]}, "host": h_res, "docker": d_res}))
    return _ret("PASS", EXIT_PASS) if parity else _ret("DUAL_CANONICAL_MISMATCH_OR_FAIL", EXIT_CHECK_FAIL)


def _ci_parse_exec(ns: argparse.Namespace) -> dict[str, Any]:
    t0 = time.monotonic()
    repo_p = Path(ns.repo).resolve()
    ref = ns.ref or "HEAD"
    nvmrc = _run_git_bounded(repo_p, ["show", f"{ref}:.nvmrc"]).decode("utf-8").strip()
    lts = _run_git_bounded(repo_p, ["show", f"{ref}:.node-lts-version"]).decode("utf-8").strip()
    base_oid = _run_git_bounded(repo_p, ["rev-parse", f"{ref}^" + "{commit}"]).decode("utf-8").strip()

    ci_in, ci_ex = parse_ci_artifacts(
        Path(ns.run_json).read_bytes(),
        Path(ns.jobs_json).read_bytes(),
        Path(ns.verify_log).read_bytes(),
        Path(ns.gateway_log).read_bytes(),
        expected_nodes=(nvmrc, lts),
    )
    if ns.out_ci_input:
        out_ci = Path(ns.out_ci_input).resolve()
        out_ci.parent.mkdir(parents=True, exist_ok=True)
        out_ci.write_bytes((json.dumps(ci_in, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    if ns.out_extract:
        out_ex = Path(ns.out_extract).resolve()
        out_ex.parent.mkdir(parents=True, exist_ok=True)
        out_ex.write_bytes((json.dumps(ci_ex, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    checks = [{"name": "ci_parse", "status": "PASS", "reason_code": "OK", "elapsed_sec": round(time.monotonic() - t0, 3), "details": ci_ex}]
    return _build_envelope(subcommand="ci-parse", base_oid=base_oid, candidate_sha=ci_in["head_sha"], overall_status="PASS", exit_code=EXIT_PASS, elapsed_sec=time.monotonic() - t0, checks=checks)


def _template_init_exec(ns: argparse.Namespace) -> dict[str, Any]:
    t0 = time.monotonic()
    repo_p = Path(ns.repo).resolve()
    out_dir = validate_external_dir(ns.out_dir, [repo_p], "--out-dir")
    out_dir.mkdir(parents=True, exist_ok=True)
    base_oid = _run_git_bounded(repo_p, ["rev-parse", f"{ns.base}^" + "{commit}"]).decode("utf-8").strip()
    slug = ns.task_id.lower()
    branch = f"batch/{slug}"

    is_test_fix = ns.template == "test-fix"
    focused = {"pytest_args": ["-q", "-rs", "scripts/tests/test_example.py"], "limit_sec": 600} if is_test_fix else None
    plan_doc = {
        "schema_version": 1,
        "task_id": ns.task_id,
        "kind": "production",
        "base_oid": base_oid,
        "branch": branch,
        "commit_message": f"{ns.task_id}: {ns.summary}",
        "one_liner": ns.summary,
        "bundle_output": False,
        "e24": bool(is_test_fix),
        "runner_update": False,
        "focused": focused,
    }
    defn_doc = {
        "schema_version": 1,
        "task_id": ns.task_id,
        "kind": "production",
        "template": ns.template,
        "base_oid": base_oid,
        "branch": branch,
        "focused": focused,
        "text_ops": [],
    }
    checklist_doc = {
        "schema_version": 1,
        "task_id": ns.task_id,
        "template": ns.template,
        "requires_spec_tables": bool(is_test_fix),
        "requires_dso": bool(is_test_fix),
        "requires_e27": bool(is_test_fix),
    }
    for fname, obj in (("plan.json", plan_doc), ("definition.json", defn_doc), ("author_checklist.json", checklist_doc)):
        (out_dir / fname).write_bytes((json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    checks = [{"name": "template_init", "status": "PASS", "reason_code": "OK", "elapsed_sec": round(time.monotonic() - t0, 3), "details": {"out_dir": str(out_dir), "template": ns.template}}]
    return _build_envelope(subcommand="template-init", base_oid=base_oid, candidate_sha=None, overall_status="PASS", exit_code=EXIT_PASS, elapsed_sec=time.monotonic() - t0, checks=checks)


def validate_ablation_spec(spec_path: str | Path) -> list[dict[str, Any]]:
    """Validate declarative ablation JSON Schema v1 (cases, safe relpath, test targets, per-case env)."""
    try:
        doc = json.loads(Path(spec_path).read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_INVALID_SPEC", f"invalid ablation spec: {exc}") from None
    if not isinstance(doc, dict) or type(doc.get("schema_version")) is not int or doc["schema_version"] != 1:
        raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_INVALID_SPEC", "spec must be object with schema_version == 1")
    raw_cases = doc.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_INVALID_SPEC", "cases must be a non-empty list")
    if len(raw_cases) > ABLATE_MAX_CASES:
        raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_TOO_MANY_CASES", f"too many ablation cases: {len(raw_cases)}")

    cases: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for c in raw_cases:
        if not isinstance(c, dict):
            raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_INVALID_SPEC", "ablation case must be JSON object")
        cid = c.get("id")
        if not isinstance(cid, str) or not ABLATE_ID_RE.match(cid):
            raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_INVALID_SPEC", f"invalid case id: {cid!r}")
        if cid in seen_ids:
            raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_DUPLICATE_ID", f"duplicate case id: {cid}")
        seen_ids.add(cid)

        rel = c.get("file")
        if not isinstance(rel, str):
            raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_UNSAFE_PATH", f"invalid file: {rel!r}")
        try:
            _validate_pack_relpath(rel)
        except PipelineError:
            raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_UNSAFE_PATH", f"unsafe file: {rel!r}") from None
        if ".git" in [s.lower() for s in rel.split("/")]:
            raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_UNSAFE_PATH", f".git path forbidden: {rel!r}")

        old_s, new_s = c.get("old"), c.get("new")
        if not isinstance(old_s, str) or not isinstance(new_s, str) or not old_s or new_s == old_s:
            raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_INVALID_SPEC", f"invalid old/new in case {cid}")

        raw_test = c.get("test")
        raw_tlist = [raw_test] if isinstance(raw_test, str) else raw_test
        if not isinstance(raw_tlist, list) or not raw_tlist or not all(isinstance(x, str) for x in raw_tlist):
            raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_INVALID_TEST_TARGET", f"invalid test in case {cid}")
        targets = [x.strip() for x in raw_tlist]
        if any(not t or t.startswith("-") for t in targets):
            raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_INVALID_TEST_TARGET", f"unsafe test target in case {cid}")

        raw_env = c.get("env", {})
        if not isinstance(raw_env, dict):
            raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_INVALID_ENV", f"env must be object in case {cid}")
        norm_env: dict[str, str | None] = {}
        for k, v in sorted(raw_env.items()):
            if not k or not k.isascii() or "=" in k or "\x00" in k or k.upper() in ABLATE_FORBIDDEN_ENV_KEYS:
                raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_INVALID_ENV", f"invalid env key {k!r} in case {cid}")
            if v is not None and (not isinstance(v, str) or "\x00" in v):
                raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_INVALID_ENV", f"invalid env value for {k!r} in case {cid}")
            norm_env[k] = v

        cases.append({"id": cid, "file": rel, "old": old_s, "new": new_s, "test": targets, "env": norm_env})
    return cases


def _safe_regular_file_in_root(
    root_dir: Path,
    rel: str,
    *,
    missing_code: str = "ABLATE_FILE_NOT_FOUND",
    unsafe_code: str = "ABLATE_UNSAFE_PATH",
) -> Path:
    cur = root_dir
    for seg in rel.split("/"):
        cur = cur / seg
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            raise PipelineError(EXIT_INVALID_ARGS, missing_code, f"target file missing: {rel}") from None
        if stat.S_ISLNK(st.st_mode) or (hasattr(st, "st_file_attributes") and bool(st.st_file_attributes & 0x400)):
            raise PipelineError(EXIT_INVALID_ARGS, unsafe_code, f"symlink/reparse forbidden: {rel}")
    if not stat.S_ISREG(st.st_mode):
        raise PipelineError(EXIT_INVALID_ARGS, unsafe_code, f"target is not a regular file: {rel}")
    return cur


def _require_safe_source_file(path: str | Path, label: str) -> Path:
    p = Path(path)
    if _has_reparse_or_symlink_ancestor(p):
        raise PipelineError(EXIT_INVALID_ARGS, "REPARSE_OR_SYMLINK_FORBIDDEN", f"{label} traverses symlink/reparse point: {p}")
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        raise PipelineError(EXIT_INVALID_ARGS, "STAGE_SOURCE_MISSING", f"{label} missing: {p}") from None
    if not stat.S_ISREG(st.st_mode):
        raise PipelineError(EXIT_INVALID_ARGS, "STAGE_UNSAFE_SOURCE", f"{label} is not a regular file: {p}")
    return Path(os.path.realpath(str(p)))


def _load_json_object(path: Path, label: str) -> dict[str, Any]:
    try:
        doc = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise PipelineError(EXIT_INVALID_ARGS, "STAGE_METADATA_INVALID", f"{label} invalid JSON: {exc}") from None
    if not isinstance(doc, dict):
        raise PipelineError(EXIT_INVALID_ARGS, "STAGE_METADATA_INVALID", f"{label} must be JSON object")
    return doc


def _normalize_stage_authors(authors_doc: dict[str, Any], *, task_id: str, base_oid: str) -> list[dict[str, str]]:
    if "authors" in authors_doc:
        if authors_doc.get("task_id") != task_id or str(authors_doc.get("base_oid") or "").lower() != base_oid:
            raise PipelineError(EXIT_INVALID_ARGS, "STAGE_METADATA_MISMATCH", "structured authors.json task_id/base_oid mismatch")
        raw_list = authors_doc.get("authors")
        if not isinstance(raw_list, list) or not raw_list:
            raise PipelineError(EXIT_INVALID_ARGS, "STAGE_AUTHORS_INVALID", "authors list must be non-empty")
        pairs: list[tuple[Any, Any]] = []
        for item in raw_list:
            if not isinstance(item, dict):
                raise PipelineError(EXIT_INVALID_ARGS, "STAGE_AUTHORS_INVALID", "authors entry must be object")
            pairs.append((item.get("path"), item.get("sha256")))
    else:
        pairs = list(authors_doc.items())
        if not pairs:
            raise PipelineError(EXIT_INVALID_ARGS, "STAGE_AUTHORS_INVALID", "authors map must be non-empty")

    normalized: list[dict[str, str]] = []
    seen_cf: set[str] = set()
    for raw_rel, raw_sha in pairs:
        if not isinstance(raw_rel, str) or not isinstance(raw_sha, str) or not HEX64_RE.match(raw_sha):
            raise PipelineError(EXIT_INVALID_ARGS, "STAGE_AUTHORS_INVALID", f"invalid author entry: {raw_rel!r}")
        rel = raw_rel.replace("\\", "/")
        try:
            _validate_pack_relpath(rel)
        except PipelineError:
            raise PipelineError(EXIT_INVALID_ARGS, "STAGE_UNSAFE_PATH", f"unsafe author path: {rel!r}") from None
        if ".git" in [s.lower() for s in rel.split("/")] or rel.casefold() in seen_cf:
            raise PipelineError(EXIT_INVALID_ARGS, "STAGE_UNSAFE_PATH", f"forbidden/duplicate author path: {rel!r}")
        seen_cf.add(rel.casefold())
        normalized.append({"path": rel, "sha256": raw_sha.lower()})
    normalized.sort(key=lambda e: e["path"])
    return normalized


def collect_dso_stage(
    *,
    pb_out_dir: str | Path,
    plan_path: str | Path,
    definition_path: str | Path,
    patch_path: str | Path,
    stage_dir: str | Path,
    forbidden_roots: list[str | Path] | tuple[str | Path, ...],
    task_id: str | None = None,
    base_oid: str | None = None,
    prompt_path: str | Path | None = None,
    e24_discover_path: str | Path | None = None,
    evidence_files: list[str | Path] | tuple[str | Path, ...] = (),
) -> dict[str, Any]:
    """TD-157 R2a (C1): Collect pb_out/plan/definition/patch/e24/evidence into an empty stage_dir."""
    pb_p = Path(pb_out_dir)
    if _has_reparse_or_symlink_ancestor(pb_p):
        raise PipelineError(EXIT_INVALID_ARGS, "REPARSE_OR_SYMLINK_FORBIDDEN", f"--pb-out traverses symlink/reparse: {pb_p}")
    if not pb_p.is_dir():
        raise PipelineError(EXIT_INVALID_ARGS, "STAGE_SOURCE_MISSING", f"--pb-out directory missing: {pb_p}")

    stage_real = validate_external_dir(stage_dir, [*forbidden_roots, pb_p], "--stage-dir")
    pb_real = validate_external_dir(pb_p, [stage_real], "--pb-out")
    if stage_real.exists() and any(stage_real.iterdir()):
        raise PipelineError(EXIT_INVALID_ARGS, "STAGE_DIR_NOT_EMPTY", f"--stage-dir must not exist or be empty: {stage_real}")

    plan_p = _require_safe_source_file(plan_path, "plan.json")
    defn_p = _require_safe_source_file(definition_path, "definition.json")
    patch_p = _require_safe_source_file(patch_path, "author.patch")
    plan_doc = _load_json_object(plan_p, "plan.json")
    defn_doc = _load_json_object(defn_p, "definition.json")

    p_tid, p_base = plan_doc.get("task_id"), plan_doc.get("base_oid")
    d_tid, d_base = defn_doc.get("task_id"), defn_doc.get("base_oid")
    if not isinstance(p_tid, str) or not p_tid.strip() or not isinstance(p_base, str) or not HEX40_RE.match(p_base):
        raise PipelineError(EXIT_INVALID_ARGS, "STAGE_METADATA_INVALID", "plan.json missing valid task_id/base_oid")
    if not isinstance(d_tid, str) or not d_tid.strip() or not isinstance(d_base, str) or not HEX40_RE.match(d_base):
        raise PipelineError(EXIT_INVALID_ARGS, "STAGE_METADATA_INVALID", "definition.json missing valid task_id/base_oid")
    resolved_tid = p_tid.strip()
    resolved_base = p_base.lower()
    if d_tid.strip() != resolved_tid or d_base.lower() != resolved_base:
        raise PipelineError(EXIT_INVALID_ARGS, "STAGE_METADATA_MISMATCH", "plan.json and definition.json task_id/base_oid differ")
    if task_id is not None and task_id.strip() != resolved_tid:
        raise PipelineError(EXIT_INVALID_ARGS, "STAGE_METADATA_MISMATCH", f"--task-id mismatch: {task_id!r} != {resolved_tid!r}")
    if base_oid is not None and base_oid.strip().lower() != resolved_base:
        raise PipelineError(EXIT_INVALID_ARGS, "STAGE_METADATA_MISMATCH", f"--base mismatch: {base_oid!r} != {resolved_base!r}")

    pb_prompt_p = _require_safe_source_file(pb_real / f"{resolved_tid}-prompt.txt", f"{resolved_tid}-prompt.txt")
    prompt_bytes = pb_prompt_p.read_bytes()
    if prompt_path is not None:
        ext_prompt_p = _require_safe_source_file(prompt_path, "--prompt")
        if _sha256_bytes(ext_prompt_p.read_bytes()) != _sha256_bytes(prompt_bytes):
            raise PipelineError(EXIT_INVALID_ARGS, "STAGE_METADATA_MISMATCH", "--prompt differs from pb_out prompt")

    pb_authors_p = _require_safe_source_file(pb_real / "authors.json", "pb_out/authors.json")
    authors_entries = _normalize_stage_authors(
        _load_json_object(pb_authors_p, "pb_out/authors.json"),
        task_id=resolved_tid,
        base_oid=resolved_base,
    )
    auth_root = pb_real / "authored" if (pb_real / "authored").is_dir() else (pb_real / "authors" if (pb_real / "authors").is_dir() else None)
    if auth_root is None or _has_reparse_or_symlink_ancestor(auth_root):
        raise PipelineError(EXIT_INVALID_ARGS, "STAGE_SOURCE_MISSING", f"authored directory missing or unsafe in {pb_real}")

    author_payloads: list[tuple[str, bytes]] = []
    for entry in authors_entries:
        rel, want_sha = entry["path"], entry["sha256"]
        src_p = _safe_regular_file_in_root(auth_root, rel, missing_code="STAGE_SOURCE_MISSING", unsafe_code="STAGE_UNSAFE_PATH")
        raw = src_p.read_bytes()
        if _sha256_bytes(raw) != want_sha:
            raise PipelineError(EXIT_CHECK_FAIL, "STAGE_AUTHOR_SHA_MISMATCH", f"SHA mismatch for authored file {rel}")
        author_payloads.append((rel, raw))

    e24_src: Path | None = None
    if e24_discover_path is not None:
        e24_src = _require_safe_source_file(e24_discover_path, "e24_discover.json")
    else:
        ev_hint = defn_doc.get("e24_evidence")
        if isinstance(ev_hint, str) and ev_hint.strip():
            ev_rel = ev_hint.strip().replace("\\", "/")
            try:
                _validate_pack_relpath(ev_rel)
            except PipelineError:
                raise PipelineError(EXIT_INVALID_ARGS, "STAGE_METADATA_INVALID", f"unsafe e24_evidence: {ev_rel!r}") from None
            cand_ev = defn_p.parent / ev_rel
            if cand_ev.exists():
                e24_src = _require_safe_source_file(cand_ev, "e24_discover.json")
        if e24_src is None and (pb_real / "e24_discover.json").exists():
            e24_src = _require_safe_source_file(pb_real / "e24_discover.json", "e24_discover.json")

    e24_bytes: bytes | None = None
    if e24_src is not None:
        _load_json_object(e24_src, "e24_discover.json")
        e24_bytes = e24_src.read_bytes()
    elif defn_doc.get("e24") is True or plan_doc.get("e24") is True:
        raise PipelineError(EXIT_INVALID_ARGS, "STAGE_E24_DISCOVER_MISSING", "e24=true requires e24_discover.json")

    ev_payloads: list[tuple[str, bytes]] = []
    seen_ev: set[str] = set()
    for ep in evidence_files:
        safe_ep = _require_safe_source_file(ep, "evidence_file")
        name = safe_ep.name
        _validate_pack_relpath(name)
        cf = name.casefold()
        if cf in seen_ev:
            raise PipelineError(EXIT_INVALID_ARGS, "STAGE_DUPLICATE_EVIDENCE", f"duplicate evidence filename: {name}")
        seen_ev.add(cf)
        ev_payloads.append((name, safe_ep.read_bytes()))

    stage_real.mkdir(parents=True, exist_ok=True)
    (stage_real / "plan.json").write_bytes(plan_p.read_bytes())
    (stage_real / "definition.json").write_bytes(defn_p.read_bytes())
    (stage_real / "author.patch").write_bytes(patch_p.read_bytes())
    (stage_real / f"{resolved_tid}-prompt.txt").write_bytes(prompt_bytes)
    structured_authors = {"task_id": resolved_tid, "base_oid": resolved_base, "authors": authors_entries}
    (stage_real / "authors.json").write_bytes((json.dumps(structured_authors, indent=2) + "\n").encode("utf-8"))
    if e24_bytes is not None:
        (stage_real / "e24_discover.json").write_bytes(e24_bytes)
    for rel, raw in author_payloads:
        dst = stage_real / "authors" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(raw)
    if ev_payloads:
        ev_dir = stage_real / "evidence"
        ev_dir.mkdir()
        for name, raw in ev_payloads:
            (ev_dir / name).write_bytes(raw)

    return {
        "stage_dir": str(stage_real),
        "task_id": resolved_tid,
        "base_oid": resolved_base,
        "author_count": len(author_payloads),
        "has_e24_discover": e24_bytes is not None,
        "evidence_files": [name for name, _ in ev_payloads],
    }


def _build_ablate_env(bt_dir: Path, case_env: dict[str, str | None]) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() not in ABLATE_SCRUB_ENV_KEYS}
    env.update({
        "TEMP": str(bt_dir),
        "TMP": str(bt_dir),
        "TMPDIR": str(bt_dir),
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    for k, v in case_env.items():
        if v is None:
            for ek in [ek for ek in env if (ek.upper() == k.upper() if os.name == "nt" else ek == k)]:
                env.pop(ek, None)
        else:
            env[k] = v
    return env


def _ablate_output_has_target_failed(output_text: str, targets: list[str]) -> bool:
    """Match raw pytest `FAILED <target>` lines without stripping ANSI color codes (B-4)."""
    norm_targets = [t.replace("\\", "/") for t in targets]
    for line in output_text.splitlines():
        if not line.startswith("FAILED "):
            continue
        nodeid = line[7:].split(" - ", 1)[0].strip().replace("\\", "/")
        for t in norm_targets:
            if (nodeid == t or nodeid.startswith(t + "[")) if "::" in t else nodeid.startswith(t + "::"):
                return True
    return False


def _classify_ablate_case(*, rc: int | None, timed_out: bool, launch_error: str | None, output_text: str, targets: list[str]) -> str:
    """B-1 + B-3 closed-set verdict: launch_error->INVALID, timed_out->TIMEOUT, rc==0->SURVIVED, rc==1+target FAILED->KILLED, else INVALID."""
    if launch_error is not None:
        return "INVALID"
    if timed_out:
        return "TIMEOUT"
    if rc == 0:
        return "SURVIVED"
    if rc == 1 and _ablate_output_has_target_failed(output_text, targets):
        return "KILLED"
    return "INVALID"


def run_declarative_ablations(
    *,
    repo: str | Path,
    base_oid: str,
    spec_path: str | Path,
    patch_path: str | Path | None = None,
    temp_dir: str | Path | None = None,
    case_timeout: float = DEFAULT_ABLATE_CASE_TIMEOUT,
    baseline_timeout: float = DEFAULT_ABLATE_BASELINE_TIMEOUT,
) -> dict[str, Any]:
    """TD-157 (2)+(3): Run baseline controls grouped by canonical env, then strict single-point ablations with finally restore."""
    t0 = time.monotonic()
    case_to = _check_positive_timeout(case_timeout, "--case-timeout")
    base_to = _check_positive_timeout(baseline_timeout, "--baseline-timeout")
    cases = validate_ablation_spec(spec_path)
    repo_p = Path(repo).resolve()
    td_path, _ = ensure_safe_temp_dir(temp_dir, [repo_p])
    td_base = str(td_path)

    resolved_base = _run_git_bounded(repo_p, ["rev-parse", f"{base_oid}^{{commit}}"]).decode("utf-8").strip()
    patch_p: Path | None = None
    if patch_path is not None:
        patch_p = Path(patch_path).resolve()
        if not patch_p.is_file():
            raise PipelineError(EXIT_INVALID_ARGS, "PATCH_NOT_FOUND", f"patch not found: {patch_p}")

    with tempfile.TemporaryDirectory(prefix="hhai-ablate-", dir=td_base) as td:
        cand_dir = Path(td) / "cand"
        _clone_isolated(repo_p, cand_dir, td, "GIT_CLONE_FAILED", "ablate isolated clone failed")
        _run_git_bounded(cand_dir, ["checkout", "-q", resolved_base])
        if patch_p is not None and patch_p.read_bytes().strip():
            _run_git_bounded(cand_dir, ["apply", "--index", str(patch_p)])

        target_paths = {c["file"]: _safe_regular_file_in_root(cand_dir, c["file"]) for c in cases}

        groups: dict[str, dict[str, Any]] = {}
        for c in cases:
            ekey = json.dumps(c["env"], ensure_ascii=False)
            grp = groups.setdefault(ekey, {"env": c["env"], "targets": []})
            for t in c["test"]:
                if t not in grp["targets"]:
                    grp["targets"].append(t)

        baseline_results: list[dict[str, Any]] = []
        checks: list[dict[str, Any]] = []
        for idx, (ekey, grp) in enumerate(groups.items()):
            bt_ctrl = Path(td) / f"bt_b{idx}"
            bt_ctrl.mkdir()
            cmd = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "-ra", f"--basetemp={bt_ctrl}", *grp["targets"], "--color=no"]
            gt0 = time.monotonic()
            res = bounded_process.run_bounded(cmd, str(cand_dir), base_to, env=_build_ablate_env(bt_ctrl, grp["env"]), merge_stderr=True)
            gel = round(time.monotonic() - gt0, 3)
            out_txt = res.stdout.decode("utf-8", errors="replace")
            baseline_results.append({
                "env_signature": _sha256_bytes(ekey.encode("utf-8")),
                "env": grp["env"],
                "targets": grp["targets"],
                "rc": res.returncode,
                "elapsed_sec": gel,
                "output_tail": out_txt.splitlines()[-10:],
            })
            if res.launch_error is not None or res.timed_out:
                checks.append({"name": "baseline_controls", "status": "ERROR", "reason_code": "ABLATE_BASELINE_TIMEOUT", "elapsed_sec": gel, "details": {"baseline_groups": baseline_results}})
                return _build_envelope(subcommand="ablate", base_oid=resolved_base, candidate_sha=None, overall_status="ABLATE_BASELINE_TIMEOUT", exit_code=EXIT_INTERNAL, elapsed_sec=time.monotonic() - t0, checks=checks)
            if res.returncode != 0:
                checks.append({"name": "baseline_controls", "status": "FAIL", "reason_code": "ABLATE_BASELINE_FAILED", "elapsed_sec": gel, "details": {"baseline_groups": baseline_results}})
                return _build_envelope(subcommand="ablate", base_oid=resolved_base, candidate_sha=None, overall_status="ABLATE_BASELINE_FAILED", exit_code=EXIT_CHECK_FAIL, elapsed_sec=time.monotonic() - t0, checks=checks)

        checks.append({"name": "baseline_controls", "status": "PASS", "reason_code": "OK", "elapsed_sec": round(time.monotonic() - t0, 3), "details": {"baseline_groups": baseline_results}})

        case_results: list[dict[str, Any]] = []
        for idx, c in enumerate(cases):
            fp = target_paths[c["file"]]
            orig_bytes = fp.read_bytes()
            orig_sha = _sha256_bytes(orig_bytes)
            try:
                orig_txt = orig_bytes.decode("utf-8")
            except UnicodeDecodeError:
                raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_INVALID_SPEC", f"target file not UTF-8: {c['file']}") from None
            cnt = orig_txt.count(c["old"])
            if cnt == 0:
                raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_ANCHOR_NOT_FOUND", f"anchor not found for case {c['id']}")
            if cnt > 1:
                raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_ANCHOR_AMBIGUOUS", f"anchor ambiguous ({cnt}) for case {c['id']}")
            ablated_txt = orig_txt.replace(c["old"], c["new"], 1)
            if c["file"].endswith(".py"):
                try:
                    ast.parse(ablated_txt, filename=c["file"])
                except SyntaxError as exc:
                    raise PipelineError(EXIT_INVALID_ARGS, "ABLATE_SYNTAX_ERROR", f"case {c['id']} causes SyntaxError: {exc}") from None

            bt_case = Path(td) / f"bt_c{idx}"
            bt_case.mkdir()
            cmd = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "-ra", f"--basetemp={bt_case}", *c["test"], "--color=no"]
            ct0 = time.monotonic()
            try:
                fp.write_bytes(ablated_txt.encode("utf-8"))
                res = bounded_process.run_bounded(cmd, str(cand_dir), case_to, env=_build_ablate_env(bt_case, c["env"]), merge_stderr=True)
            finally:
                fp.write_bytes(orig_bytes)
                if _sha256_bytes(fp.read_bytes()) != orig_sha:
                    raise PipelineError(EXIT_INTERNAL, "ABLATE_RESTORE_FAILED", f"failed restoring {c['file']}")
            cel = round(time.monotonic() - ct0, 3)
            out_txt = res.stdout.decode("utf-8", errors="replace")
            status = _classify_ablate_case(rc=res.returncode, timed_out=res.timed_out, launch_error=res.launch_error, output_text=out_txt, targets=c["test"])
            case_results.append({
                "id": c["id"],
                "file": c["file"],
                "test": c["test"],
                "env": c["env"],
                "rc": res.returncode,
                "status": status,
                "elapsed_sec": cel,
                "output_tail": out_txt.splitlines()[-15:],
            })

    summary = {s: sum(1 for r in case_results if r["status"] == s) for s in ("KILLED", "SURVIVED", "TIMEOUT", "INVALID")}
    summary["total"] = len(case_results)
    if summary["TIMEOUT"]:
        overall_status, exit_code = "ABLATE_CASE_TIMEOUT", EXIT_INTERNAL
    elif summary["INVALID"]:
        overall_status, exit_code = "ABLATE_INVALID_KILL", EXIT_CHECK_FAIL
    elif summary["SURVIVED"]:
        overall_status, exit_code = "ABLATE_SURVIVED", EXIT_CHECK_FAIL
    else:
        overall_status, exit_code = "PASS", EXIT_PASS
    checks.append({
        "name": "ablation_cases",
        "status": "PASS" if exit_code == EXIT_PASS else ("ERROR" if exit_code == EXIT_INTERNAL else "FAIL"),
        "reason_code": "OK" if exit_code == EXIT_PASS else overall_status,
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "details": {"cases": case_results, "summary": summary},
    })
    return _build_envelope(subcommand="ablate", base_oid=resolved_base, candidate_sha=None, overall_status=overall_status, exit_code=exit_code, elapsed_sec=time.monotonic() - t0, checks=checks)


def _ablate_exec(ns: argparse.Namespace) -> dict[str, Any]:
    return run_declarative_ablations(
        repo=ns.repo,
        base_oid=ns.base,
        spec_path=ns.spec,
        patch_path=ns.patch,
        temp_dir=ns.temp_dir,
        case_timeout=ns.case_timeout,
        baseline_timeout=ns.baseline_timeout,
    )


def _dump_json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _run_postmain_tool(cmd: list[str], cwd: Path, env: dict[str, str], timeout: float, timeout_code: str) -> bounded_process.BoundedResult:
    res = bounded_process.run_bounded(cmd, str(cwd), timeout, env=env, merge_stderr=True)
    if res.launch_error is not None or res.timed_out:
        raise PipelineError(EXIT_INTERNAL, timeout_code, f"{timeout_code}")
    return res


def _build_clean_subtool_env(tmp_dir: Path) -> dict[str, str]:
    """Build scrubbed deterministic env for read-only postmain verification subprocesses."""
    return {k: v for k, v in _build_dso_baseline_env(tmp_dir).items() if k.upper() not in ABLATE_SCRUB_ENV_KEYS}


def _atomic_write_bytes(path: Path, data: bytes) -> dict[str, Any]:
    """Write bytes atomically via mkstemp + fsync + os.replace and return path/sha256/bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="tmp-pm-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return {"path": str(path), "sha256": _sha256_bytes(data), "bytes": len(data)}


def _parse_and_bind_postmain_prompts(prod_path: Path, promo_path: Path) -> dict[str, Any]:
    """Parse production + promotion prompts via batch_runner and enforce S1 branch/base cross-binding."""
    try:
        specs, shas = [], []
        for p in (prod_path, promo_path):
            if not p.name.endswith("-prompt.txt"):
                raise ValueError("PROMPT_NAME_INVALID")
            raw = p.read_bytes()
            shas.append(_sha256_bytes(raw))
            specs.append(batch_runner.load_spec(batch_runner.prompt_lines(raw), p.name[:-11]))
        prod_spec, promo_spec = specs
    except (OSError, UnicodeDecodeError, ValueError, batch_runner.Halt) as exc:
        raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_PROMPT_BINDING_MISMATCH", str(exc)) from None

    if (
        prod_spec.get("kind") != "production"
        or promo_spec.get("kind") != "promotion"
        or promo_spec["task_id"] != batch_runner.promotion_task_for_branch(prod_spec["branch"])
        or promo_spec["base_oid"] != prod_spec["base_oid"]
        or promo_spec["candidate_branch"] != prod_spec["branch"]
    ):
        raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_PROMPT_BINDING_MISMATCH", "production/promotion spec mismatch")
    return {
        "task_id": prod_spec["task_id"], "promote_task_id": promo_spec["task_id"],
        "base_oid": prod_spec["base_oid"].lower(), "branch": prod_spec["branch"],
        "promoted_sha": promo_spec["candidate_oid"].lower(),
        "prod_prompt_sha256": shas[0], "promote_prompt_sha256": shas[1],
    }


def _extract_reply_postmain_ci(reply_text: str, *, promoted_sha: str) -> dict[str, Any]:
    """Extract unique CI_RUN phase=postmain line bound to branch=main and promoted_sha."""
    matches = [m for ln in reply_text.splitlines() if (m := REPLY_POSTMAIN_CI_RE.match(ln.strip()))]
    if len(matches) != 1:
        raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_REPLY_CI_MISMATCH", f"expected 1 postmain CI_RUN line, got {len(matches)}")
    m = matches[0]
    branch, head_sha = m.group(3), m.group(4).lower()
    if branch != "main" or head_sha != promoted_sha:
        raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_REPLY_CI_MISMATCH", f"reply CI_RUN drift: {branch}/{head_sha}")
    return {"run_id": int(m.group(1)), "run_attempt": int(m.group(2)), "branch": branch, "head_sha": head_sha}


POSTMAIN_CHAT_HASH_DRIFT_CODES: frozenset[str] = frozenset({
    "REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT",
    "REPLY_TRANSCRIPTION_DRIFT",
    "REPLY_SHA_INVALID",
    "REPLY_LINE_MALFORMED",
})


def _extract_reply_check_fail_code(lines: list[str]) -> str | None:
    for ln in lines:
        if ln.startswith("REPLY_CHECK FAIL "):
            return ln[len("REPLY_CHECK FAIL "):].strip()
    return None


def _invoke_reply_check(
    repo_p: Path,
    promo_prompt: Path,
    reply_path: Path,
    *,
    promote_task_id: str,
    promoted_sha: str,
    env: dict[str, str],
    cwd: Path,
    timeout: float,
) -> tuple[int, list[str], bool]:
    cmd = [sys.executable, str(repo_p / "scripts/reply_check.py"), "--prompt", str(promo_prompt), "--reply", str(reply_path)]
    res = _run_postmain_tool(cmd, cwd, env, timeout, "POSTMAIN_REPLY_TIMEOUT")
    lines = [ln.strip() for ln in res.stdout.decode("utf-8", errors="replace").splitlines()]
    if res.returncode == 2:
        code = "POSTMAIN_REPLY_PENDING" if "REPLY_CHECK RESULT=CI_PENDING" in lines else "POSTMAIN_REPLY_FAILED"
        raise PipelineError(EXIT_CHECK_FAIL, code, code)
    want = f"REPLY_CHECK TASK={promote_task_id} KIND=promotion OUTCOME=MAIN={promoted_sha}"
    passed = (
        res.returncode == 0
        and want in lines
        and "REPLY_CHECK FIELDS=PASS" in lines
        and "REPLY_CHECK RESULT=PASS" in lines
    )
    return res.returncode, lines, passed


def _run_postmain_reply_check(
    repo_p: Path,
    promo_prompt: Path,
    promote_reply: Path,
    *,
    promote_task_id: str,
    promoted_sha: str,
    env: dict[str, str],
    cwd: Path,
    timeout: float,
    executor_reply_file: Path | None = None,
) -> dict[str, Any]:
    """Run reply_check.py fail-closed, with optional TD-185 C1 canonical executor-reply-file cross-check."""
    if executor_reply_file is None:
        rc, lines, passed = _invoke_reply_check(
            repo_p, promo_prompt, promote_reply,
            promote_task_id=promote_task_id, promoted_sha=promoted_sha,
            env=env, cwd=cwd, timeout=timeout,
        )
        if not passed:
            fail_code = _extract_reply_check_fail_code(lines)
            if fail_code == "REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT":
                raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_REPLY_SHA_SUFFIX_DRIFT", fail_code)
            raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_REPLY_FAILED", f"reply_check rc={rc}")
        return {"rc": 0, "lines": lines[-4:]}

    expected_name = f"{promote_task_id}-executor-reply.txt"
    if executor_reply_file.name != expected_name:
        raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_EXECUTOR_REPLY_FILE_NAME_MISMATCH", executor_reply_file.name)
    exec_rc, exec_lines, exec_passed = _invoke_reply_check(
        repo_p, promo_prompt, executor_reply_file,
        promote_task_id=promote_task_id, promoted_sha=promoted_sha,
        env=env, cwd=cwd, timeout=timeout,
    )
    if not exec_passed:
        raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_REPLY_FAILED", f"canonical reply_check rc={exec_rc}")
    exec_text = executor_reply_file.read_bytes().decode("utf-8", errors="replace")
    try:
        exec_pair = reply_check.extract_canonical_reply_body_sha256(exec_text)
    except reply_check.CheckError as exc:
        raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_REPLY_FAILED", str(exc)) from None
    if exec_pair is None:
        raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_REPLY_FAILED", "canonical executor reply file missing body hash")
    exec_actual, exec_claimed = exec_pair
    if exec_actual != exec_claimed:
        raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_REPLY_FAILED", "canonical executor reply file mismatched body hash")

    chat_rc, chat_lines, chat_passed = _invoke_reply_check(
        repo_p, promo_prompt, promote_reply,
        promote_task_id=promote_task_id, promoted_sha=promoted_sha,
        env=env, cwd=cwd, timeout=timeout,
    )
    if not chat_passed:
        fail_code = _extract_reply_check_fail_code(chat_lines)
        if fail_code not in POSTMAIN_CHAT_HASH_DRIFT_CODES:
            raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_REPLY_FAILED", f"chat reply_check rc={chat_rc} code={fail_code}")
    else:
        fail_code = None
    chat_text = promote_reply.read_bytes().decode("utf-8", errors="replace")
    try:
        chat_pair = reply_check.extract_canonical_reply_body_sha256(chat_text)
    except reply_check.CheckError as exc:
        raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_REPLY_CROSS_CHECK_MISMATCH", str(exc)) from None
    if chat_pair is None or chat_pair[0] != exec_actual:
        raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_REPLY_CROSS_CHECK_MISMATCH", "chat reply body differs from canonical file")
    return {
        "rc": 0,
        "lines": exec_lines[-4:],
        "reply_source": "dual_exact_match" if chat_passed else "executor_reply_file_canonical",
        "chat_drift": fail_code,
        "canonical_body_sha256": exec_actual,
    }


def _log_has_exact_checkout_sha(raw_bytes: bytes, promoted_sha: str) -> dict[str, bool]:
    """M1: Require all 3 full 40-hex checkout forms in raw log (Linux /usr/bin/git & Windows quoted git.exe)."""
    text = ANSI_RE.sub("", raw_bytes.decode("utf-8", errors="replace"))
    sha = re.escape(promoted_sha.lower())
    flags = re.MULTILINE | re.IGNORECASE
    has_ref = bool(re.search(rf"^{_LOG_TS_OPT}[ \t]*ref:[ \t]+{sha}[ \t]*\r?$", text, flags))
    has_rp = bool(re.search(rf"^{_LOG_TS_OPT}{_LOG_GIT_CMD}rev-parse[ \t]+--verify[ \t]+--quiet[ \t]+{sha}\^\{{object\}}[ \t]*\r?$", text, flags))
    has_co = bool(re.search(rf"^{_LOG_TS_OPT}{_LOG_GIT_CMD}checkout[ \t]+--progress[ \t]+--force[ \t]+{sha}[ \t]*\r?$", text, flags))
    has_hn = bool(re.search(rf"^{_LOG_TS_OPT}HEAD is now at {re.escape(promoted_sha[:7].lower())}\b", text, flags))
    return {"ref": has_ref, "rev_parse": has_rp, "checkout": has_co, "head_now": has_hn, "all_required": has_ref and has_rp and has_co}


def _verify_postmain_ci_bindings(
    *,
    run_json_bytes: bytes,
    jobs_json_bytes: bytes,
    verify_log_bytes: bytes,
    gateway_log_bytes: bytes,
    expected_nodes: tuple[str, str],
    promoted_sha: str,
    reply_ci: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Verify parse_ci_artifacts + strict M2 run/jobs fields + M1 exact 40-hex checkout SHA in both raw logs."""
    ci_in, ci_ex = parse_ci_artifacts(run_json_bytes, jobs_json_bytes, verify_log_bytes, gateway_log_bytes, expected_nodes=expected_nodes)
    run_obj = json.loads(run_json_bytes.decode("utf-8"))
    jobs_raw = json.loads(jobs_json_bytes.decode("utf-8"))
    jobs_list = jobs_raw.get("jobs") if isinstance(jobs_raw, dict) else jobs_raw

    for ok, code in (
        (str(run_obj.get("head_sha") or "").lower() == promoted_sha, "POSTMAIN_CI_SHA_MISMATCH"),
        (run_obj.get("head_branch") == "main", "POSTMAIN_CI_BRANCH_MISMATCH"),
        (run_obj.get("event") == "push", "POSTMAIN_CI_EVENT_MISMATCH"),
        (run_obj.get("name") == POSTMAIN_WORKFLOW_NAME and run_obj.get("path") == POSTMAIN_WORKFLOW_PATH, "POSTMAIN_CI_WORKFLOW_MISMATCH"),
        (run_obj.get("id") == reply_ci["run_id"] and run_obj.get("run_attempt") == reply_ci["run_attempt"], "POSTMAIN_CI_RUN_ID_MISMATCH"),
    ):
        if not ok:
            raise PipelineError(EXIT_CHECK_FAIL, code, code)

    job_ids: dict[str, int] = {}
    for jname in ("verify", "gateway-windows"):
        j = next(x for x in jobs_list if isinstance(x, dict) and x.get("name") == jname)
        jid = j.get("id")
        if (
            type(jid) is not int or jid <= 0
            or j.get("run_id") != reply_ci["run_id"] or j.get("run_attempt") != reply_ci["run_attempt"]
            or not isinstance(j.get("head_sha"), str) or j["head_sha"].lower() != promoted_sha
            or j.get("head_branch") != "main" or j.get("workflow_name") != POSTMAIN_WORKFLOW_NAME
        ):
            raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_CI_JOB_BINDING_MISMATCH", f"job {jname} mismatch")
        job_ids[jname] = jid

    v_sha = _log_has_exact_checkout_sha(verify_log_bytes, promoted_sha)
    g_sha = _log_has_exact_checkout_sha(gateway_log_bytes, promoted_sha)
    if not (v_sha["all_required"] and g_sha["all_required"]):
        raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_CI_LOG_SHA_MISSING", "raw log missing 40-hex checkout SHA")
    ci_ex["job_ids"], ci_ex["log_sha_bindings"] = job_ids, {"verify": v_sha, "gateway-windows": g_sha}
    return ci_in, ci_ex


def _run_postmain_audit_packet(
    repo_p: Path, prod_prompt: Path, promoted_sha: str, remote_refs: Path,
    ci_json_p: Path, ap_workdir: Path, ap_out_p: Path, *, env: dict[str, str], cwd: Path, timeout: float,
) -> dict[str, Any]:
    """Run scripts/audit_packet.py --checks --ci-branch main --expect-main candidate."""
    cmd = [
        sys.executable, str(repo_p / "scripts/audit_packet.py"),
        "--repo", str(repo_p), "--prompt", str(prod_prompt), "--candidate", promoted_sha,
        "--remote-refs", str(remote_refs), "--ci", str(ci_json_p), "--ci-branch", "main",
        "--expect-main", "candidate", "--checks", "--workdir", str(ap_workdir), "--out", str(ap_out_p),
    ]
    res = _run_postmain_tool(cmd, cwd, env, timeout, "POSTMAIN_AUDIT_PACKET_TIMEOUT")
    try:
        doc = json.loads(ap_out_p.read_bytes().decode("utf-8"))
        facts = doc["facts"]
        by_id = {f["id"]: f for f in facts}
        if (
            res.returncode == 0 and not doc["summary"]["conflicts"] and not doc["summary"]["missing"]
            and len(facts) == len(audit_packet.FACT_IDS) and all(f.get("status") == "MATCH" for f in facts)
            and by_id["R_MAIN"]["detail"] == {"at": "candidate", "expect": "candidate"}
            and by_id["I_RUN"]["detail"]["branch"] == "main"
        ):
            return {"packet": doc, "k_focused": by_id["K_FOCUSED"].get("detail")}
    except (OSError, UnicodeDecodeError, ValueError, TypeError, KeyError):
        pass
    raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_AUDIT_PACKET_FAILED", f"audit_packet rc={res.returncode}")


def _run_postmain_cap_count(repo_p: Path, promoted_sha: str, *, env: dict[str, str], cwd: Path, timeout: float) -> dict[str, Any]:
    """Run scripts/cap_count.py --from-git --ref <promoted_sha> --json and verify d6.match is True."""
    cmd = [sys.executable, str(repo_p / "scripts/cap_count.py"), "--repo", str(repo_p), "--ref", promoted_sha, "--from-git", "--json"]
    res = _run_postmain_tool(cmd, cwd, env, timeout, "POSTMAIN_CAP_COUNT_TIMEOUT")
    try:
        doc = json.loads(res.stdout.decode("utf-8"))
        d6 = doc["d6"]
        if res.returncode == 0 and d6["match"] is True and type(d6["count"]) is int and d6["count"] == d6["declared"] >= 0 and isinstance(doc["cap2"], dict):
            return doc
    except (UnicodeDecodeError, ValueError, TypeError, KeyError):
        pass
    raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_CAP_COUNT_MISMATCH", f"cap_count rc={res.returncode}")


def _cleanup_strict_prefix_dirs(
    temp_dir: Path, *, active_dir: Path, min_age_sec: float = DEFAULT_POSTMAIN_CLEANUP_MIN_AGE_SEC, now_epoch: float | None = None,
) -> dict[str, list[str]]:
    """S2: Clean only aged non-symlink/0x400 hhai-postmain-* dirs under explicit temp_dir via atomic rename."""
    if min_age_sec < 0:
        raise PipelineError(EXIT_INVALID_ARGS, "INVALID_CLEANUP_MIN_AGE", "min_age_sec < 0")
    if _has_reparse_or_symlink_ancestor(temp_dir):
        raise PipelineError(EXIT_INVALID_ARGS, "REPARSE_OR_SYMLINK_FORBIDDEN", f"unsafe cleanup root: {temp_dir}")
    now = time.time() if now_epoch is None else float(now_epoch)
    active_norm = _norm_key(active_dir)
    res_map: dict[str, list[str]] = {k: [] for k in ("removed", "skipped_prefix", "skipped_unsafe", "skipped_young", "skipped_busy")}
    for idx, entry in enumerate(sorted(os.scandir(temp_dir), key=lambda e: e.name)):
        ep = Path(entry.path)
        if _norm_key(ep) == active_norm:
            continue
        if not POSTMAIN_CLEANUP_PREFIX_RE.match(entry.name):
            res_map["skipped_prefix"].append(entry.name)
            continue
        try:
            st = os.lstat(ep)
            if (not stat.S_ISDIR(st.st_mode)) or (hasattr(st, "st_file_attributes") and bool(st.st_file_attributes & 0x400)):
                res_map["skipped_unsafe"].append(entry.name)
                continue
            if (now - float(st.st_mtime)) < min_age_sec:
                res_map["skipped_young"].append(entry.name)
                continue
            tomb = temp_dir / f".del-{os.getpid()}-{idx}-{entry.name}"
            os.rename(ep, tomb)
        except OSError:
            res_map["skipped_busy"].append(entry.name)
            continue
        shutil.rmtree(tomb)
        res_map["removed"].append(entry.name)
    return res_map


def _evaluate_postmain_verdict(
    prompt_binding: str, reply_state: str, repo_head_policy: str, ci_state: str, audit_state: str, cap_state: str,
) -> tuple[str, int]:
    """Deterministic sequential first-failure classifier for TD-133 864-state matrix (M3)."""
    for ok, code, rc in (
        (prompt_binding == "match", "POSTMAIN_PROMPT_BINDING_MISMATCH", EXIT_CHECK_FAIL),
        (reply_state != "timeout", "POSTMAIN_REPLY_TIMEOUT", EXIT_INTERNAL),
        (reply_state != "ci_pending", "POSTMAIN_REPLY_PENDING", EXIT_CHECK_FAIL),
        (reply_state == "pass", "POSTMAIN_REPLY_FAILED", EXIT_CHECK_FAIL),
        (repo_head_policy != "require_drifted_or_dirty", "POSTMAIN_REPO_HEAD_MISMATCH", EXIT_CHECK_FAIL),
        (ci_state == "valid", f"POSTMAIN_CI_{ci_state.upper()}", EXIT_CHECK_FAIL),
        (audit_state != "timeout", "POSTMAIN_AUDIT_PACKET_TIMEOUT", EXIT_INTERNAL),
        (audit_state == "all_match", "POSTMAIN_AUDIT_PACKET_FAILED", EXIT_CHECK_FAIL),
        (cap_state == "match", "POSTMAIN_CAP_COUNT_MISMATCH", EXIT_CHECK_FAIL),
    ):
        if not ok:
            return code, rc
    return "PASS", EXIT_PASS


def _parse_wf_run_and_log(
    run_bytes: bytes,
    log_bytes: bytes,
    *,
    promoted_sha: str,
    is_candidate: bool,
) -> dict[str, Any]:
    """Parse one Windows Full Tests run JSON + reconcile raw log (fail-closed WF_UNVERIFIABLE)."""
    try:
        run_obj = json.loads(run_bytes.decode("utf-8"))
        log_text = log_bytes.decode("utf-8", errors="strict")
    except (UnicodeDecodeError, ValueError) as exc:
        raise PipelineError(EXIT_CHECK_FAIL, "WF_UNVERIFIABLE", f"invalid wf input: {exc}") from None
    if not isinstance(run_obj, dict):
        raise PipelineError(EXIT_CHECK_FAIL, "WF_UNVERIFIABLE", "wf run json must be object")
    run_id = run_obj.get("id")
    branch = run_obj.get("head_branch")
    bad_branch = (not branch or branch == "main") if is_candidate else (branch != "main")
    if (
        type(run_id) is not int or run_id <= 0
        or run_obj.get("name") != WF_WORKFLOW_NAME
        or run_obj.get("path") != WF_WORKFLOW_PATH
        or run_obj.get("event") != "push"
        or str(run_obj.get("head_sha") or "").lower() != promoted_sha
        or bad_branch
        or type(run_obj.get("run_attempt")) is not int or run_obj.get("run_attempt") != 1
        or run_obj.get("status") != "completed"
    ):
        raise PipelineError(EXIT_CHECK_FAIL, "WF_UNVERIFIABLE", "wf run metadata mismatch or incomplete")

    lines = [_WF_TS_PREFIX_RE.sub("", raw.rstrip("\r")) for raw in log_text.split("\n")]
    rec_hits = [m for ln in lines if (m := _WF_RECONCILE_RE.match(ln))]
    hdr_hits = [(idx, m) for idx, ln in enumerate(lines) if (m := _WF_FAILED_HDR_RE.match(ln))]
    if len(rec_hits) != 1 or len(hdr_hits) != 1:
        raise PipelineError(EXIT_CHECK_FAIL, "WF_UNVERIFIABLE", "expected single reconcile & failed header line")
    rec_m = rec_hits[0]
    hdr_idx, hdr_m = hdr_hits[0]

    rec_status = rec_m.group(1)
    failures = int(rec_m.group(7))
    errors = int(rec_m.group(8))
    reasons_raw = rec_m.group(9)
    total = int(hdr_m.group(1))
    raw_count = int(hdr_m.group(2))
    truncated = hdr_m.group(3) == "true"
    shards_raw = hdr_m.group(4)

    if truncated:
        raise PipelineError(EXIT_CHECK_FAIL, "WF_UNVERIFIABLE", "failed_nodeids truncated")
    conclusion = run_obj.get("conclusion")
    if rec_status == "PASS" and not (conclusion == "success" and reasons_raw == "NONE" and failures == 0 and errors == 0):
        raise PipelineError(EXIT_CHECK_FAIL, "WF_UNVERIFIABLE", "reconcile PASS inconsistent with run")
    if rec_status == "FAIL" and not (conclusion == "failure" and reasons_raw != "NONE"):
        raise PipelineError(EXIT_CHECK_FAIL, "WF_UNVERIFIABLE", "reconcile FAIL inconsistent with run")

    failed_nodeids: list[str] = []
    for ln in lines[hdr_idx + 1 :]:
        if not ln.startswith("  FAILED "):
            break
        nid = ln[len("  FAILED "):]
        if not nid or nid != nid.strip():
            raise PipelineError(EXIT_CHECK_FAIL, "WF_UNVERIFIABLE", "malformed FAILED nodeid line")
        failed_nodeids.append(nid)
    if len(failed_nodeids) != total or len(set(failed_nodeids)) != total:
        raise PipelineError(EXIT_CHECK_FAIL, "WF_UNVERIFIABLE", "FAILED line count or duplicate mismatch")
    if raw_count != failures + errors or (raw_count > 0 and total == 0):
        raise PipelineError(EXIT_CHECK_FAIL, "WF_UNVERIFIABLE", "raw failure count mismatch")

    if shards_raw == "NONE":
        if total != 0:
            raise PipelineError(EXIT_CHECK_FAIL, "WF_UNVERIFIABLE", "shards=NONE with nonzero failures")
        failed_shards: list[int] = []
    else:
        try:
            failed_shards = [int(tok) for tok in shards_raw.split(",")]
        except ValueError:
            raise PipelineError(EXIT_CHECK_FAIL, "WF_UNVERIFIABLE", "invalid failed shards csv") from None
        if total == 0 or any(i <= 0 for i in failed_shards) or len(set(failed_shards)) != len(failed_shards):
            raise PipelineError(EXIT_CHECK_FAIL, "WF_UNVERIFIABLE", "inconsistent failed shards csv")

    reasons = [] if reasons_raw == "NONE" else reasons_raw.split(",")
    return {
        "run_id": run_id,
        "head_branch": branch,
        "conclusion": conclusion,
        "status": rec_status,
        "failures": failures,
        "errors": errors,
        "raw": raw_count,
        "total": total,
        "reasons": reasons,
        "failed_shards": sorted(failed_shards),
        "failed_nodeids": sorted(failed_nodeids),
    }


def _load_promoted_s1_registry(repo_p: Path, promoted_sha: str) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """NB5: Load s1-registry.json strictly from promoted_sha git object (never working tree)."""
    try:
        raw = _run_git_bounded(repo_p, ["show", f"{promoted_sha}:docs/governance/s1-registry.json"])
        doc = json.loads(raw.decode("utf-8"))
    except (PipelineError, UnicodeDecodeError, ValueError) as exc:
        raise PipelineError(EXIT_CHECK_FAIL, "WF_UNVERIFIABLE", f"cannot read promoted registry: {exc}") from None
    causes = doc.get("causes") if isinstance(doc, dict) else None
    if not isinstance(causes, list):
        raise PipelineError(EXIT_CHECK_FAIL, "WF_UNVERIFIABLE", "promoted registry causes invalid")
    open_map: dict[str, list[str]] = {}
    fixed_map: dict[str, list[str]] = {}
    for c in causes:
        if not isinstance(c, dict):
            continue
        cid = c.get("id")
        fnids = c.get("failedNodeids")
        if not isinstance(cid, str) or not isinstance(fnids, list):
            continue
        target = fixed_map if c.get("status") == "fixed" else open_map
        for nid in fnids:
            if isinstance(nid, str):
                target.setdefault(nid, []).append(cid)
    return open_map, fixed_map


def _evaluate_windows_full(
    repo_p: Path,
    *,
    promoted_sha: str,
    task_id: str,
    main_run_bytes: bytes,
    main_log_bytes: bytes,
    cand_run_bytes: bytes | None = None,
    cand_log_bytes: bytes | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Evaluate Windows Full Tests against promoted s1-registry.json (d8-s1-registry.md §7 a-f + B2/NB5)."""
    main_info = _parse_wf_run_and_log(main_run_bytes, main_log_bytes, promoted_sha=promoted_sha, is_candidate=False)
    runs = [main_info]
    cand_info: dict[str, Any] | None = None
    if cand_run_bytes is not None and cand_log_bytes is not None:
        cand_info = _parse_wf_run_and_log(cand_run_bytes, cand_log_bytes, promoted_sha=promoted_sha, is_candidate=True)
        runs.append(cand_info)
    open_map, fixed_map = _load_promoted_s1_registry(repo_p, promoted_sha)

    same_failures: bool | None = (main_info["failed_nodeids"] == cand_info["failed_nodeids"]) if cand_info is not None else None
    union_failed = sorted(set().union(*(r["failed_nodeids"] for r in runs)))
    failed_runs = [r for r in runs if r["status"] == "FAIL"]
    infra_reasons: list[str] = []
    for r in failed_runs:
        allowed = {f"SHARD_{i}_{sfx}" for i in r["failed_shards"] for sfx in _WF_TEST_FAILURE_SUFFIXES}
        extra = [x for x in r["reasons"] if x not in allowed]
        if extra:
            infra_reasons.extend(extra)
        if not r["failed_nodeids"]:
            infra_reasons.append("EMPTY_FAILED_NODEIDS")
    infra_reasons = sorted(set(infra_reasons))

    uncovered = [n for n in union_failed if n not in open_map]
    fixed_regs = [n for n in uncovered if n in fixed_map]
    new_failures = [n for n in uncovered if n not in fixed_map]

    if not failed_runs:
        verdict = "WF_PASS"
        reset_req = False
    elif infra_reasons:
        verdict = "WF_INFRA_FAILURE"
        reset_req = True
    elif not uncovered:
        verdict = "WF_KNOWN_OPEN_NO_RESET"
        reset_req = False
    elif fixed_regs:
        verdict = "WF_FIXED_REGRESSION"
        reset_req = True
    else:
        verdict = "WF_NEW_FAILURE"
        reset_req = True

    draft: dict[str, Any] | None = None
    if reset_req:
        commit_date = _run_git_bounded(repo_p, ["show", "-s", "--format=%cs", promoted_sha]).decode("utf-8").strip()
        run_ids = [r["run_id"] for r in runs]
        draft = {
            "schema": 2,
            "kind": "S1_REGISTRY_DRAFT",
            "candidateOnly": True,
            "id": None,
            "title": None,
            "status": None,
            "tasks": [task_id],
            "watch": [f"windows-full:{verdict}"],
            "class": "UNCLASSIFIED",
            "confirmed": False,
            "by": "aud_pipeline",
            "verified": {"by": "aud_pipeline", "date": commit_date, "basis": f"windows-full {verdict} runs={run_ids}"},
            "evidence": f"promoted_sha={promoted_sha} runs={run_ids} verdict={verdict} infra={infra_reasons}",
            "failedNodeids": union_failed,
            "newFailures": new_failures,
            "fixedRegressions": fixed_regs,
            "infraReasons": infra_reasons,
        }

    detail: dict[str, Any] = {
        "verdict": verdict,
        "d6_reset_required": reset_req,
        "union_failed_nodeids": union_failed,
        "new_failures": new_failures,
        "fixed_regressions": fixed_regs,
        "infra_reasons": infra_reasons,
        "candidate_main_same_failures": same_failures,
        "runs": runs,
    }
    return detail, draft


def _postmain_verify_exec(ns: argparse.Namespace) -> dict[str, Any]:
    """TD-031: Single-command offline POST-MAIN verifier (8-step cross-bound, read-only toward --repo)."""
    t0 = time.monotonic()
    repo_p = Path(ns.repo).resolve()
    audit_to = _check_positive_timeout(ns.audit_packet_timeout, "--audit-packet-timeout")
    tool_to = _check_positive_timeout(ns.tool_timeout, "--tool-timeout")
    if ns.cleanup_min_age_sec < 0:
        raise PipelineError(EXIT_INVALID_ARGS, "INVALID_CLEANUP_MIN_AGE", "min_age_sec < 0")
    if ns.cleanup_stale_temp and not ns.temp_dir:
        raise PipelineError(EXIT_INVALID_ARGS, "CLEANUP_REQUIRES_EXPLICIT_TEMP_DIR", "--temp-dir required")

    in_paths = {lbl: _require_safe_source_file(getattr(ns, lbl), f"--{lbl}") for lbl in ("prod_prompt", "promote_prompt", "promote_reply", "remote_refs", "run_json", "jobs_json", "verify_log", "gateway_log")}
    if getattr(ns, "executor_reply_file", None):
        in_paths["executor_reply_file"] = _require_safe_source_file(ns.executor_reply_file, "--executor-reply-file")
    wf_opt_labels = ("wf_run_json", "wf_reconcile_log", "wf_candidate_run_json", "wf_candidate_reconcile_log")
    wf_enabled = bool(getattr(ns, "require_windows_full", False)) or any(getattr(ns, lbl, None) for lbl in wf_opt_labels)
    for lbl in wf_opt_labels:
        val = getattr(ns, lbl, None)
        if val:
            in_paths[lbl] = _require_safe_source_file(val, f"--{lbl.replace('_', '-')}")
    in_norms = {_norm_key(p) for p in in_paths.values()}

    if getattr(ns, "json_out", None):
        jp = Path(ns.json_out)
        try:
            if _has_reparse_or_symlink_ancestor(jp) or jp.is_dir():
                raise PipelineError(EXIT_INVALID_ARGS, "INVALID_EXTERNAL_DIR", f"unsafe --json-out: {jp}")
            if _norm_key(validate_external_dir(jp.parent, [repo_p], "--json-out") / jp.name) in in_norms:
                raise PipelineError(EXIT_INVALID_ARGS, "OUT_CONFLICTS_WITH_INPUT", "collides with input")
        except PipelineError:
            ns.json_out = None
            raise

    out_dir_p = validate_external_dir(ns.out_dir, [repo_p], "--out-dir") if ns.out_dir else None
    out_zip_p = (validate_external_dir(Path(ns.out_zip).parent, [repo_p], "--out-zip") / Path(ns.out_zip).name) if ns.out_zip else None
    out_names = ("ci_postmain.json", "ci_extract.json", "audit_packet_postmain.json", "cap_count_postmain.json", "postmain_summary.json", "wf_s1_draft.json")
    if out_dir_p and any(_norm_key(out_dir_p / fn) in in_norms for fn in out_names):
        raise PipelineError(EXIT_INVALID_ARGS, "OUT_CONFLICTS_WITH_INPUT", "out-dir collides with input")
    if out_zip_p and (_has_reparse_or_symlink_ancestor(Path(ns.out_zip)) or _norm_key(out_zip_p) in in_norms):
        raise PipelineError(EXIT_INVALID_ARGS, "OUT_CONFLICTS_WITH_INPUT", "out-zip collides or traverses link")

    td_path, _ = ensure_safe_temp_dir(ns.temp_dir, [repo_p], max_rel_len=EMX_PATCH_MAX_REL_LEN)
    checks: list[dict[str, Any]] = []
    base_oid: str | None = None
    promoted_sha: str | None = None

    def _run_step(name: str, fn: Any) -> Any:
        st = time.monotonic()
        try:
            det = fn()
        except PipelineError as exc:
            checks.append({"name": name, "status": "ERROR" if exc.exit_code == EXIT_INTERNAL else "FAIL", "reason_code": exc.reason_code, "elapsed_sec": round(time.monotonic() - st, 3), "details": {"detail": exc.detail}})
            raise
        rc_ok = "OK_CANONICAL_REPLY_FILE_VERIFIED" if det.get("reply_source") == "executor_reply_file_canonical" else "OK"
        checks.append({"name": name, "status": "PASS", "reason_code": rc_ok, "elapsed_sec": round(time.monotonic() - st, 3), "details": det})
        return det

    try:
        bind = _run_step("prompt_binding", lambda: _parse_and_bind_postmain_prompts(in_paths["prod_prompt"], in_paths["promote_prompt"]))
        base_oid, promoted_sha = bind["base_oid"], bind["promoted_sha"]
        with tempfile.TemporaryDirectory(prefix="hhai-postmain-", dir=str(td_path)) as run_td:
            run_td_p = Path(run_td)
            sub_env = _build_clean_subtool_env(run_td_p)

            def _step2() -> dict[str, Any]:
                rd = _run_postmain_reply_check(repo_p, in_paths["promote_prompt"], in_paths["promote_reply"], promote_task_id=bind["promote_task_id"], promoted_sha=promoted_sha, env=sub_env, cwd=run_td_p, timeout=tool_to, executor_reply_file=in_paths.get("executor_reply_file"))
                rd["reply_ci"] = _extract_reply_postmain_ci(in_paths["promote_reply"].read_bytes().decode("utf-8", errors="replace"), promoted_sha=promoted_sha)
                return rd

            reply_det = _run_step("reply_check", _step2)

            def _step3() -> dict[str, Any]:
                if _run_git_bounded(repo_p, ["rev-parse", "--is-shallow-repository"]).decode("utf-8").strip() != "false":
                    raise PipelineError(EXIT_CHECK_FAIL, "SHALLOW_REPO", "shallow repository")
                try:
                    for oid in (base_oid, promoted_sha):
                        _run_git_bounded(repo_p, ["cat-file", "-t", f"{oid}^{{commit}}"])
                except PipelineError as exc:
                    if exc.exit_code == EXIT_INTERNAL:
                        raise
                    raise PipelineError(EXIT_CHECK_FAIL, "CANDIDATE_NOT_IN_REPO", "commit missing") from None
                head = _run_git_bounded(repo_p, ["rev-parse", "HEAD"]).decode("utf-8").strip().lower()
                dirty = bool(parse_git_status_z_paths(_run_git_bounded(repo_p, ["status", "--porcelain=v1", "--untracked-files=all", "-z"])))
                if ns.require_repo_head and (head != promoted_sha or dirty):
                    raise PipelineError(EXIT_CHECK_FAIL, "POSTMAIN_REPO_DIRTY" if head == promoted_sha else "POSTMAIN_REPO_HEAD_MISMATCH", head)
                return {"local_head": head, "dirty": dirty}

            _run_step("repo_alignment", _step3)

            raw_blobs = {lbl: p.read_bytes() for lbl, p in in_paths.items()}

            def _step4() -> dict[str, Any]:
                nvmrc = _run_git_bounded(repo_p, ["show", f"{promoted_sha}:.nvmrc"]).decode("utf-8").strip()
                lts = _run_git_bounded(repo_p, ["show", f"{promoted_sha}:.node-lts-version"]).decode("utf-8").strip()
                ci_in, ci_ex = _verify_postmain_ci_bindings(
                    run_json_bytes=raw_blobs["run_json"], jobs_json_bytes=raw_blobs["jobs_json"],
                    verify_log_bytes=raw_blobs["verify_log"], gateway_log_bytes=raw_blobs["gateway_log"],
                    expected_nodes=(nvmrc, lts), promoted_sha=promoted_sha, reply_ci=reply_det["reply_ci"],
                )
                return {"ci_input": ci_in, "ci_extract": ci_ex}

            ci_det = _run_step("ci_bindings", _step4)
            ci_json_p = run_td_p / "ci_postmain.json"
            _atomic_write_bytes(ci_json_p, _dump_json_bytes(ci_det["ci_input"]))

            ap_det = _run_step("audit_packet", lambda: _run_postmain_audit_packet(
                repo_p, in_paths["prod_prompt"], promoted_sha, in_paths["remote_refs"], ci_json_p,
                run_td_p / "ap_wd", run_td_p / "ap_out.json", env=sub_env, cwd=run_td_p, timeout=audit_to,
            ))
            cap_doc = _run_step("cap_count", lambda: _run_postmain_cap_count(repo_p, promoted_sha, env=sub_env, cwd=run_td_p, timeout=tool_to))

            wf_det: dict[str, Any] | None = None
            if wf_enabled:
                def _step_wf() -> dict[str, Any]:
                    has_main = ("wf_run_json" in raw_blobs) and ("wf_reconcile_log" in raw_blobs)
                    has_cand_run = "wf_candidate_run_json" in raw_blobs
                    has_cand_log = "wf_candidate_reconcile_log" in raw_blobs
                    if not has_main or (has_cand_run != has_cand_log):
                        raise PipelineError(EXIT_CHECK_FAIL, "WF_UNVERIFIABLE", "incomplete --wf-* arguments")
                    det, draft = _evaluate_windows_full(
                        repo_p,
                        promoted_sha=promoted_sha,
                        task_id=bind["task_id"],
                        main_run_bytes=raw_blobs["wf_run_json"],
                        main_log_bytes=raw_blobs["wf_reconcile_log"],
                        cand_run_bytes=raw_blobs.get("wf_candidate_run_json"),
                        cand_log_bytes=raw_blobs.get("wf_candidate_reconcile_log"),
                    )
                    if draft is not None:
                        det["draft"] = draft
                        if out_dir_p:
                            draft_b = _dump_json_bytes(draft)
                            det["draft_path"] = str(out_dir_p / "wf_s1_draft.json")
                            det["draft_bytes"] = _atomic_write_bytes(out_dir_p / "wf_s1_draft.json", draft_b)
                            det["draft_sha256"] = _sha256_bytes(draft_b)
                    return det

                wf_st = time.monotonic()
                try:
                    wf_det = _step_wf()
                except PipelineError as exc:
                    checks.append({"name": "windows_full", "status": "FAIL", "reason_code": exc.reason_code, "elapsed_sec": round(time.monotonic() - wf_st, 3), "details": {"detail": exc.detail}})
                    raise
                verdict = wf_det["verdict"]
                if verdict in ("WF_PASS", "WF_KNOWN_OPEN_NO_RESET"):
                    checks.append({"name": "windows_full", "status": "PASS", "reason_code": verdict, "elapsed_sec": round(time.monotonic() - wf_st, 3), "details": wf_det})
                else:
                    checks.append({"name": "windows_full", "status": "FAIL", "reason_code": verdict, "elapsed_sec": round(time.monotonic() - wf_st, 3), "details": wf_det})
                    rep = _build_envelope(subcommand="postmain-verify", base_oid=base_oid, candidate_sha=promoted_sha, overall_status=verdict, exit_code=EXIT_CHECK_FAIL, elapsed_sec=time.monotonic() - t0, checks=checks)
                    rep["authority"] = "MECHANICAL_POSTMAIN_CHECK_NOT_SOLE_VERDICT"
                    return rep

            cleanup_res = _cleanup_strict_prefix_dirs(td_path, active_dir=run_td_p, min_age_sec=ns.cleanup_min_age_sec) if ns.cleanup_stale_temp else None
            next_warm_cmd = _build_postmain_next_warm_cmd(repo_p)
            summary_doc = {
                "schema_version": SCHEMA_VERSION, "authority": "MECHANICAL_POSTMAIN_CHECK_NOT_SOLE_VERDICT",
                "task_id": bind["task_id"], "promote_task_id": bind["promote_task_id"], "base_oid": base_oid, "promoted_sha": promoted_sha,
                "inputs": {lbl: {"filename": p.name, "sha256": _sha256_bytes(raw_blobs[lbl]), "bytes": len(raw_blobs[lbl])} for lbl, p in in_paths.items()},
                "ci_extract": ci_det["ci_extract"], "cap_count": cap_doc, "audit_packet_k_focused": ap_det["k_focused"], "cleanup": cleanup_res,
                "next_warm_cmd": next_warm_cmd,
            }
            if wf_det is not None:
                summary_doc["windows_full"] = wf_det
            if "reply_source" in reply_det:
                summary_doc["reply_verification"] = {k: reply_det[k] for k in ("reply_source", "chat_drift", "canonical_body_sha256")}
            art_bytes = {
                "ci_postmain.json": _dump_json_bytes(ci_det["ci_input"]), "ci_extract.json": _dump_json_bytes(ci_det["ci_extract"]),
                "audit_packet_postmain.json": _dump_json_bytes(ap_det["packet"]), "cap_count_postmain.json": _dump_json_bytes(cap_doc),
                "postmain_summary.json": _dump_json_bytes(summary_doc),
            }
            written = {fn: _atomic_write_bytes(out_dir_p / fn, blob) for fn, blob in art_bytes.items()} if out_dir_p else {}
            zip_info = None
            if out_zip_p:
                pack_src = run_td_p / "pack_src"
                for fn, blob in art_bytes.items():
                    _atomic_write_bytes(pack_src / fn, blob)
                man_b = _dump_json_bytes({"schema_version": SCHEMA_VERSION, "task_id": bind["promote_task_id"], "base_oid": base_oid, "promoted_sha": promoted_sha, "authority": "MECHANICAL_POSTMAIN_CHECK_NOT_SOLE_VERDICT", "files": {fn: {"sha256": _sha256_bytes(b), "bytes": len(b)} for fn, b in art_bytes.items()}})
                _atomic_write_bytes(pack_src / "EVIDENCE_MANIFEST.json", man_b)
                sums = sorted(f"{_sha256_bytes(b)}  {fn}" for fn, b in {**art_bytes, "EVIDENCE_MANIFEST.json": man_b}.items())
                _atomic_write_bytes(pack_src / "SHA256SUMS.txt", ("\n".join(sums) + "\n").encode("utf-8"))
                zip_info = build_reproducible_pack(pack_src, out_zip_p, zip_entry_time=ns.zip_entry_time)
            checks.append({"name": "closeout_stage", "status": "PASS", "reason_code": "OK", "elapsed_sec": 0.0, "details": {"written": written, "zip": zip_info, "cleanup": cleanup_res, "next_warm_cmd": next_warm_cmd}})
    except PipelineError as exc:
        rep = _build_envelope(subcommand="postmain-verify", base_oid=base_oid, candidate_sha=promoted_sha, overall_status=exc.reason_code, exit_code=exc.exit_code, elapsed_sec=time.monotonic() - t0, checks=checks)
    else:
        rep = _build_envelope(subcommand="postmain-verify", base_oid=base_oid, candidate_sha=promoted_sha, overall_status="PASS", exit_code=EXIT_PASS, elapsed_sec=time.monotonic() - t0, checks=checks)
        rep["next_warm_cmd"] = next_warm_cmd
    rep["authority"] = "MECHANICAL_POSTMAIN_CHECK_NOT_SOLE_VERDICT"
    return rep


def _build_postmain_next_warm_cmd(repo_p: Path) -> list[str]:
    """Build advisory next draft_precheck --warm-base-cache command after verified postmain."""
    return [
        "python",
        "scripts/draft_precheck.py",
        "--warm-base-cache",
        "--source",
        str(repo_p),
        "--base-cache-dir",
        "<BASE_CACHE_DIR>",
        "--workdir",
        "<WARM_WORKDIR>",
        "--gate4-mode",
        "grouped",
    ]


def _default_d5_clone(repo_p: Path, dst_dir: Path, cwd: str) -> None:
    _clone_isolated(repo_p, dst_dir, cwd, "GIT_CLONE_FAILED", "d5-check isolated clone failed", extra_args=("--no-checkout",))


def _verify_d5_manifest_and_provenance(
    em: dict[str, Any],
    pack_dir: Path,
    file_shas: dict[str, str],
    *,
    task_id: str,
) -> None:
    """Validate EVIDENCE_MANIFEST.json schema_version, files bytes, and d5_provenance binding."""
    files_obj = em.get("files")
    expected_rels = set(file_shas) - {"EVIDENCE_MANIFEST.json"}
    if em.get("schema_version") != SCHEMA_VERSION or not isinstance(files_obj, dict):
        raise PipelineError(EXIT_CHECK_FAIL, "MANIFEST_INVALID", "manifest header/files invalid")
    if set(files_obj) != expected_rels or any(
        not isinstance(meta, dict) or meta.get("bytes") != (pack_dir / rel).stat().st_size
        for rel, meta in files_obj.items()
    ):
        raise PipelineError(EXIT_CHECK_FAIL, "MANIFEST_FILE_MISMATCH", "manifest files/bytes mismatch")

    prov = em.get("d5_provenance")
    want_inputs = {**{k: file_shas[fn] for k, fn in D5_PROVENANCE_INPUT_FILES}, "prompt": file_shas[f"{task_id}-prompt.txt"]}
    ok_prov = (
        isinstance(prov, dict)
        and isinstance(prov.get("command"), list)
        and bool(prov.get("tool"))
        and bool(prov.get("tool_version"))
        and HEX64_RE.match(str(prov.get("tool_sha256"))) is not None
        and str(prov.get("output_sha256")).lower() == _canonical_sha256(files_obj)
        and prov.get("result") == "PASS"
        and prov.get("input_shas") == want_inputs
    )
    if not ok_prov:
        raise PipelineError(EXIT_CHECK_FAIL, "MANIFEST_INVALID", "d5_provenance verification failed")


def verify_d5_pack(
    *,
    repo: str | Path,
    pack_path: str | Path,
    temp_dir: str | Path | None = None,
    clone_fn: Any = None,
) -> dict[str, Any]:
    """Read-only verification of DSO-PACK hashes, EVIDENCE_MANIFEST, shared-clone patch parity & D5 eligibility."""
    t0 = time.monotonic()
    repo_p = Path(repo).resolve()
    pack_p = _require_safe_source_file(pack_path, "--pack")
    td_path, _ = ensure_safe_temp_dir(temp_dir, [repo_p], max_rel_len=EMX_PATCH_MAX_REL_LEN)
    checks: list[dict[str, Any]] = []
    do_clone = clone_fn or _default_d5_clone

    with tempfile.TemporaryDirectory(prefix="hhai-d5chk-", dir=str(td_path)) as td:
        pack_dir = Path(td) / "pack"
        tmp_clone = Path(td) / "clone"
        try:
            extracted = dso_verify.safe_extract_zip(pack_p, pack_dir)
        except dso_verify.DsoVerifyError as exc:
            raise PipelineError(EXIT_CHECK_FAIL, exc.reason_code, exc.message) from None
        if any(rel.lower().endswith(".pyo") for rel in extracted):
            raise PipelineError(EXIT_CHECK_FAIL, "BYTECODE_IN_PACK", "forbidden .pyo bytecode entry")
        checks.append({"name": "safe_archive", "status": "PASS", "reason_code": "OK", "elapsed_sec": 0.0, "details": {"file_count": len(extracted)}})

        ok_pi, pi_reason, pi_det, file_shas = dso_verify._check_pack_integrity(pack_dir, extracted)
        if not ok_pi:
            raise PipelineError(EXIT_CHECK_FAIL, D5_INTEGRITY_REASON_MAP.get(pi_reason, pi_reason), pi_reason)
        if "EVIDENCE_MANIFEST.json" not in file_shas:
            raise PipelineError(EXIT_CHECK_FAIL, "MANIFEST_MISSING", "EVIDENCE_MANIFEST.json missing")
        task_id, base_oid = pi_det["task_id"], str(pi_det["base_oid"]).lower()
        checks.append({"name": "sha256sums", "status": "PASS", "reason_code": "OK", "elapsed_sec": 0.0, "details": {"verified_files": len(file_shas)}})

        defn_doc = _load_json_object(pack_dir / "definition.json", "definition.json")
        authors_doc = _load_json_object(pack_dir / "authors.json", "authors.json")
        em_doc = _load_json_object(pack_dir / "EVIDENCE_MANIFEST.json", "EVIDENCE_MANIFEST.json")
        declared = {e["path"]: e["sha256"] for e in _normalize_stage_authors(authors_doc, task_id=task_id, base_oid=base_oid)}
        _verify_d5_manifest_and_provenance(em_doc, pack_dir, file_shas, task_id=task_id)
        checks.append({"name": "manifest_provenance", "status": "PASS", "reason_code": "OK", "elapsed_sec": 0.0, "details": {"output_sha256": em_doc["d5_provenance"]["output_sha256"]}})

        do_clone(repo_p, tmp_clone, td)
        try:
            _run_git_bounded(tmp_clone, ["checkout", "-q", base_oid])
            patch_p = pack_dir / "author.patch"
            if patch_p.read_bytes().strip():
                _run_git_bounded(tmp_clone, ["apply", "--check", str(patch_p)])
                _run_git_bounded(tmp_clone, ["apply", "--index", str(patch_p)])
            tree_oid = _run_git_bounded(tmp_clone, ["write-tree"]).decode("utf-8").strip()
            diff_raw = _run_git_bounded(tmp_clone, ["diff", "--name-only", "-z", base_oid]).split(b"\x00")
            unt_raw = _run_git_bounded(tmp_clone, ["ls-files", "--others", "--exclude-standard", "-z"]).split(b"\x00")
        except PipelineError as exc:
            if exc.exit_code == EXIT_INTERNAL:
                raise
            raise PipelineError(EXIT_CHECK_FAIL, "PATCH_OR_AUTHORS_MISMATCH", exc.detail) from None

        actual_changed = sorted({_normalize_repo_relpath(b.decode("utf-8")) for b in (*diff_raw, *unt_raw) if b})
        if actual_changed != sorted(declared) or any(
            not (pack_dir / "authors" / rel).is_file()
            or not (tmp_clone / rel).is_file()
            or (pack_dir / "authors" / rel).read_bytes() != (tmp_clone / rel).read_bytes()
            or _sha256_bytes((tmp_clone / rel).read_bytes()) != want_sha
            for rel, want_sha in declared.items()
        ):
            raise PipelineError(EXIT_CHECK_FAIL, "PATCH_OR_AUTHORS_MISMATCH", "author parity mismatch")
        checks.append({"name": "patch_authors_parity", "status": "PASS", "reason_code": "OK", "elapsed_sec": 0.0, "details": {"tree_oid": tree_oid, "author_count": len(declared)}})

        expected_elig = evaluate_d5_eligibility(
            actual_changed,
            defn_doc,
            linux_evidence=str(em_doc.get("linux_evidence")),
            spec_review_gate=em_doc.get("spec_review_gate"),
            verifier_tools=VERIFIER_TOOLS | compute_verifier_tools(repo_p),
        )
        if em_doc.get("d5_eligibility") != expected_elig:
            raise PipelineError(EXIT_CHECK_FAIL, "ELIGIBILITY_MISMATCH", "d5_eligibility disagrees with pack contents")
        checks.append({"name": "d5_eligibility", "status": "PASS", "reason_code": "OK", "elapsed_sec": 0.0, "details": expected_elig})

    rep = _build_envelope(
        subcommand="d5-check", base_oid=base_oid, candidate_sha=tree_oid,
        overall_status="PASS", exit_code=EXIT_PASS, elapsed_sec=time.monotonic() - t0, checks=checks,
    )
    rep["task_id"] = task_id
    return rep


def _d5_check_exec(ns: argparse.Namespace) -> dict[str, Any]:
    return verify_d5_pack(repo=ns.repo, pack_path=ns.pack, temp_dir=ns.temp_dir)


_POSTMAIN_ARG_SPECS: tuple[tuple[tuple[str, ...], dict[str, Any]], ...] = (
    (("--repo",), {"default": "."}),
    (("--prod-prompt",), {"required": True}), (("--promote-prompt",), {"required": True}),
    (("--promote-reply",), {"required": True}), (("--remote-refs",), {"required": True}),
    (("--run-json",), {"required": True}), (("--jobs-json",), {"required": True}),
    (("--verify-log",), {"required": True}), (("--gateway-log",), {"required": True}),
    (("--executor-reply-file",), {}),
    (("--wf-run-json",), {}), (("--wf-reconcile-log",), {}),
    (("--wf-candidate-run-json",), {}), (("--wf-candidate-reconcile-log",), {}),
    (("--require-windows-full",), {"action": "store_true"}),
    (("--temp-dir",), {}), (("--out-dir",), {}), (("--out-zip",), {}),
    (("--zip-entry-time",), {"choices": ["fixed", "taiwan"], "default": "fixed"}),
    (("--require-repo-head",), {"action": "store_true"}),
    (("--cleanup-stale-temp",), {"action": "store_true"}),
    (("--cleanup-min-age-sec",), {"type": float, "default": DEFAULT_POSTMAIN_CLEANUP_MIN_AGE_SEC}),
    (("--audit-packet-timeout",), {"type": float, "default": DEFAULT_POSTMAIN_AUDIT_TIMEOUT}),
    (("--tool-timeout",), {"type": float, "default": DEFAULT_POSTMAIN_TOOL_TIMEOUT}),
    (("--json-out",), {}),
)


_GATE1_ARG_SPECS: tuple[tuple[tuple[str, ...], dict[str, Any]], ...] = (
    (("--mode",), {"choices": ["full", "linux-fast-screen"], "required": True}),
    (("--repo",), {"default": "."}), (("--base",), {"default": "HEAD"}),
    (("--task-id",), {"required": True}), (("--out-zip",), {}), (("--out-dir",), {}),
    (("--stage-dir",), {}), (("--pb-out",), {}), (("--patch",), {}), (("--plan",), {}),
    (("--definition",), {}), (("--prompt",), {}), (("--e24-discover",), {}),
    (("--evidence-file",), {"dest": "evidence_files", "action": "append", "default": []}),
    (("--temp-dir",), {}), (("--spec-review-ref",), {}), (("--spec-file-sha256",), {}),
    (("--closed-loop-exempt",), {}), (("--test-files",), {"nargs": "*"}),
    (("--fast-tests",), {"nargs": "*"}), (("--tests",), {"nargs": "*"}),
    (("--docker-image",), {}), (("--deps-volume",), {}),
    (("--prepare-deps-volume",), {"action": "store_true"}),
    (("--max-mutants",), {"type": int, "default": 400}),
    (("--qualname",), {"dest": "qualnames", "action": "append", "default": []}),
    (("--test-map",), {}), (("--baseline-max-sec",), {"type": float, "default": DEFAULT_BASELINE_MAX_SEC}),
    (("--baseline-probe-timeout",), {"type": float, "default": DEFAULT_BASELINE_PROBE_TIMEOUT}),
    (("--mutate-test-cmd",), {}), (("--accept",), {}), (("--ablate-spec",), {}),
    (("--zip-entry-time",), {"choices": ["fixed", "taiwan"], "default": "fixed"}),
    (("--dso-verify-timeout",), {"type": float, "default": DEFAULT_DSO_VERIFY_TIMEOUT}),
    (("--require-delivery-ready",), {"action": "store_true"}),
    (("--allow-linux-skips-reason",), {}), (("--forbid-linux-skips",), {"action": "store_true"}),
    (("--ast-guard-timeout",), {"type": float, "default": DEFAULT_AST_GUARD_TIMEOUT}),
    (("--mutate-timeout-mode",), {"default": None}),
    (("--mutate-timeout-factor",), {"type": float, "default": None}),
    (("--mutate-timeout-constant",), {"type": float, "default": None}),
    (("--mutate-per-mutant-timeout",), {"type": float, "default": None}),
    (("--mutate-total-timeout",), {"type": float, "default": DEFAULT_MUTATE_TOTAL_TIMEOUT}),
    (("--mutate-workers",), {"default": DEFAULT_MUTATE_WORKERS}),
    (("--mutant-memory-limit-mb",), {"type": int, "default": DEFAULT_MUTANT_MEMORY_LIMIT_MB}),
    (("--affected-timeout",), {"type": float, "default": None}),
    (("--affected-receipt",), {}),
    (("--json-out",), {}),
)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Unified Auditor Pipeline CLI (TD-144b)")
    sub = ap.add_subparsers(dest="subcommand", required=True)

    p_pl = sub.add_parser("preflight-lint", help="Run cheapest-first lint, MAX_PATH, AST guard & optional --fast")
    p_pl.add_argument("--repo", default=".")
    p_pl.add_argument("--base", default="HEAD")
    p_pl.add_argument("--patch")
    p_pl.add_argument("--plan")
    p_pl.add_argument("--definition")
    p_pl.add_argument("--prompt")
    p_pl.add_argument("--files", nargs="*")
    p_pl.add_argument("--tab-allowlist", nargs="*")
    p_pl.add_argument("--temp-dir")
    p_pl.add_argument("--max-rel-len", type=int, default=146)
    p_pl.add_argument("--cache-dir")
    p_pl.add_argument("--ast-guard-timeout", type=float, default=DEFAULT_AST_GUARD_TIMEOUT)
    p_pl.add_argument("--fast-timeout", type=float, default=DEFAULT_PYTEST_TIMEOUT)
    p_pl.add_argument("--json-out")

    p_em = sub.add_parser("env-matrix", help="Run min-env, docker-linux, docker-verify-all, or output-form matrix")
    p_em.add_argument("--repo", default=".")
    p_em.add_argument("--base", default="HEAD")
    p_em.add_argument("--patch")
    p_em.add_argument("--mode", choices=["min-env", "docker-linux", "docker-verify-all", "output-form"], required=True)
    p_em.add_argument("--tests", nargs="+")
    p_em.add_argument("--verify-mode", choices=["sequential", "grouped"], default="sequential")
    p_em.add_argument("--node-track", choices=["nvmrc", "lts", "both"], default="both")
    p_em.add_argument("--image-manifest")
    p_em.add_argument("--host-lock-path")
    p_em.add_argument("--docker-image")
    p_em.add_argument("--deps-volume")
    p_em.add_argument("--prepare-deps-volume", action="store_true")
    p_em.add_argument("--allow-not-run-platform", action="store_true")
    p_em.add_argument("--require-linux", action="store_true")
    p_em.add_argument("--temp-dir")
    p_em.add_argument("--pytest-timeout", type=float, default=DEFAULT_PYTEST_TIMEOUT)
    p_em.add_argument("--docker-timeout", type=float, default=DEFAULT_DOCKER_TIMEOUT)
    p_em.add_argument("--docker-artifact-json-out")
    p_em.add_argument("--json-out")

    p_dp = sub.add_parser("dso-pack", help="Verify gates & package reproducible DSO-PACK (+ dual Step D)")
    p_dp.add_argument("--repo", default=".")
    p_dp.add_argument("--base", default="HEAD")
    p_dp.add_argument("--task-id", required=True)
    p_dp.add_argument("--stage-dir", required=True)
    p_dp.add_argument("--out-zip", required=True)
    p_dp.add_argument("--patch")
    p_dp.add_argument("--changed-files", nargs="*")
    p_dp.add_argument("--spec-review-ref")
    p_dp.add_argument("--spec-file-sha256")
    p_dp.add_argument("--closed-loop-exempt")
    p_dp.add_argument("--test-files", nargs="*")
    p_dp.add_argument("--fast-tests", nargs="*")
    p_dp.add_argument("--base-matrix-json")
    p_dp.add_argument("--cand-matrix-json")
    p_dp.add_argument("--allow-not-run-platform", action="store_true")
    p_dp.add_argument("--max-mutants", type=int, default=400)
    p_dp.add_argument("--qualname", dest="qualnames", action="append", default=[])
    p_dp.add_argument("--zip-entry-time", choices=["fixed", "taiwan"], default="fixed")
    p_dp.add_argument("--run-dual-dso-verify", action="store_true")
    p_dp.add_argument("--parallel-dual", action="store_true")
    p_dp.add_argument("--docker-image")
    p_dp.add_argument("--dso-verify-timeout", type=float, default=DEFAULT_DSO_VERIFY_TIMEOUT)
    p_dp.add_argument("--test-map")
    p_dp.add_argument("--affected-receipt")
    p_dp.add_argument("--mutate-gate-receipt")
    p_dp.add_argument("--baseline-max-sec", type=float, default=DEFAULT_BASELINE_MAX_SEC)
    p_dp.add_argument("--baseline-probe-timeout", type=float, default=DEFAULT_BASELINE_PROBE_TIMEOUT)
    p_dp.add_argument("--ast-guard-timeout", type=float, default=DEFAULT_AST_GUARD_TIMEOUT)
    p_dp.add_argument("--mutate-timeout-mode", default=None)
    p_dp.add_argument("--mutate-timeout-factor", type=float, default=None)
    p_dp.add_argument("--mutate-timeout-constant", type=float, default=None)
    p_dp.add_argument("--mutate-per-mutant-timeout", type=float, default=None)
    p_dp.add_argument("--mutate-total-timeout", type=float, default=DEFAULT_MUTATE_TOTAL_TIMEOUT)
    p_dp.add_argument("--mutate-workers", default=DEFAULT_MUTATE_WORKERS)
    p_dp.add_argument("--mutant-memory-limit-mb", type=int, default=DEFAULT_MUTANT_MEMORY_LIMIT_MB)
    p_dp.add_argument("--mutate-test-cmd")
    p_dp.add_argument("--accept")
    p_dp.add_argument("--host-dso-json-out")
    p_dp.add_argument("--docker-dso-json-out")
    p_dp.add_argument("--temp-dir")
    p_dp.add_argument("--collect-from-pb-out")
    p_dp.add_argument("--plan")
    p_dp.add_argument("--definition")
    p_dp.add_argument("--e24-discover")
    p_dp.add_argument("--evidence-file", dest="evidence_files", action="append", default=[])
    p_dp.add_argument("--json-out")

    p_pdv = sub.add_parser("pre-dso-verify", help="Run Host+Docker strict zero-timeout mutation gate before affected tests (C3/C4/D1)")
    for flags, kw in _PRE_DSO_VERIFY_ARG_SPECS:
        p_pdv.add_argument(*flags, **kw)

    p_ab = sub.add_parser("ablate", help="Run declarative single-point ablations with per-case env")
    p_ab.add_argument("--repo", default=".")
    p_ab.add_argument("--base", default="HEAD")
    p_ab.add_argument("--patch")
    p_ab.add_argument("--spec", required=True)
    p_ab.add_argument("--temp-dir")
    p_ab.add_argument("--case-timeout", type=float, default=DEFAULT_ABLATE_CASE_TIMEOUT)
    p_ab.add_argument("--baseline-timeout", type=float, default=DEFAULT_ABLATE_BASELINE_TIMEOUT)
    p_ab.add_argument("--json-out")

    p_ci = sub.add_parser("ci-parse", help="Parse GitHub Actions REST JSON + raw logs")
    p_ci.add_argument("--repo", default=".")
    p_ci.add_argument("--ref", default="HEAD")
    p_ci.add_argument("--run-json", required=True)
    p_ci.add_argument("--jobs-json", required=True)
    p_ci.add_argument("--verify-log", required=True)
    p_ci.add_argument("--gateway-log", required=True)
    p_ci.add_argument("--out-ci-input")
    p_ci.add_argument("--out-extract")
    p_ci.add_argument("--json-out")

    p_ti = sub.add_parser("template-init", help="Scaffold test-fix or state-only batch files outside --repo")
    p_ti.add_argument("--repo", default=".")
    p_ti.add_argument("--base", default="HEAD")
    p_ti.add_argument("--task-id", required=True)
    p_ti.add_argument("--template", choices=["test-fix", "state-only"], required=True)
    p_ti.add_argument("--summary", default="Batch summary")
    p_ti.add_argument("--out-dir", required=True)
    p_ti.add_argument("--json-out")

    p_g1 = sub.add_parser("gate1", help="Integrated Gate 1 entrypoint (--mode full or linux-fast-screen)")
    for flags, kw in _GATE1_ARG_SPECS:
        p_g1.add_argument(*flags, **kw)

    p_pm = sub.add_parser("postmain-verify", help="Offline single-command POST-MAIN verifier (TD-031)")
    for flags, kw in _POSTMAIN_ARG_SPECS:
        p_pm.add_argument(*flags, **kw)

    p_d5 = sub.add_parser("d5-check", help="Offline read-only verification of DSO-PACK provenance, patch parity & D5 eligibility")
    p_d5.add_argument("--repo", default=".")
    p_d5.add_argument("--pack", required=True)
    p_d5.add_argument("--temp-dir")
    p_d5.add_argument("--json-out")

    p_cp = sub.add_parser("ci-parity", help="Compare docker-verify-all JSON against CI verify log (N2 + C1)")
    p_cp.add_argument("--repo", default=".")
    p_cp.add_argument("--docker-result", required=True)
    p_cp.add_argument("--ci-verify-log", required=True)
    p_cp.add_argument("--ci-head-sha", required=True)
    p_cp.add_argument("--expected-audited-tag-count", type=int)
    p_cp.add_argument("--allow-skip-delta", action="append", default=[])
    p_cp.add_argument("--json-out")

    return ap


def _ci_parity_exec(ns: argparse.Namespace) -> dict[str, Any]:
    t0 = time.monotonic()
    repo_p = Path(ns.repo).resolve()
    if not HEX40_RE.fullmatch(ns.ci_head_sha):
        raise PipelineError(EXIT_INVALID_ARGS, "PARITY_SHA_MISMATCH", f"invalid --ci-head-sha: {ns.ci_head_sha}")
    ci_head_sha = ns.ci_head_sha.lower()
    expected_tree_oid = _run_git_bounded(repo_p, ["rev-parse", f"{ci_head_sha}^{{tree}}"]).decode("utf-8").strip()

    try:
        docker_doc = json.loads(Path(ns.docker_result).read_bytes().decode("utf-8"))
        ci_log_bytes = Path(ns.ci_verify_log).read_bytes()
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PipelineError(EXIT_INVALID_ARGS, "PARITY_INPUT_INVALID", str(exc)) from None

    delta = dict(docker_verify.DEFAULT_EXPECTED_SKIP_DELTA)
    for spec in ns.allow_skip_delta:
        nid, _, cnt_s = str(spec).partition("=")
        if not nid.strip() or not cnt_s.strip().isdigit() or int(cnt_s) < 1:
            raise PipelineError(EXIT_INVALID_ARGS, "PARITY_INPUT_INVALID", f"bad --allow-skip-delta: {spec}")
        delta[nid.strip()] = int(cnt_s)

    try:
        res = docker_verify.compare_docker_ci_parity(
            docker_doc, ci_log_bytes,
            expected_ci_head_sha=ci_head_sha,
            expected_tree_oid=expected_tree_oid,
            expected_audited_tag_count=getattr(ns, "expected_audited_tag_count", None),
            expected_skip_delta=delta,
        )
    except docker_verify.DockerVerifyError as exc:
        raise PipelineError(EXIT_CHECK_FAIL, exc.reason_code, exc.detail) from None

    checks = [{"name": "ci_parity", "status": "PASS", "reason_code": "OK", "elapsed_sec": round(time.monotonic() - t0, 3), "details": res}]
    return _build_envelope(
        subcommand="ci-parity", base_oid=ci_head_sha, candidate_sha=ci_head_sha,
        overall_status="PASS", exit_code=EXIT_PASS, elapsed_sec=time.monotonic() - t0, checks=checks,
        cache_block={"enabled": False, "hit": False, "cache_kind": None, "cache_key": None, "source_payload_sha256": None, "tested_tree_oid": expected_tree_oid, "bypass_reason": "NOT_ENABLED"},
    )


def main(argv: list[str] | None = None) -> int:
    t0 = time.monotonic()
    ap = build_parser()
    try:
        ns = ap.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_INVALID_ARGS

    handlers = {
        "preflight-lint": _preflight_lint_exec,
        "env-matrix": _env_matrix_exec,
        "dso-pack": _dso_pack_exec,
        "pre-dso-verify": _pre_dso_verify_exec,
        "ablate": _ablate_exec,
        "ci-parse": _ci_parse_exec,
        "template-init": _template_init_exec,
        "gate1": _gate1_exec,
        "postmain-verify": _postmain_verify_exec,
        "d5-check": _d5_check_exec,
        "ci-parity": _ci_parity_exec,
    }
    try:
        report = handlers[ns.subcommand](ns)
    except PipelineError as exc:
        report = _build_envelope(
            subcommand=ns.subcommand,
            base_oid=None,
            candidate_sha=None,
            overall_status=exc.reason_code,
            exit_code=exc.exit_code,
            elapsed_sec=time.monotonic() - t0,
            checks=[{"name": ns.subcommand, "status": "FAIL" if exc.exit_code == EXIT_CHECK_FAIL else "ERROR", "reason_code": exc.reason_code, "elapsed_sec": round(time.monotonic() - t0, 3), "details": {"detail": exc.detail}}],
        )
    except Exception as exc:
        report = _build_envelope(
            subcommand=ns.subcommand,
            base_oid=None,
            candidate_sha=None,
            overall_status="INTERNAL_ERROR",
            exit_code=EXIT_INTERNAL,
            elapsed_sec=time.monotonic() - t0,
            checks=[{"name": ns.subcommand, "status": "ERROR", "reason_code": type(exc).__name__, "elapsed_sec": round(time.monotonic() - t0, 3), "details": {"detail": str(exc)}}],
        )

    if getattr(ns, "json_out", None):
        out_p = Path(ns.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes((json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    if report.get("next_warm_cmd"):
        print("POSTMAIN_NEXT_WARM_CMD=" + " ".join(report["next_warm_cmd"]))
    print(f"AUD_PIPELINE sub={report['subcommand']} status={report['overall_status']} exit={report['exit_code']} sec={report['elapsed_sec']}")
    return int(report["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())

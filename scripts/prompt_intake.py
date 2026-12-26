#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/prompt_intake.py

Canonical prompt intake for Executor batches (B-107 canonical tooling).

Copies an auditor-delivered prompt file into .git/<task-id>-prompt.txt only after
mechanical qualification, replacing per-batch hand-written PowerShell checks.

Checks (fail-closed, no content echo):
1. task id is safe ASCII; expected SHA-256 is 64 hex characters.
2. source path is absolute and has no traversal segment.
3. every ancestor directory of the source and of the repository .git directory
   is a real directory (not a symlink, junction or other reparse point).
4. source exists, is a regular non-reparse file, and 0 < size <= 1 MiB.
5. SHA-256 of the bytes read equals the expected value.
6. target .git/<task-id>-prompt.txt does not exist; it is created exclusively
   from the same bytes that were hashed, then re-read and re-hashed.

Exit codes: 0 PASS; 2 USAGE; 3 SOURCE_MISSING; 4 SOURCE_INVALID;
5 SOURCE_HASH_MISMATCH; 6 TARGET_EXISTS; 7 PATH_NOT_SAFE; 8 COPY_VERIFY_FAILED.
The tool never deletes, overwrites or renames any file.

When the target already exists the exit code stays 6 in every case (a repeated paste is never
accepted, even with identical bytes), but the S1 line carries a read-only description of what is
already there, so a repeated paste can be told apart from a real second execution:

    S1 TARGET_EXISTS prompt=<SAME|DIFFERENT|UNREADABLE> control=NONE
    S1 TARGET_EXISTS prompt=<...> control=PRESENT done=<steps|NONE> halted=<None|code> binding=<MATCH|MISMATCH>
    S1 TARGET_EXISTS prompt=<...> control=UNREADABLE
    S1 TARGET_EXISTS prompt=UNKNOWN control=UNKNOWN

prompt= compares the existing target with the bytes that were just verified against the expected
SHA-256. control= describes .git/<task-id>-control.json: NONE only when lstat reports that the path
does not exist at the moment of the check (any other lstat error is UNREADABLE; NONE is a snapshot and
does not prove that no other conversation is about to start); a record that cannot be read as a plain bounded file, is not valid JSON, repeats a key, names
another task, or carries values outside the fixed character sets is UNREADABLE, never NONE.
UNREADABLE and UNKNOWN must not be treated as "not started". Values copied from the control record
are printed only after matching a fixed character set, so file content is never echoed.
"""

import argparse
import hashlib
import json
import os
import re
import stat
import sys

repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if repo_root not in sys.path:
    sys.path.insert(0, repo_root)

from scripts.governance_preflight import (  # noqa: E402
    is_safe_task_id,
    check_raw_path_segments,
    get_canonical_git_dir,
)
from scripts.batch_runner import (  # noqa: E402
    Halt as RunnerHalt,
    check_sync_client_stopped,
    check_worktree_sync_hygiene,
    derive_prompt_brief,
)

MAX_PROMPT_BYTES = 1024 * 1024
MAX_CONTROL_BYTES = 1024 * 1024
MAX_DONE_STEPS = 40
SHA256_RE = re.compile(r"[0-9a-f]{64}")
STEP_NAME_RE = re.compile(r"[a-z0-9_]{1,40}")
HALTED_RE = re.compile(r"[A-Za-z0-9_:.\-]{1,120}")
REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)

EXIT_USAGE = 2
EXIT_SOURCE_MISSING = 3
EXIT_SOURCE_INVALID = 4
EXIT_SOURCE_HASH_MISMATCH = 5
EXIT_TARGET_EXISTS = 6
EXIT_PATH_NOT_SAFE = 7
EXIT_COPY_VERIFY_FAILED = 8
EXIT_PRECONDITION_REFUSED = 9


class PreconditionRefused(Exception):
    def __init__(self, code: str):
        self.code = code


class IntakeError(Exception):
    def __init__(self, code: int, label: str):
        super().__init__(label)
        self.code = code
        self.label = label


def is_link_or_reparse(st_result, path: str) -> bool:
    if stat.S_ISLNK(st_result.st_mode) or os.path.islink(path):
        return True
    if getattr(st_result, "st_reparse_tag", 0) != 0:
        return True
    if getattr(st_result, "st_file_attributes", 0) & REPARSE_ATTR:
        return True
    return False


def ensure_safe_directory_chain(directory: str) -> None:
    """Every component from the filesystem root down to `directory` must be a real directory."""
    current = os.path.abspath(directory)
    chain = []
    while True:
        chain.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    for path in reversed(chain):
        try:
            st_result = os.lstat(path)
        except OSError:
            raise IntakeError(EXIT_PATH_NOT_SAFE, "PATH_NOT_SAFE")
        if is_link_or_reparse(st_result, path) or not stat.S_ISDIR(st_result.st_mode):
            raise IntakeError(EXIT_PATH_NOT_SAFE, "PATH_NOT_SAFE")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _reject_duplicate_keys(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError("duplicate key")
        seen[key] = value
    return seen


def _read_plain_file(path: str, limit: int):
    """Bounded read of a regular, non-link file. None when it cannot be read as exactly that."""
    try:
        st_result = os.lstat(path)
        if is_link_or_reparse(st_result, path) or not stat.S_ISREG(st_result.st_mode) or st_result.st_size > limit:
            return None
        with open(path, "rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        return None
    if len(data) > limit:
        return None
    return data


def _control_summary(parsed, task_id: str, expected: str):
    """(done_text, halted_text, binding) from a parsed control record, or None when it is not trustworthy."""
    if not isinstance(parsed, dict) or parsed.get("task_id") != task_id:
        return None
    done = parsed.get("done")
    if not isinstance(done, list) or len(done) > MAX_DONE_STEPS:
        return None
    for name in done:
        if not isinstance(name, str) or not STEP_NAME_RE.fullmatch(name):
            return None
    halted = parsed.get("halted")
    if halted is None:
        halted_text = "None"
    elif isinstance(halted, str) and HALTED_RE.fullmatch(halted):
        halted_text = halted
    else:
        return None
    binding = "MATCH" if parsed.get("prompt_sha256") == expected else "MISMATCH"
    return (",".join(done) if done else "NONE"), halted_text, binding


def _classify_existing_file(path: str, expected_sha: str, limit: int) -> str:
    try:
        os.lstat(path)
    except FileNotFoundError:
        return "MISSING"
    except OSError:
        return "UNREADABLE"
    data = _read_plain_file(path, limit)
    if data is None:
        return "UNREADABLE"
    return "SAME" if sha256_hex(data) == expected_sha else "DIFFERENT"


def describe_existing_target(git_dir_abs: str, task_id: str, expected: str, *, expected_brief: str | None = None) -> str:
    """Read-only S1 label for an already existing target; never writes, deletes or renames anything."""
    brief_suffix = ""
    try:
        if expected_brief is not None:
            brief_state = _classify_existing_file(
                os.path.join(git_dir_abs, f"{task_id}-brief.txt"), expected_brief, MAX_PROMPT_BYTES
            )
            brief_suffix = f" brief={brief_state}"
        prompt = _classify_existing_file(os.path.join(git_dir_abs, f"{task_id}-prompt.txt"), expected, MAX_PROMPT_BYTES)
        control_path = os.path.join(git_dir_abs, f"{task_id}-control.json")
        try:
            os.lstat(control_path)
        except FileNotFoundError:
            return f"TARGET_EXISTS prompt={prompt} control=NONE{brief_suffix}"
        except OSError:
            return f"TARGET_EXISTS prompt={prompt} control=UNREADABLE{brief_suffix}"
        raw = _read_plain_file(control_path, MAX_CONTROL_BYTES)
        parsed = None
        if raw is not None:
            try:
                parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys)
            except (ValueError, UnicodeError, RecursionError):
                parsed = None
        summary = _control_summary(parsed, task_id, expected)
        if summary is None:
            return f"TARGET_EXISTS prompt={prompt} control=UNREADABLE{brief_suffix}"
        done_text, halted_text, binding = summary
        return f"TARGET_EXISTS prompt={prompt} control=PRESENT done={done_text} halted={halted_text} binding={binding}{brief_suffix}"
    except Exception:  # noqa: BLE001 - a description failure must never change the exit code or hide the S1
        if expected_brief is not None:
            return "TARGET_EXISTS prompt=UNKNOWN control=UNKNOWN brief=UNKNOWN"
        return "TARGET_EXISTS prompt=UNKNOWN control=UNKNOWN"


def _write_and_verify_exclusive(path: str, data: bytes, expected_sha: str, existing_label_fn) -> None:
    try:
        with open(path, "xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError:
        raise IntakeError(EXIT_TARGET_EXISTS, existing_label_fn())
    except OSError:
        raise IntakeError(EXIT_COPY_VERIFY_FAILED, "COPY_VERIFY_FAILED")
    try:
        st_target = os.lstat(path)
        if is_link_or_reparse(st_target, path) or not stat.S_ISREG(st_target.st_mode):
            raise IntakeError(EXIT_COPY_VERIFY_FAILED, "COPY_VERIFY_FAILED")
        with open(path, "rb") as handle:
            written = handle.read()
    except OSError:
        raise IntakeError(EXIT_COPY_VERIFY_FAILED, "COPY_VERIFY_FAILED")
    if sha256_hex(written) != expected_sha:
        raise IntakeError(EXIT_COPY_VERIFY_FAILED, "COPY_VERIFY_FAILED")


def intake(task_id: str, source: str, expected_sha256: str, repo_root_arg: str, *, emit_brief: bool = False):
    if not is_safe_task_id(task_id):
        raise IntakeError(EXIT_USAGE, "USAGE_INVALID_TASK_ID")
    expected = (expected_sha256 or "").strip().lower()
    if not SHA256_RE.fullmatch(expected):
        raise IntakeError(EXIT_USAGE, "USAGE_INVALID_SHA256")
    if not source or not os.path.isabs(source):
        raise IntakeError(EXIT_USAGE, "USAGE_SOURCE_NOT_ABSOLUTE")
    ok_raw, _ = check_raw_path_segments(source)
    if not ok_raw:
        raise IntakeError(EXIT_USAGE, "USAGE_SOURCE_PATH_INVALID")

    source_abs = os.path.abspath(source)
    ensure_safe_directory_chain(os.path.dirname(source_abs))

    if not os.path.lexists(source_abs):
        raise IntakeError(EXIT_SOURCE_MISSING, "SOURCE_MISSING")
    try:
        st_source = os.lstat(source_abs)
    except OSError:
        raise IntakeError(EXIT_SOURCE_INVALID, "SOURCE_INVALID")
    if is_link_or_reparse(st_source, source_abs) or not stat.S_ISREG(st_source.st_mode):
        raise IntakeError(EXIT_SOURCE_INVALID, "SOURCE_INVALID")
    if st_source.st_size <= 0 or st_source.st_size > MAX_PROMPT_BYTES:
        raise IntakeError(EXIT_SOURCE_INVALID, "SOURCE_INVALID")

    try:
        with open(source_abs, "rb") as handle:
            data = handle.read(MAX_PROMPT_BYTES + 1)
    except OSError:
        raise IntakeError(EXIT_SOURCE_INVALID, "SOURCE_INVALID")
    if len(data) == 0 or len(data) > MAX_PROMPT_BYTES:
        raise IntakeError(EXIT_SOURCE_INVALID, "SOURCE_INVALID")
    if sha256_hex(data) != expected:
        raise IntakeError(EXIT_SOURCE_HASH_MISMATCH, "SOURCE_HASH_MISMATCH")

    repo_root_abs = os.path.abspath(repo_root_arg)
    ok_git, _, git_dir_abs = get_canonical_git_dir(repo_root_abs)
    if not ok_git:
        raise IntakeError(EXIT_PATH_NOT_SAFE, "PATH_NOT_SAFE")
    ensure_safe_directory_chain(git_dir_abs)

    brief_data = None
    brief_sha = None
    brief_target = None
    if emit_brief:
        try:
            brief_data = derive_prompt_brief(data, task_id)
        except RunnerHalt:
            raise IntakeError(EXIT_SOURCE_INVALID, "BRIEF_EXTRACT_FAILED") from None
        brief_sha = sha256_hex(brief_data)
        brief_target = os.path.join(git_dir_abs, f"{task_id}-brief.txt")

    target = os.path.join(git_dir_abs, f"{task_id}-prompt.txt")
    if os.path.lexists(target) or (brief_target is not None and os.path.lexists(brief_target)):
        raise IntakeError(
            EXIT_TARGET_EXISTS,
            describe_existing_target(git_dir_abs, task_id, expected, expected_brief=brief_sha),
        )
    try:
        check_sync_client_stopped()
        check_worktree_sync_hygiene(repo_root_abs)
    except RunnerHalt as exc:
        raise PreconditionRefused(str(exc)) from None

    # N1: write and verify brief first, then prompt.txt last so prompt.txt presence proves complete intake.
    if emit_brief:
        _write_and_verify_exclusive(
            brief_target,
            brief_data,
            brief_sha,
            lambda: describe_existing_target(git_dir_abs, task_id, expected, expected_brief=brief_sha),
        )
    _write_and_verify_exclusive(
        target,
        data,
        expected,
        lambda: describe_existing_target(git_dir_abs, task_id, expected, expected_brief=brief_sha),
    )
    if emit_brief:
        return f".git/{task_id}-prompt.txt", f".git/{task_id}-brief.txt", brief_sha
    return f".git/{task_id}-prompt.txt"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Canonical prompt intake (B-107 canonical tooling).")
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--source", required=True, help="Absolute path of the downloaded prompt file")
    parser.add_argument("--sha256", required=True, help="Expected SHA-256 (64 hex)")
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--brief", action="store_true", help="Derive and write .git/<task-id>-brief.txt before prompt.txt")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return EXIT_USAGE
    try:
        result = intake(args.task_id, args.source, args.sha256, args.repo_root, emit_brief=args.brief)
    except PreconditionRefused as exc:
        print(f"PRECONDITION_REFUSED CODE={exc.code}")
        return EXIT_PRECONDITION_REFUSED
    except IntakeError as exc:
        print(f"S1 {exc.label}")
        return exc.code
    if args.brief:
        rel_target, rel_brief, brief_sha = result
        print(
            f"PROMPT_INTAKE PASS task={args.task_id} sha256={args.sha256.strip().lower()} "
            f"target={rel_target} brief={rel_brief} brief_sha256={brief_sha}"
        )
    else:
        print(f"PROMPT_INTAKE PASS task={args.task_id} sha256={args.sha256.strip().lower()} target={result}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Verification Primitives Tool (Pilot INC-C, B-69).

This module provides cross-platform read-only verification primitives designed
to produce identical results across Windows and Linux environments.

Subcommands:
  count: Count needle occurrences in target file with CRLF normalization.
  sha256: Compute raw and LF-normalized SHA-256 digests of a file.
  git-diff-digest: Digest git diff bytes and changed/untracked paths.
  ci-status: Poll GitHub Actions workflow and job completion using anonymous,
             unauthenticated public metadata query (no Authorization header,
             no credential reading, no environment enumeration). When unable
             to complete (exit code 2), reports CI PENDING/UNKNOWN and defers
             decision to external macro auditor.

Exit code contract:
  0 = PASS (expect matched) or REPORT (no expect provided)
  1 = CANDIDATE_INVALID (tool completed normally, but candidate expect mismatched)
  2 = VERIFICATION_TOOL_UNABLE_TO_COMPLETE (tool unable to complete verification,
      e.g., file read error, invalid UTF-8, git failure, invalid arguments, HTTP error, timeout)

Crucial Safety Rule:
  When this tool reports VERIFICATION_TOOL_UNABLE_TO_COMPLETE (exit code 2),
  the executor MUST STOP and escalate for decision. Do NOT modify the tool on
  the fly and do NOT attempt alternative ad-hoc comparison methods.
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re
import subprocess
import tempfile
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def emit_json(payload: dict) -> None:
    """Emit a single line of sorted ASCII-only JSON to stdout."""
    line = json.dumps(payload, ensure_ascii=True, sort_keys=True)
    sys.stdout.write(line + "\n")


def emit_unable(command: str, reason: str) -> None:
    """Emit UNABLE status JSON and exit with code 2."""
    emit_json({
        "command": command,
        "reason": reason,
        "status": "VERIFICATION_TOOL_UNABLE_TO_COMPLETE",
        "tool": "verification_primitives",
        "version": 1,
    })
    sys.exit(2)


def cmd_count(args: argparse.Namespace) -> None:
    command = "count"
    target_path = Path(args.target)
    needle_path = Path(args.needle_file)

    try:
        target_bytes = target_path.read_bytes()
    except Exception:
        emit_unable(command, "FILE_READ_ERROR")

    try:
        needle_bytes = needle_path.read_bytes()
    except Exception:
        emit_unable(command, "FILE_READ_ERROR")

    if needle_bytes.startswith(b"\xef\xbb\xbf"):
        emit_unable(command, "NEEDLE_HAS_BOM")

    try:
        target_text = target_bytes.decode("utf-8")
    except UnicodeDecodeError:
        emit_unable(command, "UTF8_DECODE_ERROR")

    try:
        needle_text = needle_bytes.decode("utf-8")
    except UnicodeDecodeError:
        emit_unable(command, "UTF8_DECODE_ERROR")

    # needle 只剝除檔尾恰好一個行尾（CRLF 或 LF）；剝除後為空 → UNABLE（EMPTY_NEEDLE）
    if needle_text.endswith("\r\n"):
        needle_text = needle_text[:-2]
    elif needle_text.endswith("\n"):
        needle_text = needle_text[:-1]

    if not needle_text:
        emit_unable(command, "EMPTY_NEEDLE")

    # 比對前 target 與 needle 皆僅將 CRLF 正規化為 LF；計數 = 非重疊出現次數
    target_normalized = target_text.replace("\r\n", "\n")
    needle_normalized = needle_text.replace("\r\n", "\n")

    match_count = target_normalized.count(needle_normalized)
    target_sha256 = hashlib.sha256(target_bytes).hexdigest()

    if args.expect is None:
        status = "REPORT"
        exit_code = 0
    else:
        if match_count == args.expect:
            status = "PASS"
            exit_code = 0
        else:
            status = "CANDIDATE_INVALID"
            exit_code = 1

    emit_json({
        "command": command,
        "count": match_count,
        "expect": args.expect,
        "status": status,
        "target_sha256": target_sha256,
        "tool": "verification_primitives",
        "version": 1,
    })
    sys.exit(exit_code)


def _is_64_hex(val: str) -> bool:
    return len(val) == 64 and all(c in "0123456789abcdefABCDEF" for c in val)


def cmd_sha256(args: argparse.Namespace) -> None:
    command = "sha256"
    file_path = Path(args.file)

    if args.expect_raw is not None and not _is_64_hex(args.expect_raw):
        emit_unable(command, "INVALID_EXPECT")
    if args.expect_lf is not None and not _is_64_hex(args.expect_lf):
        emit_unable(command, "INVALID_EXPECT")

    try:
        raw_bytes = file_path.read_bytes()
    except Exception:
        emit_unable(command, "FILE_READ_ERROR")

    sha256_raw = hashlib.sha256(raw_bytes).hexdigest()
    sha256_lf = hashlib.sha256(raw_bytes.replace(b"\r\n", b"\n")).hexdigest()

    if args.expect_raw is None and args.expect_lf is None:
        status = "REPORT"
        exit_code = 0
    else:
        match_raw = (args.expect_raw is None) or (args.expect_raw.lower() == sha256_raw)
        match_lf = (args.expect_lf is None) or (args.expect_lf.lower() == sha256_lf)
        if match_raw and match_lf:
            status = "PASS"
            exit_code = 0
        else:
            status = "CANDIDATE_INVALID"
            exit_code = 1

    emit_json({
        "command": command,
        "expect_lf": args.expect_lf.lower() if args.expect_lf else None,
        "expect_raw": args.expect_raw.lower() if args.expect_raw else None,
        "sha256_lf": sha256_lf,
        "sha256_raw": sha256_raw,
        "status": status,
        "tool": "verification_primitives",
        "version": 1,
    })
    sys.exit(exit_code)


def _is_40_lower_hex(val: str) -> bool:
    return len(val) == 40 and all(c in "0123456789abcdef" for c in val)


def cmd_git_diff_digest(args: argparse.Namespace) -> None:
    command = "git-diff-digest"
    repo_root = args.repo_root

    if not _is_40_lower_hex(args.base):
        emit_unable(command, "INVALID_BASE")

    if args.expect is not None and not _is_64_hex(args.expect):
        emit_unable(command, "INVALID_EXPECT")

    # Check commit existence
    cat_cmd = ["git", "-C", repo_root, "cat-file", "-e", f"{args.base}^{{commit}}"]
    try:
        cat_proc = subprocess.run(
            cat_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
            shell=False,
        )
    except FileNotFoundError:
        emit_unable(command, "GIT_EXEC_ERROR")
    except subprocess.TimeoutExpired:
        emit_unable(command, "GIT_TIMEOUT")
    except Exception:
        emit_unable(command, "GIT_EXEC_ERROR")

    if cat_proc.returncode != 0:
        emit_unable(command, "BASE_NOT_FOUND")

    # Mode parameters
    if args.mode == "worktree":
        mode_args = [args.base]
    elif args.mode == "cached":
        mode_args = ["--cached", args.base]
    elif args.mode == "head":
        mode_args = [args.base, "HEAD"]
    else:
        emit_unable(command, "GIT_EXEC_ERROR")

    base_git_cmd = ["git", "-C", repo_root, "-c", "core.quotepath=false", "-c", "color.ui=never"]

    # 1. Diff raw bytes
    diff_cmd = base_git_cmd + [
        "diff",
        "--binary",
        "--full-index",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
    ] + mode_args

    try:
        diff_proc = subprocess.run(
            diff_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
            shell=False,
        )
    except FileNotFoundError:
        emit_unable(command, "GIT_EXEC_ERROR")
    except subprocess.TimeoutExpired:
        emit_unable(command, "GIT_TIMEOUT")
    except Exception:
        emit_unable(command, "GIT_EXEC_ERROR")

    if diff_proc.returncode != 0:
        emit_unable(command, "GIT_NONZERO_EXIT")

    diff_sha256 = hashlib.sha256(diff_proc.stdout).hexdigest()

    # 2. Changed paths
    name_cmd = base_git_cmd + ["diff", "--name-only", "-z"] + mode_args
    try:
        name_proc = subprocess.run(
            name_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
            shell=False,
        )
    except FileNotFoundError:
        emit_unable(command, "GIT_EXEC_ERROR")
    except subprocess.TimeoutExpired:
        emit_unable(command, "GIT_TIMEOUT")
    except Exception:
        emit_unable(command, "GIT_EXEC_ERROR")

    if name_proc.returncode != 0:
        emit_unable(command, "GIT_NONZERO_EXIT")

    raw_changed = name_proc.stdout.split(b"\x00")
    changed_paths = [p.decode("utf-8", errors="surrogateescape") for p in raw_changed if p]

    # 3. Untracked paths
    untracked_cmd = ["git", "-C", repo_root, "-c", "core.quotepath=false", "ls-files", "--others", "--exclude-standard", "-z"]
    try:
        untracked_proc = subprocess.run(
            untracked_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
            shell=False,
        )
    except FileNotFoundError:
        emit_unable(command, "GIT_EXEC_ERROR")
    except subprocess.TimeoutExpired:
        emit_unable(command, "GIT_TIMEOUT")
    except Exception:
        emit_unable(command, "GIT_EXEC_ERROR")

    if untracked_proc.returncode != 0:
        emit_unable(command, "GIT_NONZERO_EXIT")

    raw_untracked = untracked_proc.stdout.split(b"\x00")
    untracked_paths = [p.decode("utf-8", errors="surrogateescape") for p in raw_untracked if p]

    # Comparison and status
    if args.expect is None:
        status = "REPORT"
        exit_code = 0
    else:
        if diff_sha256 == args.expect.lower():
            status = "PASS"
            exit_code = 0
        else:
            status = "CANDIDATE_INVALID"
            exit_code = 1

    payload = {
        "base": args.base,
        "changed_paths": changed_paths,
        "command": command,
        "diff_sha256": diff_sha256,
        "mode": args.mode,
        "status": status,
        "tool": "verification_primitives",
        "untracked_paths": untracked_paths,
        "version": 1,
    }
    if args.expect is not None:
        payload["expect"] = args.expect.lower()

    emit_json(payload)
    sys.exit(exit_code)



# G3: The parent, not urllib's per-socket timeout, enforces each GET wall clock.
# A bounded child prevents indefinitely delayed DNS resolution or trickle bodies.
CI_TRANSPORT_K = 3
CI_GET_BUDGET = 28.0
CI_TOTAL_BUDGET = 1800.0  # 30-minute wall-clock cap across all polls
CI_MAX_BYTES = 1048576
CI_MAX_INITIAL_DELAY = 600
CI_MAX_INTERVAL = 120
CI_MAX_RATE_LIMIT_WAIT_BUDGET = 3660
CI_RATE_LIMIT_PREFLIGHT_MIN = 12
CI_RATE_LIMIT_PREFLIGHT_PAD = 5.0
CI_MISSING_JOB_GRACE_POLLS = 3
TAIPEI_TZ = timezone(timedelta(hours=8))


def _format_taipei_iso(epoch_seconds: float) -> str:
    return datetime.fromtimestamp(epoch_seconds, tz=TAIPEI_TZ).replace(microsecond=0).isoformat()


def _parse_nonneg_ascii_int(raw) -> int | None:
    return int(raw) if isinstance(raw, str) and raw.isascii() and raw.isdigit() else None


def _record_rate_limit_remaining(stats: dict, raw) -> None:
    val = raw if type(raw) is int and raw >= 0 else _parse_nonneg_ascii_int(raw)
    if val is None:
        return
    cur = stats.get('min_rate_limit_remaining')
    stats['min_rate_limit_remaining'] = val if cur is None else min(cur, val)


def _ci_http_worker(url: str) -> None:
    """Anonymous, one-shot GET; stdout is a bounded protocol, never secrets."""
    if not (re.match(r'^https://api\.github\.com/repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/actions/', url)
            or re.match(r'^http://127\.0\.0\.1:[0-9]{1,5}/repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/actions/', url)
            or re.fullmatch(r'https://api\.github\.com/rate_limit', url)
            or re.fullmatch(r'http://127\.0\.0\.1:[0-9]{1,5}/rate_limit', url)):
        print(json.dumps({'kind': 'INVALID'}))
        return
    req = urllib.request.Request(url, headers={
        'Accept': 'application/vnd.github+json',
        'User-Agent': 'hhai-verification-primitives',
    }, method='GET')
    try:
        with urllib.request.urlopen(req, timeout=CI_GET_BUDGET - 1) as response:
            headers = response.headers
            remaining = headers.get('X-RateLimit-Remaining') if headers else None
            reset = headers.get('X-RateLimit-Reset') if headers else None
            body = response.read(CI_MAX_BYTES + 1)
            if len(body) > CI_MAX_BYTES:
                print(json.dumps({'kind': 'INVALID'}))
                return
        print(json.dumps({'kind': 'OK', 'body': base64.b64encode(body).decode('ascii'),
                          'remaining': remaining, 'reset': reset}))
    except urllib.error.HTTPError as exc:
        headers = exc.headers
        print(json.dumps({'kind': 'HTTP', 'code': exc.code,
                          'retry_after': headers.get('Retry-After') if headers else None,
                          'remaining': headers.get('X-RateLimit-Remaining') if headers else None,
                          'reset': headers.get('X-RateLimit-Reset') if headers else None}))
    except (urllib.error.URLError, OSError, TimeoutError):
        print(json.dumps({'kind': 'TRANSPORT'}))
    except Exception:
        print(json.dumps({'kind': 'INVALID'}))


def _ci_bounded_get(url: str, remaining: float) -> dict:
    """OS-enforced deadline, including name resolution, TLS and body read."""
    try:
        child = subprocess.run(
            [sys.executable, os.path.abspath(__file__), '__ci_http_worker', url],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=min(CI_GET_BUDGET, remaining), check=False,
        )
        if child.returncode != 0 or len(child.stdout) > CI_MAX_BYTES * 2 or not child.stdout:
            return {'kind': 'INVALID'}
        reply = json.loads(child.stdout.decode('utf-8'))
        return reply if isinstance(reply, dict) else {'kind': 'INVALID'}
    except (subprocess.TimeoutExpired, OSError):
        return {'kind': 'TRANSPORT'}
    except (ValueError, UnicodeError):
        return {'kind': 'INVALID'}


def _ci_persist_diagnostic(relpath: str, payload: dict) -> bool:
    """Single-writer, task-local atomic JSON; no auth data or arbitrary file path."""
    if not re.fullmatch(r'\.git/[A-Za-z0-9_-]+-ci-diagnostic\.json', relpath):
        return False
    path = Path(relpath)
    if not path.parent.is_dir():
        return False
    temp = None
    try:
        fd, temp = tempfile.mkstemp(prefix=path.stem + '-tmp-', suffix='.json', dir=str(path.parent))
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as out:
            json.dump(payload, out, ensure_ascii=True, sort_keys=True)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
        return True
    except OSError:
        return False
    finally:
        # Only our own newly created temporary diagnostic may be unlinked.
        if temp and os.path.isfile(temp):
            try:
                os.unlink(temp)
            except OSError:
                pass


def cmd_ci_status(args: argparse.Namespace) -> None:
    command = "ci-status"

    api_base = getattr(args, "api_base", "https://api.github.com")
    if api_base != "https://api.github.com" and not re.fullmatch(r"^http://127\.0\.0\.1:[0-9]{1,5}$", api_base):
        emit_unable(command, "INVALID_API_BASE")

    head_sha = getattr(args, "head_sha", "")
    if not re.fullmatch(r"^[0-9a-f]{40}$", head_sha):
        emit_unable(command, "INVALID_HEAD_SHA")

    repo = getattr(args, "repo", "")
    if not re.fullmatch(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", repo):
        emit_unable(command, "INVALID_ARGUMENT")

    branch = getattr(args, "branch", "")
    if not branch or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in branch):
        emit_unable(command, "INVALID_ARGUMENT")

    required_jobs = getattr(args, "require_job", None)
    if not required_jobs or any(not isinstance(j, str) or not j.strip() for j in required_jobs):
        emit_unable(command, "INVALID_ARGUMENT")

    max_attempts = getattr(args, "max_attempts", 30)
    if type(max_attempts) is not int or not (1 <= max_attempts <= 60):
        emit_unable(command, "INVALID_ARGUMENT")

    interval_seconds = getattr(args, "interval_seconds", 20)
    if type(interval_seconds) is not int or not (0 <= interval_seconds <= CI_MAX_INTERVAL):
        emit_unable(command, "INVALID_ARGUMENT")

    initial_delay_seconds = getattr(args, "initial_delay_seconds", 0)
    if type(initial_delay_seconds) is not int or not (0 <= initial_delay_seconds <= CI_MAX_INITIAL_DELAY):
        emit_unable(command, "INVALID_ARGUMENT")

    phase = getattr(args, "phase", None)
    if phase is not None and phase not in ('candidate', 'postmain'):
        emit_unable(command, "INVALID_ARGUMENT")

    rate_limit_wait_budget = getattr(args, "rate_limit_wait_budget", 0)
    if type(rate_limit_wait_budget) is not int or not (0 <= rate_limit_wait_budget <= CI_MAX_RATE_LIMIT_WAIT_BUDGET):
        emit_unable(command, "INVALID_ARGUMENT")

    event = getattr(args, "event", "push")
    workflow_name = getattr(args, "workflow_name", "Verify")
    diagnostic_file = getattr(args, 'diagnostic_file', None)
    if diagnostic_file is not None and not re.fullmatch(r'\.git/[A-Za-z0-9_-]+-ci-diagnostic\.json', diagnostic_file):
        emit_unable(command, 'INVALID_DIAGNOSTIC_PATH')
    # Never outlive the caller's subprocess timeout (batch_runner: min(..., 1920) + rate_limit_wait_budget).
    total_deadline = time.monotonic() + min(
        CI_TOTAL_BUDGET,
        initial_delay_seconds + max_attempts * (interval_seconds + 60),
    )
    rate_limit_budget_rem = float(rate_limit_wait_budget)
    transport_stats = {'failures': 0, 'retries': 0, 'rate_limit_waits': 0,
                       'min_rate_limit_remaining': None,
                       'last_http_code': None, 'hard_deadline': True,
                       'max_consecutive_failures': CI_TRANSPORT_K}
    rate_limit_wait_events: list[dict[str, str]] = []

    def _build_diagnostic(
        status: str,
        reason: str | None,
        attempts_used: int,
        run_id: int | None,
        active_wait: dict[str, str] | None = None,
    ) -> dict:
        return {
            'schema_version': 1, 'command': 'ci-status', 'head_sha': head_sha,
            'branch': branch, 'phase_event': event, 'status': status,
            'reason': reason, 'attempts_used': attempts_used,
            'run_id': run_id, 'initial_delay_seconds': initial_delay_seconds,
            'transport': dict(transport_stats),
            'rate_limit_wait_events': list(rate_limit_wait_events),
            'active_rate_limit_wait': active_wait,
        }

    def _record_and_persist_wait(
        wait_seconds: float,
        current_attempts: int,
        current_run_id: int | None,
    ) -> None:
        transport_stats['rate_limit_waits'] += 1
        until_iso = _format_taipei_iso(time.time() + wait_seconds)
        ev = {'until': until_iso, 'phase': phase if phase is not None else 'unspecified'}
        if phase is not None:
            rate_limit_wait_events.append(ev)
        if diagnostic_file is not None:
            _ci_persist_diagnostic(
                diagnostic_file,
                _build_diagnostic('WAITING_RATE_LIMIT', 'RATE_LIMIT_WAIT', current_attempts, current_run_id, active_wait=ev),
            )

    def emit_result(
        status: str,
        exit_code: int,
        attempts_used: int,
        run_id: int | None,
        run_attempt: int | None,
        run_status: str | None,
        run_conclusion: str | None,
        jobs: dict | None,
        reason: str | None = None,
    ) -> None:
        payload = {
            "attempts_used": attempts_used,
            "branch": branch,
            "command": command,
            "event": event,
            "head_sha": head_sha,
            "jobs": jobs,
            "min_rate_limit_remaining": transport_stats['min_rate_limit_remaining'],
            "rate_limit_wait_events": list(rate_limit_wait_events),
            "rate_limit_waits": transport_stats['rate_limit_waits'],
            "repo": repo,
            "required_jobs": required_jobs,
            "run_attempt": run_attempt,
            "run_conclusion": run_conclusion,
            "run_id": run_id,
            "run_status": run_status,
            "status": status,
            "tool": "verification_primitives",
            "version": 1,
            "workflow_name": workflow_name,
        }
        if reason is not None:
            payload["reason"] = reason
        if diagnostic_file is not None:
            diagnostic = _build_diagnostic(status, reason, attempts_used, run_id, active_wait=None)
            if not _ci_persist_diagnostic(diagnostic_file, diagnostic):
                payload['status'] = 'VERIFICATION_TOOL_UNABLE_TO_COMPLETE'
                payload['reason'] = 'DIAGNOSTIC_WRITE_FAILED'
                emit_json(payload)
                sys.exit(2)
        emit_json(payload)
        sys.exit(exit_code)

    def do_get_json(url: str, current_attempts: int, current_run_id: int | None = None) -> dict:
        # Each individual HTTP child is bounded to 28 seconds. A verified
        # GitHub rate-limit reset may extend the shared deadline up to the
        # remaining --rate-limit-wait-budget; otherwise it must fit total_deadline.
        # Identity and schema failures remain terminal regardless of K.
        nonlocal total_deadline, rate_limit_budget_rem
        deadline = total_deadline
        body = None
        for request_index in range(CI_TRANSPORT_K):
            remaining_budget = min(CI_GET_BUDGET, deadline - time.monotonic())
            if remaining_budget <= 0:
                break
            get_started = time.monotonic()
            result = _ci_bounded_get(url, remaining_budget)
            # Defend also against a broken child watchdog: a GET that exceeded
            # its own 28-second envelope is not a valid late PASS.
            if time.monotonic() - get_started >= remaining_budget or time.monotonic() >= deadline:
                break
            kind = result.get('kind')
            if kind == 'OK':
                _record_rate_limit_remaining(transport_stats, result.get('remaining'))
                try:
                    candidate_body = base64.b64decode(result['body'], validate=True)
                except (ValueError, KeyError):
                    break
                if len(candidate_body) > CI_MAX_BYTES:
                    break
                body = candidate_body
                break
            limited = False
            retry_delay = 0.1 * (request_index + 1)
            if kind == 'HTTP':
                code = result.get('code')
                transport_stats['last_http_code'] = code
                _record_rate_limit_remaining(transport_stats, result.get('remaining'))
                limited = (
                    code == 429
                    or (code == 403 and (result.get('remaining') == '0' or result.get('retry_after') is not None))
                )
                transient = code in (500, 502, 503, 504)
                if not (transient or limited):
                    break
                if limited:
                    retry_after = result.get('retry_after')
                    reset = result.get('reset')
                    if retry_after is not None:
                        if not isinstance(retry_after, str) or not retry_after.isascii() or not retry_after.isdigit():
                            break
                        retry_delay = float(int(retry_after))
                    elif isinstance(reset, str) and reset.isascii() and reset.isdigit():
                        retry_delay = max(0.0, float(int(reset)) - time.time())
                    else:
                        # No server-supplied release time: stop, never hammer 429.
                        break
            elif kind != 'TRANSPORT':
                break
            transport_stats['failures'] += 1
            if request_index == CI_TRANSPORT_K - 1:
                break
            if limited and rate_limit_budget_rem >= retry_delay:
                total_deadline += retry_delay
                deadline = total_deadline
                rate_limit_budget_rem -= retry_delay
            if deadline - time.monotonic() <= retry_delay:
                break
            if limited:
                _record_and_persist_wait(retry_delay, current_attempts, current_run_id)
            transport_stats['retries'] += 1
            time.sleep(retry_delay)
        if body is None:
            emit_result(
                status="VERIFICATION_TOOL_UNABLE_TO_COMPLETE",
                exit_code=2,
                attempts_used=current_attempts,
                run_id=current_run_id,
                run_attempt=None,
                run_status=None,
                run_conclusion=None,
                jobs=None,
                reason="HTTP_ERROR",
            )

        try:
            data = json.loads(body.decode("utf-8"))
        except Exception:
            emit_result(
                status="VERIFICATION_TOOL_UNABLE_TO_COMPLETE",
                exit_code=2,
                attempts_used=current_attempts,
                run_id=current_run_id,
                run_attempt=None,
                run_status=None,
                run_conclusion=None,
                jobs=None,
                reason="INVALID_RESPONSE",
            )

        if not isinstance(data, dict):
            emit_result(
                status="VERIFICATION_TOOL_UNABLE_TO_COMPLETE",
                exit_code=2,
                attempts_used=current_attempts,
                run_id=current_run_id,
                run_attempt=None,
                run_status=None,
                run_conclusion=None,
                jobs=None,
                reason="INVALID_RESPONSE",
            )
        return data

    attempts = 0
    selected_run = None
    last_jobs_dict: dict[str, dict | None] | None = None
    missing_job_streak: tuple[tuple[int | None, int | None], int] | None = None

    effective_initial_delay = float(initial_delay_seconds)
    if rate_limit_budget_rem > 0:
        rl_res = _ci_bounded_get(f"{api_base}/rate_limit", CI_GET_BUDGET)
        if rl_res.get('kind') == 'OK':
            _record_rate_limit_remaining(transport_stats, rl_res.get('remaining'))
            try:
                rl_body = base64.b64decode(rl_res['body'], validate=True)
                rl_data = json.loads(rl_body.decode('utf-8')) if len(rl_body) <= CI_MAX_BYTES else None
                core = rl_data['resources']['core']
            except (ValueError, KeyError, TypeError, UnicodeError):
                core = None
            if isinstance(core, dict):
                core_rem = core.get('remaining')
                core_reset = core.get('reset')
                _record_rate_limit_remaining(transport_stats, core_rem)
                if type(core_rem) is int and core_rem >= 0 and type(core_reset) is int and core_reset > 0:
                    reset_wait = (float(core_reset) + CI_RATE_LIMIT_PREFLIGHT_PAD) - time.time()
                    if (
                        core_rem < CI_RATE_LIMIT_PREFLIGHT_MIN
                        and reset_wait > effective_initial_delay
                        and reset_wait <= rate_limit_budget_rem
                    ):
                        total_deadline += reset_wait
                        rate_limit_budget_rem -= reset_wait
                        _record_and_persist_wait(reset_wait, current_attempts=0, current_run_id=None)
                        time.sleep(reset_wait)
                        effective_initial_delay = 0.0
        elif rl_res.get('kind') == 'HTTP':
            _record_rate_limit_remaining(transport_stats, rl_res.get('remaining'))
    delay = min(effective_initial_delay, max(0.0, total_deadline - time.monotonic()))
    if delay > 0:
        time.sleep(delay)

    while attempts < max_attempts and time.monotonic() < total_deadline:
        attempts += 1
        last_jobs_dict = None
        query = urllib.parse.urlencode({
            "head_sha": head_sha,
            "branch": branch,
            "event": event,
            "per_page": 100,
        })
        runs_url = f"{api_base}/repos/{repo}/actions/runs?{query}"
        runs_data = do_get_json(runs_url, current_attempts=attempts)

        if "workflow_runs" not in runs_data or not isinstance(runs_data["workflow_runs"], list):
            emit_result(
                status="VERIFICATION_TOOL_UNABLE_TO_COMPLETE",
                exit_code=2,
                attempts_used=attempts,
                run_id=None,
                run_attempt=None,
                run_status=None,
                run_conclusion=None,
                jobs=None,
                reason="INVALID_RESPONSE",
            )

        matching_runs = [
            r
            for r in runs_data["workflow_runs"]
            if isinstance(r, dict)
            and r.get("name") == workflow_name
            and r.get("head_sha") == head_sha
            and r.get("head_branch") == branch
            and r.get("event") == event
        ]

        if len(matching_runs) > 1:
            emit_result(
                status="VERIFICATION_TOOL_UNABLE_TO_COMPLETE",
                exit_code=2,
                attempts_used=attempts,
                run_id=None,
                run_attempt=None,
                run_status=None,
                run_conclusion=None,
                jobs=None,
                reason="AMBIGUOUS_RUNS",
            )
        elif len(matching_runs) == 1:
            selected_run = matching_runs[0]
            if selected_run.get("status") == "completed":
                run_id = selected_run.get("id")
                run_attempt = selected_run.get("run_attempt")
                run_status = selected_run.get("status")
                run_conclusion = selected_run.get("conclusion")

                if run_id is None:
                    emit_result(
                        status="VERIFICATION_TOOL_UNABLE_TO_COMPLETE",
                        exit_code=2,
                        attempts_used=attempts,
                        run_id=None,
                        run_attempt=run_attempt,
                        run_status=run_status,
                        run_conclusion=run_conclusion,
                        jobs=None,
                        reason="INVALID_RESPONSE",
                    )

                jobs_url = f"{api_base}/repos/{repo}/actions/runs/{run_id}/jobs?filter=latest&per_page=100"
                jobs_data = do_get_json(jobs_url, current_attempts=attempts, current_run_id=run_id)

                if "jobs" not in jobs_data or not isinstance(jobs_data["jobs"], list):
                    emit_result(
                        status="VERIFICATION_TOOL_UNABLE_TO_COMPLETE",
                        exit_code=2,
                        attempts_used=attempts,
                        run_id=run_id,
                        run_attempt=run_attempt,
                        run_status=run_status,
                        run_conclusion=run_conclusion,
                        jobs=None,
                        reason="INVALID_RESPONSE",
                    )

                jobs_list = jobs_data["jobs"]
                jobs_dict: dict[str, dict | None] = {}
                for r_job in required_jobs:
                    matched = [j for j in jobs_list if isinstance(j, dict) and j.get("name") == r_job]
                    if len(matched) > 1:
                        emit_result(
                            status="VERIFICATION_TOOL_UNABLE_TO_COMPLETE",
                            exit_code=2,
                            attempts_used=attempts,
                            run_id=run_id,
                            run_attempt=run_attempt,
                            run_status=run_status,
                            run_conclusion=run_conclusion,
                            jobs=None,
                            reason="AMBIGUOUS_JOBS",
                        )
                    elif len(matched) == 1:
                        j = matched[0]
                        jobs_dict[r_job] = {
                            "conclusion": j.get("conclusion"),
                            "status": j.get("status"),
                        }
                    else:
                        jobs_dict[r_job] = None

                last_jobs_dict = jobs_dict

                has_failed_completed_job = any(
                    j_info is not None
                    and j_info.get("status") == "completed"
                    and j_info.get("conclusion") != "success"
                    for j_info in jobs_dict.values()
                )
                if has_failed_completed_job:
                    emit_result(
                        status="CANDIDATE_INVALID",
                        exit_code=1,
                        attempts_used=attempts,
                        run_id=run_id,
                        run_attempt=run_attempt,
                        run_status=run_status,
                        run_conclusion=run_conclusion,
                        jobs=jobs_dict,
                    )

                has_unsettled_job = any(
                    j_info is not None and j_info.get("status") != "completed"
                    for j_info in jobs_dict.values()
                )
                has_missing_job = any(jobs_dict.get(r_job) is None for r_job in required_jobs)
                run_conclusion_unsettled = run_conclusion in (None, "")
                if not has_unsettled_job and not run_conclusion_unsettled:
                    if run_conclusion != "success":
                        emit_result(
                            status="CANDIDATE_INVALID",
                            exit_code=1,
                            attempts_used=attempts,
                            run_id=run_id,
                            run_attempt=run_attempt,
                            run_status=run_status,
                            run_conclusion=run_conclusion,
                            jobs=jobs_dict,
                        )
                    if not has_missing_job:
                        emit_result(
                            status="PASS",
                            exit_code=0,
                            attempts_used=attempts,
                            run_id=run_id,
                            run_attempt=run_attempt,
                            run_status=run_status,
                            run_conclusion=run_conclusion,
                            jobs=jobs_dict,
                        )
                    run_key = (run_id, run_attempt)
                    if missing_job_streak is not None and missing_job_streak[0] == run_key:
                        missing_polls = missing_job_streak[1] + 1
                    else:
                        missing_polls = 1
                    missing_job_streak = (run_key, missing_polls)
                    if missing_polls >= CI_MISSING_JOB_GRACE_POLLS:
                        emit_result(
                            status="VERIFICATION_TOOL_UNABLE_TO_COMPLETE",
                            exit_code=2,
                            attempts_used=attempts,
                            run_id=run_id,
                            run_attempt=run_attempt,
                            run_status=run_status,
                            run_conclusion=run_conclusion,
                            jobs=jobs_dict,
                            reason="CI_REQUIRED_JOB_MISSING",
                        )
                else:
                    missing_job_streak = None
            else:
                missing_job_streak = None
        else:
            selected_run = None
            missing_job_streak = None

        if attempts < max_attempts:
            if time.monotonic() + interval_seconds >= total_deadline:
                break
            if interval_seconds > 0:
                time.sleep(interval_seconds)

    run_id = selected_run.get("id") if selected_run else None
    run_attempt = selected_run.get("run_attempt") if selected_run else None
    run_status = selected_run.get("status") if selected_run else None
    run_conclusion = selected_run.get("conclusion") if selected_run else None
    if run_status == "completed":
        last_unsettled = any(
            j is not None and j.get("status") != "completed"
            for j in (last_jobs_dict or {}).values()
        )
        if not last_unsettled and run_conclusion == "success":
            timeout_reason = "CI_REQUIRED_JOB_MISSING"
        else:
            timeout_reason = "CI_JOBS_NOT_SETTLED"
    else:
        timeout_reason = "CI_PENDING_TIMEOUT"
    emit_result(
        status="VERIFICATION_TOOL_UNABLE_TO_COMPLETE",
        exit_code=2,
        attempts_used=attempts,
        run_id=run_id,
        run_attempt=run_attempt,
        run_status=run_status,
        run_conclusion=run_conclusion,
        jobs=last_jobs_dict,
        reason=timeout_reason,
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="verification_primitives",
        description="Cross-platform read-only verification primitives (B-69).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # Subcommand: count
    parser_count = subparsers.add_parser("count", help="Count needle occurrences in target file")
    parser_count.add_argument("--target", required=True, help="Target file path")
    parser_count.add_argument("--needle-file", required=True, help="Needle file path")
    parser_count.add_argument("--expect", type=int, default=None, help="Expected count")
    parser_count.set_defaults(func=cmd_count)

    # Subcommand: sha256
    parser_sha256 = subparsers.add_parser("sha256", help="Compute raw and LF sha256 digests")
    parser_sha256.add_argument("--file", required=True, help="File path")
    parser_sha256.add_argument("--expect-raw", default=None, help="Expected 64-hex SHA-256 for raw bytes")
    parser_sha256.add_argument("--expect-lf", default=None, help="Expected 64-hex SHA-256 for CRLF->LF bytes")
    parser_sha256.set_defaults(func=cmd_sha256)

    # Subcommand: git-diff-digest
    parser_diff = subparsers.add_parser("git-diff-digest", help="Digest git diff and changed/untracked paths")
    parser_diff.add_argument("--base", required=True, help="40-hex base commit OID")
    parser_diff.add_argument(
        "--mode",
        choices=["worktree", "cached", "head"],
        default="worktree",
        help="Diff mode (default: worktree)",
    )
    parser_diff.add_argument("--expect", default=None, help="Expected 64-hex SHA-256 for diff bytes")
    parser_diff.add_argument("--repo-root", default=".", help="Path to repo root (default: current directory)")
    parser_diff.set_defaults(func=cmd_git_diff_digest)

    # Subcommand: ci-status
    parser_ci = subparsers.add_parser("ci-status", help="Poll GitHub Actions workflow and jobs status")
    parser_ci.add_argument("--repo", required=True, help="GitHub repository (owner/name)")
    parser_ci.add_argument("--head-sha", required=True, help="40-char lowercase hex commit SHA")
    parser_ci.add_argument("--branch", required=True, help="Target branch name")
    parser_ci.add_argument(
        "--require-job",
        action="append",
        dest="require_job",
        required=True,
        help="Required job name (repeatable, at least one required)",
    )
    parser_ci.add_argument("--event", default="push", help="Workflow event trigger (default: push)")
    parser_ci.add_argument("--workflow-name", default="Verify", help="Workflow name (default: Verify)")
    parser_ci.add_argument("--max-attempts", type=int, default=30, help="Maximum polling attempts (1-60, default: 30)")
    parser_ci.add_argument("--interval-seconds", type=int, default=20, help="Polling interval in seconds (0-120, default: 20)")
    parser_ci.add_argument("--initial-delay-seconds", type=int, default=0,
                           help="Optional initial sleep before polling in seconds (0-600, default: 0)")
    parser_ci.add_argument("--phase", choices=("candidate", "postmain"), default=None,
                           help="Optional CI phase label recorded in rate_limit_wait_events")
    parser_ci.add_argument("--rate-limit-wait-budget", type=int, default=0,
                           help="Optional extra wall-clock budget in seconds for verified rate-limit waits (0-3660, default: 0)")
    parser_ci.add_argument("--api-base", default="https://api.github.com", help="API base URL (default: https://api.github.com)")
    parser_ci.add_argument('--diagnostic-file', default=None,
                           help='Optional task-local .git/<task>-ci-diagnostic.json output')
    parser_ci.set_defaults(func=cmd_ci_status)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == '__ci_http_worker':
        _ci_http_worker(sys.argv[2])
    else:
        main()

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""G6 first slice: deterministic Windows CI sharding, probe, and fail-closed reconciliation."""

import argparse
import ctypes
import hashlib
import ast
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(SCRIPTS_DIR, ".."))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

from bounded_process import run_bounded  # noqa: E402
import gate4_groups  # noqa: E402

DEFAULT_COLLECT_TIMEOUT = 300.0
DEFAULT_PYTEST_TIMEOUT = 3000.0
SHARD_OUTPUT_ARGS = ("-q", "--durations=25", "--force-short-summary", "--color=no", "-rfEs", "--no-fold-skipped")
MAX_SKIP_REASON_LEN = 120
MAX_FAILED_NODEIDS_CHARS = 12000
MAX_GH_ANNOTATION_ITEMS = 20
MAX_GH_ANNOTATION_CHARS = 3500
_SUMMARY_KEYS = frozenset({
    "schema_version", "shard_index", "shard_count", "plan_sha256", "collected_total",
    "files", "rc", "timed_out", "launch_error", "junit_error", "elapsed_sec",
    "executed_total", "passed", "skipped", "failures", "errors", "unmapped",
    "per_file_counts", "per_file_sec", "skipped_items",
    "failed_nodeids", "failed_raw_count", "failed_nodeids_truncated",
})


def build_gate4_env(base_env=None):
    """Return Gate 4 equivalent environment without local grouped-runner prefix."""
    env = dict(os.environ if base_env is None else base_env)
    env.pop(gate4_groups.LOCAL_GATE_ENV, None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _escape_gh_annotation_data(text):
    return str(text).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _format_failed_tests_annotation(failed_sorted, *, max_items=MAX_GH_ANNOTATION_ITEMS, max_chars=MAX_GH_ANNOTATION_CHARS):
    """N2: Format single-line GitHub Actions error annotation for failed nodeids."""
    total = len(failed_sorted)
    chosen = []
    used = 0
    for item in failed_sorted[:max_items]:
        esc = _escape_gh_annotation_data(item)
        add_len = len(esc) + (3 if chosen else 0)
        if chosen and used + add_len > max_chars:
            break
        chosen.append(esc)
        used += add_len
    body = "%0A".join(chosen)
    omitted = total - len(chosen)
    if omitted > 0:
        body = "%s%%0A... (+%d more; total=%d)" % (body, omitted, total)
    return "::error title=FAILED_TESTS::%s" % body


def _decode(data):
    return (data or b"").decode("utf-8", errors="replace").replace("\r\n", "\n")


def _compute_plan_sha256(shard_count, shards, expected_by_file):
    payload = {
        "shard_count": shard_count,
        "shards": shards,
        "expected_by_file": {k: expected_by_file[k] for k in sorted(expected_by_file)},
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _configure_stdio():
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            reconf(encoding="utf-8", errors="backslashreplace")


def collect_plan(
    repo_root,
    shard_count,
    *,
    runner=None,
    collect_timeout=DEFAULT_COLLECT_TIMEOUT,
    env=None,
    timings_path=None,
    out=None,
    python_exe=sys.executable,
):
    """Collect scripts/tests and split all files evenly across shard_count VMs with LPT."""
    if shard_count < 1:
        raise ValueError("INVALID_SHARD_COUNT")
    run_fn = run_bounded if runner is None else runner
    emit = (lambda msg: print(msg, flush=True)) if out is None else out
    run_env = build_gate4_env(env)
    cmd = [python_exe, "-m", "pytest", "scripts/tests", "--collect-only", "-q", "-p", "no:cacheprovider"]
    res = run_fn(cmd, str(repo_root), collect_timeout, env=run_env, merge_stderr=True)
    text = _decode(res.stdout)
    if res.launch_error or res.timed_out or res.returncode != 0:
        if text.strip():
            emit(text.rstrip("\n"))
        raise RuntimeError(
            "COLLECT_FAILED rc=%s timed_out=%s launch_error=%s"
            % (res.returncode, res.timed_out, res.launch_error)
        )
    nodeids, declared = gate4_groups.parse_collect(text)
    if not nodeids or (declared is not None and declared != len(nodeids)):
        raise RuntimeError("COLLECT_COUNT_MISMATCH listed=%d declared=%s" % (len(nodeids), declared))
    files = gate4_groups.files_of(nodeids)
    expected_by_file = {}
    for nid in nodeids:
        fname = gate4_groups.NODEID.match(nid).group("file")
        expected_by_file[fname] = expected_by_file.get(fname, 0) + 1
    t_path = os.path.join(str(repo_root), "scripts", "gate4_timings.json") if timings_path is None else str(timings_path)
    timings, _note = gate4_groups.load_timings(t_path)
    _p1, shards, loads = gate4_groups.plan_groups(files, timings, shard_count, sequential=())
    return {
        "collected_total": len(nodeids),
        "expected_by_file": expected_by_file,
        "shards": shards,
        "loads": loads,
        "plan_sha256": _compute_plan_sha256(shard_count, shards, expected_by_file),
    }


def _case_nodeid(classname, case_name, fname):
    if fname is None:
        return "%s::%s" % (classname, case_name)
    stem = fname.removesuffix(".py").replace("/", ".")
    if classname.startswith(stem + "."):
        cls_part = classname[len(stem) + 1:].replace(".", "::")
        return "%s::%s::%s" % (fname, cls_part, case_name)
    return "%s::%s" % (fname, case_name)


def parse_junit_details(junit_path, files, *, max_failed_chars=MAX_FAILED_NODEIDS_CHARS):
    """Extract JUnit summary counts, per-file durations, skipped details, and bounded failed nodeids."""
    tests, failures, errors, skipped = gate4_groups.read_junit(junit_path)
    by_file, unmapped = gate4_groups.read_junit_files(junit_path, files)
    root = ET.parse(junit_path).getroot()
    per_file_sec = {}
    skipped_items = []
    failed_set = set()
    failed_raw_count = 0
    for case in root.iter("testcase"):
        classname = case.attrib.get("classname", "")
        case_name = case.attrib.get("name", "")
        fname = gate4_groups.classname_file(classname, files)
        if fname is not None:
            raw_time = case.attrib.get("time", "0")
            try:
                sec = max(0.0, float(raw_time))
            except ValueError:
                sec = 0.0
            per_file_sec[fname] = per_file_sec.get(fname, 0.0) + sec
        nid = _case_nodeid(classname, case_name, fname)
        skip_el = case.find("skipped")
        if skip_el is not None:
            raw_msg = skip_el.attrib.get("message") or (skip_el.text or "")
            reason = re.sub(r"\s+", " ", raw_msg).strip()[:MAX_SKIP_REASON_LEN]
            skipped_items.append({"nodeid": nid, "reason": reason})
        fail_hits = len(case.findall("failure")) + len(case.findall("error"))
        if fail_hits:
            failed_raw_count += fail_hits
            failed_set.add(nid)
    skipped_items.sort(key=lambda item: (item["nodeid"], item["reason"]))
    failed_nodeids = []
    failed_truncated = False
    used = 0
    for nid in sorted(failed_set):
        cost = len(nid) + 4
        if used + cost > max_failed_chars:
            failed_truncated = True
            break
        failed_nodeids.append(nid)
        used += cost
    return {
        "executed_total": tests,
        "passed": tests - failures - errors - skipped,
        "skipped": skipped,
        "failures": failures,
        "errors": errors,
        "unmapped": unmapped,
        "per_file_counts": {k: by_file[k] for k in sorted(by_file)},
        "per_file_sec": {k: round(per_file_sec[k], 1) for k in sorted(per_file_sec)},
        "skipped_items": skipped_items,
        "failed_nodeids": failed_nodeids,
        "failed_raw_count": failed_raw_count,
        "failed_nodeids_truncated": failed_truncated,
    }


def _probe_is_admin(win):
    if win:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    geteuid = getattr(os, "geteuid", None)
    return None if geteuid is None else (geteuid() == 0)


def probe_env(repo_root, *, runner=run_bounded, out=None, tmp_parent=None, is_windows=None):
    """Print Windows/POSIX runner environment diagnostics without mutating repo."""
    emit = (lambda msg: print(msg, flush=True)) if out is None else out
    win = (os.name == "nt") if is_windows is None else bool(is_windows)
    temp_dir = tmp_parent if tmp_parent is not None else tempfile.gettempdir()
    symlink_ok = False
    symlink_err = None
    work = tempfile.mkdtemp(prefix="hhai-ci-probe-", dir=tmp_parent)
    try:
        src = os.path.join(work, "target.txt")
        dst = os.path.join(work, "link.txt")
        with open(src, "wb") as handle:
            handle.write(b"ok")
        try:
            os.symlink(src, dst)
            symlink_ok = True
        except OSError as exc:
            symlink_err = "%s:%s" % (type(exc).__name__, getattr(exc, "winerror", exc.errno))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    git_res = runner(["git", "config", "--get", "core.autocrlf"], str(repo_root), 15.0, merge_stderr=True)
    git_autocrlf = _decode(git_res.stdout).strip() if git_res.returncode == 0 else "UNSET"
    node_res = runner(["node", "--version"], str(repo_root), 15.0, merge_stderr=True)
    node_ver = _decode(node_res.stdout).strip() if node_res.returncode == 0 else "UNAVAILABLE"
    info = {
        "symlink_create_ok": symlink_ok,
        "symlink_error": symlink_err,
        "git_core_autocrlf": git_autocrlf,
        "is_admin": _probe_is_admin(win),
        "temp_dir": str(temp_dir),
        "node_version": node_ver,
        "python_version": sys.version.split()[0],
    }
    emit("CI_WINDOWS_PROBE " + json.dumps(info, sort_keys=True, ensure_ascii=True))
    return info


def _compact_json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def run_shard(
    repo_root,
    shard_index,
    shard_count,
    output_file=None,
    *,
    github_output=None,
    runner=None,
    collect_timeout=DEFAULT_COLLECT_TIMEOUT,
    pytest_timeout=DEFAULT_PYTEST_TIMEOUT,
    env=None,
    timings_path=None,
    out=None,
    tmp_parent=None,
    python_exe=sys.executable,
):
    """Run one deterministic shard with Gate 4 parity and always emit compact summary JSON."""
    run_fn = run_bounded if runner is None else runner
    emit = (lambda msg: print(msg, flush=True)) if out is None else out
    if not (1 <= shard_index <= shard_count):
        raise ValueError("INVALID_SHARD_INDEX")
    run_env = build_gate4_env(env)
    plan = collect_plan(
        repo_root,
        shard_count,
        runner=run_fn,
        collect_timeout=collect_timeout,
        env=run_env,
        timings_path=timings_path,
        out=out,
        python_exe=python_exe,
    )
    shard_files = plan["shards"][shard_index - 1]
    work = tempfile.mkdtemp(prefix="hhai-ci-shard-%d-" % shard_index, dir=tmp_parent)
    t0 = time.monotonic()
    try:
        junit_path = os.path.join(work, "shard.xml")
        capture_path = os.path.join(work, "shard.out")
        cmd = [
            python_exe,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "--basetemp",
            os.path.join(work, "bt"),
            "--junitxml",
            junit_path,
            "-o",
            "junit_family=xunit2",
            *SHARD_OUTPUT_ARGS,
            *shard_files,
        ]
        res = run_fn(cmd, str(repo_root), pytest_timeout, env=run_env, merge_stderr=True, capture_path=capture_path)
        elapsed_sec = round(time.monotonic() - t0, 1)
        output_text = _decode(res.stdout).rstrip("\n")
        junit_error = None
        try:
            details = parse_junit_details(junit_path, shard_files)
        except ValueError as exc:
            junit_error = str(exc)
            details = {
                "executed_total": 0,
                "passed": 0,
                "skipped": 0,
                "failures": 0,
                "errors": 0,
                "unmapped": 0,
                "per_file_counts": {},
                "per_file_sec": {},
                "skipped_items": [],
                "failed_nodeids": [],
                "failed_raw_count": 0,
                "failed_nodeids_truncated": False,
            }
    finally:
        shutil.rmtree(work, ignore_errors=True)
    summary = {
        "schema_version": 1,
        "shard_index": shard_index,
        "shard_count": shard_count,
        "plan_sha256": plan["plan_sha256"],
        "collected_total": plan["collected_total"],
        "files": shard_files,
        "rc": res.returncode if type(res.returncode) is int else None,
        "timed_out": bool(res.timed_out),
        "launch_error": res.launch_error,
        "junit_error": junit_error,
        "elapsed_sec": elapsed_sec,
        **details,
    }
    compact = _compact_json(summary)
    if output_file is not None:
        with open(output_file, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(compact + "\n")
    if github_output is not None:
        with open(github_output, "a", encoding="utf-8", newline="\n") as handle:
            handle.write("summary=" + compact + "\n")
    if output_text:
        emit(output_text)
    ok = (
        summary["rc"] == 0
        and not summary["timed_out"]
        and not summary["launch_error"]
        and not summary["junit_error"]
        and summary["failures"] == 0
        and summary["errors"] == 0
        and summary["unmapped"] == 0
    )
    emit(
        "CI_WINDOWS_SHARD_RESULT shard=%d/%d status=%s rc=%s timed_out=%s executed=%d skipped=%d failures=%d errors=%d elapsed_sec=%.1f"
        % (
            shard_index,
            shard_count,
            "PASS" if ok else "FAIL",
            summary["rc"],
            summary["timed_out"],
            summary["executed_total"],
            summary["skipped"],
            summary["failures"],
            summary["errors"],
            elapsed_sec,
        )
    )
    if ok:
        return 0, summary
    return (summary["rc"] or 1), summary


def reconcile_shards(
    shard_count,
    raw_summaries,
    *,
    job_results=None,
    repo_root=None,
    verify_collect=False,
    runner=run_bounded,
    collect_timeout=DEFAULT_COLLECT_TIMEOUT,
    env=None,
    timings_path=None,
    out=None,
    python_exe=sys.executable,
):
    """Fail-closed reconciliation across all shards: presence, hash, overlap, counts, and exit status."""
    emit = (lambda msg: print(msg, flush=True)) if out is None else out
    reasons = []
    if shard_count < 1:
        reasons.append("INVALID_SHARD_COUNT")
    if job_results is not None:
        for idx, status in enumerate(job_results, 1):
            if status != "success":
                reasons.append("SHARD_%d_JOB_RESULT_%s" % (idx, status or "MISSING"))
    if len(raw_summaries) != shard_count:
        reasons.append("SUMMARY_COUNT_MISMATCH")
    docs = []
    seen_indices = set()
    for pos, raw in enumerate(raw_summaries, 1):
        if not raw or not str(raw).strip():
            reasons.append("SHARD_%d_SUMMARY_MISSING" % pos)
            continue
        try:
            doc = json.loads(raw)
        except ValueError:
            reasons.append("SHARD_%d_SUMMARY_INVALID_JSON" % pos)
            continue
        if not (isinstance(doc, dict) and _SUMMARY_KEYS <= doc.keys() and doc["schema_version"] == 1 and doc["shard_count"] == shard_count):
            reasons.append("SHARD_%d_SUMMARY_SCHEMA_INVALID" % pos)
            continue
        idx = doc["shard_index"]
        if type(idx) is not int or not (1 <= idx <= shard_count):
            reasons.append("SHARD_%d_INVALID_INDEX" % pos)
            continue
        if idx in seen_indices:
            reasons.append("DUPLICATE_SHARD_INDEX_%d" % idx)
            continue
        seen_indices.add(idx)
        docs.append(doc)
    for idx in sorted(set(range(1, shard_count + 1)) - seen_indices):
        reasons.append("MISSING_SHARD_%d" % idx)
    plan_hashes = {d["plan_sha256"] for d in docs}
    collected_totals = {d["collected_total"] for d in docs}
    if docs and (len(plan_hashes) != 1 or not next(iter(plan_hashes))):
        reasons.append("PLAN_SHA256_MISMATCH")
    if docs and (len(collected_totals) != 1 or type(next(iter(collected_totals))) is not int):
        reasons.append("COLLECTED_TOTAL_MISMATCH")
    seen_files = set()
    combined_counts, combined_sec, skipped_items = {}, {}, []
    failed_nodeids_set, failed_shards = set(), []
    failed_raw_sum = 0
    failed_truncated = False
    executed_sum = skipped_sum = failures_sum = errors_sum = unmapped_sum = 0
    max_shard_sec = 0.0
    for doc in sorted(docs, key=lambda d: d["shard_index"]):
        idx = doc["shard_index"]
        max_shard_sec = max(max_shard_sec, float(doc["elapsed_sec"]))
        for key, code in (("timed_out", "TIMEOUT"), ("launch_error", "LAUNCH_ERROR"), ("junit_error", "JUNIT_ERROR")):
            if doc[key]:
                reasons.append("SHARD_%d_%s" % (idx, code))
        if doc["rc"] != 0:
            reasons.append("SHARD_%d_NONZERO_RC" % idx)
        failures_sum += int(doc["failures"])
        errors_sum += int(doc["errors"])
        skipped_sum += int(doc["skipped"])
        executed_sum += int(doc["executed_total"])
        unmapped_sum += int(doc["unmapped"])
        expected_fail_raw = int(doc["failures"]) + int(doc["errors"])
        f_list = doc["failed_nodeids"]
        f_raw = doc["failed_raw_count"]
        f_trunc = doc["failed_nodeids_truncated"]
        if (
            not isinstance(f_list, list)
            or not all(isinstance(x, str) and x for x in f_list)
            or type(f_raw) is not int
            or f_raw < 0
            or type(f_trunc) is not bool
        ):
            reasons.append("SHARD_%d_FAILED_NODEIDS_INVALID" % idx)
        else:
            if f_trunc:
                reasons.append("SHARD_%d_FAILED_NODEIDS_TRUNCATED" % idx)
                failed_truncated = True
            if f_raw != expected_fail_raw:
                reasons.append("SHARD_%d_FAILED_RAW_COUNT_MISMATCH" % idx)
            if expected_fail_raw > 0 and not f_list:
                reasons.append("SHARD_%d_FAILED_NODEIDS_MISSING" % idx)
            if expected_fail_raw == 0 and f_list:
                reasons.append("SHARD_%d_FAILED_NODEIDS_UNEXPECTED" % idx)
            if expected_fail_raw > 0:
                failed_shards.append(idx)
                failed_raw_sum += f_raw
                failed_nodeids_set.update(f_list)
        if expected_fail_raw > 0:
            reasons.append("SHARD_%d_FAILED_TESTS" % idx)
        for fname in doc["files"]:
            if fname in seen_files:
                reasons.append("FILE_OVERLAP:" + fname)
            seen_files.add(fname)
        for fname, cnt in doc["per_file_counts"].items():
            combined_counts[fname] = combined_counts.get(fname, 0) + int(cnt)
        for fname, sec in doc["per_file_sec"].items():
            combined_sec[fname] = round(combined_sec.get(fname, 0.0) + float(sec), 1)
        skipped_items.extend(doc["skipped_items"])
    if unmapped_sum:
        reasons.append("UNMAPPED_TESTS")
    expected_collected = next(iter(collected_totals)) if len(collected_totals) == 1 else None
    if verify_collect:
        plan = collect_plan(
            REPO_ROOT if repo_root is None else repo_root,
            shard_count,
            runner=runner,
            collect_timeout=collect_timeout,
            env=env,
            timings_path=timings_path,
            out=out,
            python_exe=python_exe,
        )
        expected_collected = plan["collected_total"]
        if len(plan_hashes) != 1 or next(iter(plan_hashes)) != plan["plan_sha256"]:
            reasons.append("VERIFY_COLLECT_PLAN_SHA_MISMATCH")
        if combined_counts != plan["expected_by_file"]:
            reasons.append("FILE_COUNT_MISMATCH")
    if type(expected_collected) is int and executed_sum != expected_collected:
        reasons.append("TOTAL_COUNT_MISMATCH")
    failed_sorted = sorted(failed_nodeids_set)
    emit(
        "CI_WINDOWS_RECONCILE_FAILED total=%d raw=%d truncated=%s shards=%s"
        % (
            len(failed_sorted),
            failed_raw_sum,
            "true" if failed_truncated else "false",
            ",".join(str(i) for i in failed_shards) if failed_shards else "NONE",
        )
    )
    for nid in failed_sorted:
        emit("  FAILED %s" % nid)
    if failed_sorted:
        emit(_format_failed_tests_annotation(failed_sorted))
    skipped_items.sort(key=lambda item: (item["nodeid"], item["reason"]))
    emit("CI_WINDOWS_RECONCILE_SKIPPED total=%d" % skipped_sum)
    for item in skipped_items:
        emit("  SKIPPED %s | %s" % (item["nodeid"], item["reason"]))
    emit(
        "CI_WINDOWS_RECONCILE_TIMINGS max_shard_sec=%.1f per_file=%s"
        % (max_shard_sec, json.dumps(combined_sec, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
    )
    status = "PASS" if not reasons else "FAIL"
    emit(
        "CI_WINDOWS_RECONCILE status=%s shards=%d/%d collected=%s executed=%d skipped=%d failures=%d errors=%d reasons=%s"
        % (
            status,
            len(docs),
            shard_count,
            expected_collected,
            executed_sum,
            skipped_sum,
            failures_sum,
            errors_sum,
            ",".join(reasons) if reasons else "NONE",
        )
    )
    return (0 if status == "PASS" else 1), {
        "status": status,
        "reasons": reasons,
        "collected": expected_collected,
        "executed": executed_sum,
        "skipped": skipped_sum,
        "failures": failures_sum,
        "errors": errors_sum,
        "max_shard_sec": round(max_shard_sec, 1),
        "failed_nodeids": failed_sorted,
        "failed_raw_count": failed_raw_sum,
        "failed_nodeids_truncated": failed_truncated,
        "failed_shards": failed_shards,
    }


def main(argv=None):
    _configure_stdio()
    parser = argparse.ArgumentParser(description="Windows full CI shard helper (G6 first slice).")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_probe = sub.add_parser("probe")
    p_probe.add_argument("--repo", default=REPO_ROOT)
    p_run = sub.add_parser("run")
    p_run.add_argument("--repo", default=REPO_ROOT)
    p_run.add_argument("--shard-index", type=int, required=True)
    p_run.add_argument("--shard-count", type=int, default=4)
    p_run.add_argument("--pytest-timeout", type=float, default=DEFAULT_PYTEST_TIMEOUT)
    p_run.add_argument("--output-file", default=None)
    p_run.add_argument("--github-output", default=None)
    p_rec = sub.add_parser("reconcile")
    p_rec.add_argument("--repo", default=REPO_ROOT)
    p_rec.add_argument("--shard-count", type=int, default=4)
    p_rec.add_argument("--from-env", action="store_true")
    p_rec.add_argument("--summary-file", action="append", default=[])
    p_rec.add_argument("--verify-collect", action="store_true")
    args = parser.parse_args(argv)
    if args.cmd == "probe":
        probe_env(args.repo)
        return 0
    if args.cmd == "run":
        rc, _summary = run_shard(
            args.repo,
            args.shard_index,
            args.shard_count,
            output_file=args.output_file,
            github_output=args.github_output,
            pytest_timeout=args.pytest_timeout,
        )
        return rc
    if args.from_env:
        raw_summaries = [os.environ.get("SHARD_%d_SUMMARY" % i, "") for i in range(1, args.shard_count + 1)]
        job_results = [os.environ.get("SHARD_%d_RESULT" % i, "") for i in range(1, args.shard_count + 1)]
    else:
        raw_summaries = []
        for path in args.summary_file:
            with open(path, "r", encoding="utf-8") as handle:
                raw_summaries.append(handle.read())
        job_results = None
    rc, _result = reconcile_shards(
        args.shard_count,
        raw_summaries,
        job_results=job_results,
        repo_root=args.repo,
        verify_collect=args.verify_collect,
    )
    return rc


if __name__ == "__main__":
    sys.exit(main())

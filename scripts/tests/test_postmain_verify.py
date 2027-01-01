# -*- coding: utf-8 -*-
"""Fast unit & synthetic integration tests for scripts/aud_pipeline.py postmain-verify (TD-031)."""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import os
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import aud_pipeline as ap  # noqa: E402
import batch_runner  # noqa: E402
from test_child_pytest_helper import assert_child_returncode  # noqa: E402

BASE_SHA = "39552e175013fcb87cbea59c4540951974135570"
CAND_SHA = "18bb5b821c786f38b3d7a86d4754ee80ce53101b"
OTHER_SHA = "fb6a223c5b42ec6a71caf5a61fcd4ad075cffdc2"
TASK_ID = "B117-TD162-WARM-BASE-CACHE-R2-261205"
PROMO_ID = "PROMOTE-B117-TD162-WARM-BASE-CACHE-R2-261205"
BRANCH = "batch/b117-td162-warm-base-cache-r2-261205"


@contextlib.contextmanager
def _short_ascii_temp_dir(tmp_path: Path, max_parent_len: int = 35):
    """Create short pure-ASCII temp root outside REPO_ROOT, independent of long caller TEMP/TMP."""
    repo_cf = os.path.realpath(str(REPO_ROOT), strict=False).casefold()
    cands: list[str] = []
    if os.name == "nt":
        for anc in list(tmp_path.parents) + [Path(tmp_path.anchor or "C:\\")]:
            s = str(anc)
            if s.isascii() and len(s) <= max_parent_len and os.path.realpath(s, strict=False).casefold() != repo_cf:
                cands.append(s)
        for env_k in ("PUBLIC", "SystemRoot", "USERPROFILE"):
            v = os.environ.get(env_k)
            if env_k == "SystemRoot" and v:
                v = os.path.join(v, "Temp")
            if v and v.isascii() and len(v) <= max_parent_len:
                cands.append(v)
    else:
        cands.extend(["/tmp", str(tmp_path)])
    cands = sorted(
        (c for c in set(cands) if os.path.isdir(c) and len(c) <= max_parent_len and os.path.realpath(c, strict=False).casefold() != repo_cf),
        key=len,
    )
    for base in cands:
        try:
            with tempfile.TemporaryDirectory(prefix="t31_", dir=base) as td:
                yield td
                return
        except OSError:
            continue
    with tempfile.TemporaryDirectory(prefix="t31_", dir=str(tmp_path)) as td:
        yield td


def _init_postmain_repo(root: Path) -> tuple[str, str]:
    root.mkdir(parents=True, exist_ok=True)
    for args in (
        ["init", "-q", str(root)],
        ["-C", str(root), "config", "user.name", "T"],
        ["-C", str(root), "config", "user.email", "t@e.t"],
        ["-C", str(root), "config", "core.autocrlf", "false"],
    ):
        assert_child_returncode(subprocess.run(["git", *args], capture_output=True), 0)
    (root / ".nvmrc").write_bytes(b"24.21.0\n")
    (root / ".node-lts-version").write_bytes(b"26.13.0\n")
    assert_child_returncode(subprocess.run(["git", "-C", str(root), "add", "."], capture_output=True), 0)
    assert_child_returncode(subprocess.run(["git", "-C", str(root), "commit", "-qm", "base"], capture_output=True), 0)
    b_sha = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    (root / ".nvmrc").write_bytes(b"v24.21.0\n")
    (root / ".node-lts-version").write_bytes(b"v26.13.0\n")
    assert_child_returncode(subprocess.run(["git", "-C", str(root), "add", "."], capture_output=True), 0)
    assert_child_returncode(subprocess.run(["git", "-C", str(root), "commit", "-qm", "cand"], capture_output=True), 0)
    c_sha = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    return b_sha, c_sha


def _prod_prompt_bytes(base_oid: str = BASE_SHA, task_id: str = TASK_ID, branch: str = BRANCH) -> bytes:
    allowed = ["docs/NOTE.md", "docs/fingerprints/exec-latest.json", "docs/governance/execution-record.json"]
    spec = {
        "schema_version": 1, "task_id": task_id, "kind": "production",
        "base_oid": base_oid, "branch": branch, "commit_message": f"{task_id}: test",
        "e24": False, "runner_update": False, "focused": None,
        "start": {"mode": "clean"}, "ops": [],
        "authors": {"docs/NOTE.md": {"sha256": hashlib.sha256(b"hi\n").hexdigest(), "source": {"kind": "block", "name": "DOCS_NOTE_MD"}}},
    }
    plan = {"schema_version": 1, "task_id": task_id, "base_oid": base_oid, "allowed_paths": allowed, "required_paths": allowed}
    return (
        f"<<<BEGIN BATCH_SPEC_JSON>>>\n{json.dumps(spec)}\n<<<END BATCH_SPEC_JSON>>>\n"
        f"<<<BEGIN PLAN_JSON>>>\n{json.dumps(plan)}\n<<<END PLAN_JSON>>>\n"
        f"<<<BEGIN MUST_READ_JSON>>>\n{json.dumps({'schema_version': 1, 'commit': base_oid, 'files': []})}\n<<<END MUST_READ_JSON>>>\n"
        "<<<BEGIN DOCS_NOTE_MD>>>\nhi\n<<<END DOCS_NOTE_MD>>>\n"
    ).encode("utf-8")


def _promo_prompt_bytes(base_oid: str = BASE_SHA, cand_oid: str = CAND_SHA, promo_id: str = PROMO_ID, branch: str = BRANCH) -> bytes:
    spec = {
        "schema_version": 1, "task_id": promo_id, "kind": "promotion",
        "base_oid": base_oid, "candidate_oid": cand_oid, "candidate_branch": branch,
    }
    return (
        f"<<<BEGIN BATCH_SPEC_JSON>>>\n{json.dumps(spec)}\n<<<END BATCH_SPEC_JSON>>>\n"
        f"<<<BEGIN MUST_READ_JSON>>>\n{json.dumps({'schema_version': 1, 'commit': cand_oid, 'files': []})}\n<<<END MUST_READ_JSON>>>\n"
    ).encode("utf-8")


def _real_verify_log(sha: str = CAND_SHA, *, git_kind: str = "linux", mode: str = "valid", other_sha: str = OTHER_SHA) -> bytes:
    git_cmd = '/usr/bin/git' if git_kind == "linux" else '"C:\\Program Files\\Git\\bin\\git.exe"'
    c_sha = other_sha if mode == "old_checkout_new_info" else sha
    lines = []
    if mode != "missing_ref":
        lines.append(f"2026-12-05T07:13:27.7216760Z   ref: {c_sha}")
    if mode not in ("only_info", "only_head_now", "missing_rev_parse"):
        lines.append(f"2026-12-05T07:13:31.0400045Z [command]{git_cmd} rev-parse --verify --quiet {c_sha}^{{object}}")
        lines.append(f"2026-12-05T07:13:31.0400628Z {c_sha}")
    if mode not in ("only_info", "only_head_now", "missing_checkout"):
        lines.append(f"2026-12-05T07:13:31.0405338Z [command]{git_cmd} checkout --progress --force {c_sha}")
    lines.append(f"2026-12-05T07:13:31.1109500Z HEAD is now at {sha[:7]} commit")
    if mode in ("only_info", "old_checkout_new_info"):
        lines.append(f"2026-12-05T07:14:00.0000000Z   [INFO] commit {sha} tracked")
    lines.extend([
        "2026-12-05T07:13:36.1626759Z node: v24.21.0",
        "2026-12-05T07:20:29.1140030Z ALL 5 GATES PASSED",
        "2026-12-05T07:20:33.7878826Z NODE_VERSION_ACTUAL=v26.13.0",
        "2026-12-05T07:27:27.7101269Z ALL 5 GATES PASSED",
    ])
    return ("\n".join(lines) + "\n").encode("utf-8")


def _real_gateway_log(sha: str = CAND_SHA, *, mode: str = "valid", other_sha: str = OTHER_SHA) -> bytes:
    c_sha = other_sha if mode == "old_checkout_new_info" else sha
    lines = [
        f"2026-12-05T07:13:27.3294839Z   ref: {c_sha}",
        f'2026-12-05T07:13:32.3549225Z [command]"C:\\Program Files\\Git\\bin\\git.exe" rev-parse --verify --quiet {c_sha}^{{object}}',
        f'2026-12-05T07:13:32.4820731Z [command]"C:\\Program Files\\Git\\bin\\git.exe" checkout --progress --force {c_sha}',
        f"2026-12-05T07:13:32.7109941Z HEAD is now at {sha[:7]} commit",
        "2026-12-05T07:13:54.2060580Z NODE_VERSION_ACTUAL=v24.21.0",
        "2026-12-05T07:16:00.1670440Z === 61 passed in 124.57s ===",
        "2026-12-05T07:16:08.4781012Z NODE_VERSION_ACTUAL=v26.13.0",
        "2026-12-05T07:18:15.4946299Z === 61 passed in 126.35s ===",
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _make_ci_json(
    *, sha: str = CAND_SHA, run_id: int = 47492934526, attempt: int = 1,
    branch: str = "main", event: str = "push", name: str = "Verify",
    path: str = ".github/workflows/verify.yml", job_override: dict[str, Any] | None = None,
    drop_job_field: str | None = None,
) -> tuple[bytes, bytes]:
    run_obj = {
        "id": run_id, "run_attempt": attempt, "head_sha": sha, "head_branch": branch,
        "event": event, "name": name, "path": path, "status": "completed", "conclusion": "success",
    }
    jobs = []
    for jid, jn in ((101, "verify"), (102, "gateway-windows")):
        j: dict[str, Any] = {
            "id": jid, "name": jn, "run_id": run_id, "run_attempt": attempt,
            "head_sha": sha, "head_branch": branch, "workflow_name": "Verify",
            "status": "completed", "conclusion": "success",
        }
        if jn == "verify" and job_override:
            j.update(job_override)
        if jn == "verify" and drop_job_field:
            j.pop(drop_job_field, None)
        jobs.append(j)
    return json.dumps(run_obj).encode("utf-8"), json.dumps({"total_count": 2, "jobs": jobs}).encode("utf-8")


def _stage_bundle(tmp: Path, *, base_sha: str = BASE_SHA, cand_sha: str = CAND_SHA) -> dict[str, Path]:
    inp = tmp / "inputs"
    inp.mkdir(parents=True, exist_ok=True)
    prod = inp / f"{TASK_ID}-prompt.txt"
    promo = inp / f"{PROMO_ID}-prompt.txt"
    reply = inp / "promote_reply.txt"
    refs = inp / "remote_refs.txt"
    rj, jj = _make_ci_json(sha=cand_sha)
    run_p = inp / "run.json"
    jobs_p = inp / "jobs.json"
    v_p = inp / "verify.log"
    g_p = inp / "gateway.log"
    prod.write_bytes(_prod_prompt_bytes(base_sha))
    promo.write_bytes(_promo_prompt_bytes(base_sha, cand_sha))
    reply.write_bytes(f"CI_RUN phase=postmain run_id=47492934526 attempt=1 event=push branch=main head_sha={cand_sha} verify=success gateway-windows=success\nMAIN {cand_sha} | POST-MAIN CI PASS | S1 NONE\n".encode("utf-8"))
    refs.write_bytes(f"{cand_sha}\tHEAD\n{cand_sha}\trefs/heads/main\n{cand_sha}\trefs/heads/{BRANCH}\n".encode("utf-8"))
    run_p.write_bytes(rj)
    jobs_p.write_bytes(jj)
    v_p.write_bytes(_real_verify_log(cand_sha, git_kind="linux"))
    g_p.write_bytes(_real_gateway_log(cand_sha))
    return {
        "prod_prompt": prod, "promote_prompt": promo, "promote_reply": reply, "remote_refs": refs,
        "run_json": run_p, "jobs_json": jobs_p, "verify_log": v_p, "gateway_log": g_p,
    }


def _patch_subtools(
    monkeypatch: pytest.MonkeyPatch,
    *,
    promoted_sha: str,
    reply_rc: int = 0,
    reply_out: str | None = None,
    reply_to: bool = False,
    ap_rc: int = 0,
    ap_to: bool = False,
    ap_conflict: str | None = None,
    ap_drift_detail: bool = False,
    ap_missing: list[str] | None = None,
    ap_fact_count: int = 18,
    ap_bad_status_only: bool = False,
    ap_bad_r_main_only: bool = False,
    ap_bad_i_run_only: bool = False,
    ap_conflicts_only: list[str] | None = None,
    cap_rc: int = 0,
    cap_to: bool = False,
    cap_match: bool = True,
    cap_count_val: Any = 10,
    cap_declared_val: Any = 10,
    cap2_val: Any = None,
    seen_envs: list[dict[str, str]] | None = None,
) -> None:
    def _fake_rb(cmd, cwd, timeout, env=None, merge_stderr=False):
        sc = " ".join(str(x) for x in cmd)
        if "reply_check.py" in sc:
            if seen_envs is not None and env is not None:
                seen_envs.append(dict(env))
            if reply_to:
                return ap.bounded_process.BoundedResult(None, True, None, b"", b"", "TIMEOUT")
            txt = reply_out if reply_out is not None else (
                f"REPLY_CHECK TASK={PROMO_ID} KIND=promotion OUTCOME=MAIN={promoted_sha}\n"
                "REPLY_CHECK FIELDS=PASS\nREPLY_CHECK EVIDENCE=N/A REASON=NO_S1\nREPLY_CHECK RESULT=PASS\n"
            )
            return ap.bounded_process.BoundedResult(reply_rc, False, None, txt.encode("utf-8"), b"", "NOT_NEEDED")
        if "audit_packet.py" in sc:
            if seen_envs is not None and env is not None:
                seen_envs.append(dict(env))
            if ap_to:
                return ap.bounded_process.BoundedResult(None, True, None, b"", b"", "TIMEOUT")
            cmd_l = list(cmd)
            assert Path(cmd_l[cmd_l.index("--ci") + 1]).is_file()
            out_idx = cmd_l.index("--out") + 1
            fact_ids = (
                "C_FULL_CLONE", "C_PARENT", "C_SUBJECT", "C_PATHS", "C_AUTHOR_HASHES", "C_DIFF_CHECK", "C_EXEC_RECORD",
                "C_SELFCHECK", "R_BRANCH", "R_MAIN", "R_SIBLINGS", "K_CHECK_CONSISTENCY", "K_EXECUTION_RECORD_VERIFY",
                "K_FINGERPRINT_VERIFY", "K_FOCUSED", "I_RUN", "I_JOBS", "I_RAW_MARKERS",
            )[:ap_fact_count]
            facts = [
                {
                    "id": fid,
                    "status": ("CONFLICT" if (fid == ap_conflict or (ap_bad_status_only and fid == "C_PARENT")) else "MATCH"),
                    "detail": (
                        {"at": "base" if (fid == ap_conflict or ap_drift_detail or ap_bad_r_main_only) else "candidate", "expect": "candidate"}
                        if fid == "R_MAIN"
                        else {"branch": BRANCH if (ap_drift_detail or ap_bad_i_run_only) else "main"}
                        if fid == "I_RUN"
                        else {"totals": "10 passed"} if fid == "K_FOCUSED" else {}
                    ),
                }
                for fid in fact_ids
            ]
            doc = {
                "schema_version": 1,
                "facts": facts,
                "summary": {"conflicts": list(ap_conflicts_only) if ap_conflicts_only else ([ap_conflict] if ap_conflict else []), "missing": list(ap_missing or [])},
            }
            Path(cmd_l[out_idx]).write_bytes(json.dumps(doc).encode("utf-8"))
            return ap.bounded_process.BoundedResult(ap_rc, False, None, b"AUDIT_PACKET RESULT\n", b"", "NOT_NEEDED")
        if "cap_count.py" in sc:
            if seen_envs is not None and env is not None:
                seen_envs.append(dict(env))
            if cap_to:
                return ap.bounded_process.BoundedResult(None, True, None, b"", b"", "TIMEOUT")
            doc = {
                "source": "repo",
                "d6": {"count": cap_count_val if cap_match or cap_count_val != 10 else 9, "declared": cap_declared_val, "match": cap_match},
                "cap2": {"count": 3, "target": 20} if cap2_val is None else cap2_val,
            }
            return ap.bounded_process.BoundedResult(cap_rc, False, None, json.dumps(doc).encode("utf-8"), b"", "NOT_NEEDED")
        cp = subprocess.run(list(cmd), cwd=cwd, env=env, capture_output=True, timeout=timeout)
        return ap.bounded_process.BoundedResult(cp.returncode, False, None, cp.stdout, cp.stderr, "NOT_NEEDED")

    monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_rb)


def _cli_args(repo: Path, files: dict[str, Path], temp_dir: str, extra: list[str] = ()) -> list[str]:
    return [
        "postmain-verify", "--repo", str(repo),
        "--prod-prompt", str(files["prod_prompt"]), "--promote-prompt", str(files["promote_prompt"]),
        "--promote-reply", str(files["promote_reply"]), "--remote-refs", str(files["remote_refs"]),
        "--run-json", str(files["run_json"]), "--jobs-json", str(files["jobs_json"]),
        "--verify-log", str(files["verify_log"]), "--gateway-log", str(files["gateway_log"]),
        "--temp-dir", temp_dir, *extra,
    ]


def test_fast_unit_td031_rejects_mismatched_prompt_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """P1 + S1: reject mismatched task_id / kind / base_oid / branch / filename between prod & promote prompts."""
    files = _stage_bundle(tmp_path)
    bind = ap._parse_and_bind_postmain_prompts(files["prod_prompt"], files["promote_prompt"])
    assert bind["promoted_sha"] == CAND_SHA
    assert bind["prod_prompt_sha256"] == hashlib.sha256(files["prod_prompt"].read_bytes()).hexdigest()
    assert bind["promote_prompt_sha256"] == hashlib.sha256(files["promote_prompt"].read_bytes()).hexdigest()
    assert bind["prod_prompt_sha256"] != bind["promote_prompt_sha256"]
    assert batch_runner.promotion_task_for_branch(BRANCH) == PROMO_ID

    bad_name = tmp_path / f"{PROMO_ID}.notes.json"
    bad_name.write_bytes(files["promo_prompt"].read_bytes() if "promo_prompt" in files else files["promote_prompt"].read_bytes())
    with pytest.raises(ap.PipelineError) as exc_nm:
        ap._parse_and_bind_postmain_prompts(files["prod_prompt"], bad_name)
    assert exc_nm.value.reason_code == "POSTMAIN_PROMPT_BINDING_MISMATCH"

    wrong_promo = tmp_path / "PROMOTE-B117-OTHER-R1-261205-prompt.txt"
    wrong_promo.write_bytes(_promo_prompt_bytes(BASE_SHA, CAND_SHA, "PROMOTE-B117-OTHER-R1-261205", "batch/b117-other-r1-261205"))
    with pytest.raises(ap.PipelineError) as exc:
        ap._parse_and_bind_postmain_prompts(files["prod_prompt"], wrong_promo)
    assert exc.value.reason_code == "POSTMAIN_PROMPT_BINDING_MISMATCH" and exc.value.exit_code == ap.EXIT_CHECK_FAIL

    wrong_base = tmp_path / f"{PROMO_ID}-prompt.txt"
    wrong_base.write_bytes(_promo_prompt_bytes(OTHER_SHA, CAND_SHA))
    with pytest.raises(ap.PipelineError) as exc2:
        ap._parse_and_bind_postmain_prompts(files["prod_prompt"], wrong_base)
    assert exc2.value.reason_code == "POSTMAIN_PROMPT_BINDING_MISMATCH"

    # Isolate each cross-spec condition via load_spec mock
    base_prod = {"kind": "production", "task_id": TASK_ID, "base_oid": BASE_SHA, "branch": BRANCH}
    base_promo = {"kind": "promotion", "task_id": PROMO_ID, "base_oid": BASE_SHA, "candidate_branch": BRANCH, "candidate_oid": CAND_SHA}
    for p_over, m_over in (
        ({"kind": "promotion"}, {}),
        ({}, {"kind": "production"}),
        ({}, {"task_id": "PROMOTE-OTHER"}),
        ({}, {"candidate_branch": "batch/other"}),
    ):
        seq = iter([{**base_prod, **p_over}, {**base_promo, **m_over}])
        monkeypatch.setattr(ap.batch_runner, "load_spec", lambda _l, _t: next(seq))
        with pytest.raises(ap.PipelineError) as exc_i:
            ap._parse_and_bind_postmain_prompts(files["prod_prompt"], files["promote_prompt"])
        assert exc_i.value.reason_code == "POSTMAIN_PROMPT_BINDING_MISMATCH"


def test_fast_unit_td031_rejects_ci_pending_and_reply_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """P2 + M3: reply_check rc=2 disambiguates CI_PENDING vs NOT_VERIFIED (both exit 1), timeout/launch exit 3, rc=0 isolated lines."""
    files = _stage_bundle(tmp_path)
    _patch_subtools(monkeypatch, promoted_sha=CAND_SHA, reply_rc=2, reply_out="REPLY_CHECK RESULT=CI_PENDING\n")
    with pytest.raises(ap.PipelineError) as exc:
        ap._run_postmain_reply_check(tmp_path, files["promote_prompt"], files["promote_reply"], promote_task_id=PROMO_ID, promoted_sha=CAND_SHA, env={}, cwd=tmp_path, timeout=10.0)
    assert exc.value.reason_code == "POSTMAIN_REPLY_PENDING" and exc.value.exit_code == ap.EXIT_CHECK_FAIL

    _patch_subtools(monkeypatch, promoted_sha=CAND_SHA, reply_rc=2, reply_out="REPLY_CHECK RESULT=NOT_VERIFIED\n")
    with pytest.raises(ap.PipelineError) as exc2:
        ap._run_postmain_reply_check(tmp_path, files["promote_prompt"], files["promote_reply"], promote_task_id=PROMO_ID, promoted_sha=CAND_SHA, env={}, cwd=tmp_path, timeout=10.0)
    assert exc2.value.reason_code == "POSTMAIN_REPLY_FAILED" and exc2.value.exit_code == ap.EXIT_CHECK_FAIL

    _patch_subtools(monkeypatch, promoted_sha=CAND_SHA, reply_to=True)
    with pytest.raises(ap.PipelineError) as exc3:
        ap._run_postmain_reply_check(tmp_path, files["promote_prompt"], files["promote_reply"], promote_task_id=PROMO_ID, promoted_sha=CAND_SHA, env={}, cwd=tmp_path, timeout=10.0)
    assert exc3.value.reason_code == "POSTMAIN_REPLY_TIMEOUT" and exc3.value.exit_code == ap.EXIT_INTERNAL

    want = f"REPLY_CHECK TASK={PROMO_ID} KIND=promotion OUTCOME=MAIN={CAND_SHA}"
    for r_rc, r_out in (
        (1, f"{want}\nREPLY_CHECK FIELDS=PASS\nREPLY_CHECK RESULT=PASS\n"),
        (0, "REPLY_CHECK FIELDS=PASS\nREPLY_CHECK RESULT=PASS\n"),
        (0, f"{want}\nREPLY_CHECK RESULT=PASS\n"),
        (0, f"{want}\nREPLY_CHECK FIELDS=PASS\n"),
    ):
        _patch_subtools(monkeypatch, promoted_sha=CAND_SHA, reply_rc=r_rc, reply_out=r_out)
        with pytest.raises(ap.PipelineError) as exc4:
            ap._run_postmain_reply_check(tmp_path, files["promote_prompt"], files["promote_reply"], promote_task_id=PROMO_ID, promoted_sha=CAND_SHA, env={}, cwd=tmp_path, timeout=10.0)
        assert exc4.value.reason_code == "POSTMAIN_REPLY_FAILED"

    _patch_subtools(monkeypatch, promoted_sha=CAND_SHA, reply_rc=0, reply_out=f"L0\n{want}\nREPLY_CHECK FIELDS=PASS\nEV\nREPLY_CHECK RESULT=PASS\n")
    ok_res = ap._run_postmain_reply_check(tmp_path, files["promote_prompt"], files["promote_reply"], promote_task_id=PROMO_ID, promoted_sha=CAND_SHA, env={}, cwd=tmp_path, timeout=10.0)
    assert ok_res == {"rc": 0, "lines": [want, "REPLY_CHECK FIELDS=PASS", "EV", "REPLY_CHECK RESULT=PASS"]}


def test_fast_unit_td031_rejects_reply_ci_sha_or_branch_drift() -> None:
    """P3: _extract_reply_postmain_ci rejects candidate-branch, drifted head_sha, 0 matches, or 2 matches."""
    valid_ln = f"CI_RUN phase=postmain run_id=123 attempt=1 event=push branch=main head_sha={CAND_SHA} verify=success gateway-windows=success"
    for bad in (
        "no postmain ci line\n",
        f"{valid_ln}\n{valid_ln}\n",
        f"CI_RUN phase=postmain run_id=123 attempt=1 event=push branch={BRANCH} head_sha={CAND_SHA} verify=success gateway-windows=success\n",
        f"CI_RUN phase=postmain run_id=123 attempt=1 event=push branch=main head_sha={OTHER_SHA} verify=success gateway-windows=success\n",
    ):
        with pytest.raises(ap.PipelineError) as exc:
            ap._extract_reply_postmain_ci(bad, promoted_sha=CAND_SHA)
        assert exc.value.reason_code == "POSTMAIN_REPLY_CI_MISMATCH"


def test_fast_unit_td031_rejects_candidate_branch_ci_run() -> None:
    """P4: Reject candidate branch CI run impersonating post-main."""
    rj, jj = _make_ci_json(branch=BRANCH)
    with pytest.raises(ap.PipelineError) as exc:
        ap._verify_postmain_ci_bindings(
            run_json_bytes=rj, jobs_json_bytes=jj, verify_log_bytes=_real_verify_log(),
            gateway_log_bytes=_real_gateway_log(), expected_nodes=("24.21.0", "26.13.0"),
            promoted_sha=CAND_SHA, reply_ci={"run_id": 47492934526, "run_attempt": 1},
        )
    assert exc.value.reason_code == "POSTMAIN_CI_BRANCH_MISMATCH"


def test_fast_unit_td031_rejects_non_push_ci_event() -> None:
    """P5 + M2: Reject non-push event and wrong workflow name/path (no default fallback)."""
    for kw, want in (
        ({"event": "workflow_dispatch"}, "POSTMAIN_CI_EVENT_MISMATCH"),
        ({"name": "Other"}, "POSTMAIN_CI_WORKFLOW_MISMATCH"),
        ({"name": ""}, "POSTMAIN_CI_WORKFLOW_MISMATCH"),
        ({"path": ".github/workflows/other.yml"}, "POSTMAIN_CI_WORKFLOW_MISMATCH"),
    ):
        rj, jj = _make_ci_json(**kw)
        with pytest.raises(ap.PipelineError) as exc:
            ap._verify_postmain_ci_bindings(
                run_json_bytes=rj, jobs_json_bytes=jj, verify_log_bytes=_real_verify_log(),
                gateway_log_bytes=_real_gateway_log(), expected_nodes=("24.21.0", "26.13.0"),
                promoted_sha=CAND_SHA, reply_ci={"run_id": 47492934526, "run_attempt": 1},
            )
        assert exc.value.reason_code == want


def test_fast_unit_td031_rejects_run_id_or_attempt_mismatch() -> None:
    """P6: Reject run_id or run_attempt mismatch between reply and run.json."""
    for kw in ({"run_id": 999999}, {"attempt": 2}):
        rj, jj = _make_ci_json(**kw)
        with pytest.raises(ap.PipelineError) as exc:
            ap._verify_postmain_ci_bindings(
                run_json_bytes=rj, jobs_json_bytes=jj, verify_log_bytes=_real_verify_log(),
                gateway_log_bytes=_real_gateway_log(), expected_nodes=("24.21.0", "26.13.0"),
                promoted_sha=CAND_SHA, reply_ci={"run_id": 47492934526, "run_attempt": 1},
            )
        assert exc.value.reason_code == "POSTMAIN_CI_RUN_ID_MISMATCH"


def test_fast_unit_td031_rejects_job_splicing_mismatch() -> None:
    """P7 + M2: Reject missing required job metadata or invalid job id; accept jid=1 and ignore non-dict items."""
    rj, jj_ok = _make_ci_json(job_override={"id": 1})
    jj_doc = json.loads(jj_ok.decode("utf-8"))
    jj_doc["jobs"].insert(0, "non-dict-noise")
    _, ci_ex = ap._verify_postmain_ci_bindings(
        run_json_bytes=rj, jobs_json_bytes=json.dumps(jj_doc).encode("utf-8"),
        verify_log_bytes=_real_verify_log(), gateway_log_bytes=_real_gateway_log(),
        expected_nodes=("24.21.0", "26.13.0"), promoted_sha=CAND_SHA,
        reply_ci={"run_id": 47492934526, "run_attempt": 1},
    )
    assert ci_ex["job_ids"] == {"verify": 1, "gateway-windows": 102}

    for kw in (
        {"drop_job_field": "head_sha"},
        {"drop_job_field": "run_attempt"},
        {"drop_job_field": "workflow_name"},
        {"job_override": {"id": True}},
        {"job_override": {"id": 0}},
        {"job_override": {"head_sha": OTHER_SHA}},
        {"job_override": {"run_id": 111}},
        {"job_override": {"head_branch": BRANCH}},
        {"job_override": {"workflow_name": "Other"}},
    ):
        rj, jj = _make_ci_json(**kw)
        with pytest.raises(ap.PipelineError) as exc:
            ap._verify_postmain_ci_bindings(
                run_json_bytes=rj, jobs_json_bytes=jj, verify_log_bytes=_real_verify_log(),
                gateway_log_bytes=_real_gateway_log(), expected_nodes=("24.21.0", "26.13.0"),
                promoted_sha=CAND_SHA, reply_ci={"run_id": 47492934526, "run_attempt": 1},
            )
        assert exc.value.reason_code == "POSTMAIN_CI_JOB_BINDING_MISMATCH"


def test_fast_unit_td031_rejects_stale_raw_log_without_sha() -> None:
    """P8 + M1: Require all 3 exact 40-hex checkout lines; reject [INFO]-only, old checkout, 7-hex only."""
    assert ap._log_has_exact_checkout_sha(_real_verify_log(git_kind="linux"), CAND_SHA)["all_required"] is True
    assert ap._log_has_exact_checkout_sha(_real_verify_log(git_kind="windows"), CAND_SHA)["all_required"] is True
    assert ap._log_has_exact_checkout_sha(_real_gateway_log(), CAND_SHA)["all_required"] is True

    rj, jj = _make_ci_json()
    for bad_mode in ("only_info", "old_checkout_new_info", "only_head_now", "missing_ref", "missing_rev_parse", "missing_checkout"):
        with pytest.raises(ap.PipelineError) as exc:
            ap._verify_postmain_ci_bindings(
                run_json_bytes=rj, jobs_json_bytes=jj,
                verify_log_bytes=_real_verify_log(mode=bad_mode), gateway_log_bytes=_real_gateway_log(),
                expected_nodes=("24.21.0", "26.13.0"), promoted_sha=CAND_SHA, reply_ci={"run_id": 47492934526, "run_attempt": 1},
            )
        assert exc.value.reason_code == "POSTMAIN_CI_LOG_SHA_MISSING"
    # gateway-windows stale checkout also fails even when verify.log is valid
    with pytest.raises(ap.PipelineError) as exc_g:
        ap._verify_postmain_ci_bindings(
            run_json_bytes=rj, jobs_json_bytes=jj,
            verify_log_bytes=_real_verify_log(), gateway_log_bytes=_real_gateway_log(mode="old_checkout_new_info"),
            expected_nodes=("24.21.0", "26.13.0"), promoted_sha=CAND_SHA, reply_ci={"run_id": 47492934526, "run_attempt": 1},
        )
    assert exc_g.value.reason_code == "POSTMAIN_CI_LOG_SHA_MISSING"


def test_fast_unit_td031_rejects_audit_packet_conflict_or_base_main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """P9 + M3: Reject every isolated audit_packet failure condition and map timeout to exit 3."""
    files = _stage_bundle(tmp_path)
    ap_out = tmp_path / "ap.json"
    _patch_subtools(monkeypatch, promoted_sha=CAND_SHA, ap_conflict="R_MAIN")
    with pytest.raises(ap.PipelineError) as exc:
        ap._run_postmain_audit_packet(tmp_path, files["prod_prompt"], CAND_SHA, files["remote_refs"], files["run_json"], tmp_path / "wd", ap_out, env={}, cwd=tmp_path, timeout=10.0)
    assert exc.value.reason_code == "POSTMAIN_AUDIT_PACKET_FAILED" and exc.value.exit_code == ap.EXIT_CHECK_FAIL

    _patch_subtools(monkeypatch, promoted_sha=CAND_SHA, ap_drift_detail=True)
    with pytest.raises(ap.PipelineError) as exc_d:
        ap._run_postmain_audit_packet(tmp_path, files["prod_prompt"], CAND_SHA, files["remote_refs"], files["run_json"], tmp_path / "wd", ap_out, env={}, cwd=tmp_path, timeout=10.0)
    assert exc_d.value.reason_code == "POSTMAIN_AUDIT_PACKET_FAILED" and exc_d.value.exit_code == ap.EXIT_CHECK_FAIL

    for kw in (
        {"ap_rc": 1},
        {"ap_missing": ["C_PARENT"]},
        {"ap_fact_count": 16},
        {"ap_bad_status_only": True},
        {"ap_bad_r_main_only": True},
        {"ap_bad_i_run_only": True},
        {"ap_conflicts_only": ["C_PARENT"]},
    ):
        _patch_subtools(monkeypatch, promoted_sha=CAND_SHA, **kw)
        with pytest.raises(ap.PipelineError) as exc_s:
            ap._run_postmain_audit_packet(tmp_path, files["prod_prompt"], CAND_SHA, files["remote_refs"], files["run_json"], tmp_path / "wd", ap_out, env={}, cwd=tmp_path, timeout=10.0)
        assert exc_s.value.reason_code == "POSTMAIN_AUDIT_PACKET_FAILED"

    _patch_subtools(monkeypatch, promoted_sha=CAND_SHA, ap_to=True)
    with pytest.raises(ap.PipelineError) as exc2:
        ap._run_postmain_audit_packet(tmp_path, files["prod_prompt"], CAND_SHA, files["remote_refs"], files["run_json"], tmp_path / "wd", ap_out, env={}, cwd=tmp_path, timeout=10.0)
    assert exc2.value.reason_code == "POSTMAIN_AUDIT_PACKET_TIMEOUT" and exc2.value.exit_code == ap.EXIT_INTERNAL


def test_fast_unit_td031_rejects_cap_count_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """P10: Reject every isolated cap_count failure condition, allow 0/0, return parsed doc, map timeout exit 3."""
    _patch_subtools(monkeypatch, promoted_sha=CAND_SHA, cap_count_val=0, cap_declared_val=0, cap_match=True)
    zero_doc = ap._run_postmain_cap_count(tmp_path, CAND_SHA, env={}, cwd=tmp_path, timeout=10.0)
    assert zero_doc["d6"]["count"] == 0 and isinstance(zero_doc["cap2"], dict)

    for kw in (
        {"cap_rc": 1},
        {"cap_match": False, "cap_count_val": 9, "cap_declared_val": 9},
        {"cap_match": True, "cap_count_val": True, "cap_declared_val": True},
        {"cap_match": True, "cap_count_val": 9, "cap_declared_val": 10},
        {"cap_match": True, "cap_count_val": -1, "cap_declared_val": -1},
        {"cap2_val": "bad"},
    ):
        _patch_subtools(monkeypatch, promoted_sha=CAND_SHA, **kw)
        with pytest.raises(ap.PipelineError) as exc:
            ap._run_postmain_cap_count(tmp_path, CAND_SHA, env={}, cwd=tmp_path, timeout=10.0)
        assert exc.value.reason_code == "POSTMAIN_CAP_COUNT_MISMATCH" and exc.value.exit_code == ap.EXIT_CHECK_FAIL

    _patch_subtools(monkeypatch, promoted_sha=CAND_SHA, cap_to=True)
    with pytest.raises(ap.PipelineError) as exc2:
        ap._run_postmain_cap_count(tmp_path, CAND_SHA, env={}, cwd=tmp_path, timeout=10.0)
    assert exc2.value.reason_code == "POSTMAIN_CAP_COUNT_TIMEOUT" and exc2.value.exit_code == ap.EXIT_INTERNAL


def test_fast_unit_td031_require_repo_head_fails_on_drift_or_dirty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """P11: --require-repo-head rejects drifted HEAD or dirty worktree; non-strict allows earlier HEAD."""
    repo = tmp_path / "repo"
    b_sha, c_sha = _init_postmain_repo(repo)
    files = _stage_bundle(tmp_path, base_sha=b_sha, cand_sha=c_sha)
    _patch_subtools(monkeypatch, promoted_sha=c_sha)

    assert_child_returncode(subprocess.run(["git", "-C", str(repo), "checkout", "-q", b_sha], capture_output=True), 0)
    with _short_ascii_temp_dir(tmp_path) as td:
        assert ap.main(_cli_args(repo, files, td, ["--require-repo-head"])) == ap.EXIT_CHECK_FAIL
        assert ap.main(_cli_args(repo, files, td)) == ap.EXIT_PASS

        assert_child_returncode(subprocess.run(["git", "-C", str(repo), "checkout", "-q", c_sha], capture_output=True), 0)
        (repo / "dirty.txt").write_bytes(b"x\n")
        assert ap.main(_cli_args(repo, files, td, ["--require-repo-head"])) == ap.EXIT_CHECK_FAIL


def test_fast_unit_td031_cleanup_preserves_nonprefix_young_and_links(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """P12 + S2: Clean only aged hhai-postmain-*; reject hhai-ap-*, young, links, busy rename; verify age > max timeout."""
    assert ap.DEFAULT_POSTMAIN_AUDIT_TIMEOUT + 2 * ap.DEFAULT_POSTMAIN_TOOL_TIMEOUT < ap.DEFAULT_POSTMAIN_CLEANUP_MIN_AGE_SEC
    files = _stage_bundle(tmp_path)
    # Explicit --cleanup-stale-temp without --temp-dir -> exit 2
    args_no_td = [
        "postmain-verify", "--repo", str(tmp_path),
        "--prod-prompt", str(files["prod_prompt"]), "--promote-prompt", str(files["promote_prompt"]),
        "--promote-reply", str(files["promote_reply"]), "--remote-refs", str(files["remote_refs"]),
        "--run-json", str(files["run_json"]), "--jobs-json", str(files["jobs_json"]),
        "--verify-log", str(files["verify_log"]), "--gateway-log", str(files["gateway_log"]),
        "--cleanup-stale-temp",
    ]
    assert ap.main(args_no_td) == ap.EXIT_INVALID_ARGS

    with _short_ascii_temp_dir(tmp_path) as td:
        root = Path(td)
        now = 2_000_000.0
        active = root / "hhai-postmain-active99"
        old_pm = root / "hhai-postmain-old11111"
        young_pm = root / "hhai-postmain-young22"
        old_ap = root / "hhai-ap-old11111111"
        other = root / "user-scratch-dir"
        busy_pm = root / "hhai-postmain-busy3333"
        target_outside = tmp_path / "keep_me"
        target_outside.mkdir()
        (target_outside / "important.txt").write_bytes(b"keep")
        link_pm = root / "hhai-postmain-link4444"
        for d in (active, old_pm, young_pm, old_ap, other, busy_pm):
            d.mkdir()
            (d / "f.txt").write_bytes(b"x")
            os.utime(d, (now - 4000, now - 4000))
        os.utime(young_pm, (now - 100, now - 100))

        link_created = False
        try:
            os.symlink(str(target_outside), str(link_pm), target_is_directory=True)
            link_created = True
        except OSError:
            if os.name == "nt":
                cp = subprocess.run(["cmd", "/c", "mklink", "/J", str(link_pm), str(target_outside)], capture_output=True)
                link_created = cp.returncode == 0
        assert link_created, "symlink or junction must be created in test"

        orig_rename = os.rename

        def _busy_rename(src, dst):
            if Path(src).name == "hhai-postmain-busy3333":
                raise PermissionError("busy handle")
            return orig_rename(src, dst)

        monkeypatch.setattr(os, "rename", _busy_rename)
        res = ap._cleanup_strict_prefix_dirs(root, active_dir=active, min_age_sec=3600.0, now_epoch=now)
        assert res["removed"] == ["hhai-postmain-old11111"]
        assert not old_pm.exists()
        assert active.exists() and (young_pm / "f.txt").is_file()
        assert "hhai-ap-old11111111" in res["skipped_prefix"] and old_ap.exists()
        assert "user-scratch-dir" in res["skipped_prefix"] and other.exists()
        assert "hhai-postmain-link4444" in res["skipped_unsafe"] and (target_outside / "important.txt").is_file()
        assert "hhai-postmain-busy3333" in res["skipped_busy"] and (busy_pm / "f.txt").is_file()


def test_fast_unit_td031_store_stage_cache_forbids_postmain_verify(tmp_path: Path) -> None:
    """P13: store_stage_cache refuses to cache postmain-verify."""
    cdir = tmp_path / "cache"
    k = "a" * 64
    ap.store_stage_cache(cdir, "postmain-verify", k, {"exit_code": 0, "overall_status": "PASS", "tested_tree_oid": "b" * 40})
    assert not (cdir / f"{k}.json").exists()


def test_fast_unit_td031_td133_exhaustive_864_state_matrix() -> None:
    """M3 + TD-133: 2*4*3*6*3*2 = 864 states verify sequential first-failure exit codes."""
    combos = list(itertools.product(
        ("match", "mismatch"),
        ("pass", "ci_pending", "failed", "timeout"),
        ("no_require_match", "require_aligned", "require_drifted_or_dirty"),
        ("valid", "branch_mismatch", "event_mismatch", "run_id_mismatch", "job_mismatch", "log_sha_missing"),
        ("all_match", "conflict_or_missing", "timeout"),
        ("match", "mismatch"),
    ))
    assert len(combos) == 864
    for pb, rs, rp, cs, as_, cps in combos:
        status, rc = ap._evaluate_postmain_verdict(pb, rs, rp, cs, as_, cps)
        all_ok = (pb == "match" and rs == "pass" and rp != "require_drifted_or_dirty" and cs == "valid" and as_ == "all_match" and cps == "match")
        if all_ok:
            assert (status, rc) == ("PASS", 0)
        elif pb != "match":
            assert rc == 1
        elif rs != "pass":
            assert rc == (3 if rs == "timeout" else 1)
        elif rp == "require_drifted_or_dirty":
            assert rc == 1
        elif cs != "valid":
            assert rc == 1
        elif as_ != "all_match":
            assert rc == (3 if as_ == "timeout" else 1)
        else:
            assert rc == 1
    assert ap._evaluate_postmain_verdict("mismatch", "pass", "no_require_match", "valid", "timeout", "match")[1] == 1
    assert ap._evaluate_postmain_verdict("match", "pass", "no_require_match", "valid", "timeout", "match")[1] == 3


def test_fast_unit_td031_valid_outputs_manifest_and_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """S4 + output collision + clean env + zip manifest + 150-char TEMP survival + read-only --repo."""
    with _short_ascii_temp_dir(tmp_path) as short_root:
        sr = Path(short_root)
        long_tmp = sr / ("a" * 60) / ("b" * 90)
        long_tmp.mkdir(parents=True, exist_ok=True)
        assert len(str(long_tmp)) >= 150
        for k in ("TEMP", "TMP", "TMPDIR"):
            monkeypatch.setenv(k, str(long_tmp))
        monkeypatch.setenv("FORCE_COLOR", "1")
        monkeypatch.setenv("PYTEST_ADDOPTS", "-x")
        monkeypatch.setattr(tempfile, "tempdir", None)

        repo = sr / "repo"
        b_sha, c_sha = _init_postmain_repo(repo)
        work = sr / "work"
        files = _stage_bundle(work, base_sha=b_sha, cand_sha=c_sha)
        seen_envs: list[dict[str, str]] = []
        _patch_subtools(monkeypatch, promoted_sha=c_sha, seen_envs=seen_envs)

        out_dir = sr / "out_dir"
        out_zip = sr / "out.zip"
        json_out = sr / "rep.json"
        rc = ap.main(_cli_args(repo, files, str(sr), ["--require-repo-head", "--out-dir", str(out_dir), "--out-zip", str(out_zip), "--json-out", str(json_out)]))
        captured = capsys.readouterr().out.strip().splitlines()
        assert rc == 0 and any(ln.startswith("AUD_PIPELINE sub=postmain-verify status=PASS exit=0 ") for ln in captured)
        rep = json.loads(json_out.read_text(encoding="utf-8"))
        assert rep["authority"] == "MECHANICAL_POSTMAIN_CHECK_NOT_SOLE_VERDICT"
        summary = json.loads((out_dir / "postmain_summary.json").read_text(encoding="utf-8"))
        assert len(summary["inputs"]) == 8
        for lbl, p in files.items():
            assert summary["inputs"][lbl] == {"filename": p.name, "sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "bytes": p.stat().st_size}
        with zipfile.ZipFile(out_zip, "r") as zf:
            names = set(zf.namelist())
            assert {"EVIDENCE_MANIFEST.json", "SHA256SUMS.txt", "postmain_summary.json", "ci_postmain.json"} <= names
        assert seen_envs and all("FORCE_COLOR" not in e and "PYTEST_ADDOPTS" not in e for e in seen_envs)

        # Input collision -> exit 2 without overwriting input
        orig_reply = files["promote_reply"].read_bytes()
        assert ap.main(_cli_args(repo, files, str(sr), ["--json-out", str(files["promote_reply"])])) == ap.EXIT_INVALID_ARGS
        assert files["promote_reply"].read_bytes() == orig_reply
        # Inside --repo -> exit 2
        assert ap.main(_cli_args(repo, files, str(sr), ["--json-out", str(repo / "bad.json")])) == ap.EXIT_INVALID_ARGS
        assert not (repo / "bad.json").exists()


def test_fast_unit_td031_tool_and_atomic_write_edge_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kill mutants in _run_postmain_tool (merge_stderr, launch_error) & _atomic_write_bytes (parents, flush/fsync, return dict)."""
    seen_kw: list[dict[str, Any]] = []

    def _rb_spy(cmd, cwd, timeout, env=None, merge_stderr=False):
        seen_kw.append({"merge_stderr": merge_stderr})
        return ap.bounded_process.BoundedResult(0, False, None, b"ok", b"", "NOT_NEEDED")

    monkeypatch.setattr(ap.bounded_process, "run_bounded", _rb_spy)
    ok_r = ap._run_postmain_tool(["echo"], tmp_path, {}, 5.0, "T_ERR")
    assert ok_r.stdout == b"ok" and seen_kw == [{"merge_stderr": True}]

    monkeypatch.setattr(
        ap.bounded_process, "run_bounded",
        lambda cmd, cwd, timeout, env=None, merge_stderr=False: ap.bounded_process.BoundedResult(None, False, "ENOENT", b"", b"", "NOT_NEEDED"),
    )
    with pytest.raises(ap.PipelineError) as exc:
        ap._run_postmain_tool(["missing"], tmp_path, {}, 5.0, "POSTMAIN_REPLY_TIMEOUT")
    assert exc.value.exit_code == ap.EXIT_INTERNAL and exc.value.reason_code == "POSTMAIN_REPLY_TIMEOUT"

    fsync_sizes: list[int] = []
    orig_fsync = os.fsync

    def _spy_fsync(fd: int) -> None:
        fsync_sizes.append(os.fstat(fd).st_size)
        orig_fsync(fd)

    monkeypatch.setattr(os, "fsync", _spy_fsync)
    nested = tmp_path / "deep" / "sub" / "payload.bin"
    payload = b"hello-td031\n"
    meta = ap._atomic_write_bytes(nested, payload)
    assert nested.read_bytes() == payload
    assert fsync_sizes == [len(payload)]
    assert meta == {"path": str(nested), "sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload)}


def test_fast_unit_td031_cleanup_isolation_and_edges(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kill _cleanup_strict_prefix_dirs edge mutants: min_age, symlink ancestor, now_epoch=None, lstat attrs 0x400 vs 1, boundary < vs <=."""
    root = tmp_path / "clean_root"
    root.mkdir()
    active = root / "hhai-postmain-active00"
    active.mkdir()

    with pytest.raises(ap.PipelineError) as exc_neg:
        ap._cleanup_strict_prefix_dirs(root, active_dir=active, min_age_sec=-0.1)
    assert exc_neg.value.reason_code == "INVALID_CLEANUP_MIN_AGE"

    orig_has_link = ap._has_reparse_or_symlink_ancestor
    monkeypatch.setattr(ap, "_has_reparse_or_symlink_ancestor", lambda p: True if Path(p) == root else orig_has_link(p))
    with pytest.raises(ap.PipelineError) as exc_lnk:
        ap._cleanup_strict_prefix_dirs(root, active_dir=active, min_age_sec=0.0)
    assert exc_lnk.value.reason_code == "REPARSE_OR_SYMLINK_FORBIDDEN"
    monkeypatch.setattr(ap, "_has_reparse_or_symlink_ancestor", orig_has_link)

    now = 2_000_000.0
    reg_file = root / "hhai-postmain-reg1111"
    reg_file.write_bytes(b"reg")
    dir_lnk = root / "hhai-postmain-lnk2222"
    dir_rep = root / "hhai-postmain-rep3333"
    dir_ro = root / "hhai-postmain-ro44444"
    dir_eq = root / "hhai-postmain-eq55555"
    dir_yng = root / "hhai-postmain-yng6666"
    for d in (dir_lnk, dir_rep, dir_ro, dir_eq, dir_yng):
        d.mkdir()
        (d / "x.txt").write_bytes(b"1")

    class _FakeStat:
        def __init__(self, st_mode: int, st_mtime: float, attrs: int | None = None) -> None:
            self.st_mode = st_mode
            self.st_mtime = st_mtime
            if attrs is not None:
                self.st_file_attributes = attrs

    fake_map = {
        "hhai-postmain-lnk2222": _FakeStat(0o120777, now - 5000.0, None),
        "hhai-postmain-rep3333": _FakeStat(0o040755, now - 5000.0, 0x400),
        "hhai-postmain-ro44444": _FakeStat(0o040755, now - 5000.0, 1),
        "hhai-postmain-eq55555": _FakeStat(0o040755, now - 3600.0, None),
        "hhai-postmain-yng6666": _FakeStat(0o040755, now - 3599.0, 0),
    }
    orig_lstat = os.lstat

    def _patched_lstat(p: Any, *args: Any, **kwargs: Any) -> Any:
        if not args and not kwargs:
            nm = Path(p).name
            if Path(p).parent == root and nm in fake_map:
                return fake_map[nm]
        return orig_lstat(p, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _patched_lstat)
    res = ap._cleanup_strict_prefix_dirs(root, active_dir=active, min_age_sec=3600.0, now_epoch=now)
    assert sorted(res["removed"]) == ["hhai-postmain-eq55555", "hhai-postmain-ro44444"]
    assert not dir_ro.exists() and not dir_eq.exists()
    assert not any(p.name.startswith(".del-") for p in root.iterdir())
    assert res["skipped_young"] == ["hhai-postmain-yng6666"] and dir_yng.exists()
    assert sorted(res["skipped_unsafe"]) == ["hhai-postmain-lnk2222", "hhai-postmain-reg1111", "hhai-postmain-rep3333"]

    # Default now_epoch=None with min_age_sec=0.0 cleans aged entries too (mocked clock, Q4)
    fixed_epoch = 1767091200.0
    monkeypatch.setattr(ap.time, "time", lambda: fixed_epoch)
    dir_now = root / "hhai-postmain-now7777"
    dir_now.mkdir()
    (dir_now / "k.txt").write_bytes(b"k")
    os.utime(dir_now, (fixed_epoch - 5.0, fixed_epoch - 5.0))
    res0 = ap._cleanup_strict_prefix_dirs(root, active_dir=active, min_age_sec=0.0)
    assert "hhai-postmain-now7777" in res0["removed"] and not dir_now.exists()


def test_fast_unit_td031_exec_guards_required_args_and_timings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kill _POSTMAIN_ARG_SPECS required flags, _postmain_verify_exec input/output guards, _run_step, _step3 shallow/missing."""
    with _short_ascii_temp_dir(tmp_path) as short_root:
        sr = Path(short_root)
        repo = sr / "repo"
        b_sha, c_sha = _init_postmain_repo(repo)
        work = sr / "work"
        files = _stage_bundle(work, base_sha=b_sha, cand_sha=c_sha)
        _patch_subtools(monkeypatch, promoted_sha=c_sha)

        base_cli = _cli_args(repo, files, str(sr))
        for flag in ("--prod-prompt", "--promote-prompt", "--promote-reply", "--remote-refs", "--run-json", "--jobs-json", "--verify-log", "--gateway-log"):
            idx = base_cli.index(flag)
            trimmed = base_cli[:idx] + base_cli[idx + 2:]
            assert ap.main(trimmed) == ap.EXIT_INVALID_ARGS

        assert ap.main([*base_cli, "--cleanup-min-age-sec", "-0.1"]) == ap.EXIT_INVALID_ARGS
        assert ap.main([*base_cli, "--cleanup-min-age-sec", "0.0"]) == ap.EXIT_PASS

        j_no_td = sr / "no_td.json"
        args_no_td = [
            "postmain-verify", "--repo", str(repo),
            "--prod-prompt", str(files["prod_prompt"]), "--promote-prompt", str(files["promote_prompt"]),
            "--promote-reply", str(files["promote_reply"]), "--remote-refs", str(files["remote_refs"]),
            "--run-json", str(files["run_json"]), "--jobs-json", str(files["jobs_json"]),
            "--verify-log", str(files["verify_log"]), "--gateway-log", str(files["gateway_log"]),
            "--json-out", str(j_no_td),
        ]
        assert ap.main([*args_no_td, "--cleanup-stale-temp"]) == ap.EXIT_INVALID_ARGS
        assert json.loads(j_no_td.read_text(encoding="utf-8"))["overall_status"] == "CLEANUP_REQUIRES_EXPLICIT_TEMP_DIR"

        # Verify default TEMP path without --cleanup-stale-temp keeps aged hhai-postmain-* dir; with --cleanup-stale-temp deletes it
        d_td = sr / "def_td"
        d_td.mkdir()
        stale = d_td / "hhai-postmain-stale999"
        stale.mkdir()
        (stale / "f.txt").write_bytes(b"s")
        fixed_epoch = 1767091200.0
        monkeypatch.setattr(ap.time, "time", lambda: fixed_epoch)
        os.utime(stale, (fixed_epoch - 7200.0, fixed_epoch - 7200.0))
        for k in ("TEMP", "TMP", "TMPDIR"):
            monkeypatch.setenv(k, str(d_td))
        monkeypatch.setattr(tempfile, "tempdir", None)
        assert ap.main(args_no_td) == ap.EXIT_PASS and stale.exists()
        assert ap.main(_cli_args(repo, files, str(d_td), ["--cleanup-stale-temp", "--cleanup-min-age-sec", "60.0"])) == ap.EXIT_PASS
        assert not stale.exists()

        # --json-out existing dir / symlink ancestor -> exit 2
        existing_dir = sr / "exdir"
        existing_dir.mkdir()
        assert ap.main([*base_cli, "--json-out", str(existing_dir)]) == ap.EXIT_INVALID_ARGS
        bad_j = sr / "sym_j" / "r.json"
        bad_j.parent.mkdir()
        orig_lnk = ap._has_reparse_or_symlink_ancestor
        monkeypatch.setattr(ap, "_has_reparse_or_symlink_ancestor", lambda p: True if Path(p) == bad_j else orig_lnk(p))
        assert ap.main([*base_cli, "--json-out", str(bad_j)]) == ap.EXIT_INVALID_ARGS
        monkeypatch.setattr(ap, "_has_reparse_or_symlink_ancestor", orig_lnk)

        # --out-dir collides via postmain_summary.json name inside input set, --out-zip collides or traverses link
        col_dir = sr / "col_dir"
        col_dir.mkdir()
        col_in = col_dir / "postmain_summary.json"
        col_in.write_bytes(files["remote_refs"].read_bytes())
        assert ap.main([*base_cli[:base_cli.index("--remote-refs") + 1], str(col_in), *base_cli[base_cli.index("--remote-refs") + 2:], "--out-dir", str(col_dir)]) == ap.EXIT_INVALID_ARGS
        assert ap.main([*base_cli, "--out-zip", str(files["promote_reply"])]) == ap.EXIT_INVALID_ARGS
        bad_zip = sr / "sym_z" / "p.zip"
        bad_zip.parent.mkdir()
        monkeypatch.setattr(ap, "_has_reparse_or_symlink_ancestor", lambda p: True if Path(p) == bad_zip else orig_lnk(p))
        assert ap.main([*base_cli, "--out-zip", str(bad_zip)]) == ap.EXIT_INVALID_ARGS
        monkeypatch.setattr(ap, "_has_reparse_or_symlink_ancestor", orig_lnk)

        # _step3 shallow & missing commit commit errors
        orig_git = ap._run_git_bounded
        monkeypatch.setattr(ap, "_run_git_bounded", lambda r, args: b"true\n" if args[:2] == ["rev-parse", "--is-shallow-repository"] else orig_git(r, args))
        j_sh = sr / "sh.json"
        assert ap.main([*base_cli, "--json-out", str(j_sh)]) == ap.EXIT_CHECK_FAIL
        assert json.loads(j_sh.read_text(encoding="utf-8"))["overall_status"] == "SHALLOW_REPO"

        def _fail_cat(r, args):
            if args[:1] == ["cat-file"]:
                raise ap.PipelineError(ap.EXIT_CHECK_FAIL, "GIT_FAILED", "missing commit")
            return orig_git(r, args)

        monkeypatch.setattr(ap, "_run_git_bounded", _fail_cat)
        j_cm = sr / "cm.json"
        assert ap.main([*base_cli, "--json-out", str(j_cm)]) == ap.EXIT_CHECK_FAIL
        assert json.loads(j_cm.read_text(encoding="utf-8"))["overall_status"] == "CANDIDATE_NOT_IN_REPO"
        monkeypatch.setattr(ap, "_run_git_bounded", orig_git)

        # Deterministic monotonic clock checks step elapsed_sec (- vs +, round 3) & closeout check presence
        t_vals = iter([100.0, 100.0, 100.0, 100.12349])
        monkeypatch.setattr(ap.time, "monotonic", lambda: next(t_vals, 100.5))
        j_ok = sr / "ok_t.json"
        assert ap.main([*base_cli, "--json-out", str(j_ok)]) == ap.EXIT_PASS
        doc = json.loads(j_ok.read_text(encoding="utf-8"))
        assert [c["name"] for c in doc["checks"]] == [
            "prompt_binding", "reply_check", "repo_alignment", "ci_bindings", "audit_packet", "cap_count", "closeout_stage",
        ]
        assert doc["checks"][0]["elapsed_sec"] == 0.123
        assert doc["checks"][2]["details"] == {"local_head": c_sha, "dirty": False}
        assert doc["elapsed_sec"] == 0.5

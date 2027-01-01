# -*- coding: utf-8 -*-
"""Tests for scripts/aud_pipeline.py (TD-144b / TD-138 / TD-092 / TD-147 / TD-150 / TD-153 / TD-127).

Fast unit tests are placed at the top; slower git/CLI/subprocess integration tests follow at the bottom (TD-153).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import itertools
import json
import os
import subprocess
import sys
import tempfile
from typing import Any
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import aud_pipeline as ap  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_heavy_verify_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HHAI_HEAVY_VERIFY_LOCK", str(tmp_path / "ap_heavy_verify.lock"))
    monkeypatch.setattr(ap.docker_verify, "list_host_processes", lambda **kw: [(os.getpid(), "python pytest")])


def _init_mini_repo(repo: Path, files: dict[str, bytes]) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "core.autocrlf", "false"], check=True)
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "base"], check=True)
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()


def _short_ascii_temp_dir(tmp_path: Path, max_parent_len: int = 35):
    """Create a short pure-ASCII temporary directory outside REPO_ROOT, independent of caller TEMP/TMP."""
    repo_cf = os.path.realpath(str(REPO_ROOT), strict=False).casefold()
    cands: list[str] = []
    if os.name == "nt":
        for anc in tmp_path.parents:
            if anc != anc.parent:
                s = str(anc)
                if s.isascii() and len(s) <= max_parent_len:
                    cands.append(s)
        for p_env in (os.environ.get("PUBLIC"), os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "Temp"), os.environ.get("USERPROFILE")):
            if p_env and p_env.isascii() and len(p_env) <= max_parent_len:
                cands.append(p_env)
        drive_root = Path(tmp_path.anchor or "C:\\")
        if str(drive_root).isascii():
            cands.append(str(drive_root))
    else:
        cands.extend(["/tmp", "/var/tmp"])
    seen: set[str] = set()
    for d in cands:
        key = d.casefold()
        if key in seen or not os.path.isdir(d):
            continue
        seen.add(key)
        d_cf = os.path.realpath(d, strict=False).casefold()
        if d_cf == repo_cf or d_cf.startswith(repo_cf + os.sep.casefold()):
            continue
        try:
            return tempfile.TemporaryDirectory(prefix="ap_", dir=d)
        except OSError:
            continue
    return tempfile.TemporaryDirectory(prefix="ap_")


def _patch_ablate_pytest(mp: pytest.MonkeyPatch, pytest_handler: object) -> None:
    """Isolate git clone/git commands and route child pytest calls to pytest_handler (no launcher aliasing)."""
    mp.setattr(
        ap,
        "_clone_isolated",
        lambda src, dst, td, *a: subprocess.run(
            ["git", "--no-optional-locks", "clone", "-q", "-c", "core.autocrlf=false", "--no-local", str(src), str(dst)],
            check=True,
        ),
    )
    mp.setattr(ap, "_run_git_bounded", lambda cwd, args, timeout=120.0: subprocess.check_output(["git", "--no-optional-locks", "-C", str(cwd), *args]))
    mp.setattr(ap.bounded_process, "run_bounded", pytest_handler)


# --- Fast In-Memory / Local Unit Tests (placed first per TD-153 (1)) ---


def _build_stage_fixture(
    root: Path,
    *,
    task_id: str = "B117-TEST-R1-261203",
    base_oid: str = "a" * 40,
    e24: bool = True,
    e24_evidence: object = "e24_discover.json",
    create_e24_in_pb: bool = True,
    create_e24_near_def: bool = False,
    structured_authors: bool = False,
    authors_dir_name: str = "authored",
) -> dict[str, Any]:
    pb_out = root / "pb_out"
    pb_out.mkdir(parents=True, exist_ok=True)
    meta_dir = root / "meta"
    meta_dir.mkdir(parents=True, exist_ok=True)

    f1_bytes = b"def alpha():\n    return 1\n"
    f2_bytes = b"def beta():\n    return 2\n"
    s1 = hashlib.sha256(f1_bytes).hexdigest()
    s2 = hashlib.sha256(f2_bytes).hexdigest()
    a_root = pb_out / authors_dir_name
    for rel, raw in (("scripts/z_mod.py", f1_bytes), ("scripts/sub/a_mod.py", f2_bytes)):
        fp = a_root / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(raw)

    if structured_authors:
        authors_payload: dict[str, Any] = {
            "task_id": task_id,
            "base_oid": base_oid,
            "authors": [
                {"path": "scripts\\z_mod.py", "sha256": s1.upper()},
                {"path": "scripts/sub/a_mod.py", "sha256": s2},
            ],
        }
    else:
        authors_payload = {"scripts\\z_mod.py": s1.upper(), "scripts/sub/a_mod.py": s2}
    (pb_out / "authors.json").write_bytes((json.dumps(authors_payload, indent=2) + "\n").encode("utf-8"))

    prompt_p = pb_out / f"{task_id}-prompt.txt"
    prompt_p.write_bytes(b"PROMPT BODY\n")
    plan_p = meta_dir / "plan.json"
    plan_p.write_bytes((json.dumps({"task_id": task_id, "base_oid": base_oid, "e24": e24}, indent=2) + "\n").encode("utf-8"))
    defn_p = meta_dir / "definition.json"
    defn_obj: dict[str, Any] = {"schema_version": 1, "task_id": task_id, "base_oid": base_oid, "e24": e24}
    if e24_evidence is not None:
        defn_obj["e24_evidence"] = e24_evidence
    defn_p.write_bytes((json.dumps(defn_obj, indent=2) + "\n").encode("utf-8"))
    patch_p = meta_dir / "author.patch"
    patch_p.write_bytes(b"diff --git a/x b/x\n")

    e24_bytes = (json.dumps({"matches": ["scripts/sub/a_mod.py"]}, indent=2) + "\n").encode("utf-8")
    if create_e24_in_pb:
        (pb_out / "e24_discover.json").write_bytes(e24_bytes)
    if create_e24_near_def and isinstance(e24_evidence, str) and e24_evidence.strip():
        (meta_dir / e24_evidence).write_bytes(e24_bytes)

    return {
        "pb_out": pb_out,
        "plan": plan_p,
        "definition": defn_p,
        "patch": patch_p,
        "prompt": prompt_p,
        "stage_dir": root / "dso_stage",
        "task_id": task_id,
        "base_oid": base_oid,
        "hashes": {"scripts/sub/a_mod.py": s2, "scripts/z_mod.py": s1},
    }


def _make_mini_patch(repo: Path, updates: dict[str, bytes], patch_out: Path) -> Path:
    """Apply file updates temporarily on a mini repo, emit unified LF patch, and restore clean HEAD."""
    created: list[str] = []
    modified: list[str] = []
    for rel, content in updates.items():
        fp = repo / rel
        if fp.exists():
            modified.append(rel)
        else:
            created.append(rel)
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(content)
    for rel in created:
        subprocess.run(["git", "-C", str(repo), "add", "-N", rel], check=True)
    diff_bytes = subprocess.check_output(["git", "-C", str(repo), "diff", "-U3"])
    patch_out.write_bytes(diff_bytes.replace(b"\r\n", b"\n"))
    if created:
        subprocess.run(["git", "-C", str(repo), "reset", "-q", "--", *created], check=True)
        for rel in created:
            (repo / rel).unlink()
    if modified:
        subprocess.run(["git", "-C", str(repo), "checkout", "--", *modified], check=True)
    return patch_out


def _setup_gate1_mocks(
    mp: pytest.MonkeyPatch,
    root: Path,
    *,
    win_ok: bool = True,
    linux_skips: int = 0,
    docker_ok: bool = True,
    host_ok: bool = True,
    parity_diff: str | None = None,
    host_caught_timeout: int = 0,
    docker_caught_timeout: int = 0,
    is_win: bool = True,
) -> dict[str, Any]:
    """Install deterministic in-memory fakes for fast gate1 unit and TD-133 state-machine tests."""
    calls: dict[str, Any] = {"host_called": 0, "docker_called": 0, "matrix_modes": [], "pre_fail": False, "ablate_fail": False, "pack_fail": False}
    repo_d = root / "g1_repo"
    repo_d.mkdir(parents=True, exist_ok=True)
    mp.setattr(ap, "_is_windows", lambda: is_win)
    mp.setattr(ap, "_run_git_bounded", lambda r, a, timeout=120.0: ("b" * 40 + "\n").encode("utf-8"))
    mp.setattr(ap, "validate_external_dir", lambda p, forb, lbl="dir": Path(p).resolve())
    mp.setattr(ap, "ensure_safe_temp_dir", lambda td, forb, max_rel_len=146, label="--temp-dir": ((root / "g1_td"), {"base_len": 10, "outer_len": 60, "inner_len": 100, "limit": 240}))
    (root / "g1_td").mkdir(parents=True, exist_ok=True)
    mp.setattr(ap, "_preflight_lint_exec", lambda ns: {"exit_code": 1 if calls["pre_fail"] else 0, "overall_status": "AST_GUARD_VIOLATION" if calls["pre_fail"] else "PASS", "elapsed_sec": 0.01, "checks": []})
    mp.setattr(ap, "run_declarative_ablations", lambda **kw: {"exit_code": 1 if calls["ablate_fail"] else 0, "overall_status": "ABLATE_SURVIVED" if calls["ablate_fail"] else "PASS", "elapsed_sec": 0.01, "checks": []})

    def _fake_emx(ns: argparse.Namespace) -> dict[str, Any]:
        calls["matrix_modes"].append(ns.mode)
        if ns.mode == "min-env" and is_win and not getattr(ns, "docker_image", None):
            return {"exit_code": 0, "overall_status": "NOT_RUN_PLATFORM", "elapsed_sec": 0.01, "checks": [{"name": "windows_analogue", "status": "PASS" if win_ok else "FAIL"}]}
        if ns.mode in ("docker-linux", "min-env"):
            return {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": [{"name": "docker_linux", "status": "PASS", "details": {"skipped_count": linux_skips}}]}
        return {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": []}

    mp.setattr(ap, "_env_matrix_exec", _fake_emx)
    mp.setattr(ap, "_dso_pack_exec", lambda ns: {"exit_code": 1 if calls["pack_fail"] else 0, "overall_status": "CHECK_FAIL" if calls["pack_fail"] else "PASS", "elapsed_sec": 0.01, "checks": []})
    mp.setattr(ap, "validate_docker_image_ref", lambda ref: {"ref": ref or "img@sha256:" + "0" * 64, "kind": "repo_digest", "repo_digest": ref or "img@sha256:" + "0" * 64, "image_id": None})

    def _fake_docker_dso(**kw: Any) -> dict[str, Any]:
        calls["docker_called"] += 1
        return {
            "rc": 0 if docker_ok else 1,
            "status": "VERIFIED" if docker_ok else "FAILED",
            "canonical_sha256": "c1",
            "content_canonical_sha256": "DIFF_CC" if parity_diff == "content" else "cc1",
            "inputs": {"pack_sha256": "DIFF_IN"} if parity_diff == "inputs" else {"pack_sha256": "pk1"},
            "survived": 0 if docker_ok else 1,
            "caught_timeout": docker_caught_timeout,
            "survived_ids": [] if docker_ok else ["M-1122334455"],
            "elapsed_sec": 0.02,
            "json_path": str(kw.get("out_json_path")) if kw.get("out_json_path") else None,
        }

    def _fake_host_dso(**kw: Any) -> dict[str, Any]:
        calls["host_called"] += 1
        return {
            "rc": 0 if host_ok else 1,
            "status": "VERIFIED" if host_ok else "FAILED",
            "canonical_sha256": "DIFF_CAN" if parity_diff == "canonical" else "c1",
            "content_canonical_sha256": "cc1",
            "inputs": {"pack_sha256": "pk1"},
            "survived": 0 if host_ok else 1,
            "caught_timeout": host_caught_timeout,
            "survived_ids": [],
            "elapsed_sec": 0.02,
            "json_path": str(kw.get("out_json_path")) if kw.get("out_json_path") else None,
        }

    mp.setattr(ap, "_run_docker_dso_verify", _fake_docker_dso)
    mp.setattr(ap, "_run_host_dso_verify", _fake_host_dso)
    calls["repo"] = repo_d
    return calls


def _g1_ns(repo: Path, out_dir: Path, **over: Any) -> argparse.Namespace:
    base = {
        "mode": "full", "repo": str(repo), "base": "HEAD", "task_id": "B117-T-R1-261204",
        "out_zip": str(out_dir / "final.zip"), "out_dir": str(out_dir), "stage_dir": None, "pb_out": None,
        "patch": None, "plan": None, "definition": None, "prompt": None, "e24_discover": None, "evidence_files": [],
        "temp_dir": str(out_dir / "td"), "spec_review_ref": None, "spec_file_sha256": None, "closed_loop_exempt": None,
        "test_files": ["scripts/tests/test_a.py"], "fast_tests": None, "tests": ["scripts/tests/test_a.py"],
        "docker_image": "img@sha256:" + "1" * 64, "deps_volume": None, "prepare_deps_volume": False,
        "max_mutants": 400, "qualnames": (), "test_map": None, "baseline_max_sec": 120.0,
        "baseline_probe_timeout": 180.0, "mutate_test_cmd": None, "accept": None, "ablate_spec": None,
        "zip_entry_time": "fixed", "dso_verify_timeout": 100.0, "require_delivery_ready": False,
        "allow_linux_skips_reason": None, "forbid_linux_skips": False, "json_out": None,
    }
    base.update(over)
    return argparse.Namespace(**base)


def _wf_make_run_bytes(
    sha: str,
    *,
    run_id: Any = 9001,
    branch: str = "main",
    name: str = "Windows Full Tests",
    path: str = ".github/workflows/windows-full.yml",
    event: str = "push",
    attempt: Any = 1,
    status: str = "completed",
    conclusion: str = "success",
) -> bytes:
    obj = {
        "id": run_id, "name": name, "path": path, "event": event,
        "head_branch": branch, "head_sha": sha, "run_attempt": attempt,
        "status": status, "conclusion": conclusion,
    }
    return (json.dumps(obj) + "\n").encode("utf-8")


def _wf_make_log_bytes(
    *,
    status: str = "PASS",
    failed: list[str] | None = None,
    raw: int | None = None,
    failures: int | None = None,
    errors: int = 0,
    truncated: bool = False,
    shards: str | None = None,
    reasons: str | None = None,
) -> bytes:
    flist = list(failed or [])
    raw_n = len(flist) if raw is None else raw
    fail_n = raw_n - errors if failures is None else failures
    sh_s = shards if shards is not None else ("NONE" if not flist else "3,4")
    if reasons is None:
        if status == "PASS":
            rsn_s = "NONE"
        else:
            idx_list = [i for i in sh_s.split(",") if i.isdigit()]
            rsn_s = ",".join(f"SHARD_{i}_{sfx}" for i in idx_list for sfx in ("JOB_RESULT_failure", "NONZERO_RC", "FAILED_TESTS"))
    else:
        rsn_s = reasons
    ts = "2026-12-24T06:27:15.0000000Z "
    rows = [
        f"{ts}CI_WINDOWS_RECONCILE_FAILED total={len(flist)} raw={raw_n} truncated={'true' if truncated else 'false'} shards={sh_s}",
        *[f"{ts}  FAILED {n}" for n in flist],
        f"{ts}CI_WINDOWS_RECONCILE status={status} shards=4/4 collected=4375 executed=4375 skipped=16 failures={fail_n} errors={errors} reasons={rsn_s}",
    ]
    return ("\n".join(rows) + "\n").encode("utf-8")


def _wf_init_reg_repo(tmp_path: Path, causes: list[dict[str, Any]]) -> tuple[Path, str]:
    repo = tmp_path / "wf_repo"
    sha = _init_mini_repo(repo, {
        "docs/governance/s1-registry.json": (json.dumps({"schema": 2, "causes": causes}) + "\n").encode("utf-8"),
        ".nvmrc": b"24.21.0\n",
        ".node-lts-version": b"26.13.0\n",
    })
    return repo, sha


def test_fast_unit_wf_all_verdicts_b2_nb2_nb4_nb5(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    open_4 = [
        "scripts/tests/test_d5_td037_harden.py::test_1",
        "scripts/tests/test_d5_td037_harden.py::test_2",
        "scripts/tests/test_d5_td037_harden.py::test_3",
        "scripts/tests/test_draft_precheck.py::test_c3",
    ]
    fixed_1 = ["scripts/tests/test_old_fixed.py::test_reg"]
    causes = [
        {"id": "S1C-031", "status": "planned", "failedNodeids": open_4[:3]},
        {"id": "S1C-032", "status": "planned", "failedNodeids": open_4[3:]},
        {"id": "S1C-030", "status": "fixed", "failedNodeids": fixed_1},
        {"id": "S1C-029", "status": "fixed", "failedNodeids": [open_4[0]]},
    ]
    fake_repo = tmp_path / "wf_repo"
    sha = "a" * 40
    state: dict[str, bytes | None] = {
        "reg": (json.dumps({"schema": 2, "causes": causes}) + "\n").encode("utf-8"),
    }

    def fake_git(repo_arg: Path, args: list[str], **_kwargs: Any) -> bytes:
        assert repo_arg == fake_repo
        if args == ["show", f"{sha}:docs/governance/s1-registry.json"]:
            if state["reg"] is None:
                raise ap.PipelineError(ap.EXIT_CHECK_FAIL, "GIT_FAILED", "missing")
            return state["reg"]
        if args == ["show", "-s", "--format=%cs", sha]:
            return b"2026-12-24\n"
        raise AssertionError(f"unexpected git args: {args}")

    monkeypatch.setattr(ap, "_run_git_bounded", fake_git)

    # WF_PASS (main + candidate)
    det_p, dr_p = ap._evaluate_windows_full(
        fake_repo, promoted_sha=sha, task_id="T1",
        main_run_bytes=_wf_make_run_bytes(sha, run_id=1),
        main_log_bytes=_wf_make_log_bytes(status="PASS"),
        cand_run_bytes=_wf_make_run_bytes(sha, run_id=2, branch="batch/t1"),
        cand_log_bytes=_wf_make_log_bytes(status="PASS"),
    )
    assert det_p["verdict"] == "WF_PASS" and det_p["d6_reset_required"] is False and dr_p is None
    assert det_p["runs"][0]["reasons"] == [] and det_p["runs"][1]["reasons"] == []

    # Half-pair candidate args to _evaluate_windows_full are ignored (only main evaluated)
    for half_cr, half_cl in (
        (_wf_make_run_bytes(sha, run_id=2, branch="batch/t1"), None),
        (None, _wf_make_log_bytes(status="PASS")),
    ):
        det_h, dr_h = ap._evaluate_windows_full(
            fake_repo, promoted_sha=sha, task_id="T1",
            main_run_bytes=_wf_make_run_bytes(sha, run_id=1),
            main_log_bytes=_wf_make_log_bytes(status="PASS"),
            cand_run_bytes=half_cr,
            cand_log_bytes=half_cl,
        )
        assert det_h["verdict"] == "WF_PASS" and det_h["candidate_main_same_failures"] is None and dr_h is None

    # Rule b: identical known open failures -> WF_KNOWN_OPEN_NO_RESET, no draft (even if open_4[0] also in fixed cause S1C-029)
    det_b, dr_b = ap._evaluate_windows_full(
        fake_repo, promoted_sha=sha, task_id="T1",
        main_run_bytes=_wf_make_run_bytes(sha, run_id=1, conclusion="failure"),
        main_log_bytes=_wf_make_log_bytes(status="FAIL", failed=open_4, shards="3,4"),
    )
    assert det_b["verdict"] == "WF_KNOWN_OPEN_NO_RESET" and det_b["d6_reset_required"] is False and dr_b is None

    # Rule c: same count (4) but 1 nodeid swapped -> WF_NEW_FAILURE
    swapped = open_4[:3] + ["scripts/tests/test_other.py::test_new"]
    det_c, dr_c = ap._evaluate_windows_full(
        fake_repo, promoted_sha=sha, task_id="T1",
        main_run_bytes=_wf_make_run_bytes(sha, run_id=1, conclusion="failure"),
        main_log_bytes=_wf_make_log_bytes(status="FAIL", failed=swapped, shards="3,4"),
    )
    assert det_c["verdict"] == "WF_NEW_FAILURE" and det_c["d6_reset_required"] is True
    assert det_c["new_failures"] == ["scripts/tests/test_other.py::test_new"]
    assert dr_c is not None and dr_c["schema"] == 2 and dr_c["kind"] == "S1_REGISTRY_DRAFT"
    assert dr_c["candidateOnly"] is True and dr_c["tasks"] == ["T1"] and dr_c["verified"]["date"] == "2026-12-24"
    assert dr_c["newFailures"] == ["scripts/tests/test_other.py::test_new"]
    assert dr_c["fixedRegressions"] == [] and dr_c["infraReasons"] == []
    assert dr_c["confirmed"] is False and dr_c["class"] == "UNCLASSIFIED"

    # Rule d: fixed cause nodeid recurs -> WF_FIXED_REGRESSION
    det_d, dr_d = ap._evaluate_windows_full(
        fake_repo, promoted_sha=sha, task_id="T1",
        main_run_bytes=_wf_make_run_bytes(sha, run_id=1, conclusion="failure"),
        main_log_bytes=_wf_make_log_bytes(status="FAIL", failed=fixed_1, shards="2"),
    )
    assert det_d["verdict"] == "WF_FIXED_REGRESSION" and det_d["d6_reset_required"] is True
    assert det_d["fixed_regressions"] == fixed_1
    assert dr_d is not None and dr_d["schema"] == 2 and dr_d["kind"] == "S1_REGISTRY_DRAFT"
    assert dr_d["candidateOnly"] is True and dr_d["tasks"] == ["T1"] and dr_d["verified"]["date"] == "2026-12-24"
    assert dr_d["newFailures"] == [] and dr_d["fixedRegressions"] == fixed_1 and dr_d["infraReasons"] == []

    # Rule e: identical candidate & main failures -> 1 deduped draft
    det_e, dr_e = ap._evaluate_windows_full(
        fake_repo, promoted_sha=sha, task_id="T1",
        main_run_bytes=_wf_make_run_bytes(sha, run_id=10, conclusion="failure"),
        main_log_bytes=_wf_make_log_bytes(status="FAIL", failed=fixed_1, shards="2"),
        cand_run_bytes=_wf_make_run_bytes(sha, run_id=11, branch="batch/t1", conclusion="failure"),
        cand_log_bytes=_wf_make_log_bytes(status="FAIL", failed=fixed_1, shards="2"),
    )
    assert det_e["candidate_main_same_failures"] is True and dr_e is not None and dr_e["failedNodeids"] == fixed_1

    # NB5: differing candidate & main failures -> union in 1 draft
    extra_f = ["scripts/tests/test_cand_only.py::test_x"]
    det_u, dr_u = ap._evaluate_windows_full(
        fake_repo, promoted_sha=sha, task_id="T1",
        main_run_bytes=_wf_make_run_bytes(sha, run_id=10, conclusion="failure"),
        main_log_bytes=_wf_make_log_bytes(status="FAIL", failed=open_4, shards="3,4"),
        cand_run_bytes=_wf_make_run_bytes(sha, run_id=11, branch="batch/t1", conclusion="failure"),
        cand_log_bytes=_wf_make_log_bytes(status="FAIL", failed=extra_f, shards="1"),
    )
    assert det_u["verdict"] == "WF_NEW_FAILURE" and det_u["candidate_main_same_failures"] is False
    assert dr_u is not None and dr_u["failedNodeids"] == sorted(open_4 + extra_f)
    assert dr_u["schema"] == 2 and dr_u["kind"] == "S1_REGISTRY_DRAFT" and dr_u["candidateOnly"] is True
    assert dr_u["tasks"] == ["T1"] and dr_u["verified"]["date"] == "2026-12-24"
    assert dr_u["newFailures"] == extra_f and dr_u["fixedRegressions"] == [] and dr_u["infraReasons"] == []

    # B2 negative (i): shard 1 timeout with 0 failures -> WF_INFRA_FAILURE (NOT WF_KNOWN_OPEN_NO_RESET)
    det_b2a, dr_b2a = ap._evaluate_windows_full(
        fake_repo, promoted_sha=sha, task_id="T1",
        main_run_bytes=_wf_make_run_bytes(sha, run_id=20, conclusion="failure"),
        main_log_bytes=_wf_make_log_bytes(status="FAIL", failed=[], shards="NONE", reasons="SHARD_1_TIMEOUT,SHARD_1_JUNIT_ERROR,TOTAL_COUNT_MISMATCH"),
    )
    assert det_b2a["verdict"] == "WF_INFRA_FAILURE" and det_b2a["d6_reset_required"] is True and dr_b2a is not None
    assert "SHARD_1_TIMEOUT" in det_b2a["infra_reasons"]
    assert "EMPTY_FAILED_NODEIDS" in det_b2a["infra_reasons"] and "EMPTY_FAILED_NODEIDS" in dr_b2a["infraReasons"]
    assert dr_b2a["schema"] == 2 and dr_b2a["kind"] == "S1_REGISTRY_DRAFT" and dr_b2a["candidateOnly"] is True
    assert dr_b2a["tasks"] == ["T1"] and dr_b2a["verified"]["date"] == "2026-12-24"
    assert dr_b2a["newFailures"] == [] and dr_b2a["fixedRegressions"] == [] and "SHARD_1_TIMEOUT" in dr_b2a["infraReasons"]

    # B2 negative (ii): known 4 failures on shards 3,4 PLUS shard 1 timeout -> WF_INFRA_FAILURE
    mixed_rsn = "SHARD_1_TIMEOUT,SHARD_3_JOB_RESULT_failure,SHARD_3_NONZERO_RC,SHARD_3_FAILED_TESTS,SHARD_4_JOB_RESULT_failure,SHARD_4_NONZERO_RC,SHARD_4_FAILED_TESTS"
    det_b2b, dr_b2b = ap._evaluate_windows_full(
        fake_repo, promoted_sha=sha, task_id="T1",
        main_run_bytes=_wf_make_run_bytes(sha, run_id=21, conclusion="failure"),
        main_log_bytes=_wf_make_log_bytes(status="FAIL", failed=open_4, shards="3,4", reasons=mixed_rsn),
    )
    assert det_b2b["verdict"] == "WF_INFRA_FAILURE" and det_b2b["d6_reset_required"] is True and dr_b2b is not None
    assert dr_b2b["infraReasons"] == ["SHARD_1_TIMEOUT"]

    # NB2: same test body failure + teardown error (failures=1, errors=1, total=1, raw=2) passes parser cleanly
    parsed_nb2 = ap._parse_wf_run_and_log(
        _wf_make_run_bytes(sha, conclusion="failure"),
        _wf_make_log_bytes(status="FAIL", failed=fixed_1, raw=2, failures=1, errors=1, shards="2"),
        promoted_sha=sha,
        is_candidate=False,
    )
    assert parsed_nb2["total"] == 1 and parsed_nb2["raw"] == 2

    # Rule f / NB4 / NB5 WF_UNVERIFIABLE negatives
    bad_pairs = [
        (_wf_make_run_bytes(sha, status="in_progress", conclusion="success"), _wf_make_log_bytes()),
        (_wf_make_run_bytes(sha, run_id=True), _wf_make_log_bytes()),
        (_wf_make_run_bytes(sha, attempt=True), _wf_make_log_bytes()),
        (_wf_make_run_bytes(sha, attempt=2), _wf_make_log_bytes()),
        (json.dumps({"id": 1, "name": "Windows Full Tests", "path": ".github/workflows/windows-full.yml", "event": "push", "head_branch": "main", "head_sha": "0" * 40, "run_attempt": 1, "status": "completed", "conclusion": "success"}).encode(), _wf_make_log_bytes()),
        (_wf_make_run_bytes(sha, branch="batch/wrong"), _wf_make_log_bytes()),
        (_wf_make_run_bytes(sha, name="Other"), _wf_make_log_bytes()),
        (_wf_make_run_bytes(sha, conclusion="cancelled"), _wf_make_log_bytes(status="PASS")),
        (_wf_make_run_bytes(sha, conclusion="cancelled"), _wf_make_log_bytes(status="FAIL", failed=fixed_1, shards="2")),
        (_wf_make_run_bytes(sha, conclusion="failure"), _wf_make_log_bytes(status="FAIL", failed=fixed_1, truncated=True, shards="2")),
        (_wf_make_run_bytes(sha, conclusion="failure"), _wf_make_log_bytes(status="FAIL", failed=fixed_1, raw=9, failures=1, shards="2")),
        (_wf_make_run_bytes(sha), b"no reconcile lines here\n"),
        # Single-violation missing header only / missing reconcile only (guards explicit check without assert)
        (_wf_make_run_bytes(sha), b"2026-12-24T06:27:15.0000000Z CI_WINDOWS_RECONCILE status=PASS shards=4/4 collected=4375 executed=4375 skipped=16 failures=0 errors=0 reasons=NONE\n"),
        (_wf_make_run_bytes(sha), b"2026-12-24T06:27:15.0000000Z CI_WINDOWS_RECONCILE_FAILED total=0 raw=0 truncated=false shards=NONE\n"),
        (_wf_make_run_bytes(sha, conclusion="failure"), _wf_make_log_bytes(status="FAIL", failed=[], shards="2")),
        (b"{bad", _wf_make_log_bytes()),
        (b"[]", _wf_make_log_bytes()),
        (_wf_make_run_bytes(sha, run_id=0), _wf_make_log_bytes()),
        (_wf_make_run_bytes(sha, path=".github/workflows/other.yml"), _wf_make_log_bytes()),
        (_wf_make_run_bytes(sha, event="workflow_dispatch"), _wf_make_log_bytes()),
        (_wf_make_run_bytes(sha), _wf_make_log_bytes(status="PASS") + _wf_make_log_bytes(status="PASS")),
        (_wf_make_run_bytes(sha, conclusion="failure"), _wf_make_log_bytes(status="PASS")),
        (_wf_make_run_bytes(sha, conclusion="success"), _wf_make_log_bytes(status="FAIL", failed=fixed_1, shards="2")),
        (_wf_make_run_bytes(sha, conclusion="failure"), _wf_make_log_bytes(status="FAIL", failed=fixed_1, reasons="NONE", shards="2")),
        (_wf_make_run_bytes(sha, conclusion="failure"), _wf_make_log_bytes(status="FAIL", failed=fixed_1, shards="NONE", reasons="SHARD_1_FAILED_TESTS")),
        (_wf_make_run_bytes(sha, conclusion="failure"), _wf_make_log_bytes(status="FAIL", failed=fixed_1, shards="abc")),
        (_wf_make_run_bytes(sha, conclusion="failure"), _wf_make_log_bytes(status="FAIL", failed=fixed_1, shards="0")),
        (_wf_make_run_bytes(sha, conclusion="failure"), _wf_make_log_bytes(status="FAIL", failed=fixed_1, shards="2,2")),
        (_wf_make_run_bytes(sha, conclusion="failure"), _wf_make_log_bytes(status="FAIL", failed=["scripts/tests/a.py::t", "scripts/tests/a.py::t"], shards="2")),
        (_wf_make_run_bytes(sha, conclusion="failure"), (
            "2026-12-24T06:27:15.0000000Z CI_WINDOWS_RECONCILE_FAILED total=1 raw=1 truncated=false shards=2\n"
            "2026-12-24T06:27:15.0000000Z   FAILED scripts/tests/a.py::t\n"
            "2026-12-24T06:27:15.0000000Z   FAILED scripts/tests/a.py::t\n"
            "2026-12-24T06:27:15.0000000Z CI_WINDOWS_RECONCILE status=FAIL shards=4/4 collected=4375 executed=4375 skipped=16 failures=1 errors=0 reasons=SHARD_2_FAILED_TESTS\n"
        ).encode("utf-8")),
        (_wf_make_run_bytes(sha, conclusion="failure"), _wf_make_log_bytes(status="FAIL", failed=[""], raw=1, failures=1, errors=0, shards="2")),
        (_wf_make_run_bytes(sha, conclusion="failure"), _wf_make_log_bytes(status="FAIL", failed=["scripts/tests/a.py::t "], shards="2")),
        (_wf_make_run_bytes(sha, conclusion="failure"), _wf_make_log_bytes(status="FAIL", failed=fixed_1, raw=1, failures=0, errors=0, shards="2")),
        (_wf_make_run_bytes(sha, conclusion="failure"), _wf_make_log_bytes(status="FAIL", failed=[], raw=1, failures=1, errors=0, shards="NONE", reasons="SHARD_1_FAILED_TESTS")),
        (_wf_make_run_bytes(sha, conclusion="success"), _wf_make_log_bytes(status="PASS", failed=["scripts/tests/a.py::t1"], raw=1, failures=1, errors=0, shards="1", reasons="NONE")),
        (_wf_make_run_bytes(sha, conclusion="success"), _wf_make_log_bytes(status="PASS", failed=["scripts/tests/a.py::t1"], raw=1, failures=0, errors=1, shards="1", reasons="NONE")),
        (_wf_make_run_bytes(sha, conclusion="success"), _wf_make_log_bytes(status="PASS", failed=[], raw=0, failures=1, errors=0, shards="NONE")),
        (_wf_make_run_bytes(sha, conclusion="success"), _wf_make_log_bytes(status="PASS", reasons="SHARD_1_TIMEOUT")),
        (_wf_make_run_bytes(sha, conclusion="success"), b"\xff"),
    ]
    for rb, lb in bad_pairs:
        with pytest.raises(ap.PipelineError) as ei:
            ap._parse_wf_run_and_log(rb, lb, promoted_sha=sha, is_candidate=False)
        assert ei.value.reason_code == "WF_UNVERIFIABLE" and ei.value.exit_code == ap.EXIT_CHECK_FAIL

    # Candidate branch == main or empty must fail WF_UNVERIFIABLE
    for bad_br in ("main", ""):
        with pytest.raises(ap.PipelineError) as ei_cb:
            ap._parse_wf_run_and_log(_wf_make_run_bytes(sha, branch=bad_br), _wf_make_log_bytes(), promoted_sha=sha, is_candidate=True)
        assert ei_cb.value.reason_code == "WF_UNVERIFIABLE"

    # Non-list causes, invalid JSON, non-dict JSON -> WF_UNVERIFIABLE; non-dict/missing-field cause entries skipped safely
    for bad_reg in (b'{"schema":2,"causes":"bad"}\n', b"{bad", b"[]", None):
        state["reg"] = bad_reg
        with pytest.raises(ap.PipelineError) as ei_bc:
            ap._load_promoted_s1_registry(fake_repo, sha)
        assert ei_bc.value.reason_code == "WF_UNVERIFIABLE"

    state["reg"] = json.dumps({"schema": 2, "causes": [
        "x",
        {"id": 1, "status": "planned", "failedNodeids": ["scripts/tests/bad1.py::t"]},
        {"id": "S1C-BAD", "status": "planned", "failedNodeids": "scripts/tests/bad2.py::t"},
        {"id": "S1C-001", "status": "planned", "failedNodeids": [123, "scripts/tests/ok.py::t"]},
    ]}).encode() + b"\n"
    om, fm = ap._load_promoted_s1_registry(fake_repo, sha)
    assert om == {"scripts/tests/ok.py::t": ["S1C-001"]} and fm == {}


def test_fast_unit_wf_postmain_verify_exec_exit_and_draft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """NB5: postmain-verify exits non-zero on WF_NEW_FAILURE/WF_INFRA_FAILURE while writing wf_s1_draft.json."""
    fixed_1 = ["scripts/tests/test_old_fixed.py::test_reg"]
    open_1 = ["scripts/tests/test_d5_td037_harden.py::test_open"]
    repo = tmp_path / "wf_repo"
    repo.mkdir()
    sha = "a" * 40
    reg_bytes = (json.dumps({"schema": 2, "causes": [
        {"id": "S1C-030", "status": "fixed", "failedNodeids": fixed_1},
        {"id": "S1C-031", "status": "planned", "failedNodeids": open_1},
    ]}) + "\n").encode("utf-8")

    def fake_git(repo_arg: Path, args: list[str], **_kwargs: Any) -> bytes:
        assert repo_arg == repo
        if args == ["rev-parse", "--is-shallow-repository"]:
            return b"false\n"
        if args == ["cat-file", "-t", f"{sha}^{{commit}}"]:
            return b"commit\n"
        if args == ["rev-parse", "HEAD"]:
            return f"{sha}\n".encode("utf-8")
        if args == ["status", "--porcelain=v1", "--untracked-files=all", "-z"]:
            return b""
        if args == ["show", f"{sha}:.nvmrc"]:
            return b"24.21.0\n"
        if args == ["show", f"{sha}:.node-lts-version"]:
            return b"26.13.0\n"
        if args == ["show", f"{sha}:docs/governance/s1-registry.json"]:
            return reg_bytes
        if args == ["show", "-s", "--format=%cs", sha]:
            return b"2026-12-24\n"
        raise AssertionError(f"unexpected git args: {args}")

    dummy = tmp_path / "dummy.txt"
    dummy.write_bytes(b"x\n")
    wf_run = tmp_path / "wf_run.json"
    wf_log = tmp_path / "wf_rec.log"
    wf_run.write_bytes(_wf_make_run_bytes(sha, conclusion="failure"))
    wf_log.write_bytes(_wf_make_log_bytes(status="FAIL", failed=fixed_1, shards="2"))
    out_dir = tmp_path / "pm_out"
    out_dir.mkdir()

    monkeypatch.setattr(ap, "_run_git_bounded", fake_git)
    monkeypatch.setattr(ap, "_parse_and_bind_postmain_prompts", lambda *a: {"task_id": "T1", "promote_task_id": "PROMOTE-T1", "base_oid": sha, "promoted_sha": sha})
    monkeypatch.setattr(ap, "_run_postmain_reply_check", lambda *a, **k: {"reply_ci": {"run_id": 1, "run_attempt": 1}})
    monkeypatch.setattr(ap, "_extract_reply_postmain_ci", lambda *a, **k: {"run_id": 1, "run_attempt": 1})
    monkeypatch.setattr(ap, "_verify_postmain_ci_bindings", lambda **k: ({}, {}))
    monkeypatch.setattr(ap, "_run_postmain_audit_packet", lambda *a, **k: {"packet": {}, "k_focused": None})
    monkeypatch.setattr(ap, "_run_postmain_cap_count", lambda *a, **k: {"d6": {"match": True, "count": 0, "declared": 0}, "cap2": {}})

    def _run_with_fixed_clock(ns_obj: argparse.Namespace) -> dict[str, Any]:
        tick = {"val": 100.0}

        def _mono() -> float:
            cur = tick["val"]
            tick["val"] = cur + 0.1111
            return cur

        with monkeypatch.context() as mp:
            mp.setattr(ap.time, "monotonic", _mono)
            return ap._postmain_verify_exec(ns_obj)

    with _short_ascii_temp_dir(tmp_path) as td:
        ns = ap.build_parser().parse_args([
            "postmain-verify", "--repo", str(repo),
            "--prod-prompt", str(dummy), "--promote-prompt", str(dummy),
            "--promote-reply", str(dummy), "--remote-refs", str(dummy),
            "--run-json", str(dummy), "--jobs-json", str(dummy),
            "--verify-log", str(dummy), "--gateway-log", str(dummy),
            "--wf-run-json", str(wf_run), "--wf-reconcile-log", str(wf_log),
            "--out-dir", str(out_dir), "--temp-dir", td,
        ])
        rep = _run_with_fixed_clock(ns)
    assert rep["exit_code"] == ap.EXIT_CHECK_FAIL
    assert rep["overall_status"] == "WF_FIXED_REGRESSION"
    assert 0.0 < rep["elapsed_sec"] < 10.0
    wf_fail_chk = next(c for c in rep["checks"] if c["name"] == "windows_full")
    assert wf_fail_chk["elapsed_sec"] == 0.111
    draft_path = out_dir / "wf_s1_draft.json"
    assert draft_path.is_file()
    assert json.loads(draft_path.read_text(encoding="utf-8"))["candidateOnly"] is True

    # Default getattr(ns, "require_windows_full", False) when attribute absent and no --wf-* args
    with _short_ascii_temp_dir(tmp_path) as td:
        ns_nowf = ap.build_parser().parse_args([
            "postmain-verify", "--repo", str(repo),
            "--prod-prompt", str(dummy), "--promote-prompt", str(dummy),
            "--promote-reply", str(dummy), "--remote-refs", str(dummy),
            "--run-json", str(dummy), "--jobs-json", str(dummy),
            "--verify-log", str(dummy), "--gateway-log", str(dummy),
            "--temp-dir", td,
        ])
        delattr(ns_nowf, "require_windows_full")
        rep_nowf = ap._postmain_verify_exec(ns_nowf)
    assert rep_nowf["exit_code"] == ap.EXIT_PASS and not any(c["name"] == "windows_full" for c in rep_nowf["checks"])

    # Incomplete --wf-* flags (require-only, run-only, log-only) fail closed with WF_UNVERIFIABLE
    for extra_args in (
        ["--require-windows-full"],
        ["--wf-run-json", str(wf_run)],
        ["--wf-reconcile-log", str(wf_log)],
    ):
        with _short_ascii_temp_dir(tmp_path) as td:
            ns_inc = ap.build_parser().parse_args([
                "postmain-verify", "--repo", str(repo),
                "--prod-prompt", str(dummy), "--promote-prompt", str(dummy),
                "--promote-reply", str(dummy), "--remote-refs", str(dummy),
                "--run-json", str(dummy), "--jobs-json", str(dummy),
                "--verify-log", str(dummy), "--gateway-log", str(dummy),
                *extra_args, "--temp-dir", td,
            ])
            rep_inc = ap._postmain_verify_exec(ns_inc)
        assert rep_inc["exit_code"] == ap.EXIT_CHECK_FAIL and rep_inc["overall_status"] == "WF_UNVERIFIABLE", extra_args

    # Half candidate args fail closed with WF_UNVERIFIABLE
    with _short_ascii_temp_dir(tmp_path) as td:
        ns_half = ap.build_parser().parse_args([
            "postmain-verify", "--repo", str(repo),
            "--prod-prompt", str(dummy), "--promote-prompt", str(dummy),
            "--promote-reply", str(dummy), "--remote-refs", str(dummy),
            "--run-json", str(dummy), "--jobs-json", str(dummy),
            "--verify-log", str(dummy), "--gateway-log", str(dummy),
            "--wf-run-json", str(wf_run), "--wf-reconcile-log", str(wf_log),
            "--wf-candidate-run-json", str(wf_run), "--temp-dir", td,
        ])
        rep_half = ap._postmain_verify_exec(ns_half)
    assert rep_half["exit_code"] == ap.EXIT_CHECK_FAIL and rep_half["overall_status"] == "WF_UNVERIFIABLE"

    # WF_PASS exits 0, records windows_full check & postmain_summary.json, and writes no draft
    out_pass = tmp_path / "pm_pass"
    out_pass.mkdir()
    wf_pass_run = tmp_path / "wf_pass_run.json"
    wf_pass_log = tmp_path / "wf_pass.log"
    wf_pass_run.write_bytes(_wf_make_run_bytes(sha, conclusion="success"))
    wf_pass_log.write_bytes(_wf_make_log_bytes(status="PASS"))
    with _short_ascii_temp_dir(tmp_path) as td:
        ns_pass = ap.build_parser().parse_args([
            "postmain-verify", "--repo", str(repo),
            "--prod-prompt", str(dummy), "--promote-prompt", str(dummy),
            "--promote-reply", str(dummy), "--remote-refs", str(dummy),
            "--run-json", str(dummy), "--jobs-json", str(dummy),
            "--verify-log", str(dummy), "--gateway-log", str(dummy),
            "--wf-run-json", str(wf_pass_run), "--wf-reconcile-log", str(wf_pass_log),
            "--out-dir", str(out_pass), "--temp-dir", td,
        ])
        rep_pass = _run_with_fixed_clock(ns_pass)
    assert rep_pass["exit_code"] == ap.EXIT_PASS and rep_pass["overall_status"] == "PASS"
    wf_pass_chk = next(c for c in rep_pass["checks"] if c["name"] == "windows_full")
    assert wf_pass_chk["status"] == "PASS" and wf_pass_chk["reason_code"] == "WF_PASS" and wf_pass_chk["elapsed_sec"] == 0.111
    assert not (out_pass / "wf_s1_draft.json").exists()
    assert json.loads((out_pass / "postmain_summary.json").read_text(encoding="utf-8"))["windows_full"]["verdict"] == "WF_PASS"

    # WF_KNOWN_OPEN_NO_RESET exits 0 without writing a draft
    out_known = tmp_path / "pm_known"
    out_known.mkdir()
    wf_known_run = tmp_path / "wf_known_run.json"
    wf_known_log = tmp_path / "wf_known.log"
    wf_known_run.write_bytes(_wf_make_run_bytes(sha, conclusion="failure"))
    wf_known_log.write_bytes(_wf_make_log_bytes(status="FAIL", failed=open_1, shards="3"))
    with _short_ascii_temp_dir(tmp_path) as td:
        ns_known = ap.build_parser().parse_args([
            "postmain-verify", "--repo", str(repo),
            "--prod-prompt", str(dummy), "--promote-prompt", str(dummy),
            "--promote-reply", str(dummy), "--remote-refs", str(dummy),
            "--run-json", str(dummy), "--jobs-json", str(dummy),
            "--verify-log", str(dummy), "--gateway-log", str(dummy),
            "--wf-run-json", str(wf_known_run), "--wf-reconcile-log", str(wf_known_log),
            "--out-dir", str(out_known), "--temp-dir", td,
        ])
        rep_known = _run_with_fixed_clock(ns_known)
    assert rep_known["exit_code"] == ap.EXIT_PASS and rep_known["overall_status"] == "PASS"
    wf_known_chk = next(c for c in rep_known["checks"] if c["name"] == "windows_full")
    assert wf_known_chk["status"] == "PASS" and wf_known_chk["reason_code"] == "WF_KNOWN_OPEN_NO_RESET" and wf_known_chk["elapsed_sec"] == 0.111
    assert not (out_known / "wf_s1_draft.json").exists()
    assert json.loads((out_known / "postmain_summary.json").read_text(encoding="utf-8"))["windows_full"]["verdict"] == "WF_KNOWN_OPEN_NO_RESET"

    # FAIL without --out-dir still returns WF_FIXED_REGRESSION non-zero with draft in check details
    with _short_ascii_temp_dir(tmp_path) as td:
        ns_nodir = ap.build_parser().parse_args([
            "postmain-verify", "--repo", str(repo),
            "--prod-prompt", str(dummy), "--promote-prompt", str(dummy),
            "--promote-reply", str(dummy), "--remote-refs", str(dummy),
            "--run-json", str(dummy), "--jobs-json", str(dummy),
            "--verify-log", str(dummy), "--gateway-log", str(dummy),
            "--wf-run-json", str(wf_run), "--wf-reconcile-log", str(wf_log),
            "--temp-dir", td,
        ])
        rep_nodir = ap._postmain_verify_exec(ns_nodir)
    assert rep_nodir["exit_code"] == ap.EXIT_CHECK_FAIL and rep_nodir["overall_status"] == "WF_FIXED_REGRESSION"
    wf_chk = next(c for c in rep_nodir["checks"] if c["name"] == "windows_full")
    assert wf_chk["details"]["draft"]["candidateOnly"] is True and "draft_path" not in wf_chk["details"]


def test_fast_unit_wf_git_show_ignores_dirty_worktree(tmp_path: Path) -> None:
    repo, sha = _wf_init_reg_repo(tmp_path, [{"id": "S1C-031", "status": "planned", "failedNodeids": ["scripts/tests/a.py::t1"]}])
    (repo / "docs/governance/s1-registry.json").write_bytes(b'{"schema":2,"causes":[]}\n')
    open_map, fixed_map = ap._load_promoted_s1_registry(repo, sha)
    assert open_map == {"scripts/tests/a.py::t1": ["S1C-031"]} and fixed_map == {}
    with pytest.raises(ap.PipelineError) as ei:
        ap._load_promoted_s1_registry(repo, "0" * 40)
    assert ei.value.reason_code == "WF_UNVERIFIABLE"


def test_fast_unit_repo_ast_guards_all_outcomes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests #9, #10, #11, #12, #18: exact nodeids, rc=4/rc=5/count mismatch/missing/timeout/violation."""
    assert ap.DEFAULT_AST_GUARD_TIMEOUT == 120.0
    assert len(ap.FULL_REPO_AST_GUARD_SPECS) == 4
    labels = [sp[0] for sp in ap.FULL_REPO_AST_GUARD_SPECS]
    assert labels == ["gate_runner_ast", "child_pytest_ast", "gov_literal_ast", "ps1_pure_ascii"]
    for _lbl, _rel, nids in ap.FULL_REPO_AST_GUARD_SPECS:
        assert nids and all("::" in nid for nid in nids)

    # Direct _parse_pytest_passed_and_skipped checks (no summary / skipped-only summary)
    assert ap._parse_pytest_passed_and_skipped("no summary here") == (0, 0)
    assert ap._parse_pytest_passed_and_skipped("2 skipped in 0.10s\n") == (0, 2)

    # Direct _list_base_present_files checks (GIT_* scrubbing, prompt=0, merge_stderr, failure -> set())
    monkeypatch.setenv("GIT_DIR", "/bad_inherited_git_dir")
    monkeypatch.setenv("KEEP_ME_KEY", "1")
    seen_ls: list[dict[str, Any]] = []

    def _ls_ok(cmd, cwd, timeout, env=None, merge_stderr=False):
        seen_ls.append({"env": dict(env or {}), "merge_stderr": merge_stderr})
        return ap.bounded_process.BoundedResult(0, False, None, b"a\\b.py\n\n", b"", "NOT_NEEDED")

    monkeypatch.setattr(ap.bounded_process, "run_bounded", _ls_ok)
    ls_res = ap._list_base_present_files(tmp_path, "a" * 40, ["a/b.py"])
    assert ls_res == {"a/b.py"}
    assert "GIT_DIR" not in seen_ls[0]["env"]
    assert seen_ls[0]["env"].get("KEEP_ME_KEY") == "1"
    assert seen_ls[0]["env"].get("GIT_TERMINAL_PROMPT") == "0"
    assert seen_ls[0]["merge_stderr"] is True
    for bad_rc, bad_to, bad_err in ((0, False, "ENOENT"), (0, True, None), (1, False, None)):
        monkeypatch.setattr(
            ap.bounded_process, "run_bounded",
            lambda cmd, cwd, timeout, env=None, merge_stderr=False, _r=bad_rc, _t=bad_to, _e=bad_err: (
                ap.bounded_process.BoundedResult(_r, _t, _e, b"x.py\n", b"", "NOT_NEEDED")
            ),
        )
        bad_ls = ap._list_base_present_files(tmp_path, "a" * 40, ["x.py"])
        assert isinstance(bad_ls, set) and bad_ls == set()

    # Build minimal repo with all 4 guard files present
    for _lbl, rel, _nids in ap.FULL_REPO_AST_GUARD_SPECS:
        fp = tmp_path / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(b"def test_stub():\n    pass\n")

    seen_cmds: list[list[str]] = []
    seen_envs: list[dict[str, str]] = []

    def _ok_rb(cmd, cwd, timeout, env=None, merge_stderr=False):
        seen_cmds.append(list(cmd))
        seen_envs.append(dict(env or {}))
        nids_cnt = sum(1 for tok in cmd if "::" in tok)
        assert "-k" not in cmd, "substring -k forbidden by N2"
        assert float(timeout) == 120.0
        assert merge_stderr is True
        return ap.bounded_process.BoundedResult(0, False, None, f"{nids_cnt} passed in 0.12s\n".encode("utf-8"), b"", "NOT_NEEDED")

    # Deterministic monotonic clock checks 3-decimal elapsed rounding on PASS
    monkeypatch.setattr(ap.time, "monotonic", itertools.count(100.0, 0.12349).__next__)
    monkeypatch.setattr(ap.bounded_process, "run_bounded", _ok_rb)
    td_custom = tmp_path / "td_custom"
    res_ok = ap.run_full_repo_ast_guards(tmp_path, temp_dir=td_custom)
    assert res_ok["exit_code"] == ap.EXIT_PASS and len(res_ok["groups"]) == 4
    assert res_ok["elapsed_sec"] == 1.111
    for g, sp in zip(res_ok["groups"], ap.FULL_REPO_AST_GUARD_SPECS):
        assert g["executed_nodeids_count"] == len(sp[2]) == g["expected_nodeids_count"]
        assert g["elapsed_sec"] == 0.123
    assert seen_envs[0].get("TEMP") == str(td_custom) and seen_envs[0].get("TMP") == str(td_custom)

    # temp_dir=None preserves existing TEMP
    seen_envs.clear()
    monkeypatch.setenv("TEMP", "KEEP_ORIG_TEMP")
    res_none_td = ap.run_full_repo_ast_guards(tmp_path, temp_dir=None)
    assert res_none_td["exit_code"] == ap.EXIT_PASS
    assert seen_envs[0].get("TEMP") == "KEEP_ORIG_TEMP"

    # FAIL group 0 with 20 lines verifies tail[-15:], groups_out append, executed=0, elapsed_sec rounding
    monkeypatch.setattr(ap.time, "monotonic", itertools.count(100.0, 0.12349).__next__)
    twenty_lines = ("\n".join(f"L{i}" for i in range(20)) + "\n").encode("utf-8")
    monkeypatch.setattr(
        ap.bounded_process, "run_bounded",
        lambda cmd, cwd, timeout, env=None, merge_stderr=False: (
            ap.bounded_process.BoundedResult(1, False, None, twenty_lines, b"", "NOT_NEEDED")
        ),
    )
    res_tail = ap.run_full_repo_ast_guards(tmp_path, temp_dir=tmp_path)
    assert res_tail["exit_code"] == ap.EXIT_CHECK_FAIL and res_tail["reason_code"] == "AST_GUARD_VIOLATION"
    assert res_tail["elapsed_sec"] == 0.37
    assert len(res_tail["groups"]) == 1
    assert res_tail["groups"][0]["elapsed_sec"] == 0.123
    assert res_tail["groups"][0]["executed_nodeids_count"] == 0
    assert len(res_tail["output_tail"]) == 15 and res_tail["output_tail"][0] == "L5"

    # #9: child_pytest_ast violation & ps1_pure_ascii violation each independently fail
    for bad_file in ("scripts/tests/test_child_pytest_helper.py", "scripts/tests/test_channel_gateway_core.py"):
        def _viol_rb(cmd, cwd, timeout, env=None, merge_stderr=False, _bf=bad_file):
            if any(str(tok).startswith(_bf + "::") for tok in cmd):
                return ap.bounded_process.BoundedResult(1, False, None, b"1 failed in 0.10s\n", b"", "NOT_NEEDED")
            nids_cnt = sum(1 for tok in cmd if "::" in tok)
            return ap.bounded_process.BoundedResult(0, False, None, f"{nids_cnt} passed in 0.10s\n".encode("utf-8"), b"", "NOT_NEEDED")

        monkeypatch.setattr(ap.bounded_process, "run_bounded", _viol_rb)
        res_v = ap.run_full_repo_ast_guards(tmp_path, temp_dir=tmp_path)
        assert res_v["exit_code"] == ap.EXIT_CHECK_FAIL and res_v["reason_code"] == "AST_GUARD_VIOLATION"

    # #10: rc=5 -> AST_GUARD_EMPTY; #18: rc=4 -> AST_GUARD_MISSING; count mismatch & skipped -> AST_GUARD_COUNT_MISMATCH
    for rc_code, out_b, want_reason in (
        (5, b"no tests ran in 0.01s\n", "AST_GUARD_EMPTY"),
        (4, b"ERROR: not found\n", "AST_GUARD_MISSING"),
        (0, b"1 passed in 0.10s\n", "AST_GUARD_COUNT_MISMATCH"),
        (0, b"4 passed, 1 skipped in 0.10s\n", "AST_GUARD_COUNT_MISMATCH"),
    ):
        monkeypatch.setattr(
            ap.bounded_process, "run_bounded",
            lambda cmd, cwd, timeout, env=None, merge_stderr=False, _rc=rc_code, _ob=out_b: (
                ap.bounded_process.BoundedResult(_rc, False, None, _ob, b"", "NOT_NEEDED")
            ),
        )
        res_e = ap.run_full_repo_ast_guards(tmp_path, temp_dir=tmp_path)
        assert res_e["exit_code"] == ap.EXIT_CHECK_FAIL and res_e["reason_code"] == want_reason, f"got {res_e}"
        assert len(res_e["groups"]) == 1 and res_e["groups"][0]["reason_code"] == want_reason

    # #12: Timeout AND launch_error -> EXIT_INTERNAL AST_GUARD_TIMEOUT
    for is_to, l_err in ((True, None), (False, "ENOENT")):
        monkeypatch.setattr(
            ap.bounded_process, "run_bounded",
            lambda cmd, cwd, timeout, env=None, merge_stderr=False, _to=is_to, _le=l_err: (
                ap.bounded_process.BoundedResult(None, _to, _le, b"", b"", "TREE_SIGNALLED")
            ),
        )
        res_to = ap.run_full_repo_ast_guards(tmp_path, temp_dir=tmp_path)
        assert res_to["exit_code"] == ap.EXIT_INTERNAL and res_to["reason_code"] == "AST_GUARD_TIMEOUT"

    # #11: Guard file deleted when present in base_present_files -> AST_GUARD_MISSING
    monkeypatch.setattr(ap.bounded_process, "run_bounded", _ok_rb)
    (tmp_path / "scripts/tests/test_child_pytest_helper.py").unlink()
    res_del = ap.run_full_repo_ast_guards(
        tmp_path,
        base_present_files={"scripts/tests/test_child_pytest_helper.py"},
        temp_dir=tmp_path,
    )
    assert res_del["exit_code"] == ap.EXIT_CHECK_FAIL and res_del["reason_code"] == "AST_GUARD_MISSING"


def test_fast_unit_dso_timeout_flag_passthrough_omits_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test #14 (passthrough): None flags omitted; explicit flags forwarded to host & docker dso_verify."""
    parsed = ap.build_parser().parse_args([
        "dso-pack", "--task-id", "T", "--stage-dir", "s", "--out-zip", "z",
        "--ast-guard-timeout", "99",
        "--mutate-timeout-mode", "fixed",
        "--mutate-timeout-factor", "2.0",
        "--mutate-timeout-constant", "5.0",
        "--mutate-per-mutant-timeout", "180.0",
    ])
    assert parsed.ast_guard_timeout == 99.0
    assert parsed.mutate_timeout_mode == "fixed"
    assert parsed.mutate_timeout_factor == 2.0
    assert parsed.mutate_timeout_constant == 5.0
    assert parsed.mutate_per_mutant_timeout == 180.0

    seen_host_cmds: list[list[str]] = []
    monkeypatch.setattr(
        ap.bounded_process, "run_bounded",
        lambda cmd, cwd, timeout, env=None, merge_stderr=False: (
            seen_host_cmds.append(list(cmd))
            or ap.bounded_process.BoundedResult(0, False, None, b"", b"", "NOT_NEEDED")
        ),
    )
    pack_p = tmp_path / "p.zip"
    pack_p.write_bytes(b"z")
    ap._run_host_dso_verify_unlocked(repo_p=tmp_path, out_zip=pack_p, dso_timeout=60.0)
    assert "--mutate-timeout-mode" not in seen_host_cmds[-1]
    assert "--mutate-timeout-factor" not in seen_host_cmds[-1]
    assert "--mutate-timeout-constant" not in seen_host_cmds[-1]
    assert "--mutate-per-mutant-timeout" not in seen_host_cmds[-1]

    ap._run_host_dso_verify_unlocked(
        repo_p=tmp_path, out_zip=pack_p, dso_timeout=60.0,
        mutate_timeout_mode="fixed", mutate_timeout_factor=2.0,
        mutate_timeout_constant=5.0, mutate_per_mutant_timeout=180.0,
    )
    hc = seen_host_cmds[-1]
    assert hc[hc.index("--mutate-timeout-mode") + 1] == "fixed"
    assert hc[hc.index("--mutate-timeout-factor") + 1] == "2.0"
    assert hc[hc.index("--mutate-timeout-constant") + 1] == "5.0"
    assert hc[hc.index("--mutate-per-mutant-timeout") + 1] == "180.0"

    seen_sh: list[str] = []
    monkeypatch.setattr(ap, "_run_git_bounded", lambda r, args, timeout=120.0: b"a" * 40 + b"\n")

    def _fake_docker_run(**kw: Any) -> dict[str, Any]:
        seen_sh.append(kw["sh_cmd"])
        out_dest = kw["out_dir_dest"]
        out_dest.mkdir(parents=True, exist_ok=True)
        (out_dest / "dso_out.json").write_text(json.dumps({"overall_status": "VERIFIED", "exit_code": 0}), encoding="utf-8", newline="\n")
        return {"rc": 0, "probe_metrics": {}}

    monkeypatch.setattr(ap, "_docker_run_isolated", _fake_docker_run)
    ap._run_docker_dso_verify(
        repo_p=tmp_path, base_oid="a" * 40, out_zip=pack_p,
        docker_info={"ref": "img@sha256:" + "0" * 64}, dso_timeout=60.0,
    )
    assert "--mutate-timeout-mode" not in seen_sh[-1]
    ap._run_docker_dso_verify(
        repo_p=tmp_path, base_oid="a" * 40, out_zip=pack_p,
        docker_info={"ref": "img@sha256:" + "0" * 64}, dso_timeout=60.0,
        mutate_timeout_mode="dynamic", mutate_timeout_factor=1.5,
        mutate_timeout_constant=15.0, mutate_per_mutant_timeout=300.0,
    )
    assert "--mutate-timeout-mode dynamic" in seen_sh[-1]
    assert "--mutate-per-mutant-timeout 300.0" in seen_sh[-1]


def test_fast_unit_dso_pack_ast_guards_block_missing_nodeid_and_skip_docs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests #14 & #18 (end-to-end dso-pack): real pytest rc=4 blocks pack.zip; doc-only skips guards."""
    repo = tmp_path / "repo_dp"
    # Real guard file present in base, missing one expected nodeid -> real pytest rc=4 -> AST_GUARD_MISSING
    base = _init_mini_repo(
        repo,
        {
            "scripts/mod.py": b"def f(x):\n    return x + 1\n",
            "scripts/tests/test_channel_gateway_core.py": b"def test_other_only():\n    assert True\n",
            "docs/note.md": b"# note\n",
        },
    )
    stage = tmp_path / "stage_dp"
    stage.mkdir()
    (stage / "hello.txt").write_bytes(b"ok\n")
    out_zip_bad = tmp_path / "pack_bad.zip"
    j_bad = tmp_path / "dp_bad.json"
    monkeypatch.setattr(ap.time, "monotonic", itertools.count(500.0, 0.25).__next__)
    dummy_ar = tmp_path / "ar_ast.json"
    dummy_ar.write_bytes(b"{}\n")
    monkeypatch.setattr(ap.affected_tests, "compute_author_tree_oid", lambda *a, **kw: "c" * 40)
    monkeypatch.setattr(ap.affected_tests, "verify_affected_receipt", lambda *a, **kw: {"status": "PASS", "scope": "AFFECTED", "base_oid": base, "author_tree_oid": "c" * 40, "tests_total": 1})
    dummy_mg = tmp_path / "mg_ast.json"
    dummy_mg.write_bytes(b"{}\n")
    monkeypatch.setattr(ap, "verify_mutate_gate_receipt", lambda *a, **kw: {"status": "PASS", "base_oid": base, "author_tree_oid": "c" * 40})
    with _short_ascii_temp_dir(tmp_path) as short_td:
        rc_bad = ap.main([
            "dso-pack", "--repo", str(repo), "--base", base, "--task-id", "B117-T-R1-261220",
            "--stage-dir", str(stage), "--out-zip", str(out_zip_bad),
            "--changed-files", "scripts/mod.py", "--affected-receipt", str(dummy_ar),
            "--mutate-gate-receipt", str(dummy_mg),
            "--spec-review-ref", "M-261220-1650-SO-1", "--spec-file-sha256", "a" * 64,
            "--temp-dir", short_td, "--json-out", str(j_bad),
        ])
    assert rc_bad == ap.EXIT_CHECK_FAIL, f"expected CHECK_FAIL on rc=4, got {rc_bad}"
    rep_bad = json.loads(j_bad.read_text(encoding="utf-8"))
    assert rep_bad["overall_status"] == "AST_GUARD_MISSING"
    assert rep_bad["elapsed_sec"] < 100.0
    fg_bad = next(c for c in rep_bad["checks"] if c["name"] == "full_repo_ast_guards")
    assert "output_tail" in fg_bad["details"] and fg_bad["details"]["output_tail"]
    assert not out_zip_bad.exists(), "pack.zip MUST NOT be written when AST guard fails"

    # .ps1-only change also triggers AST guards
    out_zip_ps1 = tmp_path / "pack_ps1.zip"
    j_ps1 = tmp_path / "dp_ps1.json"
    with _short_ascii_temp_dir(tmp_path) as short_td:
        rc_ps1 = ap.main([
            "dso-pack", "--repo", str(repo), "--base", base, "--task-id", "B117-T-R1-261220",
            "--stage-dir", str(stage), "--out-zip", str(out_zip_ps1),
            "--changed-files", "setup.ps1", "--affected-receipt", str(dummy_ar),
            "--spec-review-ref", "M-261220-1650-SO-1", "--spec-file-sha256", "a" * 64,
            "--temp-dir", short_td, "--json-out", str(j_ps1),
        ])
    assert rc_ps1 == ap.EXIT_CHECK_FAIL
    assert json.loads(j_ps1.read_text(encoding="utf-8"))["overall_status"] == "AST_GUARD_MISSING"

    # Docs-only change skips AST guards and records triggered=False in EVIDENCE_MANIFEST.json & checks
    out_zip_doc = tmp_path / "pack_doc.zip"
    j_doc = tmp_path / "dp_doc.json"
    rc_doc = ap.main([
        "dso-pack", "--repo", str(repo), "--base", base, "--task-id", "B117-T-R1-261220",
        "--stage-dir", str(stage), "--out-zip", str(out_zip_doc),
        "--changed-files", "docs/note.md", "--affected-receipt", str(dummy_ar), "--json-out", str(j_doc),
    ])
    assert rc_doc == ap.EXIT_PASS and out_zip_doc.is_file()
    man = json.loads((stage / "EVIDENCE_MANIFEST.json").read_text(encoding="utf-8"))
    assert man["full_repo_ast_guards"]["triggered"] is False
    rep_doc = json.loads(j_doc.read_text(encoding="utf-8"))
    assert any(c["name"] == "full_repo_ast_guards" and c["reason_code"] == "NO_SCRIPTS_OR_PS1_CHANGED" for c in rep_doc["checks"])

    # Two-commit mini-repo with --patch (valid base_ok, broken HEAD -> exercises clone, checkout base_oid, empty & delete patch)
    repo2 = tmp_path / "repo_dp2"
    stub_dam = (
        b"import json, pathlib, sys\n"
        b"out = sys.argv[sys.argv.index('--json-out') + 1]\n"
        b"pathlib.Path(out).write_bytes(json.dumps({'summary': {'total': 0}}).encode('utf-8'))\n"
    )
    base_ok = _init_mini_repo(
        repo2,
        {
            "scripts/mod.py": b"def f(x):\n    return x + 1\n",
            "scripts/diff_ast_mutate.py": stub_dam,
            "scripts/tests/test_channel_gateway_core.py": b"def test_gateway_powershell_scripts_are_pure_ascii():\n    assert True\n",
        },
    )
    (repo2 / "scripts/tests/test_channel_gateway_core.py").write_bytes(b"def test_other_only():\n    assert True\n")
    subprocess.run(["git", "-C", str(repo2), "add", "scripts/tests/test_channel_gateway_core.py"], check=True)
    subprocess.run(["git", "-C", str(repo2), "commit", "-qm", "break on head"], check=True)

    empty_patch = tmp_path / "empty.patch"
    empty_patch.write_bytes(b"   \n")
    stage2 = tmp_path / "stage_dp2"
    stage2.mkdir()
    (stage2 / "hello.txt").write_bytes(b"ok\n")
    out_zip_ep = tmp_path / "pack_ep.zip"
    j_ep = tmp_path / "dp_ep.json"
    with _short_ascii_temp_dir(tmp_path) as short_td:
        rc_ep = ap.main([
            "dso-pack", "--repo", str(repo2), "--base", base_ok, "--task-id", "B117-T-R1-261220",
            "--stage-dir", str(stage2), "--out-zip", str(out_zip_ep),
            "--patch", str(empty_patch), "--changed-files", "scripts/mod.py",
            "--affected-receipt", str(dummy_ar), "--mutate-gate-receipt", str(dummy_mg),
            "--spec-review-ref", "M-261220-1650-SO-1", "--spec-file-sha256", "a" * 64,
            "--temp-dir", short_td, "--json-out", str(j_ep),
        ])
    assert rc_ep == ap.EXIT_PASS and out_zip_ep.is_file()
    rep_ep = json.loads(j_ep.read_text(encoding="utf-8"))
    fg_ep = next(c for c in rep_ep["checks"] if c["name"] == "full_repo_ast_guards")
    assert fg_ep["status"] == "PASS" and "output_tail" not in fg_ep["details"]

    del_patch = tmp_path / "del_guard.patch"
    subprocess.run(["git", "-C", str(repo2), "checkout", "-q", base_ok], check=True)
    (repo2 / "scripts/tests/test_channel_gateway_core.py").unlink()
    del_patch.write_bytes(subprocess.check_output(["git", "-C", str(repo2), "diff", "-U3"]))
    subprocess.run(["git", "-C", str(repo2), "checkout", "-q", "--", "scripts/tests/test_channel_gateway_core.py"], check=True)
    out_zip_del = tmp_path / "pack_del.zip"
    j_del = tmp_path / "dp_del.json"
    with _short_ascii_temp_dir(tmp_path) as short_td:
        rc_del = ap.main([
            "dso-pack", "--repo", str(repo2), "--base", base_ok, "--task-id", "B117-T-R1-261220",
            "--stage-dir", str(stage2), "--out-zip", str(out_zip_del),
            "--patch", str(del_patch), "--changed-files", "scripts/tests/test_channel_gateway_core.py",
            "--affected-receipt", str(dummy_ar), "--mutate-gate-receipt", str(dummy_mg),
            "--spec-review-ref", "M-261220-1650-SO-1", "--spec-file-sha256", "a" * 64,
            "--temp-dir", short_td, "--json-out", str(j_del),
        ])
    assert rc_del == ap.EXIT_CHECK_FAIL and not out_zip_del.exists()
    assert json.loads(j_del.read_text(encoding="utf-8"))["overall_status"] == "AST_GUARD_MISSING"


def test_fast_unit_preflight_lint_catches_child_pytest_violation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test #13: preflight-lint keeps static_ast_guard name + 15-field envelope and catches child_pytest_ast."""
    repo = tmp_path / "repo_pl13"
    base = _init_mini_repo(
        repo,
        {
            "scripts/tests/test_gate_runner.py": (
                b"def test_g3_f_r3_tree_signal_deadline_guard(): pass\n"
                b"def test_g3_f_r3_tree_signal_deadline_guard_mutations(): pass\n"
                b"def test_g7_b3a2_encoded_exit_code_guard_catches_the_real_s1_writing_and_its_variants(): pass\n"
                b"def test_g7_b3a2_encoded_wrapper_guard_covers_keyword_only_cmd_and_string_claims(): pass\n"
            ),
            "scripts/tests/test_child_pytest_helper.py": (
                b"from pathlib import Path\n"
                b"def test_fast_unit_ast_guards_reject_real_r2_patterns(): pass\n"
                b"def test_fast_unit_ast_guard_no_new_direct_subprocess_m_pytest(): pass\n"
                b"def test_fast_unit_ast_guard_no_new_bare_returncode_asserts():\n"
                b"    assert 'BARE_RC' not in (Path(__file__).parent / 'test_t.py').read_text(encoding='utf-8')\n"
                b"def test_fast_unit_ast_guard_no_real_clock_in_tests(): pass\n"
            ),
            "scripts/tests/test_t.py": b"def test_ok(): pass\n",
        },
    )
    (repo / "scripts/tests/test_t.py").write_bytes(b"# BARE_RC\ndef test_ok(): pass\n")
    patch_p = tmp_path / "c.patch"
    patch_p.write_bytes(subprocess.check_output(["git", "-C", str(repo), "diff", "-U3"]))
    subprocess.run(["git", "-C", str(repo), "checkout", "--", "scripts/tests/test_t.py"], check=True)
    out_j = tmp_path / "pl13.json"
    with _short_ascii_temp_dir(tmp_path) as short_td:
        rc = ap.main(["preflight-lint", "--repo", str(repo), "--base", base, "--patch", str(patch_p), "--temp-dir", short_td, "--max-rel-len", "40", "--json-out", str(out_j)])
    assert rc == ap.EXIT_CHECK_FAIL
    rep = json.loads(out_j.read_text(encoding="utf-8"))
    assert len(rep) == 15
    assert rep["checks"][-1]["name"] == "static_ast_guard"
    assert rep["checks"][-1]["reason_code"] == "AST_GUARD_VIOLATION"
    assert "output_tail" in rep["checks"][-1]["details"] and rep["checks"][-1]["details"]["output_tail"]

    # Clean passing preflight-lint omits output_tail
    out_ok = tmp_path / "pl13_ok.json"
    with _short_ascii_temp_dir(tmp_path) as short_td:
        rc_ok = ap.main(["preflight-lint", "--repo", str(repo), "--base", base, "--temp-dir", short_td, "--max-rel-len", "40", "--json-out", str(out_ok)])
    assert rc_ok == ap.EXIT_PASS
    rep_ok = json.loads(out_ok.read_text(encoding="utf-8"))
    assert "output_tail" not in rep_ok["checks"][-1]["details"]

    # Patch deleting guard file present at Base fails with AST_GUARD_MISSING
    (repo / "scripts/tests/test_child_pytest_helper.py").unlink()
    del_p = tmp_path / "del_cph.patch"
    del_p.write_bytes(subprocess.check_output(["git", "-C", str(repo), "diff", "-U3"]))
    subprocess.run(["git", "-C", str(repo), "checkout", "--", "scripts/tests/test_child_pytest_helper.py"], check=True)
    out_del = tmp_path / "pl13_del.json"
    with _short_ascii_temp_dir(tmp_path) as short_td:
        rc_del = ap.main(["preflight-lint", "--repo", str(repo), "--base", base, "--patch", str(del_p), "--temp-dir", short_td, "--max-rel-len", "40", "--json-out", str(out_del)])
    assert rc_del == ap.EXIT_CHECK_FAIL
    assert json.loads(out_del.read_text(encoding="utf-8"))["checks"][-1]["reason_code"] == "AST_GUARD_MISSING"

    # EXIT_INTERNAL maps to INTERNAL_ERROR envelope with proper non-huge elapsed_sec
    monkeypatch.setattr(ap.time, "monotonic", itertools.count(500.0, 0.25).__next__)
    monkeypatch.setattr(
        ap, "run_full_repo_ast_guards",
        lambda *a, **kw: {
            "status": "ERROR", "reason_code": "AST_GUARD_TIMEOUT",
            "exit_code": ap.EXIT_INTERNAL, "elapsed_sec": 0.1,
            "timeout_per_group_sec": 120.0, "groups": [], "output_tail": [],
        },
    )
    out_int = tmp_path / "pl13_int.json"
    with _short_ascii_temp_dir(tmp_path) as short_td:
        rc_int = ap.main(["preflight-lint", "--repo", str(repo), "--base", base, "--temp-dir", short_td, "--max-rel-len", "40", "--json-out", str(out_int)])
    assert rc_int == ap.EXIT_INTERNAL
    rep_int = json.loads(out_int.read_text(encoding="utf-8"))
    assert rep_int["overall_status"] == "INTERNAL_ERROR" and rep_int["elapsed_sec"] < 100.0


def test_fast_unit_r2b_env_matrix_unit_matrix_and_clocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-157 R2b: Fast in-memory coverage of _env_matrix_exec Win/POSIX/Docker/output-form branches, merge_stderr, and clocks."""
    td_dir = tmp_path / "em_td"
    td_dir.mkdir()
    monkeypatch.setattr(ap, "_run_git_bounded", lambda r, a, timeout=120.0: b"a" * 40 + b"\n")
    monkeypatch.setattr(ap, "ensure_safe_temp_dir", lambda td, forb, max_rel_len=60, label="--temp-dir": (td_dir, {"outer_len": 40}))
    monkeypatch.setattr(ap, "compute_tested_tree_oid", lambda *a, **kw: ("b" * 40, "c" * 40))
    monkeypatch.setattr(ap, "validate_docker_image_ref", lambda ref: {"ref": ref, "kind": "repo_digest"})

    def _make_clock():
        it = iter([10.0])
        return lambda: next(it, 11.12345)

    def _emx_ns(**over: Any) -> argparse.Namespace:
        d = {
            "repo": str(tmp_path), "base": "HEAD", "pytest_timeout": 10.0, "docker_timeout": 10.0,
            "patch": None, "temp_dir": str(td_dir), "tests": ["t.py"], "mode": "min-env",
            "docker_image": None, "prepare_deps_volume": False, "deps_volume": None,
            "allow_not_run_platform": False, "require_linux": False, "docker_artifact_json_out": None,
        }
        d.update(over)
        return argparse.Namespace(**d)

    # 1. Windows + --docker-image takes docker delegation (must not enter windows_analogue)
    with monkeypatch.context() as mp_wd:
        mp_wd.setattr(ap, "_is_windows", lambda: True)
        mp_wd.setattr(ap, "_prepare_local_env_matrix_exec_dir", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not enter win analogue")))
        mp_wd.setattr(ap, "_docker_archive_and_run", lambda **kw: {"rc": 0, "elapsed_sec": 0.1})
        rep_wd = ap._env_matrix_exec(_emx_ns(docker_image="img@sha256:" + "1" * 64))
        assert rep_wd["exit_code"] == 0 and rep_wd["checks"][0]["name"] == "linux_min_env_docker"

    # 2. Windows min-env without docker_image: merge_stderr=True and (allowed, w_ok) truth table
    with monkeypatch.context() as mp_wm:
        mp_wm.setattr(ap, "_is_windows", lambda: True)
        mp_wm.setattr(ap, "_prepare_local_env_matrix_exec_dir", lambda *a, **kw: contextlib.nullcontext((tmp_path, "c" * 40, False)))
        win_state = {"rc": 0, "merge_stderr": []}

        def _fake_win_rb(cmd, cwd, to, env=None, merge_stderr=False):
            win_state["merge_stderr"].append(merge_stderr)
            return ap.bounded_process.BoundedResult(win_state["rc"], False, None, b"", b"", "OK")

        mp_wm.setattr(ap.bounded_process, "run_bounded", _fake_win_rb)

        rep_allow_ok = ap._env_matrix_exec(_emx_ns(allow_not_run_platform=True, require_linux=False))
        assert rep_allow_ok["exit_code"] == 0 and rep_allow_ok["overall_status"] == "NOT_RUN_PLATFORM"
        assert win_state["merge_stderr"][-1] is True

        rep_deny_ok = ap._env_matrix_exec(_emx_ns(allow_not_run_platform=False, require_linux=False))
        assert rep_deny_ok["exit_code"] == 1 and rep_deny_ok["overall_status"] == "CHECK_FAIL"

        win_state["rc"] = 1
        rep_allow_fail = ap._env_matrix_exec(_emx_ns(allow_not_run_platform=True, require_linux=False))
        assert rep_allow_fail["exit_code"] == 1 and rep_allow_fail["overall_status"] == "CHECK_FAIL"

    # 3. POSIX min-env: merge_stderr=True, PASS vs LINUX_MIN_ENV_FAILED, and elapsed_sec precision
    with monkeypatch.context() as mp_pm:
        mp_pm.setattr(ap, "_is_windows", lambda: False)
        mp_pm.setattr(ap, "_prepare_local_env_matrix_exec_dir", lambda *a, **kw: contextlib.nullcontext((tmp_path, "c" * 40, False)))
        pm_state = {"rc": 0, "merge_stderr": []}

        def _fake_pm_rb(cmd, cwd, to, env=None, merge_stderr=False):
            pm_state["merge_stderr"].append(merge_stderr)
            return ap.bounded_process.BoundedResult(pm_state["rc"], False, None, b"1 passed\n", b"", "OK")

        mp_pm.setattr(ap.bounded_process, "run_bounded", _fake_pm_rb)
        mp_pm.setattr(ap.time, "monotonic", _make_clock())
        rep_pm_ok = ap._env_matrix_exec(_emx_ns())
        chk_ok = rep_pm_ok["checks"][0]
        assert rep_pm_ok["exit_code"] == 0 and rep_pm_ok["overall_status"] == "PASS"
        assert chk_ok["status"] == "PASS" and chk_ok["reason_code"] == "OK" and chk_ok["elapsed_sec"] == 1.123
        assert pm_state["merge_stderr"][-1] is True

        pm_state["rc"] = 1
        mp_pm.setattr(ap.time, "monotonic", _make_clock())
        rep_pm_fail = ap._env_matrix_exec(_emx_ns())
        chk_fail = rep_pm_fail["checks"][0]
        assert rep_pm_fail["exit_code"] == 1 and rep_pm_fail["overall_status"] == "CHECK_FAIL"
        assert chk_fail["status"] == "FAIL" and chk_fail["reason_code"] == "LINUX_MIN_ENV_FAILED" and chk_fail["elapsed_sec"] == 1.123

    # 4. output-form: parallel PASS, parallel timeout, and sequential timeout clocks & merge_stderr
    with monkeypatch.context() as mp_of:
        mp_of.setattr(ap, "_prepare_local_env_matrix_exec_dir", lambda *a, **kw: contextlib.nullcontext((tmp_path, "c" * 40, False)))
        of_mode = {"kind": "pass", "merge_stderr": []}

        def _fake_of_rb(cmd, cwd, to, env=None, merge_stderr=False):
            of_mode["merge_stderr"].append(merge_stderr)
            if of_mode["kind"] == "pass":
                return ap.bounded_process.BoundedResult(0, False, None, b"", b"", "OK")
            if of_mode["kind"] == "par_to":
                return ap.bounded_process.BoundedResult(0, True, None, b"", b"", "TIMEOUT")
            if any(Path(str(a).split("=", 1)[1]).name.startswith("par_") for a in cmd if str(a).startswith("--basetemp=")):
                return ap.bounded_process.BoundedResult(1, False, None, b"", b"", "FAIL")
            return ap.bounded_process.BoundedResult(0, True, None, b"", b"", "TIMEOUT")

        mp_of.setattr(ap.bounded_process, "run_bounded", _fake_of_rb)

        mp_of.setattr(ap.time, "monotonic", _make_clock())
        rep_of_pass = ap._env_matrix_exec(_emx_ns(mode="output-form"))
        assert rep_of_pass["exit_code"] == 0 and rep_of_pass["checks"][0]["elapsed_sec"] == 1.123
        assert all(of_mode["merge_stderr"])

        of_mode["kind"] = "par_to"
        mp_of.setattr(ap.time, "monotonic", _make_clock())
        rep_par_to = ap._env_matrix_exec(_emx_ns(mode="output-form"))
        assert rep_par_to["exit_code"] == 3 and rep_par_to["checks"][0]["name"] == "output_form_parallel"
        assert rep_par_to["checks"][0]["elapsed_sec"] == 1.123

        of_mode["kind"] = "seq_to"
        mp_of.setattr(ap.time, "monotonic", _make_clock())
        rep_seq_to = ap._env_matrix_exec(_emx_ns(mode="output-form"))
        assert rep_seq_to["exit_code"] == 3 and rep_seq_to["checks"][0]["name"] == "output_form_sequential"
        assert rep_seq_to["checks"][0]["elapsed_sec"] == 1.123



def test_fast_unit_td210_output_form_par_ctl_outer_dir_does_not_mask_seq(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-210 / M-261221-0928-SO-1 N4: outer directory named par_ctl must not trigger par_ predicate on seq_ legs."""
    outer = tmp_path / "par_ctl"
    outer.mkdir()
    td_dir = outer / "em_td"
    td_dir.mkdir()
    monkeypatch.setattr(ap, "_run_git_bounded", lambda r, a, timeout=120.0: b"a" * 40 + b"\n")
    monkeypatch.setattr(ap, "ensure_safe_temp_dir", lambda td, forb, max_rel_len=60, label="--temp-dir": (td_dir, {"outer_len": 40}))
    monkeypatch.setattr(ap, "compute_tested_tree_oid", lambda *a, **kw: ("b" * 40, "c" * 40))
    monkeypatch.setattr(ap, "_prepare_local_env_matrix_exec_dir", lambda *a, **kw: contextlib.nullcontext((outer, "c" * 40, False)))

    def _run_with_pred(pred):
        def _fake(cmd, cwd, to, env=None, merge_stderr=False):
            if pred(cmd):
                return ap.bounded_process.BoundedResult(1, False, None, b"", b"", "FAIL")
            return ap.bounded_process.BoundedResult(0, True, None, b"", b"", "TIMEOUT")

        with monkeypatch.context() as mp:
            mp.setattr(ap.bounded_process, "run_bounded", _fake)
            ns = argparse.Namespace(
                repo=str(outer), base="HEAD", pytest_timeout=10.0, docker_timeout=10.0,
                patch=None, temp_dir=str(td_dir), tests=["t.py"], mode="output-form",
                docker_image=None, prepare_deps_volume=False, deps_volume=None,
                allow_not_run_platform=False, require_linux=False, docker_artifact_json_out=None,
            )
            return ap._env_matrix_exec(ns)

    # Negative control: old substring predicate mistakenly matches outer par_ctl on seq_ legs -> exit_code 1
    rep_old = _run_with_pred(lambda cmd: any("par_" in str(a) for a in cmd))
    assert rep_old["exit_code"] == 1

    # New leaf-name predicate matches only --basetemp leaf starting with par_ -> sequential timeout exit_code 3
    rep_new = _run_with_pred(
        lambda cmd: any(Path(str(a).split("=", 1)[1]).name.startswith("par_") for a in cmd if str(a).startswith("--basetemp="))
    )
    assert rep_new["exit_code"] == 3 and rep_new["checks"][0]["name"] == "output_form_sequential"

def test_fast_unit_r2b_dso_helpers_and_parser_boundaries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-157 R2b: Fast unit assertions for _extract_survived_ids, _format_dso_result, _run_host_dso_verify, _dso_pack_exec clock, _gate1_chk, _resolve_gate1_plan, _check_linux_skips, and gate1 parser."""
    assert ap._extract_survived_ids({"mutation": {"survived": [{"id": "M-S1"}]}}) == ["M-S1"]

    r0 = ap._format_dso_result(0, {}, 0.1, None)
    assert r0["inputs"] == {} and type(r0["inputs"]) is dict
    r1 = ap._format_dso_result(0, {}, 0.1, None, extra={"artifacts_copied": True})
    assert r1["artifacts_copied"] is True

    host_seen: list[tuple[list[str], bool]] = []
    with monkeypatch.context() as mp_h:
        def _fake_host_rb(cmd, cwd, to, merge_stderr=False):
            host_seen.append((list(cmd), merge_stderr))
            return ap.bounded_process.BoundedResult(0, False, "launch_err", b"", b"", "ERR")

        mp_h.setattr(ap.bounded_process, "run_bounded", _fake_host_rb)
        with pytest.raises(ap.PipelineError) as e_hl:
            ap._run_host_dso_verify(repo_p=tmp_path, out_zip=tmp_path / "p.zip", dso_timeout=5.0)
        assert e_hl.value.exit_code == 3 and e_hl.value.reason_code == "HOST_DSO_TIMEOUT"
        assert host_seen[-1][1] is True
        assert host_seen[-1][0][host_seen[-1][0].index("--max-mutants") + 1] == "400"

    assert ap._check_dual_dso_parity(
        {"rc": 1, "status": "FAIL", "survived": 0, "caught_timeout": 0},
        {"rc": 0, "status": "VERIFIED", "survived": 0, "caught_timeout": 0},
    ) is False

    # _dso_pack_exec honors explicit stage_collect_monotonic kwarg over global default
    sc_stage = tmp_path / "sc_stage"
    sc_stage.mkdir()
    tiny_patch = tmp_path / "tiny.patch"
    tiny_patch.write_bytes(b"")
    with monkeypatch.context() as mp_dp:
        mp_dp.setattr(ap, "_STAGE_COLLECT_MONOTONIC", lambda: 0.0)
        mp_dp.setattr(ap, "_run_git_bounded", lambda r, a, timeout=120.0: b"a" * 40 + b"\n")
        mp_dp.setattr(ap, "validate_external_dir", lambda p, forb, lbl="dir": Path(p).resolve())
        mp_dp.setattr(ap, "collect_dso_stage", lambda **kw: {"stage_dir": str(sc_stage), "author_count": 0})
        mp_dp.setattr(ap, "check_spec_review_gate", lambda *a, **kw: {"status": "EXEMPT"})
        mp_dp.setattr(ap, "build_reproducible_pack", lambda *a, **kw: {"zip": "ok"})

        def _fake_dp_rb(cmd, cwd, to, env=None, merge_stderr=False):
            if "--json-out" in cmd:
                Path(cmd[cmd.index("--json-out") + 1]).write_text('{"summary": {"total": 0}}', encoding="utf-8", newline="\n")
            return ap.bounded_process.BoundedResult(0, False, None, b"", b"", "OK")

        mp_dp.setattr(ap.bounded_process, "run_bounded", _fake_dp_rb)
        ar_clk = tmp_path / "ar_clk.json"
        ar_clk.write_bytes(b"{}\n")
        mp_dp.setattr(ap.affected_tests, "compute_author_tree_oid", lambda *a, **kw: "c" * 40)
        mp_dp.setattr(ap.affected_tests, "verify_affected_receipt", lambda *a, **kw: {"status": "PASS", "scope": "NO_EFFECT", "base_oid": "1" * 40, "author_tree_oid": "c" * 40, "tests_total": 0})
        ns_dp = argparse.Namespace(
            repo=str(tmp_path), base="HEAD", out_zip=str(tmp_path / "dp.zip"),
            collect_from_pb_out=str(tmp_path / "pb"), plan=str(tmp_path / "pl.json"),
            definition=str(tmp_path / "df.json"), patch=str(tiny_patch), affected_receipt=str(ar_clk),
            temp_dir=str(tmp_path),
            stage_dir=str(sc_stage), task_id="T-CLK", e24_discover=None, evidence_files=[],
            changed_files=[], spec_review_ref=None, spec_file_sha256=None, closed_loop_exempt=None,
            test_files=[], fast_tests=[], base_matrix_json=None, cand_matrix_json=None,
            allow_not_run_platform=False, max_mutants=300, qualnames=[], test_map=None, accept=None,
            zip_entry_time="fixed", run_dual_dso_verify=False,
        )
        dp_rep = ap._dso_pack_exec(ns_dp, stage_collect_monotonic=iter([5.0, 6.25]).__next__)
        sc_chk = next(c for c in dp_rep["checks"] if c["name"] == "dso_stage_collect")
        assert sc_chk["elapsed_sec"] == 1.25

    c_ok = ap._gate1_chk("k", True, "GOOD", "BAD", 0.5, {})
    assert c_ok["status"] == "PASS" and c_ok["reason_code"] == "GOOD"
    c_no = ap._gate1_chk("k", False, "GOOD", "BAD", 0.5, {})
    assert c_no["status"] == "FAIL" and c_no["reason_code"] == "BAD"

    p_custom = ap._resolve_gate1_plan(_g1_ns(tmp_path, tmp_path / "custom_out", out_zip=str(tmp_path / "zdir" / "p.zip")))
    assert p_custom["out_dir"] == (tmp_path / "custom_out").resolve()
    ns_def_od = _g1_ns(tmp_path, tmp_path / "out_z", out_zip=str(tmp_path / "zdir" / "p.zip"))
    ns_def_od.out_dir = None
    p_def_od = ap._resolve_gate1_plan(ns_def_od)
    assert p_def_od["out_dir"] == (tmp_path / "zdir").resolve()
    p_tf = ap._resolve_gate1_plan(_g1_ns(tmp_path, tmp_path / "out_z", tests=[], test_files=["scripts/tests/only_tf.py"]))
    assert p_tf["test_targets"] == ["scripts/tests/only_tf.py"]

    for empty_linux in ({"checks": [{"details": None}]}, {"checks": None}, {"checks": []}):
        sk = ap._check_linux_skips(empty_linux, forbid_skips=True, allow_reason=None)
        assert sk["status"] == "PASS" and sk["details"]["skipped_count"] == 0

    parser = ap.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["gate1", "--repo", ".", "--task-id", "T"])
    with pytest.raises(SystemExit):
        parser.parse_args(["gate1", "--mode", "full", "--repo", "."])
    parsed = parser.parse_args(["gate1", "--mode", "full", "--task-id", "T"])
    assert parsed.max_mutants == 400


def test_fast_unit_r2b_gate1_defaults_spies_and_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-157 R2b: Cover _gate1_exec base_ns defaults, nested out_dir mkdir, max_rel_len=146, clocks, and check entries."""
    calls = _setup_gate1_mocks(monkeypatch, tmp_path, is_win=True)
    td_dir = tmp_path / "g1_td_spy"
    td_dir.mkdir(exist_ok=True)
    rec: dict[str, Any] = {"td": [], "pl": [], "emx": [], "dp": [], "drefs": [], "ddso": []}

    monkeypatch.setattr(ap, "ensure_safe_temp_dir", lambda td, forb, max_rel_len=146, label="--temp-dir": rec["td"].append((list(forb), max_rel_len)) or (td_dir, {}))
    monkeypatch.setattr(ap, "_preflight_lint_exec", lambda ns: rec["pl"].append(vars(ns)) or {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": []})

    orig_emx = ap._env_matrix_exec
    def _spy_emx(ns: argparse.Namespace) -> dict[str, Any]:
        rec["emx"].append(dict(vars(ns)))
        return orig_emx(ns)
    monkeypatch.setattr(ap, "_env_matrix_exec", _spy_emx)

    monkeypatch.setattr(ap, "_dso_pack_exec", lambda ns: rec["dp"].append(dict(vars(ns))) or {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": []})
    monkeypatch.setattr(ap, "validate_docker_image_ref", lambda ref: rec["drefs"].append((ref, type(ref))) or {"ref": ref or "img@sha256:" + "0" * 64, "kind": "repo_digest"})

    orig_ddso = ap._run_docker_dso_verify
    def _spy_ddso(**kw: Any) -> dict[str, Any]:
        rec["ddso"].append(dict(kw))
        return orig_ddso(**kw)
    monkeypatch.setattr(ap, "_run_docker_dso_verify", _spy_ddso)

    nested_out = tmp_path / "deep" / "nested_out"
    ns_min = argparse.Namespace(
        mode="full", repo=str(calls["repo"]), base="HEAD", task_id="T-MIN",
        out_zip=str(nested_out / "deliv.zip"), out_dir=str(nested_out),
        tests=["t.py"], test_files=None, docker_image="img@sha256:" + "1" * 64,
        require_delivery_ready=False, allow_linux_skips_reason=None, forbid_linux_skips=False,
    )
    clk_a = iter([100.0])
    with monkeypatch.context() as mp_ca:
        mp_ca.setattr(ap.time, "monotonic", lambda: next(clk_a, 101.5))
        rep_a = ap._gate1_exec(ns_min)

    assert rep_a["exit_code"] == 0 and rep_a["overall_status"] == "PASS" and rep_a["elapsed_sec"] == 1.5
    assert nested_out.is_dir()
    assert rec["td"][-1][1] == 146 and rec["pl"][-1]["max_rel_len"] == 146
    of_ns = rec["emx"][0]
    for zero_k in ("prepare_deps_volume", "allow_not_run_platform", "require_linux", "run_dual_dso_verify", "parallel_dual"):
        assert of_ns[zero_k] == 0
    assert rec["emx"][1]["allow_not_run_platform"] == 1 and rec["emx"][1]["docker_image"] is None
    assert rec["ddso"][-1]["max_mutants"] == 400
    assert rec["dp"][-1]["stage_dir"] == str(nested_out / "dso_stage") and rec["dp"][-1]["run_dual_dso_verify"] == 0
    assert json.loads((nested_out / "cand_matrix.json").read_text(encoding="utf-8"))["overall_status"] == "PASS"
    assert rec["drefs"][-1] == ("img@sha256:" + "1" * 64, str)
    assert [c["name"] for c in rep_a["checks"]] == [
        "preflight_lint", "output_form_matrix", "windows_analogue", "docker_linux_matrix",
        "linux_skips_guard", "dso_pack", "docker_dso_verify", "dual_dso_verify",
    ]
    assert next(c for c in rep_a["checks"] if c["name"] == "dso_pack")["details"] == {"out_zip": str((nested_out / "deliv.zip").resolve())}

    # Call B: existing nested_out, explicit stage_dir + docker_image=None + run_dual_dso_verify=1 forced to 0
    explicit_stage = tmp_path / "my_stage"
    ns_b = _g1_ns(calls["repo"], nested_out, out_zip=str(nested_out / "deliv2.zip"), stage_dir=str(explicit_stage), docker_image=None, run_dual_dso_verify=1)
    rep_b = ap._gate1_exec(ns_b)
    assert rep_b["exit_code"] == 0
    assert explicit_stage in rec["td"][-1][0]
    assert rec["dp"][-1]["stage_dir"] == str(explicit_stage) and rec["dp"][-1]["run_dual_dso_verify"] == 0
    assert rec["drefs"][-1] == ("", str)

    # Call C: POSIX min-env sends require_linux=1
    rec["emx"].clear()
    monkeypatch.setattr(ap, "_is_windows", lambda: False)
    rep_c = ap._gate1_exec(_g1_ns(calls["repo"], tmp_path / "out_pos"))
    assert rep_c["exit_code"] == 0 and rec["emx"][1]["require_linux"] == 1


def test_fast_unit_ensure_safe_temp_dir_rejects_root_paths_without_mkdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-157 R2b (N1/S4): Drive/filesystem root paths are rejected by validate_temp_dir_max_path before mkdir."""
    mkdir_calls: list[str] = []
    orig_mkdir = Path.mkdir

    def _spy_mkdir(self: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False) -> None:
        mkdir_calls.append(str(self))
        orig_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)

    repo = tmp_path / "repo_n1"
    repo.mkdir()
    monkeypatch.setattr(Path, "mkdir", _spy_mkdir)
    for root_candidate in ("/", "C:\\", "//"):
        with pytest.raises(ap.PipelineError) as exc_info:
            ap.ensure_safe_temp_dir(root_candidate, [repo])
        assert exc_info.value.exit_code == 2
        assert exc_info.value.reason_code == "TEMP_NOT_ABSOLUTE"
    assert mkdir_calls == []


def test_fast_unit_gate1_linux_fast_screen_not_delivery_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B1 + M1: linux-fast-screen writes screen-<task_id>.zip, skips host, returns SCREEN_PASS_NOT_DELIVERY_READY with delivery_ready=False."""
    calls = _setup_gate1_mocks(monkeypatch, tmp_path)
    out_d = tmp_path / "out_b1"
    rep = ap._gate1_exec(_g1_ns(calls["repo"], out_d, mode="linux-fast-screen", out_zip=None))
    assert rep["exit_code"] == 0 and len(rep) == 15
    assert rep["overall_status"] == "SCREEN_PASS_NOT_DELIVERY_READY"
    assert calls["host_called"] == 0 and calls["docker_called"] == 1
    scr = next(c for c in rep["checks"] if c["name"] == "dso_linux_screen")
    assert scr["details"]["delivery_ready"] is False
    assert scr["details"]["screen_zip"] == str((out_d / "screen-B117-T-R1-261204.zip").resolve())


def test_fast_unit_gate1_linux_fast_screen_rejects_require_delivery_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B2: linux-fast-screen + --require-delivery-ready -> exit 2 SCREEN_CANNOT_BE_DELIVERY_READY without running checks."""
    calls = _setup_gate1_mocks(monkeypatch, tmp_path)
    with pytest.raises(ap.PipelineError) as exc_info:
        ap._gate1_exec(_g1_ns(calls["repo"], tmp_path / "out_b2", mode="linux-fast-screen", out_zip=None, require_delivery_ready=True))
    assert exc_info.value.exit_code == 2 and exc_info.value.reason_code == "SCREEN_CANNOT_BE_DELIVERY_READY"
    assert calls["matrix_modes"] == [] and calls["docker_called"] == 0 and calls["host_called"] == 0


def test_fast_unit_gate1_linux_fast_screen_rejects_out_zip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """M1 + B8: Passing --out-zip to --mode linux-fast-screen exits 2 SCREEN_CANNOT_WRITE_DELIVERY_ZIP with zero tests & zero non-screen zips."""
    calls = _setup_gate1_mocks(monkeypatch, tmp_path)
    out_d = tmp_path / "out_b8"
    out_d.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ap.PipelineError) as exc_info:
        ap._gate1_exec(_g1_ns(calls["repo"], out_d, mode="linux-fast-screen", out_zip=str(out_d / "delivery.zip")))
    assert exc_info.value.exit_code == 2 and exc_info.value.reason_code == "SCREEN_CANNOT_WRITE_DELIVERY_ZIP"
    assert calls["matrix_modes"] == []
    assert [p.name for p in out_d.glob("*.zip") if not p.name.startswith("screen-")] == []


def test_fast_unit_gate1_full_linux_fail_fast_skips_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B3: In --mode full, Docker DSO failure halts immediately (DOCKER_DSO_FAILED) and never invokes host dso_verify."""
    calls = _setup_gate1_mocks(monkeypatch, tmp_path, docker_ok=False)
    rep = ap._gate1_exec(_g1_ns(calls["repo"], tmp_path / "out_b3"))
    assert rep["exit_code"] == 1 and rep["overall_status"] == "DOCKER_DSO_FAILED"
    assert calls["docker_called"] == 1 and calls["host_called"] == 0


def test_fast_unit_gate1_parity_rejects_content_canonical_diff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B4a: Dual parity rejects content_canonical_sha256 mismatch or missing/empty hash even when canonical_sha256 matches."""
    assert ap._check_dual_dso_parity(
        {"rc": 0, "status": "VERIFIED", "survived": 0, "caught_timeout": 0, "canonical_sha256": "c1", "content_canonical_sha256": None, "inputs": {"a": "1"}},
        {"rc": 0, "status": "VERIFIED", "survived": 0, "caught_timeout": 0, "canonical_sha256": "c1", "content_canonical_sha256": None, "inputs": {"a": "1"}},
    ) is False
    calls = _setup_gate1_mocks(monkeypatch, tmp_path, parity_diff="content")
    rep = ap._gate1_exec(_g1_ns(calls["repo"], tmp_path / "out_b4a"))
    assert rep["exit_code"] == 1 and rep["overall_status"] == "DUAL_CANONICAL_MISMATCH_OR_FAIL"


def test_fast_unit_gate1_parity_rejects_inputs_diff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B4b: Dual parity rejects differing, non-dict, or empty inputs dicts even when canonical hashes match."""
    for bad_inputs in ({}, "bad"):
        assert ap._check_dual_dso_parity(
            {"rc": 0, "status": "VERIFIED", "survived": 0, "caught_timeout": 0, "canonical_sha256": "c1", "content_canonical_sha256": "cc1", "inputs": bad_inputs},
            {"rc": 0, "status": "VERIFIED", "survived": 0, "caught_timeout": 0, "canonical_sha256": "c1", "content_canonical_sha256": "cc1", "inputs": bad_inputs},
        ) is False
    calls = _setup_gate1_mocks(monkeypatch, tmp_path, parity_diff="inputs")
    rep = ap._gate1_exec(_g1_ns(calls["repo"], tmp_path / "out_b4b"))
    assert rep["exit_code"] == 1 and rep["overall_status"] == "DUAL_CANONICAL_MISMATCH_OR_FAIL"


def test_fast_unit_gate1_parity_rejects_caught_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B4c: Dual parity rejects non-zero caught_timeout on either host or docker."""
    calls = _setup_gate1_mocks(monkeypatch, tmp_path, host_caught_timeout=1)
    rep = ap._gate1_exec(_g1_ns(calls["repo"], tmp_path / "out_b4c"))
    assert rep["exit_code"] == 1 and rep["overall_status"] == "DUAL_CANONICAL_MISMATCH_OR_FAIL"


def test_fast_unit_gate1_full_forbids_linux_skips_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B5a + N2 + S6: gate1 forbids Linux skips by default; empty/conflicting flags exit 2; explicit reason allowed & logged."""
    calls = _setup_gate1_mocks(monkeypatch, tmp_path, linux_skips=2)
    rep = ap._gate1_exec(_g1_ns(calls["repo"], tmp_path / "out_b5a"))
    assert rep["exit_code"] == 1 and rep["overall_status"] == "LINUX_SKIPS_FORBIDDEN"

    for bad_kw in ({"allow_linux_skips_reason": "   "}, {"allow_linux_skips_reason": "valid", "forbid_linux_skips": True}):
        with pytest.raises(ap.PipelineError) as e_bad:
            ap._resolve_gate1_plan(_g1_ns(calls["repo"], tmp_path / "out_bad", **bad_kw))
        assert e_bad.value.exit_code == 2

    rep_ok = ap._gate1_exec(_g1_ns(calls["repo"], tmp_path / "out_b5a_ok", allow_linux_skips_reason="known-non-linux"))
    assert rep_ok["exit_code"] == 0 and rep_ok["overall_status"] == "PASS"
    sk_chk = next(c for c in rep_ok["checks"] if c["name"] == "linux_skips_guard")
    assert sk_chk["details"] == {"skipped_count": 2, "allow_linux_skips_reason": "known-non-linux"}


def test_fast_unit_gate1_full_rejects_win_analogue_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B5b: In --mode full on Windows, windows_analogue failure fails immediately with WIN_ANALOGUE_FAILED."""
    calls = _setup_gate1_mocks(monkeypatch, tmp_path, win_ok=False, is_win=True)
    rep = ap._gate1_exec(_g1_ns(calls["repo"], tmp_path / "out_b5b"))
    assert rep["exit_code"] == 1 and rep["overall_status"] == "WIN_ANALOGUE_FAILED"
    assert calls["host_called"] == 0 and calls["docker_called"] == 0


def test_fast_unit_gate1_linux_fast_screen_failure_preserves_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B6: linux-fast-screen DSO failure exits 1 CHECK_FAIL and preserves json_path and survived_ids in details."""
    calls = _setup_gate1_mocks(monkeypatch, tmp_path, docker_ok=False)
    out_d = tmp_path / "out_b6"
    rep = ap._gate1_exec(_g1_ns(calls["repo"], out_d, mode="linux-fast-screen", out_zip=None))
    assert rep["exit_code"] == 1 and rep["overall_status"] == "CHECK_FAIL"
    scr = next(c for c in rep["checks"] if c["name"] == "dso_linux_screen")
    assert scr["details"]["delivery_ready"] is False
    assert scr["details"]["json_path"] == str((out_d / "dso_linux_screen.json").resolve())
    assert scr["details"]["survived_ids"] == ["M-1122334455"]


def test_fast_unit_gate1_store_cache_rejects_gate1_subcommand(tmp_path: Path) -> None:
    """B7a: store_stage_cache refuses subcommand='gate1' even with PASS status."""
    cdir = tmp_path / "cache_b7a"
    ap.store_stage_cache(cdir, "gate1", "a" * 64, {"exit_code": 0, "overall_status": "PASS", "tested_tree_oid": "b" * 40})
    assert list(cdir.glob("*.json")) if cdir.exists() else [] == []
    assert not (cdir / ("a" * 64 + ".json")).exists()


def test_fast_unit_gate1_store_cache_rejects_screen_status(tmp_path: Path) -> None:
    """B7b: NO_CACHE_STATUSES rejects SCREEN_PASS_NOT_DELIVERY_READY on both store and load."""
    cdir = tmp_path / "cache_b7b"
    key = "c" * 64
    payload = {"exit_code": 0, "overall_status": "SCREEN_PASS_NOT_DELIVERY_READY", "tested_tree_oid": "b" * 40}
    ap.store_stage_cache(cdir, "preflight-lint", key, payload)
    assert not (cdir / f"{key}.json").exists()
    cdir.mkdir(parents=True, exist_ok=True)
    fake_env = {"schema_version": 1, "cache_kind": "aud_pipeline:preflight-lint", "cache_key": key, "source_payload_sha256": ap._canonical_sha256(payload), "payload": payload}
    (cdir / f"{key}.json").write_text(json.dumps(fake_env), encoding="utf-8", newline="\n")
    assert ap.try_load_stage_cache(cdir, "preflight-lint", key, tested_tree_oid="b" * 40) is None


def test_fast_unit_gate1_td133_exhaustive_state_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-133 + S3: Unfiltered 9-dim itertools.product (768 combos) against independent expected table."""
    calls = _setup_gate1_mocks(monkeypatch, tmp_path, is_win=True)
    out_d = tmp_path / "td133_out"
    cache_d = tmp_path / "td133_cache"
    state = {"win_ok": True, "skips": 0, "d_ok": True, "p_ok": True}

    monkeypatch.setattr(ap, "_env_matrix_exec", lambda ns: (
        {"exit_code": 0, "overall_status": "NOT_RUN_PLATFORM", "elapsed_sec": 0.01, "checks": [{"name": "windows_analogue", "status": "PASS" if state["win_ok"] else "FAIL"}]}
        if ns.mode == "min-env" else
        {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": [{"name": "docker_linux", "status": "PASS", "details": {"skipped_count": state["skips"]}}]}
    ))
    monkeypatch.setattr(ap, "_run_docker_dso_verify", lambda **kw: calls.__setitem__("docker_called", calls["docker_called"] + 1) or {
        "rc": 0 if state["d_ok"] else 1, "status": "VERIFIED" if state["d_ok"] else "FAIL",
        "canonical_sha256": "c1", "content_canonical_sha256": "cc1", "inputs": {"pk": "1"},
        "survived": 0 if state["d_ok"] else 1, "caught_timeout": 0, "survived_ids": [] if state["d_ok"] else ["M-1"],
        "elapsed_sec": 0.01, "json_path": str(out_d / "s.json"),
    })
    monkeypatch.setattr(ap, "_run_host_dso_verify", lambda **kw: calls.__setitem__("host_called", calls["host_called"] + 1) or {
        "rc": 0, "status": "VERIFIED",
        "canonical_sha256": "c1" if state["p_ok"] else "DIFF", "content_canonical_sha256": "cc1", "inputs": {"pk": "1"},
        "survived": 0, "caught_timeout": 0, "survived_ids": [], "elapsed_sec": 0.01, "json_path": str(out_d / "h.json"),
    })

    def _expected(mode: str, req_dr: bool, out_zip_set: bool, forbid_skips: bool, reason: object, skips: int, win_ok: bool, d_ok: bool, p_ok: bool) -> tuple[int, str, bool | None, bool]:
        if reason is not None and not str(reason).strip():
            return 2, "INVALID_SKIP_ALLOW_REASON", None, False
        if forbid_skips and reason is not None:
            return 2, "CONFLICTING_LINUX_SKIP_FLAGS", None, False
        if mode == "linux-fast-screen":
            if req_dr:
                return 2, "SCREEN_CANNOT_BE_DELIVERY_READY", None, False
            if out_zip_set:
                return 2, "SCREEN_CANNOT_WRITE_DELIVERY_ZIP", None, False
            if skips > 0 and reason is None:
                return 1, "LINUX_SKIPS_FORBIDDEN", None, False
            return (0, "SCREEN_PASS_NOT_DELIVERY_READY", False, False) if d_ok else (1, "CHECK_FAIL", False, False)
        if not out_zip_set:
            return 2, "MISSING_OUT_ZIP", None, False
        if not win_ok:
            return 1, "WIN_ANALOGUE_FAILED", None, False
        if skips > 0 and reason is None:
            return 1, "LINUX_SKIPS_FORBIDDEN", None, False
        if not d_ok:
            return 1, "DOCKER_DSO_FAILED", None, False
        return (0, "PASS", True, True) if p_ok else (1, "DUAL_CANONICAL_MISMATCH_OR_FAIL", False, True)

    combos = list(itertools.product(
        ("full", "linux-fast-screen"),
        (False, True),
        (False, True),
        (False, True),
        (None, "", "known-non-linux"),
        (0, 1),
        (True, False),
        (True, False),
        (True, False),
    ))
    assert len(combos) == 768
    for mode, req_dr, oz_set, forb_sk, reason, skips, win_ok, d_ok, p_ok in combos:
        state.update({"win_ok": win_ok, "skips": skips, "d_ok": d_ok, "p_ok": p_ok})
        calls["host_called"] = 0
        ns = _g1_ns(
            calls["repo"], out_d, mode=mode, require_delivery_ready=req_dr,
            out_zip=str(out_d / "deliv.zip") if oz_set else None,
            forbid_linux_skips=forb_sk, allow_linux_skips_reason=reason,
        )
        exp_rc, exp_status, exp_dr, exp_host = _expected(mode, req_dr, oz_set, forb_sk, reason, skips, win_ok, d_ok, p_ok)
        if exp_rc == 2:
            with pytest.raises(ap.PipelineError) as e_inv:
                ap._gate1_exec(ns)
            assert e_inv.value.exit_code == 2 and e_inv.value.reason_code == exp_status
            assert calls["host_called"] == 0
            continue
        rep = ap._gate1_exec(ns)
        assert rep["exit_code"] == exp_rc and rep["overall_status"] == exp_status
        assert (calls["host_called"] > 0) == exp_host
        last_det = rep["checks"][-1]["details"]
        if exp_dr is not None:
            assert last_det["delivery_ready"] is exp_dr
        if mode == "linux-fast-screen":
            assert all(c["details"].get("delivery_ready") is not True for c in rep["checks"])
        if exp_status == "SCREEN_PASS_NOT_DELIVERY_READY":
            ap.store_stage_cache(cache_d, "gate1", "d" * 64, {"exit_code": rep["exit_code"], "overall_status": rep["overall_status"], "tested_tree_oid": "b" * 40})
            assert not cache_d.exists()


def test_fast_unit_gate1_cli_and_helper_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover gate1 CLI main(), POSIX full path, fail-fast halts, _opt_path, _count_pytest_skipped, _extract_survived_ids, and _run_host_dso_verify."""
    assert ap._opt_path(None) is None and ap._opt_path(tmp_path) == tmp_path.resolve()
    assert ap._count_pytest_skipped("\x1b[33m3 skipped\x1b[0m, 1 passed") == 3
    assert ap._count_pytest_skipped("5 passed in 0.1s") == 0
    assert ap._extract_survived_ids({"mutation": {"mutants": [{"status": "CAUGHT", "id": "A"}, {"status": "SURVIVED", "mutant_id": "M-X"}]}}) == ["M-X"]
    assert ap._extract_survived_ids({"mutation": None}) == []

    # _run_host_dso_verify forwards --work-parent and maps timeout to EXIT_INTERNAL
    seen_hcmd: list[list[str]] = []
    with monkeypatch.context() as mp_h:
        mp_h.setattr(ap.bounded_process, "run_bounded", lambda cmd, cwd, to, merge_stderr=False: seen_hcmd.append(list(cmd)) or ap.bounded_process.BoundedResult(0, True, None, b"", b"", "TIMEOUT"))
        with pytest.raises(ap.PipelineError) as e_hto:
            ap._run_host_dso_verify(repo_p=tmp_path, out_zip=tmp_path / "p.zip", dso_timeout=5.0, work_parent=tmp_path)
        assert e_hto.value.exit_code == 3 and e_hto.value.reason_code == "HOST_DSO_TIMEOUT"
        assert "--work-parent" in seen_hcmd[-1]

    # _gate1_exec fail-fast branches (preflight, ablate, dso-pack, POSIX full mode, ANSI output_tail fallback)
    calls = _setup_gate1_mocks(monkeypatch, tmp_path, is_win=False)
    out_d = tmp_path / "cli_out"
    ns_no_od = _g1_ns(calls["repo"], out_d, mode="linux-fast-screen", out_zip=None)
    ns_no_od.out_dir = None
    bad_namespaces = (
        _g1_ns(calls["repo"], out_d, mode="full", out_zip=None),
        ns_no_od,
        _g1_ns(calls["repo"], out_d, tests=[], test_files=[]),
    )
    for bad_ns in bad_namespaces:
        with pytest.raises(ap.PipelineError) as e_arg:
            ap._resolve_gate1_plan(bad_ns)
        assert e_arg.value.exit_code == 2

    # POSIX full mode CLI via ap.main(["gate1", ...]) + ANSI skip fallback in output_tail
    rep_posix = ap.main([
        "gate1", "--mode", "full", "--repo", str(calls["repo"]), "--task-id", "T-POS",
        "--out-zip", str(out_d / "pos.zip"), "--out-dir", str(out_d), "--tests", "t.py",
        "--docker-image", "img@sha256:" + "1" * 64, "--temp-dir", str(tmp_path / "tdp"),
        "--ablate-spec", str(tmp_path / "ab.json"), "--json-out", str(out_d / "pos.json"),
    ])
    assert rep_posix == 0 and calls["matrix_modes"] == ["output-form", "min-env"]

    for flag in ("pre_fail", "ablate_fail", "pack_fail"):
        calls[flag] = True
        r_f = ap._gate1_exec(_g1_ns(calls["repo"], out_d, ablate_spec="ab.json"))
        assert r_f["exit_code"] == 1
        calls[flag] = False

    sk_tail = ap._check_linux_skips({"checks": [{"details": {"output_tail": ["\x1b[33m4 skipped\x1b[0m"]}}]}, forbid_skips=True, allow_reason=None)
    assert sk_tail["status"] == "FAIL" and sk_tail["details"]["skipped_count"] == 4


def test_fast_unit_r2b_env_matrix_helpers_and_boundaries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-157 R2b (M2/S5): Direct coverage of _is_windows, _scrub_local_pytest_env extra, EMX_PATCH_MAX_REL_LEN=146, and empty --tests."""
    assert ap._is_windows() is (os.name == "nt")
    with monkeypatch.context() as mp_os:
        mp_os.setattr(ap.os, "name", "nt")
        assert ap._is_windows() is True
        mp_os.setattr(ap.os, "name", "posix")
        assert ap._is_windows() is False

    scrubbed = ap._scrub_local_pytest_env({"PYTHONPATH": "x", "PYTEST_ADDOPTS": "y", "KEEP": "1"}, extra={"FOO": "bar"})
    assert scrubbed == {"KEEP": "1", "PYTHONDONTWRITEBYTECODE": "1", "FOO": "bar"}

    assert ap.EMX_PATCH_MAX_REL_LEN == 146
    base_ok = tmp_path.anchor + ("a" * (47 - len(tmp_path.anchor)))
    assert len(base_ok) == 47
    ap.validate_temp_dir_max_path(base_ok, ap.EMX_PATCH_MAX_REL_LEN)
    with pytest.raises(ap.PipelineError) as e_mp:
        ap.validate_temp_dir_max_path(base_ok + "x", ap.EMX_PATCH_MAX_REL_LEN)
    assert e_mp.value.exit_code == 2 and e_mp.value.reason_code == "MAX_PATH_EXCEEDED"

    with _short_ascii_temp_dir(tmp_path, max_parent_len=15) as short_root:
        sp = Path(short_root)
        repo_e = sp / "repo_empty_tests"
        repo_e.mkdir()
        with monkeypatch.context() as mp_e:
            mp_e.setattr(ap, "_run_git_bounded", lambda r, a, timeout=120.0: b"a" * 40 + b"\n")
            for empty_t in (None, []):
                ns_e = argparse.Namespace(repo=str(repo_e), base="HEAD", pytest_timeout=30.0, docker_timeout=30.0, patch=None, temp_dir=str(sp / "td"), tests=empty_t)
                with pytest.raises(ap.PipelineError) as e_nt:
                    ap._env_matrix_exec(ns_e)
                assert e_nt.value.exit_code == 2 and e_nt.value.reason_code == "NO_TESTS_SPECIFIED"


def test_fast_unit_dso_pack_stage_collect_reports_measured_elapsed_sec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-157 R2b (N2/S7): dso_stage_collect reports measured elapsed_sec via injectable clock (no hardcoded 0.0)."""
    with _short_ascii_temp_dir(tmp_path, max_parent_len=15) as short_root:
        sp = Path(short_root)
        repo = sp / "repo_n2"
        base_n2 = _init_mini_repo(repo, {"scripts/mod.py": b"x = 1\n"})
        fx = _build_stage_fixture(sp / "fx", base_oid=base_n2, e24=False)
        p_n2 = _make_mini_patch(repo, {"scripts/mod.py": b"x = 2\n"}, sp / "n2.patch")
        monkeypatch.setattr(ap, "_run_git_bounded", lambda r, a, timeout=120.0: (base_n2 + "\n").encode("utf-8"))
        monkeypatch.setattr(ap, "check_spec_review_gate", lambda *a, **kw: {"status": "EXEMPT"})
        monkeypatch.setattr(ap, "build_reproducible_pack", lambda *a, **kw: {"zip": "ok"})
        monkeypatch.setattr(ap, "_STAGE_COLLECT_MONOTONIC", iter([10.0, 12.3456]).__next__)

        def _fake_dam_rb(cmd, cwd, to, env=None, merge_stderr=False):
            if "--json-out" in cmd:
                Path(cmd[cmd.index("--json-out") + 1]).write_text(json.dumps({"summary": {"total": 0}}), encoding="utf-8", newline="\n")
            return ap.bounded_process.BoundedResult(0, False, None, b"", b"", "OK")

        monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_dam_rb)

        rep_json = sp / "dp_n2.json"
        ar_n2 = sp / "ar_n2.json"
        ar_n2.write_bytes(b"{}\n")
        mg_n2 = sp / "mg_n2.json"
        mg_n2.write_bytes(b"{}\n")
        monkeypatch.setattr(ap.affected_tests, "compute_author_tree_oid", lambda *a, **kw: "c" * 40)
        monkeypatch.setattr(ap.affected_tests, "verify_affected_receipt", lambda *a, **kw: {"status": "PASS", "scope": "AFFECTED", "base_oid": base_n2, "author_tree_oid": "c" * 40, "tests_total": 1})
        monkeypatch.setattr(ap, "verify_mutate_gate_receipt", lambda *a, **kw: {"status": "PASS", "base_oid": base_n2, "author_tree_oid": "c" * 40})
        rc = ap.main([
            "dso-pack", "--repo", str(repo), "--task-id", fx["task_id"],
            "--stage-dir", str(fx["stage_dir"]), "--out-zip", str(sp / "out.zip"),
            "--collect-from-pb-out", str(fx["pb_out"]), "--plan", str(fx["plan"]),
            "--definition", str(fx["definition"]), "--patch", str(p_n2),
            "--affected-receipt", str(ar_n2), "--mutate-gate-receipt", str(mg_n2),
            "--json-out", str(rep_json),
        ])
        assert rc == 0
        doc = json.loads(rep_json.read_text(encoding="utf-8"))
        sc_chk = next(c for c in doc["checks"] if c["name"] == "dso_stage_collect")
        assert sc_chk["elapsed_sec"] == 2.346


def test_fast_unit_prepare_local_env_matrix_exec_dir_mod_add_del_parity(tmp_path: Path) -> None:
    """B-M5 regression (M-261204-1519-SO-1 #3): simultaneous modify+add+delete patch yields identical tree OID across _prepare_local_env_matrix_exec_dir, compute_tested_tree_oid, and dso_verify apply semantics."""
    with _short_ascii_temp_dir(tmp_path, max_parent_len=15) as short_root:
        sp = Path(short_root)
        repo = sp / "repo_bm5"
        base = _init_mini_repo(
            repo,
            {
                "scripts/keep_mod.py": b"v = 1\n",
                "scripts/to_delete.py": b"gone = True\n",
                "scripts/unchanged.py": b"stay = 1\n",
            },
        )
        (repo / "scripts/keep_mod.py").write_bytes(b"v = 2\n")
        (repo / "scripts/brand_new.py").write_bytes(b"added = True\n")
        subprocess.run(["git", "-C", str(repo), "add", "-N", "scripts/brand_new.py"], check=True)
        (repo / "scripts/to_delete.py").unlink()
        diff_bytes = subprocess.check_output(["git", "-C", str(repo), "diff", "--binary", "HEAD"])
        patch_p = sp / "mod_add_del.patch"
        patch_p.write_bytes(diff_bytes.replace(b"\r\n", b"\n"))
        subprocess.run(["git", "-C", str(repo), "reset", "-q", "--hard", "HEAD"], check=True)
        subprocess.run(["git", "-C", str(repo), "clean", "-fdq"], check=True)

        _, expected_tree = ap.compute_tested_tree_oid(repo, base, patch_p)

        # Match dso_verify.py apply semantics (git apply --whitespace=error + git add -A + write-tree)
        dso_clone = sp / "dso_clone"
        subprocess.run(["git", "clone", "-q", "-c", "core.autocrlf=false", "--no-local", str(repo), str(dso_clone)], check=True)
        subprocess.run(["git", "-C", str(dso_clone), "checkout", "-q", base], check=True)
        subprocess.run(["git", "-C", str(dso_clone), "apply", "--whitespace=error", str(patch_p)], check=True)
        subprocess.run(["git", "-C", str(dso_clone), "add", "-A"], check=True)
        dso_style_tree = subprocess.check_output(["git", "-C", str(dso_clone), "write-tree"], text=True).strip()
        assert dso_style_tree == expected_tree

        td = sp / "emx_td"
        td.mkdir()
        with ap._prepare_local_env_matrix_exec_dir(repo, base, patch_p, str(td)) as (exec_dir, exec_tree_oid, isolated):
            assert isolated is True
            assert exec_tree_oid == expected_tree == dso_style_tree
            assert (exec_dir / "scripts/keep_mod.py").read_bytes() == b"v = 2\n"
            assert (exec_dir / "scripts/brand_new.py").read_bytes() == b"added = True\n"
            assert not (exec_dir / "scripts/to_delete.py").exists()
        assert not subprocess.check_output(["git", "-C", str(repo), "status", "--porcelain"]).strip()


def test_fast_unit_env_matrix_local_rejects_dirty_or_tree_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-157 R2b (N4/S2/N4b): Without --patch, dirty tree or HEAD != base fails read-only with ENV_MATRIX_TREE_MISMATCH and writes zero objects."""
    with _short_ascii_temp_dir(tmp_path, max_parent_len=15) as short_root:
        sp = Path(short_root)
        repo = sp / "repo_s2"
        base = _init_mini_repo(repo, {"scripts/tests/test_s2.py": b"def test_s2():\n    assert True\n"})
        obj_count_before = len(list((repo / ".git" / "objects").rglob("*")))

        pytest_called: list[bool] = []
        monkeypatch.setattr(ap, "_scrub_local_pytest_env", lambda *a, **kw: pytest_called.append(True) or {})

        # 1. Untracked file makes working tree dirty without mutating git objects
        (repo / "untracked_note.txt").write_bytes(b"new untracked content not in objects\n")
        rep_dirty = sp / "s2_dirty.json"
        rc_dirty = ap.main(["env-matrix", "--repo", str(repo), "--base", base, "--mode", "output-form", "--tests", "scripts/tests/test_s2.py", "--temp-dir", str(sp / "td"), "--json-out", str(rep_dirty)])
        assert rc_dirty == ap.EXIT_CHECK_FAIL
        assert json.loads(rep_dirty.read_text(encoding="utf-8"))["overall_status"] == "ENV_MATRIX_TREE_MISMATCH"
        assert pytest_called == []
        assert len(list((repo / ".git" / "objects").rglob("*"))) == obj_count_before
        (repo / "untracked_note.txt").unlink()

        # 2. HEAD != base_oid mismatch
        (repo / "scripts/tests/test_s2.py").write_bytes(b"def test_s2():\n    assert 2 == 2\n")
        subprocess.run(["git", "-C", str(repo), "commit", "-am", "second"], check=True)
        assert ap.main(["env-matrix", "--repo", str(repo), "--base", base, "--mode", "output-form", "--tests", "scripts/tests/test_s2.py", "--temp-dir", str(sp / "td")]) == ap.EXIT_CHECK_FAIL
        assert pytest_called == []


def test_fast_unit_env_matrix_local_applies_patch_and_rejects_base_pass_patch_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-157 R2b (N4/S1/S5/N4a): Local modes run --patch in shared isolated clone; reject Base PASS -> patch FAIL & long temp_dir."""
    with _short_ascii_temp_dir(tmp_path, max_parent_len=15) as short_root:
        sp = Path(short_root)
        # Verify clean Base without --patch sets isolated_clone=False & checkout --detach base_oid ignores newer HEAD
        repo_fix = sp / "repo_fix"
        base_fix = _init_mini_repo(repo_fix, {"scripts/tests/test_sample.py": b"def test_ok():\n    assert 1 == 2\n"})
        fix_patch = _make_mini_patch(repo_fix, {"scripts/tests/test_sample.py": b"def test_ok():\n    assert 1 == 1\n"}, sp / "fix.patch")
        _, expected_fix_oid = ap.compute_tested_tree_oid(repo_fix, base_fix, fix_patch)
        (repo_fix / "scripts/tests/test_sample.py").write_bytes(b"def test_ok():\n    assert 3 == 4\n")
        subprocess.run(["git", "-C", str(repo_fix), "commit", "-am", "newer_head"], check=True)

        # Positive 1: Base FAIL + patch PASS (at base_fix, not newer_head) -> exit 0 in output-form & Windows min-env
        of_json = sp / "of_fix.json"
        rc_of = ap.main([
            "env-matrix", "--repo", str(repo_fix), "--base", base_fix, "--patch", str(fix_patch),
            "--mode", "output-form", "--tests", "scripts/tests/test_sample.py",
            "--temp-dir", str(sp / "td"), "--json-out", str(of_json),
        ])
        assert rc_of == 0
        of_det = json.loads(of_json.read_text(encoding="utf-8"))["checks"][0]["details"]
        assert of_det["isolated_clone"] is True and of_det["exec_tree_oid"] == expected_fix_oid
        assert not subprocess.check_output(["git", "-C", str(repo_fix), "status", "--porcelain"]).strip()

        with monkeypatch.context() as mp_win:
            mp_win.setattr(ap, "_is_windows", lambda: True)
            me_json = sp / "me_fix.json"
            rc_me = ap.main([
                "env-matrix", "--repo", str(repo_fix), "--base", base_fix, "--patch", str(fix_patch),
                "--mode", "min-env", "--allow-not-run-platform",
                "--tests", "scripts/tests/test_sample.py", "--temp-dir", str(sp / "td"), "--json-out", str(me_json),
            ])
            assert rc_me == 0
            wa_det = json.loads(me_json.read_text(encoding="utf-8"))["checks"][0]["details"]
            assert wa_det["isolated_clone"] is True and wa_det["exec_tree_oid"] == expected_fix_oid

        # Clean Base without --patch -> exit 0 with isolated_clone=False; whitespace-only patch -> exit 0
        repo_reg = sp / "repo_reg"
        base_reg = _init_mini_repo(repo_reg, {"scripts/tests/test_reg.py": b"def test_reg():\n    assert True\n"})
        clean_json = sp / "clean_nop.json"
        assert ap.main([
            "env-matrix", "--repo", str(repo_reg), "--base", base_reg,
            "--mode", "output-form", "--tests", "scripts/tests/test_reg.py",
            "--temp-dir", str(sp / "td"), "--json-out", str(clean_json),
        ]) == 0
        assert json.loads(clean_json.read_text(encoding="utf-8"))["checks"][0]["details"]["isolated_clone"] is False

        ws_patch = sp / "ws.patch"
        ws_patch.write_bytes(b"   \n")
        assert ap.main([
            "env-matrix", "--repo", str(repo_reg), "--base", base_reg, "--patch", str(ws_patch),
            "--mode", "output-form", "--tests", "scripts/tests/test_reg.py", "--temp-dir", str(sp / "td"),
        ]) == 0

        # Core Negative 1 (N4): Base PASS + patch FAIL -> MUST return exit 1
        fail_patch = _make_mini_patch(repo_reg, {"scripts/tests/test_reg.py": b"def test_reg():\n    assert False\n"}, sp / "fail.patch")

        rc_neg_of = ap.main([
            "env-matrix", "--repo", str(repo_reg), "--base", base_reg, "--patch", str(fail_patch),
            "--mode", "output-form", "--tests", "scripts/tests/test_reg.py", "--temp-dir", str(sp / "td"),
        ])
        assert rc_neg_of == ap.EXIT_CHECK_FAIL

        with monkeypatch.context() as mp_win2:
            mp_win2.setattr(ap, "_is_windows", lambda: True)
            assert ap.main([
                "env-matrix", "--repo", str(repo_reg), "--base", base_reg, "--patch", str(fail_patch),
                "--mode", "min-env", "--allow-not-run-platform",
                "--tests", "scripts/tests/test_reg.py", "--temp-dir", str(sp / "td"),
            ]) == ap.EXIT_CHECK_FAIL

        # Invalid/missing/empty-effect patch & S5 long-path budget enforcement with --patch (max_rel_len=146)
        bad_patch = sp / "bad.patch"
        bad_patch.write_text("diff --git a/missing.py b/missing.py\n--- a/missing.py\n+++ b/missing.py\n@@ -1 +1 @@\n-old\n+new\n", encoding="utf-8", newline="\n")
        assert ap.main(["env-matrix", "--repo", str(repo_reg), "--base", base_reg, "--patch", str(sp / "no_such.patch"), "--mode", "output-form", "--tests", "scripts/tests/test_reg.py", "--temp-dir", str(sp / "td")]) == ap.EXIT_INVALID_ARGS
        assert ap.main(["env-matrix", "--repo", str(repo_reg), "--base", base_reg, "--patch", str(bad_patch), "--mode", "output-form", "--tests", "scripts/tests/test_reg.py", "--temp-dir", str(sp / "td")]) == ap.EXIT_INVALID_ARGS

        noop_patch = sp / "noop.patch"
        noop_patch.write_text(
            "diff --git a/scripts/tests/test_reg.py b/scripts/tests/test_reg.py\n"
            "--- a/scripts/tests/test_reg.py\n+++ b/scripts/tests/test_reg.py\n"
            "@@ -1,2 +1,2 @@\n-def test_reg():\n+def test_reg():\n     assert True\n",
            encoding="utf-8",
            newline="\n",
        )
        assert ap.main(["env-matrix", "--repo", str(repo_reg), "--base", base_reg, "--patch", str(noop_patch), "--mode", "output-form", "--tests", "scripts/tests/test_reg.py", "--temp-dir", str(sp / "td")]) == ap.EXIT_CHECK_FAIL

        long_td = sp / ("x" * max(1, 50 - len(str(sp))))
        assert len(str(long_td)) >= 48
        assert ap.main(["env-matrix", "--repo", str(repo_reg), "--base", base_reg, "--patch", str(fix_patch), "--mode", "output-form", "--tests", "scripts/tests/test_reg.py", "--temp-dir", str(long_td)]) == ap.EXIT_INVALID_ARGS
        assert not long_td.exists()


def test_fast_unit_env_matrix_local_scrubs_pythonpath_and_pytest_addopts_prod_patch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-157 R2b (M2/N4c): Product-only --patch under caller PYTHONPATH + PYTEST_ADDOPTS=--deselect MUST fail (exit 1) in all local modes."""
    with _short_ascii_temp_dir(tmp_path, max_parent_len=15) as short_root:
        sp = Path(short_root)
        repo = sp / "repo_m2"
        base = _init_mini_repo(
            repo,
            {
                "scripts/calc_mod.py": b"def compute():\n    return 42\n",
                "scripts/tests/test_calc_mod.py": (
                    b"import sys\nfrom pathlib import Path\n"
                    b"sys.path.append(str(Path(__file__).resolve().parents[1]))\n"
                    b"import calc_mod\n\n"
                    b"def test_calc():\n    assert calc_mod.compute() == 42\n\n"
                    b"def test_unrelated():\n    assert True\n"
                ),
            },
        )
        prod_patch = _make_mini_patch(repo, {"scripts/calc_mod.py": b"def compute():\n    return 99\n"}, sp / "prod_only.patch")

        monkeypatch.setenv("PYTHONPATH", str(repo / "scripts"))
        monkeypatch.setenv("PYTEST_ADDOPTS", "--deselect=scripts/tests/test_calc_mod.py::test_calc")
        assert ap.main([
            "env-matrix", "--repo", str(repo), "--base", base, "--patch", str(prod_patch),
            "--mode", "output-form", "--tests", "scripts/tests/test_calc_mod.py", "--temp-dir", str(sp / "td"),
        ]) == ap.EXIT_CHECK_FAIL

        # Verify Win min-env and POSIX min-env both scrub PYTHONPATH and PYTEST_ADDOPTS
        with monkeypatch.context() as mp_win:
            mp_win.setattr(ap, "_is_windows", lambda: True)
            assert ap.main([
                "env-matrix", "--repo", str(repo), "--base", base, "--patch", str(prod_patch),
                "--mode", "min-env", "--allow-not-run-platform",
                "--tests", "scripts/tests/test_calc_mod.py", "--temp-dir", str(sp / "td"),
            ]) == ap.EXIT_CHECK_FAIL

        scrubbed_unit = ap._scrub_local_pytest_env({"PYTHONPATH": "x", "PYTEST_ADDOPTS": "y", "KEEP_ME": "z"})
        assert scrubbed_unit == {"KEEP_ME": "z", "PYTHONDONTWRITEBYTECODE": "1"}

        seen_lin_envs: list[dict[str, str]] = []
        seen_lin_cmds: list[list[str]] = []
        with monkeypatch.context() as mp_lin:
            mp_lin.setattr(ap, "_is_windows", lambda: False)
            mp_lin.setattr(ap, "_prepare_local_env_matrix_exec_dir", lambda *a: contextlib.nullcontext((repo, "a" * 40, False)))

            def _fake_lin_rb(cmd, cwd, to, env=None, merge_stderr=False):
                seen_lin_envs.append(dict(env or {}))
                seen_lin_cmds.append(list(cmd))
                return ap.bounded_process.BoundedResult(0, False, None, b"1 passed in 0.1s\n", b"", "OK")

            mp_lin.setattr(ap.bounded_process, "run_bounded", _fake_lin_rb)
            rc_lin = ap.main(["env-matrix", "--repo", str(repo), "--base", base, "--mode", "min-env", "--tests", "scripts/tests/test_calc_mod.py", "--temp-dir", str(sp / "td")])
            assert rc_lin == 0 and seen_lin_envs and "PYTHONDONTWRITEBYTECODE=1" in seen_lin_cmds[-1]
            assert seen_lin_envs[-1].get("PYTHONDONTWRITEBYTECODE") == "1"
            assert "PYTHONPATH" not in seen_lin_envs[-1] and "PYTEST_ADDOPTS" not in seen_lin_envs[-1]


def test_fast_unit_ensure_safe_temp_dir_rejects_without_creating(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _short_ascii_temp_dir(tmp_path, max_parent_len=15) as short_root:
        root_p = Path(short_root)
        repo = root_p / "repo"
        repo.mkdir()

        # Non-existent multi-level temp dir (with space char ord==32) auto-created & idempotent on re-run
        nested = root_p / "r2 a" / "b"
        assert not nested.parent.exists()
        created, mp = ap.ensure_safe_temp_dir(nested, [repo])
        assert created.is_dir() and created == Path(os.path.realpath(str(nested), strict=False))
        assert mp["outer_len"] <= 240
        again, _ = ap.ensure_safe_temp_dir(nested, [repo])
        assert again == created

        # Empty string with ASCII CWD outside repo fails TEMP_NON_ASCII without mkdir
        cwd_safe = root_p / "cwd_ok"
        cwd_safe.mkdir()
        with monkeypatch.context() as mp_cwd:
            mp_cwd.chdir(cwd_safe)
            with pytest.raises(ap.PipelineError) as e_empty:
                ap.ensure_safe_temp_dir("", [repo])
            assert e_empty.value.exit_code == 2 and e_empty.value.reason_code == "TEMP_NON_ASCII"

        # Exact MAX_PATH boundary for default max_rel_len=146 (kills 146 -> 147 delta): base_len=47 -> outer=240 passes, 48 -> 241 fails
        base47 = root_p / ("x" * max(1, 47 - len(str(root_p)) - 1))
        if len(str(base47)) < 47:
            base47 = Path(str(base47) + ("y" * (47 - len(str(base47)))))
        assert len(str(base47)) == 47
        ok_b, ok_mp = ap.ensure_safe_temp_dir(base47, [repo])
        assert ok_mp["outer_len"] == 240 and ok_b.is_dir()
        base48 = Path(str(base47) + "z")
        assert len(str(base48)) == 48
        with pytest.raises(ap.PipelineError) as e_48:
            ap.ensure_safe_temp_dir(base48, [repo])
        assert e_48.value.exit_code == 2 and e_48.value.reason_code == "MAX_PATH_EXCEEDED"
        assert not base48.exists()

        # Inside forbidden root rejected WITHOUT creating directory (including very long absolute path -> kills `not os.path.isabs` drop)
        in_repo = repo / "never_created" / "sub"
        with pytest.raises(ap.PipelineError) as e_in:
            ap.ensure_safe_temp_dir(in_repo, [repo])
        assert e_in.value.exit_code == 2 and e_in.value.reason_code == "DIR_INSIDE_FORBIDDEN_ROOT"
        assert not in_repo.parent.exists()

        long_in_repo = repo / ("r" * 165)
        with pytest.raises(ap.PipelineError) as e_in_long:
            ap.ensure_safe_temp_dir(long_in_repo, [repo])
        assert e_in_long.value.exit_code == 2 and e_in_long.value.reason_code == "DIR_INSIDE_FORBIDDEN_ROOT"

        # Verify _env_matrix_exec passes exact max_rel_len=60 to ensure_safe_temp_dir
        import argparse as _argparse

        captured_em: dict[str, Any] = {}

        def _spy_em_td(td: Any, roots: Any, *, max_rel_len: int = 146, label: str = "--temp-dir") -> tuple[Path, dict[str, int]]:
            captured_em["max_rel_len"] = max_rel_len
            raise ap.PipelineError(ap.EXIT_INVALID_ARGS, "SPY_STOP", "stop")

        with monkeypatch.context() as mp_spy:
            mp_spy.setattr(ap, "ensure_safe_temp_dir", _spy_em_td)
            ns_em = _argparse.Namespace(repo=str(repo), base="HEAD", pytest_timeout=5.0, docker_timeout=5.0, temp_dir=str(root_p / "em_td"), patch=None, tests=["t.py"], mode="output-form")
            mp_spy.setattr(ap, "_run_git_bounded", lambda *a, **kw: b"a" * 40 + b"\n")
            with pytest.raises(ap.PipelineError) as e_spy:
                ap._env_matrix_exec(ns_em)
            assert e_spy.value.reason_code == "SPY_STOP" and captured_em.get("max_rel_len") == 60

        # Non-ASCII / relative / >240 rejected WITHOUT creating directory
        for bad, code in (
            (str(root_p / "中文" / "sub"), "TEMP_NON_ASCII"),
            ("rel/tmp/sub", "TEMP_NOT_ABSOLUTE"),
            (str(root_p / "long_parent" / ("k" * 160)), "MAX_PATH_EXCEEDED"),
        ):
            with pytest.raises(ap.PipelineError) as e_bad:
                ap.ensure_safe_temp_dir(bad, [repo])
            assert e_bad.value.exit_code == 2 and e_bad.value.reason_code == code
            if os.path.isabs(bad):
                assert not Path(bad).parent.exists()

        # Realpath expansion that exceeds MAX_PATH (step 4) or symlink/reparse ancestor (step 3) never creates dir
        exp_target = root_p / "short_alias_nonexist"
        orig_realpath = ap.os.path.realpath
        monkeypatch.setattr(ap.os.path, "realpath", lambda s, strict=False: str(root_p / ("long_" * 35)) if "short_alias" in str(s) else orig_realpath(s, strict=strict))
        with pytest.raises(ap.PipelineError) as e_exp:
            ap.ensure_safe_temp_dir(exp_target, [repo])
        assert e_exp.value.exit_code == 2 and e_exp.value.reason_code == "MAX_PATH_EXCEEDED"
        assert not exp_target.exists()
        monkeypatch.setattr(ap.os.path, "realpath", orig_realpath)

        link_child = root_p / "reparse_parent" / "child"
        with monkeypatch.context() as mp_rep:
            mp_rep.setattr(ap, "_has_reparse_or_symlink_ancestor", lambda p: True)
            with pytest.raises(ap.PipelineError) as e_rep:
                ap.ensure_safe_temp_dir(link_child, [repo])
            assert e_rep.value.exit_code == 2 and e_rep.value.reason_code == "REPARSE_OR_SYMLINK_FORBIDDEN"
            assert not link_child.parent.exists()

        # temp_dir=None uses TEMP env when set, and falls back to tempfile.gettempdir when TEMP unset
        env_td = root_p / "env"
        monkeypatch.setenv("TEMP", str(env_td))
        got_env, _ = ap.ensure_safe_temp_dir(None, [repo])
        assert got_env == Path(orig_realpath(str(env_td), strict=False)) and env_td.is_dir()

        fb_td = root_p / "fb"
        monkeypatch.delenv("TEMP", raising=False)
        monkeypatch.setattr(ap.tempfile, "gettempdir", lambda: str(fb_td))
        got_fb, _ = ap.ensure_safe_temp_dir(None, [repo])
        assert got_fb == Path(orig_realpath(str(fb_td), strict=False)) and fb_td.is_dir()


def test_fast_unit_ensure_safe_temp_dir_post_mkdir_reparse_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _short_ascii_temp_dir(tmp_path, max_parent_len=15) as short_root:
        root_p = Path(short_root)
        repo = root_p / "repo"
        repo.mkdir()
        target = root_p / "n1_td"

        calls = {"n": 0}

        def fake_reparse(p: Path) -> bool:
            calls["n"] += 1
            return calls["n"] >= 2

        monkeypatch.setattr(ap, "_has_reparse_or_symlink_ancestor", fake_reparse)
        with pytest.raises(ap.PipelineError) as exc:
            ap.ensure_safe_temp_dir(target, [repo])
        assert exc.value.exit_code == 2 and exc.value.reason_code == "REPARSE_OR_SYMLINK_FORBIDDEN"
        assert calls["n"] >= 2


def test_fast_unit_ensure_safe_temp_dir_rejects_control_chars_and_mkdir_oserror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _short_ascii_temp_dir(tmp_path, max_parent_len=15) as short_root:
        root_p = Path(short_root)
        repo = root_p / "repo"
        repo.mkdir()

        for bad_c0 in (str(root_p / "a\x00b"), str(root_p / "a\x1fb")):
            with pytest.raises(ap.PipelineError) as e_c0:
                ap.ensure_safe_temp_dir(bad_c0, [repo])
            assert e_c0.value.exit_code == 2 and e_c0.value.reason_code == "TEMP_INVALID_CHARS"

        reg = root_p / "f.txt"
        reg.write_text("file", encoding="utf-8", newline="\n")
        with pytest.raises(ap.PipelineError) as e_file:
            ap.ensure_safe_temp_dir(reg, [repo])
        assert e_file.value.exit_code == 2 and e_file.value.reason_code == "INVALID_EXTERNAL_DIR"
        with pytest.raises(ap.PipelineError) as e_fsub:
            ap.ensure_safe_temp_dir(reg / "sub", [repo])
        assert e_fsub.value.exit_code == 2 and e_fsub.value.reason_code == "TEMP_DIR_CREATE_FAILED"

        deny_dir = root_p / "deny"

        def fail_mkdir(self: Path, parents: bool = False, exist_ok: bool = False) -> None:
            raise PermissionError("denied")

        monkeypatch.setattr(Path, "mkdir", fail_mkdir)
        with pytest.raises(ap.PipelineError) as e_perm:
            ap.ensure_safe_temp_dir(deny_dir, [repo])
        assert e_perm.value.exit_code == 2 and e_perm.value.reason_code == "TEMP_DIR_CREATE_FAILED"


def test_fast_unit_collect_dso_stage_sha_mismatch(tmp_path: Path) -> None:
    fx = _build_stage_fixture(tmp_path)
    (fx["pb_out"] / "authored" / "scripts/sub/a_mod.py").write_bytes(b"TAMPERED\n")
    with pytest.raises(ap.PipelineError) as exc:
        ap.collect_dso_stage(
            pb_out_dir=fx["pb_out"],
            plan_path=fx["plan"],
            definition_path=fx["definition"],
            patch_path=fx["patch"],
            stage_dir=fx["stage_dir"],
            forbidden_roots=[tmp_path / "repo"],
        )
    assert exc.value.exit_code == ap.EXIT_CHECK_FAIL and exc.value.reason_code == "STAGE_AUTHOR_SHA_MISMATCH"
    assert not fx["stage_dir"].exists()


def test_fast_unit_collect_dso_stage_e24_required(tmp_path: Path) -> None:
    # Missing e24_discover.json fails when e24=true (either in definition or plan)
    fx = _build_stage_fixture(tmp_path / "c1", e24=True, create_e24_in_pb=False, create_e24_near_def=False)
    with pytest.raises(ap.PipelineError) as exc:
        ap.collect_dso_stage(
            pb_out_dir=fx["pb_out"],
            plan_path=fx["plan"],
            definition_path=fx["definition"],
            patch_path=fx["patch"],
            stage_dir=fx["stage_dir"],
            forbidden_roots=[tmp_path / "repo"],
        )
    assert exc.value.exit_code == 2 and exc.value.reason_code == "STAGE_E24_DISCOVER_MISSING"
    assert not fx["stage_dir"].exists()

    # e24 only true in plan.json (definition.json false) still requires e24_discover.json
    fx_plan = _build_stage_fixture(tmp_path / "c_plan", e24=False, create_e24_in_pb=False)
    p_doc = json.loads(fx_plan["plan"].read_text(encoding="utf-8"))
    p_doc["e24"] = True
    fx_plan["plan"].write_bytes((json.dumps(p_doc) + "\n").encode("utf-8"))
    with pytest.raises(ap.PipelineError) as exc_p:
        ap.collect_dso_stage(
            pb_out_dir=fx_plan["pb_out"],
            plan_path=fx_plan["plan"],
            definition_path=fx_plan["definition"],
            patch_path=fx_plan["patch"],
            stage_dir=fx_plan["stage_dir"],
            forbidden_roots=[tmp_path / "repo"],
        )
    assert exc_p.value.exit_code == 2 and exc_p.value.reason_code == "STAGE_E24_DISCOVER_MISSING"

    # e24 only true in definition.json (plan.json false) still requires e24_discover.json (kills M-c47628d821)
    fx_def_only = _build_stage_fixture(tmp_path / "c_def_only", e24=True, create_e24_in_pb=False, create_e24_near_def=False)
    p_off = json.loads(fx_def_only["plan"].read_text(encoding="utf-8"))
    p_off["e24"] = False
    fx_def_only["plan"].write_bytes((json.dumps(p_off) + "\n").encode("utf-8"))
    with pytest.raises(ap.PipelineError) as exc_d:
        ap.collect_dso_stage(
            pb_out_dir=fx_def_only["pb_out"],
            plan_path=fx_def_only["plan"],
            definition_path=fx_def_only["definition"],
            patch_path=fx_def_only["patch"],
            stage_dir=fx_def_only["stage_dir"],
            forbidden_roots=[tmp_path / "repo"],
        )
    assert exc_d.value.exit_code == 2 and exc_d.value.reason_code == "STAGE_E24_DISCOVER_MISSING"

    # e24=false allows omitting e24_discover.json
    fx_off = _build_stage_fixture(tmp_path / "c2", e24=False, create_e24_in_pb=False, e24_evidence=None)
    info = ap.collect_dso_stage(
        pb_out_dir=fx_off["pb_out"],
        plan_path=fx_off["plan"],
        definition_path=fx_off["definition"],
        patch_path=fx_off["patch"],
        stage_dir=fx_off["stage_dir"],
        forbidden_roots=[tmp_path / "repo"],
    )
    assert info["has_e24_discover"] is False and not (fx_off["stage_dir"] / "e24_discover.json").exists()

    # Invalid JSON in e24_discover.json rejected fail-closed before touching stage_dir
    fx_bad = _build_stage_fixture(tmp_path / "c3", e24=True, create_e24_in_pb=True)
    (fx_bad["pb_out"] / "e24_discover.json").write_bytes(b"{bad json")
    with pytest.raises(ap.PipelineError) as exc2:
        ap.collect_dso_stage(
            pb_out_dir=fx_bad["pb_out"],
            plan_path=fx_bad["plan"],
            definition_path=fx_bad["definition"],
            patch_path=fx_bad["patch"],
            stage_dir=fx_bad["stage_dir"],
            forbidden_roots=[tmp_path / "repo"],
        )
    assert exc2.value.exit_code == 2 and exc2.value.reason_code == "STAGE_METADATA_INVALID" and not fx_bad["stage_dir"].exists()


def test_fast_unit_collect_dso_stage_rejects_nonempty_stage_dir(tmp_path: Path) -> None:
    fx = _build_stage_fixture(tmp_path)
    stale = fx["stage_dir"] / "evidence" / "stale.json"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text('{"stale": 1}\n', encoding="utf-8", newline="\n")

    with pytest.raises(ap.PipelineError) as exc:
        ap.collect_dso_stage(
            pb_out_dir=fx["pb_out"],
            plan_path=fx["plan"],
            definition_path=fx["definition"],
            patch_path=fx["patch"],
            stage_dir=fx["stage_dir"],
            forbidden_roots=[tmp_path / "repo"],
        )
    assert exc.value.exit_code == 2 and exc.value.reason_code == "STAGE_DIR_NOT_EMPTY"
    assert stale.is_file()

    # Empty pre-existing directory IS accepted
    empty_stage = tmp_path / "empty_stage"
    empty_stage.mkdir()
    res = ap.collect_dso_stage(
        pb_out_dir=fx["pb_out"],
        plan_path=fx["plan"],
        definition_path=fx["definition"],
        patch_path=fx["patch"],
        stage_dir=empty_stage,
        forbidden_roots=[tmp_path / "repo"],
    )
    assert res["stage_dir"] == str(Path(os.path.realpath(str(empty_stage), strict=False)))


def test_fast_unit_collect_dso_stage_metadata_mismatch(tmp_path: Path) -> None:
    fx = _build_stage_fixture(tmp_path / "m1")
    d_doc = json.loads(fx["definition"].read_text(encoding="utf-8"))
    d_doc["task_id"] = "OTHER-TASK"
    fx["definition"].write_bytes((json.dumps(d_doc) + "\n").encode("utf-8"))
    with pytest.raises(ap.PipelineError) as e_tid:
        ap.collect_dso_stage(
            pb_out_dir=fx["pb_out"], plan_path=fx["plan"], definition_path=fx["definition"],
            patch_path=fx["patch"], stage_dir=fx["stage_dir"], forbidden_roots=[tmp_path / "repo"],
        )
    assert e_tid.value.exit_code == 2 and e_tid.value.reason_code == "STAGE_METADATA_MISMATCH"

    fx2 = _build_stage_fixture(tmp_path / "m2")
    d_doc2 = json.loads(fx2["definition"].read_text(encoding="utf-8"))
    d_doc2["base_oid"] = "b" * 40
    fx2["definition"].write_bytes((json.dumps(d_doc2) + "\n").encode("utf-8"))
    with pytest.raises(ap.PipelineError) as e_base:
        ap.collect_dso_stage(
            pb_out_dir=fx2["pb_out"], plan_path=fx2["plan"], definition_path=fx2["definition"],
            patch_path=fx2["patch"], stage_dir=fx2["stage_dir"], forbidden_roots=[tmp_path / "repo"],
        )
    assert e_base.value.exit_code == 2 and e_base.value.reason_code == "STAGE_METADATA_MISMATCH"

    # CLI task_id / base_oid / --prompt / structured authors mismatch
    fx3 = _build_stage_fixture(tmp_path / "m3", structured_authors=True)
    for kwargs in (
        {"task_id": "WRONG-TID"},
        {"base_oid": "c" * 40},
        {"prompt_path": fx3["patch"]},
    ):
        with pytest.raises(ap.PipelineError) as e_cli:
            ap.collect_dso_stage(
                pb_out_dir=fx3["pb_out"], plan_path=fx3["plan"], definition_path=fx3["definition"],
                patch_path=fx3["patch"], stage_dir=fx3["stage_dir"], forbidden_roots=[tmp_path / "repo"], **kwargs,
            )
        assert e_cli.value.exit_code == 2 and e_cli.value.reason_code == "STAGE_METADATA_MISMATCH"


def test_fast_unit_collect_dso_stage_flat_and_structured_compat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import dso_verify as dv

    with _short_ascii_temp_dir(tmp_path) as short_root:
        root_p = Path(short_root)
        repo = root_p / "repo"
        base_oid = _init_mini_repo(repo, {"scripts/z_mod.py": b"x = 1\n", "scripts/sub/a_mod.py": b"y = 2\n"})
        fx = _build_stage_fixture(root_p / "ok1", base_oid=base_oid, e24_evidence="   ")
        ev1 = root_p / "ok1" / "preflight.json"
        ev1.write_text('{"ok": true}\n', encoding="utf-8", newline="\n")

        info = ap.collect_dso_stage(
            pb_out_dir=fx["pb_out"],
            plan_path=fx["plan"],
            definition_path=fx["definition"],
            patch_path=fx["patch"],
            stage_dir=fx["stage_dir"],
            forbidden_roots=[repo],
            task_id=fx["task_id"],
            base_oid=base_oid.upper(),
            prompt_path=fx["prompt"],
            evidence_files=[ev1],
        )
        assert info["author_count"] == 2 and info["has_e24_discover"] is True and info["evidence_files"] == ["preflight.json"]
        st_raw = (fx["stage_dir"] / "authors.json").read_text(encoding="utf-8")
        assert '\n  "task_id":' in st_raw
        st_authors = json.loads(st_raw)
        assert st_authors == {
            "task_id": fx["task_id"],
            "base_oid": base_oid,
            "authors": [
                {"path": "scripts/sub/a_mod.py", "sha256": fx["hashes"]["scripts/sub/a_mod.py"]},
                {"path": "scripts/z_mod.py", "sha256": fx["hashes"]["scripts/z_mod.py"]},
            ],
        }
        assert (fx["stage_dir"] / "evidence" / "preflight.json").read_text(encoding="utf-8") == '{"ok": true}\n'
        assert (fx["stage_dir"] / "e24_discover.json").is_file()
        # Verify authored bytes are actually written to stage/authors/ (kills M-b8e46abdb4)
        assert (fx["stage_dir"] / "authors" / "scripts" / "z_mod.py").read_bytes() == b"def alpha():\n    return 1\n"
        assert (fx["stage_dir"] / "authors" / "scripts" / "sub" / "a_mod.py").read_bytes() == b"def beta():\n    return 2\n"

        # Verify defn["e24_evidence"] near definition.json is used cleanly & takes precedence over pb_out/e24_discover.json (kills M-96f041f634 & M-7801783e3a)
        fx_prec = _build_stage_fixture(root_p / "ok_prec", base_oid=base_oid, e24=True, create_e24_in_pb=True, create_e24_near_def=True)
        (fx_prec["definition"].parent / "e24_discover.json").write_text('{"source": "near_def"}\n', encoding="utf-8", newline="\n")
        (fx_prec["pb_out"] / "e24_discover.json").write_text('{"source": "in_pb"}\n', encoding="utf-8", newline="\n")
        ap.collect_dso_stage(
            pb_out_dir=fx_prec["pb_out"], plan_path=fx_prec["plan"], definition_path=fx_prec["definition"],
            patch_path=fx_prec["patch"], stage_dir=fx_prec["stage_dir"], forbidden_roots=[repo],
        )
        assert json.loads((fx_prec["stage_dir"] / "e24_discover.json").read_text(encoding="utf-8")) == {"source": "near_def"}

        fx_near_only = _build_stage_fixture(root_p / "ok_near_only", base_oid=base_oid, e24=True, create_e24_in_pb=False, create_e24_near_def=True)
        info_near = ap.collect_dso_stage(
            pb_out_dir=fx_near_only["pb_out"], plan_path=fx_near_only["plan"], definition_path=fx_near_only["definition"],
            patch_path=fx_near_only["patch"], stage_dir=fx_near_only["stage_dir"], forbidden_roots=[repo],
        )
        assert info_near["has_e24_discover"] is True and (fx_near_only["stage_dir"] / "e24_discover.json").is_file()

        # Verify CLI dso-pack --collect-from-pb-out end-to-end (incl. --e24-discover and nested stage_dir) + dso_verify._check_pack_integrity compatibility
        out_zip = root_p / "out_pack.zip"
        out_json = root_p / "pack_rep.json"
        cli_stage = root_p / "cli_nested" / "cli_stage"
        ev_cli_e24 = root_p / "ok_cli_e24.json"
        ev_cli_e24.write_text('{"cli_e24": true}\n', encoding="utf-8", newline="\n")
        fx_cli = _build_stage_fixture(
            root_p / "ok_cli", base_oid=base_oid, e24=True, create_e24_in_pb=False,
            create_e24_near_def=True, structured_authors=True, authors_dir_name="authors",
        )
        # Patch diff only on docs/ so spec gate passes cleanly, with minimal stub diff_ast_mutate.py in synthetic mini repo
        (repo / "docs").mkdir(exist_ok=True)
        (repo / "docs/note.md").write_text("hi\n", encoding="utf-8", newline="\n")
        (repo / "scripts").mkdir(exist_ok=True)
        (repo / "scripts/diff_ast_mutate.py").write_text(
            "import json, sys, pathlib\n"
            "args = sys.argv[1:]\n"
            "out = pathlib.Path(args[args.index('--json-out') + 1])\n"
            "out.write_text(json.dumps({'summary': {'total': 0}}), encoding='utf-8')\n",
            encoding="utf-8",
            newline="\n",
        )
        (repo / "scripts" / "tests").mkdir(parents=True, exist_ok=True)
        (repo / "scripts/tests/test_check_consistency.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8", newline="\n")
        subprocess.run(["git", "-C", str(repo), "add", "docs/note.md", "scripts/diff_ast_mutate.py", "scripts/tests/test_check_consistency.py"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "doc"], check=True)
        base_doc = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
        (repo / "docs/note.md").write_text("hi v2\n", encoding="utf-8", newline="\n")
        doc_patch = subprocess.check_output(["git", "-C", str(repo), "diff", base_doc])
        subprocess.run(["git", "-C", str(repo), "checkout", "--", "docs/note.md"], check=True)
        (fx_cli["plan"]).write_bytes((json.dumps({"task_id": fx_cli["task_id"], "base_oid": base_doc, "e24": True}) + "\n").encode("utf-8"))
        d_c = json.loads(fx_cli["definition"].read_text(encoding="utf-8"))
        d_c["base_oid"] = base_doc
        fx_cli["definition"].write_bytes((json.dumps(d_c) + "\n").encode("utf-8"))
        a_c = json.loads((fx_cli["pb_out"] / "authors.json").read_text(encoding="utf-8"))
        a_c["base_oid"] = base_doc
        (fx_cli["pb_out"] / "authors.json").write_bytes((json.dumps(a_c) + "\n").encode("utf-8"))
        fx_cli["patch"].write_bytes(doc_patch)
        wt_doc = root_p / "wt_doc"
        (wt_doc / "docs").mkdir(parents=True, exist_ok=True)
        (wt_doc / "docs/note.md").write_text("hi v2\n", encoding="utf-8", newline="\n")
        doc_tree = ap.affected_tests.compute_author_tree_oid(repo, base_doc, ["docs/note.md"], worktree_root=wt_doc)
        ar_doc = ap.affected_tests.build_affected_receipt(
            base_oid=base_doc, author_tree_oid=doc_tree, author_paths=["docs/note.md"],
            result={
                "status": "PASS", "scope": "AFFECTED",
                "selected_files": ["scripts/tests/test_check_consistency.py"],
                "executed_files": ["scripts/tests/test_check_consistency.py"],
                "groups": [{"name": "g1", "rc": 0, "files": ["scripts/tests/test_check_consistency.py"], "tests": 1, "failures": 0, "errors": 0}],
                "tests_total": 1, "failures": 0, "errors": 0, "skipped": 0,
                "started_at_utc": "2026-12-31T00:00:00Z", "ended_at_utc": "2026-12-31T00:00:01Z",
                "last_failed_load_status": "NOT_CONFIGURED", "extra_last_failed": [],
                "stages": [
                    {"name": "ast_guards", "order": 1, "status": "PASS", "rc": 0, "files_or_nodeids": list(ap.affected_tests.ALL_AST_GUARD_NODEIDS), "started_at_utc": "2026-12-31T00:00:00Z", "ended_at_utc": "2026-12-31T00:00:00Z"},
                    {"name": "changed_and_last_failed", "order": 2, "status": "PASS", "rc": 0, "files_or_nodeids": [], "started_at_utc": "2026-12-31T00:00:00Z", "ended_at_utc": "2026-12-31T00:00:00Z"},
                    {"name": "remaining_affected", "order": 3, "status": "PASS", "rc": 0, "files_or_nodeids": ["scripts/tests/test_check_consistency.py"], "started_at_utc": "2026-12-31T00:00:00Z", "ended_at_utc": "2026-12-31T00:00:01Z"},
                ],
            },
        )
        ar_doc_p = ap.affected_tests.write_affected_receipt(root_p / "ar_doc.json", ar_doc)
        mg_doc_p = root_p / "mg_doc.json"
        mg_doc_p.write_text(json.dumps({"schema_version": ap.MUTATE_GATE_SCHEMA_VERSION, "base_oid": base_doc, "author_tree_oid": doc_tree, "status": "NOT_REQUIRED"}), encoding="utf-8", newline="\n")

        assert ap.main([
            "dso-pack", "--repo", str(repo), "--base", base_doc, "--task-id", fx_cli["task_id"],
            "--collect-from-pb-out", str(fx_cli["pb_out"]), "--plan", str(fx_cli["plan"]),
            "--definition", str(fx_cli["definition"]), "--e24-discover", str(ev_cli_e24),
            "--patch", str(fx_cli["patch"]), "--affected-receipt", str(ar_doc_p), "--mutate-gate-receipt", str(mg_doc_p), "--evidence-file", str(ev1),
            "--stage-dir", str(cli_stage), "--out-zip", str(out_zip), "--json-out", str(out_json),
        ]) == 0
        assert (cli_stage / "e24_discover.json").read_text(encoding="utf-8") == '{"cli_e24": true}\n'
        rep = json.loads(out_json.read_text(encoding="utf-8"))
        col_chk = next(c for c in rep["checks"] if c["name"] == "dso_stage_collect")
        assert col_chk["status"] == "PASS" and 0.0 <= col_chk["elapsed_sec"] < 60.0

        ext_dir = root_p / "ext"
        ext_files = dv.safe_extract_zip(out_zip, ext_dir)
        ok_pi, pi_reason, pi_det, _ = dv._check_pack_integrity(ext_dir, ext_files)
        assert ok_pi and pi_reason == "OK" and pi_det["task_id"] == fx_cli["task_id"]

        # CLI negative: --collect-from-pb-out missing --plan/--definition/--patch; C1 non-empty stage_dir fails before ZIP
        for missing_args in (
            ["--definition", str(fx_cli["definition"]), "--patch", str(fx_cli["patch"])],
            ["--plan", str(fx_cli["plan"]), "--patch", str(fx_cli["patch"])],
            ["--plan", str(fx_cli["plan"]), "--definition", str(fx_cli["definition"])],
        ):
            assert ap.main([
                "dso-pack", "--repo", str(repo), "--base", base_doc, "--task-id", fx_cli["task_id"],
                "--collect-from-pb-out", str(fx_cli["pb_out"]), *missing_args,
                "--stage-dir", str(root_p / "miss_stage"), "--out-zip", str(root_p / "miss.zip"),
            ]) == 2

        stale_zip = root_p / "stale_should_not_exist.zip"
        assert ap.main([
            "dso-pack", "--repo", str(repo), "--base", base_doc, "--task-id", fx_cli["task_id"],
            "--collect-from-pb-out", str(fx_cli["pb_out"]), "--plan", str(fx_cli["plan"]),
            "--definition", str(fx_cli["definition"]), "--patch", str(fx_cli["patch"]),
            "--stage-dir", str(cli_stage), "--out-zip", str(stale_zip),
        ]) == 2
        assert not stale_zip.exists()

        # Negative guards: bad metadata, invalid authors schema, bad path, duplicate evidence, overlap, missing files
        fx_err = _build_stage_fixture(root_p / "err_all", base_oid=base_oid, e24=False, e24_evidence=123)
        info_int_hint = ap.collect_dso_stage(
            pb_out_dir=fx_err["pb_out"], plan_path=fx_err["plan"], definition_path=fx_err["definition"],
            patch_path=fx_err["patch"], stage_dir=root_p / "s_int_hint", forbidden_roots=[repo],
        )
        assert info_int_hint["has_e24_discover"] is True

        # Non-dict JSON, bad plan/def types, missing file, non-reg source
        bad_json_p = root_p / "bad_list.json"
        bad_json_p.write_text("[1, 2]\n", encoding="utf-8", newline="\n")
        for args, code in (
            ({"pb_out_dir": root_p / "no_pb"}, "STAGE_SOURCE_MISSING"),
            ({"pb_out_dir": fx_err["patch"]}, "STAGE_SOURCE_MISSING"),
            ({"plan_path": root_p / "no_plan.json"}, "STAGE_SOURCE_MISSING"),
            ({"plan_path": fx_err["pb_out"]}, "STAGE_UNSAFE_SOURCE"),
            ({"plan_path": bad_json_p}, "STAGE_METADATA_INVALID"),
            ({"e24_discover_path": root_p / "no_e24.json"}, "STAGE_SOURCE_MISSING"),
            ({"stage_dir": fx_err["pb_out"] / "sub"}, "DIR_INSIDE_FORBIDDEN_ROOT"),
        ):
            kw = dict(pb_out_dir=fx_err["pb_out"], plan_path=fx_err["plan"], definition_path=fx_err["definition"], patch_path=fx_err["patch"], stage_dir=root_p / "unused", forbidden_roots=[repo])
            kw.update(args)
            with pytest.raises(ap.PipelineError) as e_g:
                ap.collect_dso_stage(**kw)
            assert e_g.value.reason_code == code and e_g.value.exit_code == 2

        # pb_out inside stage_dir rejected; missing/bad plan & definition fields rejected; bad authors rejected
        outer_stage = root_p / "err_all" / "pb_out" / ".."
        with pytest.raises(ap.PipelineError) as e_rev:
            ap.collect_dso_stage(
                pb_out_dir=fx_err["pb_out"], plan_path=fx_err["plan"], definition_path=fx_err["definition"],
                patch_path=fx_err["patch"], stage_dir=root_p / "err_all", forbidden_roots=[repo],
            )
        assert e_rev.value.reason_code == "DIR_INSIDE_FORBIDDEN_ROOT"

        for bad_plan in ({"task_id": "  ", "base_oid": base_oid}, {"task_id": 123, "base_oid": base_oid}, {"task_id": "X", "base_oid": "bad"}, {"task_id": "X", "base_oid": 99}):
            bp = root_p / "bp.json"
            bp.write_text(json.dumps(bad_plan), encoding="utf-8", newline="\n")
            with pytest.raises(ap.PipelineError) as e_bp:
                ap.collect_dso_stage(pb_out_dir=fx_err["pb_out"], plan_path=bp, definition_path=fx_err["definition"], patch_path=fx_err["patch"], stage_dir=root_p / "u2", forbidden_roots=[repo])
            assert e_bp.value.reason_code == "STAGE_METADATA_INVALID"

        for bad_def in ({"task_id": " ", "base_oid": base_oid}, {"task_id": 1, "base_oid": base_oid}, {"task_id": "X", "base_oid": "bad"}, {"task_id": "X", "base_oid": 1}):
            bd = root_p / "bd.json"
            bd.write_text(json.dumps(bad_def), encoding="utf-8", newline="\n")
            with pytest.raises(ap.PipelineError) as e_bd:
                ap.collect_dso_stage(pb_out_dir=fx_err["pb_out"], plan_path=fx_err["plan"], definition_path=bd, patch_path=fx_err["patch"], stage_dir=root_p / "u3", forbidden_roots=[repo])
            assert e_bd.value.reason_code == "STAGE_METADATA_INVALID"

        # Unsafe e24_evidence hint rejected
        bad_ev_def = root_p / "bad_ev_def.json"
        bad_ev_def.write_text(json.dumps({"task_id": fx_err["task_id"], "base_oid": base_oid, "e24_evidence": "../escape.json"}), encoding="utf-8", newline="\n")
        with pytest.raises(ap.PipelineError) as e_evh:
            ap.collect_dso_stage(pb_out_dir=fx_err["pb_out"], plan_path=fx_err["plan"], definition_path=bad_ev_def, patch_path=fx_err["patch"], stage_dir=root_p / "u4", forbidden_roots=[repo])
        assert e_evh.value.reason_code == "STAGE_METADATA_INVALID"

        # Explicit e24_discover_path works & invalid evidence duplicate rejected
        ev_explicit = root_p / "explicit_e24.json"
        ev_explicit.write_text('{"explicit": true}\n', encoding="utf-8", newline="\n")
        ev_dup = root_p / "PREFLIGHT.json"
        ev_dup.write_text('{"dup": true}\n', encoding="utf-8", newline="\n")
        with pytest.raises(ap.PipelineError) as e_dup:
            ap.collect_dso_stage(
                pb_out_dir=fx_err["pb_out"], plan_path=fx_err["plan"], definition_path=fx_err["definition"],
                patch_path=fx_err["patch"], stage_dir=root_p / "u5", forbidden_roots=[repo],
                e24_discover_path=ev_explicit, evidence_files=[ev1, ev_dup],
            )
        assert e_dup.value.reason_code == "STAGE_DUPLICATE_EVIDENCE"

        # Authors validation edge cases directly via _normalize_stage_authors
        for bad_auth, code in (
            ({}, "STAGE_AUTHORS_INVALID"),
            ({"task_id": "T", "base_oid": "a" * 40, "authors": []}, "STAGE_AUTHORS_INVALID"),
            ({"task_id": "T", "base_oid": "a" * 40, "authors": "bad"}, "STAGE_AUTHORS_INVALID"),
            ({"task_id": "T", "base_oid": "a" * 40, "authors": 123}, "STAGE_AUTHORS_INVALID"),
            ({"task_id": "WRONG", "base_oid": "a" * 40, "authors": [{"path": "a.py", "sha256": "0" * 64}]}, "STAGE_METADATA_MISMATCH"),
            ({"task_id": "T", "base_oid": "b" * 40, "authors": [{"path": "a.py", "sha256": "0" * 64}]}, "STAGE_METADATA_MISMATCH"),
            ({"task_id": "T", "base_oid": "a" * 40, "authors": ["not_dict"]}, "STAGE_AUTHORS_INVALID"),
            ({"task_id": "T", "base_oid": "a" * 40, "authors": [{"path": 123, "sha256": "0" * 64}]}, "STAGE_AUTHORS_INVALID"),
            ({"task_id": "T", "base_oid": "a" * 40, "authors": [{"path": "a.py", "sha256": 123}]}, "STAGE_AUTHORS_INVALID"),
            ({"a.py": "not_hex64"}, "STAGE_AUTHORS_INVALID"),
            ({"../bad.py": "0" * 64}, "STAGE_UNSAFE_PATH"),
            ({".git/config": "0" * 64}, "STAGE_UNSAFE_PATH"),
            ({"A.py": "0" * 64, "a.py": "0" * 64}, "STAGE_UNSAFE_PATH"),
        ):
            with pytest.raises(ap.PipelineError) as e_na:
                ap._normalize_stage_authors(bad_auth, task_id="T", base_oid="a" * 40)
            assert e_na.value.reason_code == code and e_na.value.exit_code == 2

        # Missing authored root & missing single authored file + reparse on source file/pb_out
        fx_noauth = _build_stage_fixture(root_p / "noauth", base_oid=base_oid, e24=False)
        for p_del in sorted((fx_noauth["pb_out"] / "authored").rglob("*"), reverse=True):
            if p_del.is_file():
                p_del.unlink()
            else:
                p_del.rmdir()
        (fx_noauth["pb_out"] / "authored").rmdir()
        with pytest.raises(ap.PipelineError) as e_nadir:
            ap.collect_dso_stage(pb_out_dir=fx_noauth["pb_out"], plan_path=fx_noauth["plan"], definition_path=fx_noauth["definition"], patch_path=fx_noauth["patch"], stage_dir=root_p / "u6", forbidden_roots=[repo])
        assert e_nadir.value.reason_code == "STAGE_SOURCE_MISSING"

        (fx_noauth["pb_out"] / "authors").mkdir()
        with pytest.raises(ap.PipelineError) as e_naf:
            ap.collect_dso_stage(pb_out_dir=fx_noauth["pb_out"], plan_path=fx_noauth["plan"], definition_path=fx_noauth["definition"], patch_path=fx_noauth["patch"], stage_dir=root_p / "u7", forbidden_roots=[repo])
        assert e_naf.value.reason_code == "STAGE_SOURCE_MISSING"

        with monkeypatch.context() as mp_pbrep:
            # Missing pb_out behind reparse ancestor still reports REPARSE_OR_SYMLINK_FORBIDDEN rather than STAGE_SOURCE_MISSING (kills M-d00fcd4fb3)
            mp_pbrep.setattr(ap, "_has_reparse_or_symlink_ancestor", lambda p: "missing_pb" in str(p))
            with pytest.raises(ap.PipelineError) as e_pbrep:
                ap.collect_dso_stage(pb_out_dir=root_p / "missing_pb", plan_path=fx_noauth["plan"], definition_path=fx_noauth["definition"], patch_path=fx_noauth["patch"], stage_dir=root_p / "u8", forbidden_roots=[repo])
            assert e_pbrep.value.reason_code == "REPARSE_OR_SYMLINK_FORBIDDEN"

        with monkeypatch.context() as mp_src_rep:
            # _require_safe_source_file checks reparse ancestor (kills M-7fbf74f2d5)
            mp_src_rep.setattr(ap, "_has_reparse_or_symlink_ancestor", lambda p: p.name == "plan.json")
            with pytest.raises(ap.PipelineError) as e_srep:
                ap.collect_dso_stage(pb_out_dir=fx["pb_out"], plan_path=fx["plan"], definition_path=fx["definition"], patch_path=fx["patch"], stage_dir=root_p / "u8b", forbidden_roots=[repo])
            assert e_srep.value.reason_code == "REPARSE_OR_SYMLINK_FORBIDDEN"

        with monkeypatch.context() as mp_auth_rep:
            # auth_root reparse ancestor raises STAGE_SOURCE_MISSING (kills M-8337b589e9)
            mp_auth_rep.setattr(ap, "_has_reparse_or_symlink_ancestor", lambda p: p.name == "authored")
            with pytest.raises(ap.PipelineError) as e_arep:
                ap.collect_dso_stage(pb_out_dir=fx["pb_out"], plan_path=fx["plan"], definition_path=fx["definition"], patch_path=fx["patch"], stage_dir=root_p / "u8c", forbidden_roots=[repo])
            assert e_arep.value.reason_code == "STAGE_SOURCE_MISSING"

        # Reserved Windows evidence filename rejected via _validate_pack_relpath on both OSes
        orig_req = ap._require_safe_source_file
        with monkeypatch.context() as mp_con:
            mp_con.setattr(ap, "_require_safe_source_file", lambda p, lbl: Path("CON.json") if lbl == "evidence_file" else orig_req(p, lbl))
            with pytest.raises(ap.PipelineError) as e_res_ev:
                ap.collect_dso_stage(
                    pb_out_dir=fx["pb_out"], plan_path=fx["plan"], definition_path=fx["definition"],
                    patch_path=fx["patch"], stage_dir=root_p / "u9", forbidden_roots=[repo], evidence_files=[ev1],
                )
            assert e_res_ev.value.reason_code == "UNSAFE_PACK_ENTRY"



def test_fast_unit_ablate_spec_validation_and_helpers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Validate Schema v1 boundaries, unsafe paths, env sanitization, B-1/B-3 verdict table, and B-4 raw FAILED check."""
    def _write_spec(name: str, obj: object) -> Path:
        p = tmp_path / name
        p.write_text(json.dumps(obj), encoding="utf-8", newline="\n")
        return p

    # 1. File / JSON / schema_version / cases container checks
    with pytest.raises(ap.PipelineError) as e_miss:
        ap.validate_ablation_spec(tmp_path / "missing.json")
    assert e_miss.value.exit_code == ap.EXIT_INVALID_ARGS and e_miss.value.reason_code == "ABLATE_INVALID_SPEC"

    bad_json = tmp_path / "bad.json"
    bad_json.write_bytes(b"{not-json")
    with pytest.raises(ap.PipelineError) as e_json:
        ap.validate_ablation_spec(bad_json)
    assert e_json.value.reason_code == "ABLATE_INVALID_SPEC"

    base_case = {"id": "C1", "file": "scripts/m.py", "old": "a", "new": "b", "test": "scripts/tests/test_m.py::test_x"}
    for idx, bad_doc in enumerate([
        [],
        {"schema_version": True, "cases": [base_case]},
        {"schema_version": 2, "cases": [base_case]},
        {"schema_version": 1, "cases": []},
        {"schema_version": 1, "cases": "bad"},
        {"schema_version": 1, "cases": {f"k{i}": 1 for i in range(65)}},
        {"schema_version": 1, "cases": ["not_dict"]},
    ]):
        with pytest.raises(ap.PipelineError) as e:
            ap.validate_ablation_spec(_write_spec(f"top_{idx}.json", bad_doc))
        assert e.value.exit_code == ap.EXIT_INVALID_ARGS and e.value.reason_code == "ABLATE_INVALID_SPEC"

    # Exactly 64 passes; 65 fails ABLATE_TOO_MANY_CASES
    c64 = [{**base_case, "id": f"C{i:02d}"} for i in range(64)]
    assert len(ap.validate_ablation_spec(_write_spec("c64.json", {"schema_version": 1, "cases": c64}))) == 64
    c65 = [{**base_case, "id": f"C{i:02d}"} for i in range(65)]
    with pytest.raises(ap.PipelineError) as e_65:
        ap.validate_ablation_spec(_write_spec("c65.json", {"schema_version": 1, "cases": c65}))
    assert e_65.value.exit_code == ap.EXIT_INVALID_ARGS and e_65.value.reason_code == "ABLATE_TOO_MANY_CASES"

    # 2. Per-case field rejections (id, duplicate id, unsafe file, old/new, test flags, env)
    with pytest.raises(ap.PipelineError) as e_dup:
        ap.validate_ablation_spec(_write_spec("dup.json", {"schema_version": 1, "cases": [base_case, base_case]}))
    assert e_dup.value.reason_code == "ABLATE_DUPLICATE_ID"

    for bad_c, code in [
        ({**base_case, "id": "bad id"}, "ABLATE_INVALID_SPEC"),
        ({**base_case, "id": 123}, "ABLATE_INVALID_SPEC"),
        ({**base_case, "file": 9}, "ABLATE_UNSAFE_PATH"),
        ({**base_case, "file": "../x.py"}, "ABLATE_UNSAFE_PATH"),
        ({**base_case, "file": ".git/config"}, "ABLATE_UNSAFE_PATH"),
        ({**base_case, "file": ".GIT/HEAD"}, "ABLATE_UNSAFE_PATH"),
        ({**base_case, "file": "CON.py"}, "ABLATE_UNSAFE_PATH"),
        ({**base_case, "old": ""}, "ABLATE_INVALID_SPEC"),
        ({**base_case, "old": 1}, "ABLATE_INVALID_SPEC"),
        ({**base_case, "new": 1}, "ABLATE_INVALID_SPEC"),
        ({**base_case, "new": "a"}, "ABLATE_INVALID_SPEC"),
        ({**base_case, "test": ""}, "ABLATE_INVALID_TEST_TARGET"),
        ({**base_case, "test": []}, "ABLATE_INVALID_TEST_TARGET"),
        ({**base_case, "test": [123]}, "ABLATE_INVALID_TEST_TARGET"),
        ({**base_case, "test": {"scripts/tests/test_m.py": 1}}, "ABLATE_INVALID_TEST_TARGET"),
        ({**base_case, "test": ["-k", "foo"]}, "ABLATE_INVALID_TEST_TARGET"),
        ({**base_case, "test": ["  "]}, "ABLATE_INVALID_TEST_TARGET"),
        ({**base_case, "env": None}, "ABLATE_INVALID_ENV"),
        ({**base_case, "env": []}, "ABLATE_INVALID_ENV"),
        ({**base_case, "env": {"": "1"}}, "ABLATE_INVALID_ENV"),
        ({**base_case, "env": {"BAD\u00e9": "1"}}, "ABLATE_INVALID_ENV"),
        ({**base_case, "env": {"A=B": "1"}}, "ABLATE_INVALID_ENV"),
        ({**base_case, "env": {"A\x00B": "1"}}, "ABLATE_INVALID_ENV"),
        ({**base_case, "env": {"TEMP": "C:/x"}}, "ABLATE_INVALID_ENV"),
        ({**base_case, "env": {"tmp": "C:/x"}}, "ABLATE_INVALID_ENV"),
        ({**base_case, "env": {"K": 123}}, "ABLATE_INVALID_ENV"),
        ({**base_case, "env": {"K": True}}, "ABLATE_INVALID_ENV"),
        ({**base_case, "env": {"K": "x\x00y"}}, "ABLATE_INVALID_ENV"),
    ]:
        with pytest.raises(ap.PipelineError) as e_case:
            ap.validate_ablation_spec(_write_spec("one_bad.json", {"schema_version": 1, "cases": [bad_c]}))
        assert e_case.value.exit_code == ap.EXIT_INVALID_ARGS and e_case.value.reason_code == code

    # Valid normalization checks
    norm = ap.validate_ablation_spec(_write_spec("ok.json", {
        "schema_version": 1,
        "cases": [{**base_case, "test": [" scripts/tests/test_m.py "], "env": {"Z": "1", "A": None}}],
    }))
    assert norm[0]["test"] == ["scripts/tests/test_m.py"] and list(norm[0]["env"].keys()) == ["A", "Z"]

    # 3. _safe_regular_file_in_root (missing, directory, nested, symlink, reparse)
    sub_dir = tmp_path / "pkg" / "sub"
    sub_dir.mkdir(parents=True)
    reg_file = sub_dir / "mod.py"
    reg_file.write_text("x = 1\n", encoding="utf-8", newline="\n")
    assert ap._safe_regular_file_in_root(tmp_path, "pkg/sub/mod.py") == reg_file
    with pytest.raises(ap.PipelineError) as e_fnf:
        ap._safe_regular_file_in_root(tmp_path, "pkg/sub/nope.py")
    assert e_fnf.value.reason_code == "ABLATE_FILE_NOT_FOUND"
    with pytest.raises(ap.PipelineError) as e_dir:
        ap._safe_regular_file_in_root(tmp_path, "pkg/sub")
    assert e_dir.value.reason_code == "ABLATE_UNSAFE_PATH"
    orig_lstat = os.lstat

    class _FakeStat:
        def __init__(self, mode: int, attrs: int = 0) -> None:
            self.st_mode = mode
            self.st_file_attributes = attrs

    monkeypatch.setattr(os, "lstat", lambda p: _FakeStat(0o120000))
    with pytest.raises(ap.PipelineError) as e_sym:
        ap._safe_regular_file_in_root(tmp_path, "pkg/sub/mod.py")
    assert e_sym.value.reason_code == "ABLATE_UNSAFE_PATH" and "symlink/reparse forbidden" in str(e_sym.value)
    monkeypatch.setattr(os, "lstat", lambda p: _FakeStat(0o100644, 0x400))
    with pytest.raises(ap.PipelineError) as e_rep:
        ap._safe_regular_file_in_root(tmp_path, "pkg/sub/mod.py")
    assert e_rep.value.reason_code == "ABLATE_UNSAFE_PATH"
    monkeypatch.setattr(os, "lstat", lambda p: _FakeStat(0o100644, 0x1))
    assert ap._safe_regular_file_in_root(tmp_path, "pkg/sub/mod.py") == reg_file
    monkeypatch.setattr(os, "lstat", lambda p: type("_NoAttr", (), {"st_mode": 0o100644})())
    assert ap._safe_regular_file_in_root(tmp_path, "pkg/sub/mod.py") == reg_file
    monkeypatch.setattr(os, "lstat", orig_lstat)

    outside_dir = tmp_path / "outside_tgt"
    outside_dir.mkdir()
    (outside_dir / "secret.py").write_text("s = 1\n", encoding="utf-8", newline="\n")
    root_dir = tmp_path / "root_box"
    root_dir.mkdir()
    link_dir = root_dir / "esc"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link_dir), str(outside_dir)], check=True, capture_output=True)
    else:
        os.symlink(outside_dir, link_dir)
    try:
        with pytest.raises(ap.PipelineError) as e_real_link:
            ap._safe_regular_file_in_root(root_dir, "esc/secret.py")
        assert e_real_link.value.reason_code == "ABLATE_UNSAFE_PATH" and "symlink/reparse forbidden" in str(e_real_link.value)
    finally:
        try:
            if os.name == "nt":
                os.rmdir(link_dir)
            elif link_dir.is_symlink():
                link_dir.unlink()
        except OSError:
            pass

    # 4. _build_ablate_env scrubbing + paired nt (case-insensitive) & posix (case-sensitive) None pop
    with monkeypatch.context() as mp:
        mp.setenv("FORCE_COLOR", "1")
        mp.setenv("PY_COLORS", "1")
        mp.setenv("MyCaseVar", "keep")
        bt = tmp_path / "bt_env"
        built_posix = ap._build_ablate_env(bt, {"X_NEW": "v1", "PY_COLORS": "1"})
        assert "FORCE_COLOR" not in built_posix
        assert built_posix["PY_COLORS"] == "1" and built_posix["X_NEW"] == "v1"
        assert built_posix["TEMP"] == str(bt) and built_posix["TMP"] == str(bt) and built_posix["TMPDIR"] == str(bt)
        assert built_posix["PYTHONUTF8"] == "1" and built_posix["PYTHONIOENCODING"] == "utf-8" and built_posix["PYTHONDONTWRITEBYTECODE"] == "1"
        mp.setattr(os, "name", "nt")
        built_nt = ap._build_ablate_env(bt, {"mycasevar": None})
        assert all(k.upper() != "MYCASEVAR" for k in built_nt)
        mp.setattr(os, "name", "posix")
        mp.setattr(os, "environ", {"MyCaseVar": "keep"})
        built_px_miss = ap._build_ablate_env(bt, {"mycasevar": None})
        assert built_px_miss.get("MyCaseVar") == "keep"
        built_px_hit = ap._build_ablate_env(bt, {"MyCaseVar": None})
        assert "MyCaseVar" not in built_px_hit and built_px_hit.get("TEMP") == str(bt)

    # 5. _ablate_output_has_target_failed (raw only, backslash normalization, parametrized, no ANSI strip)
    assert ap._ablate_output_has_target_failed("FAILED pkg\\test_x.py::test_a - AssertionError", ["pkg/test_x.py::test_a"]) is True
    assert ap._ablate_output_has_target_failed("FAILED pkg/test_x.py::test_a[p1] - fail", ["pkg/test_x.py::test_a"]) is True
    assert ap._ablate_output_has_target_failed("FAILED pkg/test_x.py::test_a_extra - fail", ["pkg/test_x.py::test_a"]) is False
    assert ap._ablate_output_has_target_failed("FAILED pkg/test_x.py::test_b - fail", ["pkg/test_x.py"]) is True
    assert ap._ablate_output_has_target_failed("FAILED pkg/test_y.py::test_b - fail", ["pkg/test_x.py"]) is False
    assert ap._ablate_output_has_target_failed("ERROR pkg/test_x.py::test_a", ["pkg/test_x.py::test_a"]) is False
    assert ap._ablate_output_has_target_failed("\x1b[31mFAILED\x1b[0m pkg/test_x.py::test_a", ["pkg/test_x.py::test_a"]) is False
    assert ap._ablate_output_has_target_failed("PASSED pkg/test_x.py::test_a", ["pkg/test_x.py::test_a"]) is False

    # 6. _classify_ablate_case B-1 + B-3 closed-set truth table
    ok_out = "FAILED pkg/test_x.py::test_a - assert False"
    tgts = ["pkg/test_x.py::test_a"]
    assert ap._classify_ablate_case(rc=0, timed_out=False, launch_error="e", output_text=ok_out, targets=tgts) == "INVALID"
    assert ap._classify_ablate_case(rc=1, timed_out=True, launch_error="e", output_text=ok_out, targets=tgts) == "INVALID"
    assert ap._classify_ablate_case(rc=1, timed_out=True, launch_error=None, output_text=ok_out, targets=tgts) == "TIMEOUT"
    assert ap._classify_ablate_case(rc=0, timed_out=True, launch_error=None, output_text="", targets=tgts) == "TIMEOUT"
    assert ap._classify_ablate_case(rc=0, timed_out=False, launch_error=None, output_text="1 passed", targets=tgts) == "SURVIVED"
    assert ap._classify_ablate_case(rc=1, timed_out=False, launch_error=None, output_text=ok_out, targets=tgts) == "KILLED"
    for bad_rc in (2, 3, 4, 5, 9, -9, None):
        assert ap._classify_ablate_case(rc=bad_rc, timed_out=False, launch_error=None, output_text=ok_out, targets=tgts) == "INVALID"
    assert ap._classify_ablate_case(rc=1, timed_out=False, launch_error=None, output_text="FAILED other.py::t", targets=tgts) == "INVALID"

    # 7. Store stage cache forbids ablate + invalid timeout/patch/temp_dir/parser checks
    cache_d = tmp_path / "cache"
    cache_d.mkdir()
    ap.store_stage_cache(cache_d, "ablate", "k" * 64, {"exit_code": 0, "overall_status": "PASS", "tested_tree_oid": "a" * 40})
    assert list(cache_d.iterdir()) == []
    with pytest.raises(SystemExit) as e_arg:
        ap.build_parser().parse_args(["ablate"])
    assert e_arg.value.code == 2
    sp_ok = _write_spec("ok2.json", {"schema_version": 1, "cases": [base_case]})
    with pytest.raises(ap.PipelineError) as e_ct:
        ap.run_declarative_ablations(repo=tmp_path, base_oid="HEAD", spec_path=sp_ok, case_timeout=0)
    assert e_ct.value.reason_code == "INVALID_TIMEOUT"
    with pytest.raises(ap.PipelineError) as e_bt:
        ap.run_declarative_ablations(repo=tmp_path, base_oid="HEAD", spec_path=sp_ok, baseline_timeout=0)
    assert e_bt.value.reason_code == "INVALID_TIMEOUT"
    repo = tmp_path / "r"
    base = _init_mini_repo(repo, {"scripts/m.py": b"a = 1\n", "scripts/tests/test_m.py": b"def test_x():\n    assert True\n"})
    with _short_ascii_temp_dir(tmp_path, max_parent_len=25) as short_td:
        with pytest.raises(ap.PipelineError) as e_inroot:
            ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=sp_ok, patch_path=tmp_path / "no.patch", temp_dir=repo)
        assert e_inroot.value.reason_code == "DIR_INSIDE_FORBIDDEN_ROOT"
        p47 = os.path.join(short_td, "a" * (47 - len(short_td) - 1))
        p48 = os.path.join(short_td, "b" * (48 - len(short_td) - 1))
        os.makedirs(p48, exist_ok=True)
        with pytest.raises(ap.PipelineError) as e_p47:
            ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=sp_ok, patch_path=tmp_path / "no.patch", temp_dir=p47)
        assert e_p47.value.reason_code == "PATCH_NOT_FOUND"
        with pytest.raises(ap.PipelineError) as e_p48:
            ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=sp_ok, patch_path=tmp_path / "no.patch", temp_dir=p48)
        assert e_p48.value.reason_code == "MAX_PATH_EXCEEDED"
        with monkeypatch.context() as mp:
            mp.setenv("TEMP", short_td)
            mp.setattr(ap.tempfile, "gettempdir", lambda: p48)
            with pytest.raises(ap.PipelineError) as e_envt:
                ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=sp_ok, patch_path=tmp_path / "no.patch")
            assert e_envt.value.reason_code == "PATCH_NOT_FOUND"
            mp.setenv("TEMP", "")
            mp.setattr(ap.tempfile, "gettempdir", lambda: short_td)
            with pytest.raises(ap.PipelineError) as e_fb:
                ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=sp_ok, patch_path=tmp_path / "no.patch")
            assert e_fb.value.reason_code == "PATCH_NOT_FOUND"


def test_fast_unit_ablate_baseline_failure_stops_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Neg 1 (kills A2): Baseline control failure under clean or per-case FORCE_COLOR env stops before any ablation."""
    repo = tmp_path / "repo"
    test_src = (
        "import os\n"
        "def test_ok():\n    assert True\n"
        "def test_fail_on_color():\n    assert os.environ.get('FORCE_COLOR') != '1'\n"
    ).encode("utf-8")
    base = _init_mini_repo(repo, {"scripts/mod.py": b"def f():\n    return 1\n", "scripts/tests/test_mod.py": test_src})
    spec_p = tmp_path / "spec_bf.json"
    spec_p.write_text(json.dumps({
        "schema_version": 1,
        "cases": [{
            "id": "C_BF",
            "file": "scripts/mod.py",
            "old": "return 1",
            "new": "return 2",
            "test": "scripts/tests/test_mod.py::test_fail_on_color",
            "env": {"FORCE_COLOR": "1"},
        }],
    }), encoding="utf-8", newline="\n")

    with _short_ascii_temp_dir(tmp_path) as short_td:
        rep = ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=spec_p, temp_dir=short_td, baseline_timeout=77.0)
    assert rep["exit_code"] == ap.EXIT_CHECK_FAIL and rep["overall_status"] == "ABLATE_BASELINE_FAILED"
    assert len(rep["checks"]) == 1 and rep["checks"][0]["name"] == "baseline_controls"
    assert rep["checks"][0]["details"]["baseline_groups"][0]["rc"] == 1
    assert rep["failures_count"] == 1 and len(rep) == 15

    # Baseline timeout -> exit 3 ABLATE_BASELINE_TIMEOUT, zero ablation executions
    seen_timeouts: list[float] = []
    fifteen = b"\n".join(f"bline_{i}".encode("ascii") for i in range(15))
    b_seq = iter([
        ap.bounded_process.BoundedResult(None, True, None, b"timeout tail\n", b"", "TIMEOUT"),
        ap.bounded_process.BoundedResult(1, False, None, fifteen, b"", "NONZERO"),
        ap.bounded_process.BoundedResult(None, False, "enoent", b"launch_err\n", b"", "LAUNCH"),
    ])

    def _mock_rb(cmd: list[str], cwd: str, timeout: float, env: object = None, merge_stderr: bool = False) -> object:
        assert cmd[1:3] == ["-m", "pytest"]
        seen_timeouts.append(timeout)
        return next(b_seq)

    tick = [100.0]

    def _tick() -> float:
        tick[0] += 0.0113
        return tick[0]

    with monkeypatch.context() as mp:
        _patch_ablate_pytest(mp, _mock_rb)
        mp.setattr(ap.time, "monotonic", _tick)
        with _short_ascii_temp_dir(tmp_path) as short_td:
            rep_to = ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=spec_p, temp_dir=short_td, baseline_timeout=77.0)
            rep_fail = ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=spec_p, temp_dir=short_td, baseline_timeout=77.0)
            rep_le = ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=spec_p, temp_dir=short_td, baseline_timeout=77.0)
    assert seen_timeouts == [77.0, 77.0, 77.0]
    assert rep_to["exit_code"] == ap.EXIT_INTERNAL and rep_to["overall_status"] == "ABLATE_BASELINE_TIMEOUT"
    assert len(rep_to["checks"]) == 1 and 0 < rep_to["elapsed_sec"] < 50.0
    bg_to = rep_to["checks"][0]["details"]["baseline_groups"][0]
    assert 0 < bg_to["elapsed_sec"] < 50.0 and round(bg_to["elapsed_sec"], 3) == bg_to["elapsed_sec"]
    assert rep_fail["exit_code"] == ap.EXIT_CHECK_FAIL and rep_fail["overall_status"] == "ABLATE_BASELINE_FAILED"
    assert 0 < rep_fail["elapsed_sec"] < 50.0
    assert rep_fail["checks"][0]["details"]["baseline_groups"][0]["output_tail"] == [f"bline_{i}" for i in range(5, 15)]
    assert rep_le["exit_code"] == ap.EXIT_INTERNAL and rep_le["overall_status"] == "ABLATE_BASELINE_TIMEOUT"


def test_fast_unit_ablate_timeout_is_not_killed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Neg 3 (kills A3): Case timed_out=True records status=TIMEOUT (never KILLED), exit 3, and restores orig file."""
    repo = tmp_path / "repo"
    base = _init_mini_repo(repo, {"scripts/mod.py": b"def f():\n    return 1\n", "scripts/tests/test_mod.py": b"def test_ok():\n    assert True\n"})
    spec_p = tmp_path / "spec_to.json"
    spec_p.write_text(json.dumps({
        "schema_version": 1,
        "cases": [{"id": "C_TO", "file": "scripts/mod.py", "old": "return 1", "new": "return 2", "test": "scripts/tests/test_mod.py::test_ok"}],
    }), encoding="utf-8", newline="\n")

    calls: list[tuple[float, bool, bytes, bool]] = []

    def _mock_rb(cmd: list[str], cwd: str, timeout: float, env: object = None, merge_stderr: bool = False) -> object:
        assert cmd[1:3] == ["-m", "pytest"]
        cur_bytes = (Path(cwd) / "scripts/mod.py").read_bytes()
        bt_exists = Path(env["TEMP"]).is_dir() if isinstance(env, dict) else False
        calls.append((timeout, merge_stderr, cur_bytes, bt_exists))
        if len(calls) == 1:
            return ap.bounded_process.BoundedResult(0, False, None, b"1 passed\n", b"", "NOT_NEEDED")
        return ap.bounded_process.BoundedResult(1, True, None, b"FAILED scripts/tests/test_mod.py::test_ok\n", b"", "TIMEOUT")

    with monkeypatch.context() as mp:
        _patch_ablate_pytest(mp, _mock_rb)
        with _short_ascii_temp_dir(tmp_path) as short_td:
            rep = ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=spec_p, temp_dir=short_td, baseline_timeout=88.0, case_timeout=55.0)
    assert calls[0][0] == 88.0 and calls[1][0] == 55.0
    assert calls[0][1] is True and calls[1][1] is True
    assert calls[0][3] is True and calls[1][3] is True
    assert b"return 2" in calls[1][2]
    assert rep["exit_code"] == ap.EXIT_INTERNAL and rep["overall_status"] == "ABLATE_CASE_TIMEOUT"
    assert rep["checks"][1]["status"] == "ERROR" and rep["checks"][1]["reason_code"] == "ABLATE_CASE_TIMEOUT"
    det = rep["checks"][1]["details"]
    assert det["summary"] == {"KILLED": 0, "SURVIVED": 0, "TIMEOUT": 1, "INVALID": 0, "total": 1}
    assert det["cases"][0]["status"] == "TIMEOUT"
    assert (repo / "scripts/mod.py").read_bytes() == b"def f():\n    return 1\n"


def test_fast_unit_ablate_per_case_env_override_and_unset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Positive multi-group env (kills A4), SURVIVED, anchor errors, SyntaxError-free txt, finally restore on error, and CLI."""
    repo = tmp_path / "repo"
    mod_py = b"def f(x):\n    return x + 1\n"
    test_py = (
        "import os\n"
        "from scripts.mod import f\n"
        "def test_clean():\n    assert f(1) == 2\n"
        "def test_env_flag():\n"
        "    assert os.environ.get('FORCE_COLOR') == '1'\n"
        "    assert 'CUSTOM_FLAG' not in os.environ\n"
        "    assert f(2) == 3\n"
    ).encode("utf-8")
    base = _init_mini_repo(repo, {"scripts/__init__.py": b"", "scripts/mod.py": mod_py, "scripts/tests/test_mod.py": test_py, "scripts/note.txt": b"alpha\n"})
    monkeypatch.setenv("CUSTOM_FLAG", "parent_value")

    spec_pos = tmp_path / "spec_pos.json"
    spec_pos.write_text(json.dumps({
        "schema_version": 1,
        "cases": [
            {"id": "A_CLEAN", "file": "scripts/mod.py", "old": "return x + 1", "new": "return x + 2", "test": "scripts/tests/test_mod.py::test_clean"},
            {"id": "A_CLEAN_DUP", "file": "scripts/mod.py", "old": "return x + 1", "new": "return x + 3", "test": "scripts/tests/test_mod.py::test_clean"},
            {"id": "A_ENV", "file": "scripts/mod.py", "old": "return x + 1", "new": "return x + 4", "test": "scripts/tests/test_mod.py::test_env_flag", "env": {"FORCE_COLOR": "1", "CUSTOM_FLAG": None}},
        ],
    }), encoding="utf-8", newline="\n")

    out_j = tmp_path / "ab_cli.json"
    with _short_ascii_temp_dir(tmp_path) as short_td:
        rc = ap.main(["ablate", "--repo", str(repo), "--base", base, "--spec", str(spec_pos), "--temp-dir", short_td, "--case-timeout", "90", "--baseline-timeout", "90", "--json-out", str(out_j)])
    assert rc == ap.EXIT_PASS
    rep = json.loads(out_j.read_text(encoding="utf-8"))
    assert len(rep) == 15 and rep["overall_status"] == "PASS" and rep["base_oid"] == base
    b_groups = rep["checks"][0]["details"]["baseline_groups"]
    assert len(b_groups) == 2 and b_groups[0]["targets"] == ["scripts/tests/test_mod.py::test_clean"]
    assert all(g["rc"] == 0 and g["elapsed_sec"] >= 0 for g in b_groups)
    assert rep["checks"][1]["status"] == "PASS" and rep["checks"][1]["reason_code"] == "OK"
    c_det = rep["checks"][1]["details"]
    assert c_det["summary"] == {"KILLED": 3, "SURVIVED": 0, "TIMEOUT": 0, "INVALID": 0, "total": 3}
    assert all(c["status"] == "KILLED" and c["rc"] == 1 and c["elapsed_sec"] >= 0 for c in c_det["cases"])

    # Neg 2 SURVIVED (including non-.py target skipping ast.parse) + non-empty --patch application
    (repo / "scripts/mod.py").write_bytes(b"def f(x):\n    return x + 1  # patched\n")
    patch_p = tmp_path / "cand.patch"
    patch_p.write_bytes(subprocess.check_output(["git", "-C", str(repo), "diff", "-U3"]))
    subprocess.run(["git", "-C", str(repo), "checkout", "--", "scripts/mod.py"], check=True)
    spec_surv = tmp_path / "spec_surv.json"
    spec_surv.write_text(json.dumps({
        "schema_version": 1,
        "cases": [
            {"id": "S_PY", "file": "scripts/mod.py", "old": "# patched", "new": "# harmless", "test": "scripts/tests/test_mod.py::test_clean"},
            {"id": "S_TXT", "file": "scripts/note.txt", "old": "alpha", "new": "<<<syntax ignored in txt", "test": "scripts/tests/test_mod.py::test_clean"},
        ],
    }), encoding="utf-8", newline="\n")
    with _short_ascii_temp_dir(tmp_path) as short_td:
        rep_s = ap.run_declarative_ablations(repo=repo, base_oid=base, patch_path=patch_p, spec_path=spec_surv, temp_dir=short_td)
    assert rep_s["exit_code"] == ap.EXIT_CHECK_FAIL and rep_s["overall_status"] == "ABLATE_SURVIVED"
    assert rep_s["checks"][1]["status"] == "FAIL" and rep_s["checks"][1]["reason_code"] == "ABLATE_SURVIVED"
    assert rep_s["checks"][1]["details"]["summary"] == {"KILLED": 0, "SURVIVED": 2, "TIMEOUT": 0, "INVALID": 0, "total": 2}

    # Neg 4 anchor not found / ambiguous + Neg 9 finally restore verification failure
    for bad_old, code in [("NO_SUCH_ANCHOR", "ABLATE_ANCHOR_NOT_FOUND"), ("x", "ABLATE_ANCHOR_AMBIGUOUS")]:
        sp_a = tmp_path / f"{code}.json"
        sp_a.write_text(json.dumps({"schema_version": 1, "cases": [{"id": "CA", "file": "scripts/mod.py", "old": bad_old, "new": "z", "test": "scripts/tests/test_mod.py::test_clean"}]}), encoding="utf-8", newline="\n")
        with _short_ascii_temp_dir(tmp_path) as short_td:
            with pytest.raises(ap.PipelineError) as e_anc:
                ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=sp_a, temp_dir=short_td)
            assert e_anc.value.exit_code == ap.EXIT_INVALID_ARGS and e_anc.value.reason_code == code

    # Exception in run_bounded still restores orig_bytes, and restore SHA mismatch fails closed
    seen_cwds: list[Path] = []
    call_n = {"n": 0}

    def _boom_on_case(cmd: list[str], cwd: str, timeout: float, env: object = None, merge_stderr: bool = False) -> object:
        assert cmd[1:3] == ["-m", "pytest"]
        call_n["n"] += 1
        seen_cwds.append(Path(cwd))
        if call_n["n"] >= 2:
            raise RuntimeError("boom_mid_case")
        return ap.bounded_process.BoundedResult(0, False, None, b"1 passed\n", b"", "N")

    sp_one = tmp_path / "one.json"
    sp_one.write_text(json.dumps({"schema_version": 1, "cases": [{"id": "C1", "file": "scripts/mod.py", "old": "return x + 1", "new": "return x + 9", "test": "scripts/tests/test_mod.py::test_clean"}]}), encoding="utf-8", newline="\n")
    with _short_ascii_temp_dir(tmp_path) as short_td:
        td_persist = Path(short_td) / "p"
        td_persist.mkdir()
        with monkeypatch.context() as mp:
            _patch_ablate_pytest(mp, _boom_on_case)
            mp.setattr(ap.tempfile, "TemporaryDirectory", lambda prefix="", dir=None: contextlib.nullcontext(str(td_persist)))
            with pytest.raises(RuntimeError, match="boom_mid_case"):
                ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=sp_one, temp_dir=short_td)
        assert (seen_cwds[-1] / "scripts/mod.py").read_bytes() == mod_py

    # Non-UTF8 target file & ABLATE_RESTORE_FAILED & multi-case verdict precedence
    real_sha = ap._sha256_bytes
    mod_hits = {"n": 0}

    def _bad_restore_sha(b: bytes) -> str:
        if b == mod_py:
            mod_hits["n"] += 1
            return "orig_h" if mod_hits["n"] == 1 else "corrupt_h"
        return real_sha(b)

    with monkeypatch.context() as mp:
        mp.setattr(ap, "_sha256_bytes", _bad_restore_sha)
        with _short_ascii_temp_dir(tmp_path) as short_td:
            with pytest.raises(ap.PipelineError) as e_rst:
                ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=sp_one, temp_dir=short_td)
            assert e_rst.value.exit_code == ap.EXIT_INTERNAL and e_rst.value.reason_code == "ABLATE_RESTORE_FAILED"

    (repo / "scripts/bin.py").write_bytes(b"\xff\xfe")
    subprocess.run(["git", "-C", str(repo), "add", "scripts/bin.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "bin"], check=True)
    base2 = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    sp_u = tmp_path / "u.json"
    sp_u.write_text(json.dumps({"schema_version": 1, "cases": [{"id": "CU", "file": "scripts/bin.py", "old": "x", "new": "y", "test": "scripts/tests/test_mod.py::test_clean"}]}), encoding="utf-8", newline="\n")
    with _short_ascii_temp_dir(tmp_path) as short_td:
        with pytest.raises(ap.PipelineError) as e_utf:
            ap.run_declarative_ablations(repo=repo, base_oid=base2, spec_path=sp_u, temp_dir=short_td)
        assert e_utf.value.reason_code == "ABLATE_INVALID_SPEC"

    # Precedence: TIMEOUT > INVALID > SURVIVED across multi-case mock
    sp_prec = tmp_path / "prec.json"
    sp_prec.write_text(json.dumps({
        "schema_version": 1,
        "cases": [
            {"id": "P_SURV", "file": "scripts/mod.py", "old": "return x + 1", "new": "return x + 2", "test": "scripts/tests/test_mod.py::test_clean"},
            {"id": "P_INV", "file": "scripts/mod.py", "old": "return x + 1", "new": "return x + 3", "test": "scripts/tests/test_mod.py::test_clean"},
            {"id": "P_TO", "file": "scripts/mod.py", "old": "return x + 1", "new": "return x + 4", "test": "scripts/tests/test_mod.py::test_clean"},
        ],
    }), encoding="utf-8", newline="\n")
    seq = iter([
        ap.bounded_process.BoundedResult(0, False, None, b"1 passed", b"", "N"),
        ap.bounded_process.BoundedResult(0, False, None, b"1 passed", b"", "N"),
        ap.bounded_process.BoundedResult(9, False, None, b"", b"", "N"),
        ap.bounded_process.BoundedResult(1, True, None, b"", b"", "T"),
    ])
    with monkeypatch.context() as mp:
        _patch_ablate_pytest(mp, lambda cmd, cwd, to, env=None, merge_stderr=False: next(seq))
        with _short_ascii_temp_dir(tmp_path) as short_td:
            rep_p = ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=sp_prec, temp_dir=short_td)
    assert rep_p["exit_code"] == ap.EXIT_INTERNAL and rep_p["overall_status"] == "ABLATE_CASE_TIMEOUT"

    # Non-HEAD base checkout, whitespace empty patch skip, non-ASCII env_signature, 15-line output_tail, rounded monotonic durations
    (repo / "scripts/mod.py").write_bytes(b"def f(x):\n    return x + 999\n")
    subprocess.run(["git", "-C", str(repo), "add", "scripts/mod.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "drift_head"], check=True)
    ws_patch = tmp_path / "ws.patch"
    ws_patch.write_bytes(b"  \n\t\n")
    sp_nonascii = tmp_path / "nonascii.json"
    sp_nonascii.write_text(json.dumps({
        "schema_version": 1,
        "cases": [{
            "id": "C_NA",
            "file": "scripts/mod.py",
            "old": "return x + 1",
            "new": "return x + 5",
            "test": "scripts/tests/test_mod.py::test_clean",
            "env": {"NOTE": "\u6e2c\u8a66"},
        }],
    }, ensure_ascii=False), encoding="utf-8", newline="\n")
    twenty_lines = b"\n".join([f"cline_{i}".encode("ascii") for i in range(20)] + [b"FAILED scripts/tests/test_mod.py::test_clean - fail"])
    m_seq = iter([
        ap.bounded_process.BoundedResult(0, False, None, b"1 passed\n", b"", "N"),
        ap.bounded_process.BoundedResult(1, False, None, twenty_lines, b"", "F"),
    ])
    tick2 = [100.0]

    def _tick2() -> float:
        tick2[0] += 0.0113
        return tick2[0]

    with monkeypatch.context() as mp:
        _patch_ablate_pytest(mp, lambda cmd, cwd, to, env=None, merge_stderr=False: next(m_seq))
        mp.setattr(ap.time, "monotonic", _tick2)
        with _short_ascii_temp_dir(tmp_path) as short_td:
            rep_m = ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=sp_nonascii, patch_path=ws_patch, temp_dir=short_td)
    assert rep_m["exit_code"] == ap.EXIT_PASS and rep_m["overall_status"] == "PASS"
    bg_m = rep_m["checks"][0]["details"]["baseline_groups"][0]
    assert bg_m["env_signature"] == hashlib.sha256('{"NOTE": "\u6e2c\u8a66"}'.encode("utf-8")).hexdigest()
    c_m = rep_m["checks"][1]["details"]["cases"][0]
    assert c_m["output_tail"] == [f"cline_{i}" for i in range(6, 20)] + ["FAILED scripts/tests/test_mod.py::test_clean - fail"]
    for el_val in (rep_m["checks"][0]["elapsed_sec"], c_m["elapsed_sec"], rep_m["checks"][1]["elapsed_sec"], rep_m["elapsed_sec"]):
        assert 0 < el_val < 50.0 and round(el_val, 3) == el_val


def test_fast_unit_ablate_syntax_error_rejected(tmp_path: Path) -> None:
    """Neg 5 (kills A8): .py ablation causing SyntaxError fails fail-closed with exit 2 ABLATE_SYNTAX_ERROR."""
    repo = tmp_path / "repo"
    base = _init_mini_repo(repo, {"scripts/mod.py": b"def f():\n    return 1\n", "scripts/tests/test_mod.py": b"def test_ok():\n    assert True\n"})
    spec_p = tmp_path / "spec_syn.json"
    spec_p.write_text(json.dumps({
        "schema_version": 1,
        "cases": [{"id": "C_SYN", "file": "scripts/mod.py", "old": "return 1", "new": "def broken(:", "test": "scripts/tests/test_mod.py::test_ok"}],
    }), encoding="utf-8", newline="\n")
    with _short_ascii_temp_dir(tmp_path) as short_td:
        with pytest.raises(ap.PipelineError) as e_syn:
            ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=spec_p, temp_dir=short_td)
        assert e_syn.value.exit_code == ap.EXIT_INVALID_ARGS and e_syn.value.reason_code == "ABLATE_SYNTAX_ERROR"


def test_fast_unit_ablate_b1_b3_closed_set_invalid_kills(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B-1 & B-3 (kills A9 & A10): Module NameError (rc=2), os._exit(9) (rc=9), non-target rc=1, SIGKILL (-9), launch_error -> INVALID (exit 1)."""
    repo = tmp_path / "repo"
    test_src = (
        "from scripts.mod import f\n"
        "def test_a():\n    assert f() == 1\n"
        "def test_b():\n    assert True\n"
    ).encode("utf-8")
    base = _init_mini_repo(repo, {"scripts/__init__.py": b"", "scripts/mod.py": b"def f():\n    return 1\n", "scripts/tests/test_m.py": test_src})
    spec_p = tmp_path / "spec_inv.json"
    spec_p.write_text(json.dumps({
        "schema_version": 1,
        "cases": [
            {"id": "B1_NAMEERR", "file": "scripts/mod.py", "old": "def f():", "new": "x = missing_name\ndef f():", "test": "scripts/tests/test_m.py"},
            {"id": "B3_EXIT9", "file": "scripts/mod.py", "old": "return 1", "new": "import os; os._exit(9)", "test": "scripts/tests/test_m.py::test_a"},
        ],
    }), encoding="utf-8", newline="\n")

    with _short_ascii_temp_dir(tmp_path) as short_td:
        rep = ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=spec_p, temp_dir=short_td)
    assert rep["exit_code"] == ap.EXIT_CHECK_FAIL and rep["overall_status"] == "ABLATE_INVALID_KILL"
    det = rep["checks"][1]["details"]
    assert det["summary"] == {"KILLED": 0, "SURVIVED": 0, "TIMEOUT": 0, "INVALID": 2, "total": 2}
    assert det["cases"][0]["rc"] == 2 and det["cases"][0]["status"] == "INVALID"
    assert det["cases"][1]["rc"] == 9 and det["cases"][1]["status"] == "INVALID"

    # Also test SIGKILL (-9), rc==1 without target FAILED, and launch_error -> INVALID
    spec_neg = tmp_path / "spec_neg9.json"
    spec_neg.write_text(json.dumps({
        "schema_version": 1,
        "cases": [
            {"id": "N_SIG", "file": "scripts/mod.py", "old": "return 1", "new": "return 2", "test": "scripts/tests/test_m.py::test_a"},
            {"id": "N_LAUNCH", "file": "scripts/mod.py", "old": "return 1", "new": "return 3", "test": "scripts/tests/test_m.py::test_a"},
            {"id": "N_WRONG_RC1", "file": "scripts/mod.py", "old": "return 1", "new": "return 4", "test": "scripts/tests/test_m.py::test_a"},
        ],
    }), encoding="utf-8", newline="\n")
    seq = iter([
        ap.bounded_process.BoundedResult(0, False, None, b"1 passed", b"", "N"),
        ap.bounded_process.BoundedResult(-9, False, None, b"", b"", "N"),
        ap.bounded_process.BoundedResult(1, False, "enoent", b"FAILED scripts/tests/test_m.py::test_a", b"", "N"),
        ap.bounded_process.BoundedResult(1, False, None, b"FAILED scripts/tests/test_m.py::test_other", b"", "N"),
    ])
    with monkeypatch.context() as mp:
        _patch_ablate_pytest(mp, lambda cmd, cwd, to, env=None, merge_stderr=False: next(seq))
        with _short_ascii_temp_dir(tmp_path) as short_td:
            rep_n = ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=spec_neg, temp_dir=short_td)
    assert rep_n["exit_code"] == ap.EXIT_CHECK_FAIL and rep_n["overall_status"] == "ABLATE_INVALID_KILL"
    assert rep_n["checks"][1]["details"]["summary"] == {"KILLED": 0, "SURVIVED": 0, "TIMEOUT": 0, "INVALID": 3, "total": 3}


def test_fast_unit_ablate_b4_color_no_force_color_killed(tmp_path: Path) -> None:
    """B-4 (kills A11): Real pytest with env FORCE_COLOR=1 & PY_COLORS=1 kills via trailing --color=no."""
    repo = tmp_path / "repo"
    base = _init_mini_repo(
        repo,
        {
            "scripts/__init__.py": b"",
            "scripts/mod.py": b"def val():\n    return 1\n",
            "scripts/tests/test_c.py": b"from scripts.mod import val\ndef test_val():\n    assert val() == 1\n",
        },
    )
    spec_p = tmp_path / "spec_color.json"
    spec_p.write_text(json.dumps({
        "schema_version": 1,
        "cases": [{
            "id": "B4_COLOR",
            "file": "scripts/mod.py",
            "old": "return 1",
            "new": "return 2",
            "test": "scripts/tests/test_c.py::test_val",
            "env": {"FORCE_COLOR": "1", "PY_COLORS": "1"},
        }],
    }), encoding="utf-8", newline="\n")
    with _short_ascii_temp_dir(tmp_path) as short_td:
        rep = ap.run_declarative_ablations(repo=repo, base_oid=base, spec_path=spec_p, temp_dir=short_td)
    assert rep["exit_code"] == ap.EXIT_PASS and rep["overall_status"] == "PASS"
    c = rep["checks"][1]["details"]["cases"][0]
    assert c["status"] == "KILLED" and c["rc"] == 1


def test_fast_unit_test_order_split_underscore_and_junit_negative(tmp_path: Path) -> None:
    # 1. Substring false positives (junit/breakfast/helpful) must NOT trigger fast/slow ordering errors
    t1 = tmp_path / "test_sub_ok.py"
    t1.write_text(
        "def test_slow_e2e():\n    pass\n\ndef test_xxx_junit_yyy():\n    pass\n"
        "def test_breakfast_parser():\n    pass\n",
        encoding="utf-8",
        newline="\n",
    )
    assert ap.check_test_order_fast_first(t1) == []

    t2 = tmp_path / "test_helpful_ok.py"
    t2.write_text(
        "def test_helpful_setup():\n    pass\n\ndef test_unit_fast():\n    pass\n",
        encoding="utf-8",
        newline="\n",
    )
    assert ap.check_test_order_fast_first(t2) == []

    # 2. Real underscore tokens after slow/integration must still be caught
    t3 = tmp_path / "test_real_unit_bad.py"
    t3.write_text(
        "def test_slow_e2e():\n    pass\n\ndef test_unit_junit_after_slow():\n    pass\n",
        encoding="utf-8",
        newline="\n",
    )
    assert ap.check_test_order_fast_first(t3) == ["test_real_unit_bad.py:test_unit_junit_after_slow_after_test_slow_e2e"]

    t4 = tmp_path / "test_real_fast_bad.py"
    t4.write_text(
        "def test_integration_suite():\n    pass\n\ndef test_fast_helper():\n    pass\n",
        encoding="utf-8",
        newline="\n",
    )
    assert ap.check_test_order_fast_first(t4) == ["test_real_fast_bad.py:test_fast_helper_after_test_integration_suite"]

    # 3. Explicit fast_names overrides BOTH fast & slow token status
    t5 = tmp_path / "test_explicit.py"
    t5.write_text(
        "def test_slow_override():\n    pass\n\ndef test_fast_two():\n    pass\n",
        encoding="utf-8",
        newline="\n",
    )
    assert ap.check_test_order_fast_first(t5, fast_names=["test_slow_override"]) == []

    t6 = tmp_path / "test_explicit_after.py"
    t6.write_text(
        "def test_integration_suite():\n    pass\n\ndef test_custom_after():\n    pass\n",
        encoding="utf-8",
        newline="\n",
    )
    assert ap.check_test_order_fast_first(t6, fast_names=["test_custom_after"]) == [
        "test_explicit_after.py:test_custom_after_after_test_integration_suite"
    ]


def test_fast_unit_docker_finally_cp_on_fail_and_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    valid_ref = "hhai-td151-linux@sha256:" + "a" * 64
    monkeypatch.setenv("HHAI_HEAVY_VERIFY_LOCK", str(tmp_path / "test_ap_heavy.lock"))
    monkeypatch.setattr(ap.time, "time", lambda: 1234.567)

    def _br(rc: int | None, *, timed_out: bool = False, launch_error: str | None = None, stdout: bytes = b"") -> Any:
        return ap.bounded_process.BoundedResult(rc, timed_out, launch_error, stdout, b"", "NOT_NEEDED")

    with pytest.raises(ap.PipelineError) as e_ref:
        ap._docker_run_isolated(docker_ref="ubuntu:latest", sh_cmd="true", work_dir=tmp_path, timeout=90.0)
    assert e_ref.value.reason_code == "DOCKER_IMAGE_NOT_PINNED"

    for bad_create in (_br(1, stdout=b"no daemon"), _br(0, timed_out=True), _br(0, launch_error="enoent")):
        bad_info = [0]

        def _fake_bad_create(cmd, cwd, to, env=None, merge_stderr=False):
            if cmd[:2] == ["docker", "info"]:
                bad_info[0] += 1
                assert bad_info[0] <= 5, "unexpected docker info retry loop"
                return _br(0, stdout=b"29.10.1\n")
            if cmd[:3] == ["docker", "image", "inspect"]:
                return _br(0, stdout=("sha256:" + "a" * 64 + "\n").encode())
            if cmd[:2] == ["docker", "ps"]:
                return _br(0, stdout=b"")
            if cmd[:2] == ["docker", "run"]:
                return _br(0, stdout=b"1235\n")
            if cmd[:2] == ["docker", "create"]:
                return bad_create
            return _br(0)

        monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_bad_create)
        with pytest.raises(ap.PipelineError) as e_du:
            ap._docker_run_isolated(docker_ref=valid_ref, sh_cmd="true", work_dir=tmp_path, timeout=90.0)
        assert e_du.value.exit_code == ap.EXIT_INTERNAL and e_du.value.reason_code == "DOCKER_UNAVAILABLE"

    in_file = tmp_path / "in.tar"
    in_file.write_bytes(b"tar")
    out_dest = tmp_path / "deep" / "out"
    seen_cmds: list[list[str]] = []
    opt_info = [0]

    def _fake_opt_a(cmd, cwd, to, env=None, merge_stderr=False):
        seen_cmds.append(list(cmd))
        if cmd[:2] == ["docker", "info"]:
            opt_info[0] += 1
            assert opt_info[0] <= 5, "unexpected docker info retry loop"
            return _br(0, stdout=b"29.10.1\n")
        if cmd[:3] == ["docker", "image", "inspect"]:
            return _br(0, stdout=("sha256:" + "a" * 64 + "\n").encode())
        if cmd[:2] == ["docker", "ps"]:
            return _br(0, stdout=b"")
        if cmd[:2] == ["docker", "run"]:
            return _br(0, stdout=b"1235\n")
        if cmd[:2] == ["docker", "inspect"]:
            return _br(0, stdout=b'{"OOMKilled": false}')
        if cmd[:2] == ["docker", "start"]:
            c_cmd = next(c for c in reversed(seen_cmds) if c[:2] == ["docker", "create"])
            out_dir = Path([a for a in c_cmd if "target=/work_out" in a][0].split("source=", 1)[1].split(",", 1)[0])
            (out_dir / "_probe_metrics.json").write_bytes(b'{"memory_events":{"oom_kill":0}}')
            (out_dir / "a.json").write_bytes(b"{}")
            return _br(1, stdout=b"test failed\n")
        return _br(0)

    monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_opt_a)
    res_rc1 = ap._docker_run_isolated(
        docker_ref=valid_ref, sh_cmd="pytest", work_dir=tmp_path / "w1", timeout=90.0,
        in_files=[(in_file, "in.tar")], required_outputs=["a.json"], out_dir_dest=out_dest, deps_volume="my_deps",
    )
    assert res_rc1["rc"] == 1 and (out_dest / "a.json").is_file()
    assert not any(c[:2] == ["docker", "cp"] for c in seen_cmds)
    assert seen_cmds[-1][:2] == ["docker", "rm"]

    git_calls: list[list[str]] = []
    clone_calls_6: list[tuple[Path, Path, str, str, str]] = []
    monkeypatch.setattr(ap, "_clone_isolated", lambda r, dst, td, c, m: clone_calls_6.append((r, Path(dst), td, c, m)) or Path(dst).mkdir(parents=True, exist_ok=True))
    monkeypatch.setattr(ap, "_run_git_bounded", lambda repo, args, timeout=120.0: git_calls.append(list(args)) or ("1" * 40 + "\n").encode("utf-8"))
    lines15 = "\n".join(f"line-{i}" for i in range(15))
    ctr_captured: list[dict[str, Any]] = []

    def _fake_ctr(**kw):
        ctr_captured.append(kw)
        if kw.get("out_dir_dest") is not None:
            kw["out_dir_dest"].mkdir(parents=True, exist_ok=True)
            (kw["out_dir_dest"] / "env_matrix_result.json").write_bytes(b'{"rc":1}')
        return {"rc": 1 if kw.get("required_outputs") else 0, "stdout": lines15, "container_name": "c", "image_id": "sha256:" + "b" * 64}

    monkeypatch.setattr(ap, "_docker_run_isolated", _fake_ctr)
    monkeypatch.setattr(ap.time, "monotonic", iter([10.0, 10.1234, 20.0, 20.1234]).__next__)

    d_no_art = ap._docker_archive_and_run(
        repo_p=tmp_path, base_oid="1" * 40, patch_path=None,
        docker_info={"ref": valid_ref, "image_id": None, "repo_digest": None},
        test_targets=["scripts/tests/t.py"], docker_timeout=90.0, host_tested_tree_oid="2" * 40,
    )
    assert d_no_art["image_id"] == "sha256:" + "b" * 64 and "exec env -i" in ctr_captured[0]["sh_cmd"]

    non_empty_p = tmp_path / "p.patch"
    non_empty_p.write_text("diff --git a/a b/a\n", encoding="utf-8", newline="\n")
    art_out = tmp_path / "env_art.json"
    d_with_art = ap._docker_archive_and_run(
        repo_p=tmp_path, base_oid="1" * 40, patch_path=non_empty_p,
        docker_info={"ref": valid_ref, "image_id": "sha256:" + "c" * 64, "repo_digest": valid_ref},
        test_targets=["scripts/tests/t.py"], docker_timeout=90.0, host_tested_tree_oid="2" * 40,
        docker_artifact_json_out=art_out,
    )
    assert d_with_art["rc"] == 1 and art_out.is_file() and "/work_out/env_matrix_result.json" in ctr_captured[1]["sh_cmd"]

    monkeypatch.setattr(ap, "compute_tested_tree_oid", lambda r, b, p: ("2" * 40, "2" * 40))
    em_captured: list[Path | None] = []
    monkeypatch.setattr(ap, "_docker_archive_and_run", lambda **kw: em_captured.append(kw.get("docker_artifact_json_out")) or {"rc": 0, "elapsed_sec": 0.1})
    monkeypatch.setattr(ap.time, "monotonic", lambda: 50.0)
    em_tmp = ("C:\\t\\em" if os.name == "nt" else "/tmp/em")
    ns_em = ap.build_parser().parse_args(["env-matrix", "--repo", str(tmp_path), "--mode", "docker-linux", "--tests", "scripts/tests/t.py", "--docker-image", valid_ref, "--temp-dir", em_tmp, "--docker-artifact-json-out", str(art_out)])
    assert ap._env_matrix_exec(ns_em)["exit_code"] == 0
    ns_em_no_art = ap.build_parser().parse_args(["env-matrix", "--repo", str(tmp_path), "--mode", "docker-linux", "--tests", "scripts/tests/t.py", "--docker-image", valid_ref, "--temp-dir", em_tmp])
    assert ap._env_matrix_exec(ns_em_no_art)["exit_code"] == 0
    assert em_captured == [art_out.resolve(), None]

    out_zip = tmp_path / "pack.zip"
    out_zip.write_bytes(b"PK")
    tm_p = tmp_path / "tm.json"
    tm_p.write_text("{}", encoding="utf-8", newline="\n")
    acc_p = tmp_path / "acc.json"
    acc_p.write_text("{}", encoding="utf-8", newline="\n")
    dock_out_j = tmp_path / "dock_dso.json"
    dso_ctr_calls: list[dict[str, Any]] = []

    def _fake_dso_ctr(**kw):
        dso_ctr_calls.append(kw)
        kw["out_dir_dest"].mkdir(parents=True, exist_ok=True)
        (kw["out_dir_dest"] / "dso_out.json").write_bytes(json.dumps({
            "overall_status": "VERIFIED", "canonical_sha256": "c1", "content_canonical_sha256": "cc1",
            "mutation": {"summary": {"survived": 0, "caught_timeout": 0}},
        }).encode("utf-8"))
        return {"rc": 0, "stdout": "", "container_name": "d"}

    monkeypatch.setattr(ap, "_docker_run_isolated", _fake_dso_ctr)
    monkeypatch.setattr(ap.time, "monotonic", iter([30.0, 30.1234]).__next__)
    res_same = ap._run_docker_dso_verify(
        repo_p=tmp_path, base_oid="1" * 40, out_zip=out_zip,
        docker_info={"ref": valid_ref}, dso_timeout=90.0, qualnames=["fn_a"], max_mutants=250,
        mutate_workers="2", test_map_path=tm_p, mutate_test_cmd="{python} -m pytest {tests}",
        accept_path=acc_p, out_json_path=dock_out_j,
    )
    assert res_same["rc"] == 0 and res_same["status"] == "VERIFIED" and res_same["json_path"] == str(dock_out_j)
    assert "--test-map /work_in/test_map.json" in dso_ctr_calls[0]["sh_cmd"]
    assert "--accept /work_in/accept.json" in dso_ctr_calls[0]["sh_cmd"]

    # 8. _dso_pack_exec --run-dual-dso-verify + parity & failure branches + CLI args
    step_val = [100.0]

    def _mono_step() -> float:
        step_val[0] += 0.1234
        return step_val[0]

    monkeypatch.setattr(ap.time, "monotonic", _mono_step)
    ext_stage = tmp_path / "ext_stage"
    ext_stage.mkdir()
    (ext_stage / "f.txt").write_text("ok", encoding="utf-8", newline="\n")
    ext_repo = tmp_path / "repo_ro"
    ext_repo.mkdir()
    monkeypatch.setattr(ap, "_run_git_bounded", lambda r, a, timeout=120.0: ("1" * 40 + "\n").encode("utf-8"))
    monkeypatch.setattr(ap, "check_spec_review_gate", lambda *a, **kw: {"status": "EXEMPT"})
    monkeypatch.setattr(ap, "build_reproducible_pack", lambda *a, **kw: {"zip": "ok"})
    monkeypatch.setattr(ap, "check_test_map_baseline_budget", lambda **kw: {"status": "PASS", "reason_code": "OK", "exit_code": 0, "elapsed_sec": 0.1, "details": {"ok": True}})

    host_cmds: list[list[str]] = []
    docker_specs: list[dict[str, Any]] = []
    dual_state: dict[str, Any] = {
        "h_doc": {"overall_status": "VERIFIED", "canonical_sha256": "h1", "content_canonical_sha256": "cc1", "inputs": {"pack_sha256": "p1"}, "mutation": {"summary": {"survived": 0, "caught_timeout": 0}}},
        "h_rc": 0, "h_to": False,
        "d_res": {"rc": 0, "status": "VERIFIED", "canonical_sha256": "h1", "content_canonical_sha256": "cc1", "inputs": {"pack_sha256": "p1"}, "survived": 0, "caught_timeout": 0, "elapsed_sec": 0.2},
    }

    def _fake_host_rb(cmd, cwd, to, env=None, merge_stderr=False):
        host_cmds.append(list(cmd))
        if dual_state["h_to"]:
            return _br(0, timed_out=True)
        jidx = cmd.index("--json-out") + 1
        Path(cmd[jidx]).write_text(json.dumps(dual_state["h_doc"]), encoding="utf-8", newline="\n")
        return _br(dual_state["h_rc"])

    monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_host_rb)
    monkeypatch.setattr(ap, "_run_docker_dso_verify", lambda **kw: docker_specs.append(kw) or dict(dual_state["d_res"]))

    host_out_nested = tmp_path / "h_deep" / "sub" / "host.json"
    dock_out_nested = tmp_path / "d_deep" / "sub" / "dock.json"
    dp_rep = tmp_path / "dual_pass.json"
    pack_out = tmp_path / "out_dual.zip"
    rc_pass = ap.main([
        "dso-pack", "--repo", str(ext_repo), "--task-id", "T1", "--stage-dir", str(ext_stage),
        "--out-zip", str(pack_out), "--docker-image", valid_ref, "--run-dual-dso-verify",
        "--test-map", str(tm_p), "--accept", str(acc_p), "--mutate-test-cmd", "pytest {tests}",
        "--max-mutants", "250", "--qualname", "q1", "--host-dso-json-out", str(host_out_nested),
        "--docker-dso-json-out", str(dock_out_nested), "--temp-dir", str(tmp_path),
        "--json-out", str(dp_rep),
    ])
    assert rc_pass == 0
    assert host_out_nested.is_file()
    dp_doc = json.loads(dp_rep.read_text(encoding="utf-8"))
    dual_det = dp_doc["checks"][-1]["details"]
    assert dual_det["host"]["elapsed_sec"] == 0.123
    hcmd = host_cmds[-1]
    assert "--work-parent" in hcmd and "--test-map" in hcmd and "--accept" in hcmd and "--mutate-test-cmd" in hcmd and "--qualname" in hcmd
    assert docker_specs[-1]["max_mutants"] == 250 and docker_specs[-1]["qualnames"] == ["q1"] and docker_specs[-1]["out_json_path"] == dock_out_nested.resolve()

    # Re-run on already-existing host_dso_json_out parent & empty qualnames
    assert ap.main([
        "dso-pack", "--repo", str(ext_repo), "--task-id", "T1", "--stage-dir", str(ext_stage),
        "--out-zip", str(pack_out), "--docker-image", valid_ref, "--run-dual-dso-verify",
        "--host-dso-json-out", str(host_out_nested),
    ]) == 0
    assert docker_specs[-1]["qualnames"] == ()

    # Check every failure/mismatch branch of dual_dso_verify
    for mut_patch in [
        {"d_res": {**dual_state["d_res"], "content_canonical_sha256": "DIFF"}},
        {"d_res": {**dual_state["d_res"], "inputs": {"pack_sha256": "DIFF"}}},
        {"d_res": {**dual_state["d_res"], "survived": 1}},
        {"d_res": {**dual_state["d_res"], "caught_timeout": 1}},
        {"h_doc": {"overall_status": "VERIFIED", "canonical_sha256": "h1", "content_canonical_sha256": "cc1", "inputs": {"pack_sha256": "p1"}}},
        {"h_doc": {**dual_state["h_doc"], "mutation": {"summary": {"survived": 1, "caught_timeout": 0}}}},
        {"h_doc": {**dual_state["h_doc"], "mutation": {"summary": {"survived": 0, "caught_timeout": 1}}}},
    ]:
        saved = {k: dual_state[k] for k in mut_patch}
        dual_state.update(mut_patch)
        assert ap.main([
            "dso-pack", "--repo", str(ext_repo), "--task-id", "T1", "--stage-dir", str(ext_stage),
            "--out-zip", str(pack_out), "--docker-image", valid_ref, "--run-dual-dso-verify",
        ]) == 1
        dual_state.update(saved)

    dual_state["h_to"] = True
    assert ap.main([
        "dso-pack", "--repo", str(ext_repo), "--task-id", "T1", "--stage-dir", str(ext_stage),
        "--out-zip", str(pack_out), "--docker-image", valid_ref, "--run-dual-dso-verify",
    ]) == 3


def test_fast_unit_test_map_baseline_guard_exceeded_lists_slowest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. parse_pytest_durations_by_file: ANSI strip, backslash norm, sum across setup/call/teardown, top_nodeid strict >, sort desc then file asc
    dur_txt = "\n".join([
        "\x1b[33m2.00s teardown scripts\\tests\\test_mid.py::test_m1\x1b[0m",
        "2.00s call     scripts\\tests\\test_mid.py::test_m2",
        "36.00s call    scripts\\tests\\test_mid.py::test_m3",
        "72.50s call    scripts/tests/test_slow.py::test_s1",
        "1.1114s setup  scripts/tests/test_fast.py::test_f1",
        "8.3999s call   scripts/tests/test_fast.py::test_f2",
        "4.00s call     scripts/tests/test_alpha_tie.py::test_a",
        "4.00s call     scripts/tests/test_zeta_tie.py::test_z",
    ] + [f"0.{i:02d}s call     scripts/tests/test_extra_{i:02d}.py::test_e" for i in range(1, 9)])
    parsed = ap.parse_pytest_durations_by_file(dur_txt)
    assert len(parsed) == 13
    assert [p["file"] for p in parsed[:4]] == [
        "scripts/tests/test_slow.py",
        "scripts/tests/test_mid.py",
        "scripts/tests/test_fast.py",
        "scripts/tests/test_alpha_tie.py",
    ]
    assert parsed[1]["total_sec"] == 40.0 and parsed[1]["phases_count"] == 3 and parsed[1]["top_nodeid"] == "scripts/tests/test_mid.py::test_m3"
    assert parsed[2]["total_sec"] == 9.511
    # Test strict > when setup == call (2.00 vs 2.00 preserves first seen setup)
    tie_top = ap.parse_pytest_durations_by_file("2.00s setup    t.py::first\n2.00s call     t.py::second\n")
    assert tie_top[0]["top_nodeid"] == "t.py::first"
    assert ap.parse_pytest_durations_by_file("no durations here") == []

    # 2. _build_dso_baseline_env Q5 parity
    monkeypatch.setenv("GIT_DIR", "/bad/git")
    monkeypatch.setenv("git_work_tree", "/bad/wt")
    monkeypatch.setenv("HH_KEEP", "keep_val")
    q5_env = ap._build_dso_baseline_env(tmp_path)
    assert "GIT_DIR" not in q5_env and "git_work_tree" not in q5_env
    assert q5_env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert q5_env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert q5_env["GIT_TERMINAL_PROMPT"] == "0"
    assert q5_env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert q5_env["PYTHONUTF8"] == "1"
    assert q5_env["PYTHONIOENCODING"] == "utf-8"
    assert q5_env["TEMP"] == str(tmp_path) and q5_env["TMP"] == str(tmp_path) and q5_env["TMPDIR"] == str(tmp_path)
    assert q5_env["HH_KEEP"] == "keep_val"

    # 3. check_test_map_baseline_budget validation, unmapped fail-closed, boundary 120.0 vs 120.01, failure & timeout
    repo_ro = tmp_path / "repo_ro"
    repo_ro.mkdir()
    tm_path = tmp_path / "test_map.json"
    tm_path.write_text(
        json.dumps({
            "schema_version": 1,
            "map": {"scripts/mod_a.py": ["scripts\\tests\\test_a.py"], "scripts/mod_b.py": ["scripts/tests/test_b.py"]},
            "default": ["scripts/tests/test_default.py"],
        }),
        encoding="utf-8", newline="\n",
    )

    with pytest.raises(ap.PipelineError) as e_bad_to:
        ap.check_test_map_baseline_budget(repo_p=repo_ro, base_oid="1" * 40, patch_path=None, changed_paths=[], test_map_path=tm_path, baseline_max_sec=0.0)
    assert e_bad_to.value.reason_code == "INVALID_TIMEOUT"

    bad_tm = tmp_path / "bad_tm.json"
    bad_tm.write_text("{not json", encoding="utf-8", newline="\n")
    with pytest.raises(ap.PipelineError) as e_tm:
        ap.check_test_map_baseline_budget(repo_p=repo_ro, base_oid="1" * 40, patch_path=None, changed_paths=[], test_map_path=bad_tm)
    assert e_tm.value.reason_code == "TEST_MAP_INVALID"

    tm_no_def = tmp_path / "tm_nodef.json"
    tm_no_def.write_text(json.dumps({"schema_version": 1, "map": {"scripts/mod_a.py": ["scripts/tests/test_a.py"]}}), encoding="utf-8", newline="\n")
    with pytest.raises(ap.PipelineError) as e_unm:
        ap.check_test_map_baseline_budget(
            repo_p=repo_ro, base_oid="1" * 40, patch_path=None,
            changed_paths=["scripts/unmapped_prod.py"], test_map_path=tm_no_def,
        )
    assert e_unm.value.exit_code == ap.EXIT_CHECK_FAIL and e_unm.value.reason_code == "TEST_MAP_UNMAPPED"

    tm_empty = tmp_path / "tm_empty.json"
    tm_empty.write_text(json.dumps({"schema_version": 1, "map": {}}), encoding="utf-8", newline="\n")
    with pytest.raises(ap.PipelineError) as e_zero:
        ap.check_test_map_baseline_budget(
            repo_p=repo_ro, base_oid="1" * 40, patch_path=None,
            changed_paths=["scripts/tests/test_only.py"], test_map_path=tm_empty,
        )
    assert e_zero.value.reason_code == "TEST_MAP_INVALID"

    with pytest.raises(ap.PipelineError) as e_ext:
        ap.check_test_map_baseline_budget(
            repo_p=repo_ro, base_oid="1" * 40, patch_path=None,
            changed_paths=["scripts/mod_a.py"], test_map_path=tm_path, temp_dir=repo_ro / "inside",
        )
    assert e_ext.value.reason_code == "DIR_INSIDE_FORBIDDEN_ROOT"

    # Mock git/clone/run_bounded for fast isolated checks
    seen_tmap_git: list[list[str]] = []
    seen_rb: list[tuple[list[str], dict[str, str]]] = []
    seen_tmap_clones: list[tuple[Path, Path, str, str, str]] = []
    monkeypatch.setattr(
        ap, "_clone_isolated",
        lambda r, dst, td, c, m: seen_tmap_clones.append((r, Path(dst), td, c, m)) or Path(dst).mkdir(parents=True, exist_ok=True),
    )
    monkeypatch.setattr(ap, "_run_git_bounded", lambda r, a, timeout=120.0: seen_tmap_git.append(list(a)) or b"")

    def _br(rc: int | None, *, timed_out: bool = False, launch_error: str | None = None, stdout: bytes = b"") -> Any:
        return ap.bounded_process.BoundedResult(rc, timed_out, launch_error, stdout, b"", "NOT_NEEDED")

    rb_out = dur_txt.encode("utf-8")
    rb_mode = {"rc": 0, "to": False, "le": None, "out": rb_out}

    def _fake_tmap_rb(cmd, cwd, to, env=None, merge_stderr=False):
        if any("diff_ast_mutate.py" in str(tok) for tok in cmd) and "--json-out" in cmd:
            jidx = cmd.index("--json-out") + 1
            Path(cmd[jidx]).write_text(json.dumps({"summary": {"total": 1}}), encoding="utf-8", newline="\n")
            return _br(0)
        for tok in cmd:
            if isinstance(tok, str) and tok.startswith("--basetemp="):
                assert Path(tok.split("=", 1)[1]).is_dir()
        seen_rb.append((list(cmd), dict(env or {})))
        assert merge_stderr is True
        return _br(rb_mode["rc"], timed_out=rb_mode["to"], launch_error=rb_mode["le"], stdout=rb_mode["out"])

    monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_tmap_rb)

    # Exact 146 max_rel_len check (47 + 47 + 146 = 240 PASS, 48 fails) & TEMP fallback & guard runs via isolated nullcontext(fake_td)
    fake_td = tmp_path / "td_nest" / "td_fixed"
    monkeypatch.setattr(ap.tempfile, "TemporaryDirectory", lambda **kw: contextlib.nullcontext(str(fake_td)))
    tdir_47 = ("C:\\t\\" if os.name == "nt" else "/tmp/") + "x" * 42
    assert len(tdir_47) == 47
    res_47 = ap.check_test_map_baseline_budget(
        repo_p=repo_ro, base_oid="1" * 40, patch_path=None,
        changed_paths=["scripts/mod_a.py"], test_map_path=tm_path,
        temp_dir=tdir_47, monotonic_fn=iter([10.0, 10.1236]).__next__,
    )
    assert res_47["exit_code"] == 0 and res_47["elapsed_sec"] == 0.124
    assert seen_tmap_clones[-1] == (repo_ro, fake_td / "cand", str(fake_td), "GIT_CLONE_FAILED", "test-map baseline clone failed")
    assert ["checkout", "-q", "1" * 40] in seen_tmap_git
    tdir_48 = tdir_47 + "y"
    with pytest.raises(ap.PipelineError) as e_mp:
        ap.check_test_map_baseline_budget(
            repo_p=repo_ro, base_oid="1" * 40, patch_path=None,
            changed_paths=["scripts/mod_a.py"], test_map_path=tm_path, temp_dir=tdir_48,
        )
    assert e_mp.value.reason_code == "MAX_PATH_EXCEEDED"

    # temp_dir=None uses TEMP env, falls back when TEMP unset; whitespace patch skipped; exact 120.0s PASS
    ext_tmp_str = "C:\\t\\ext_env" if os.name == "nt" else "/tmp/ext_env"
    monkeypatch.setenv("TEMP", ext_tmp_str)
    seen_td_bases: list[str] = []

    def _rec_td(**kw):
        seen_td_bases.append(str(kw.get("dir", "")))
        return contextlib.nullcontext(str(fake_td))

    monkeypatch.setattr(ap.tempfile, "TemporaryDirectory", _rec_td)
    ws_patch = tmp_path / "ws.patch"
    ws_patch.write_text("  \n", encoding="utf-8", newline="\n")
    res_120 = ap.check_test_map_baseline_budget(
        repo_p=repo_ro, base_oid="1" * 40, patch_path=ws_patch,
        changed_paths=["scripts/tests/test_only.py", "scripts/tests/conftest.py", "scripts/test_b.py", "scripts/c_test.py", "docs/x.md"],
        test_map_path=tm_path, temp_dir=None, monotonic_fn=iter([10.0, 130.0]).__next__,
    )
    assert res_120["exit_code"] == 0 and res_120["status"] == "PASS"
    assert res_120["details"]["mapped_test_files"] == ["scripts/tests/test_a.py", "scripts/tests/test_b.py", "scripts/tests/test_default.py"]
    assert seen_td_bases[-1] == ext_tmp_str
    assert not any(g[:1] == ["apply"] for g in seen_tmap_git)

    # default=None test-only fallback & TEMP unset fallback
    monkeypatch.delenv("TEMP", raising=False)
    fallback_tmp_str = "C:\\t\\fb_env" if os.name == "nt" else "/tmp/fb_env"
    monkeypatch.setattr(ap.tempfile, "gettempdir", lambda: fallback_tmp_str)
    res_nodef = ap.check_test_map_baseline_budget(
        repo_p=repo_ro, base_oid="1" * 40, patch_path=None,
        changed_paths=["scripts/tests/test_only.py"],
        test_map_path=tm_no_def, temp_dir=None, monotonic_fn=iter([0.0, 1.0]).__next__,
    )
    assert res_nodef["details"]["mapped_test_files"] == ["scripts/tests/test_a.py"]
    assert seen_td_bases[-1] == fallback_tmp_str

    # Exceeded 120.01s + non-empty patch applied -> FAIL with top 10 slowest_files
    ne_patch = tmp_path / "ne.patch"
    ne_patch.write_text("diff --git a/x b/x\n", encoding="utf-8", newline="\n")
    seen_tmap_git.clear()
    res_120_01 = ap.check_test_map_baseline_budget(
        repo_p=repo_ro, base_oid="1" * 40, patch_path=ne_patch,
        changed_paths=["scripts/mod_a.py"], test_map_path=tm_path,
        temp_dir=tdir_47, monotonic_fn=iter([10.0, 130.01]).__next__,
    )
    assert any(g[:2] == ["apply", "--index"] for g in seen_tmap_git)
    assert res_120_01["exit_code"] == 1 and res_120_01["reason_code"] == "TEST_MAP_BASELINE_EXCEEDED"
    assert len(res_120_01["details"]["slowest_files"]) == 10
    assert res_120_01["details"]["slowest_files"][0]["file"] == "scripts/tests/test_slow.py"

    # rc=1 -> 15-line output_tail
    rb_mode.update({"rc": 1, "to": False, "le": None, "out": "\n".join(f"fail-{i}" for i in range(20)).encode("utf-8")})
    res_fail = ap.check_test_map_baseline_budget(
        repo_p=repo_ro, base_oid="1" * 40, patch_path=None,
        changed_paths=["scripts/mod_a.py"], test_map_path=tm_path,
        temp_dir=tdir_47, monotonic_fn=iter([0.0, 5.0]).__next__,
    )
    assert res_fail["exit_code"] == 1 and res_fail["reason_code"] == "TEST_MAP_BASELINE_FAILED"
    assert len(res_fail["details"]["output_tail"]) == 15

    # timed_out / launch_error -> 10-line output_tail
    for to_flag, le_flag in ((True, None), (False, "spawn err")):
        rb_mode.update({"rc": 0, "to": to_flag, "le": le_flag, "out": "\n".join(f"to-{i}" for i in range(15)).encode("utf-8")})
        res_to = ap.check_test_map_baseline_budget(
            repo_p=repo_ro, base_oid="1" * 40, patch_path=None,
            changed_paths=["scripts/mod_a.py"], test_map_path=tm_path,
            temp_dir=tdir_47, monotonic_fn=iter([0.0, 5.0]).__next__,
        )
        assert res_to["exit_code"] == 3 and res_to["reason_code"] == "TEST_MAP_BASELINE_TIMEOUT"
        assert len(res_to["details"]["output_tail"]) == 10

    # 4. dso-pack CLI guard: fail before creating ZIP, pass includes manifest test_map_baseline_guard
    stage_d = tmp_path / "stage_g"
    stage_d.mkdir()
    (stage_d / "a.txt").write_text("ok", encoding="utf-8", newline="\n")
    zip_fail = tmp_path / "should_not_exist.zip"
    monkeypatch.setattr(ap, "check_spec_review_gate", lambda *a, **kw: {"status": "NOT_APPLICABLE"})
    monkeypatch.setattr(ap, "_run_git_bounded", lambda r, a, timeout=120.0: seen_tmap_git.append(list(a)) or ("1" * 40 + "\n").encode("utf-8"))
    rb_mode.update({"rc": 0, "to": False, "le": None, "out": rb_out})
    monkeypatch.setattr(ap, "_DEFAULT_MONOTONIC", iter([float(i * 200) for i in range(1, 20)]).__next__)
    dummy_ar_tm = tmp_path / "ar_tm.json"
    dummy_ar_tm.write_bytes(b"{}\n")
    dummy_mg_tm = tmp_path / "mg_tm.json"
    dummy_mg_tm.write_bytes(b"{}\n")
    monkeypatch.setattr(ap.affected_tests, "compute_author_tree_oid", lambda *a, **kw: "c" * 40)
    monkeypatch.setattr(ap.affected_tests, "verify_affected_receipt", lambda *a, **kw: {"status": "PASS", "scope": "AFFECTED", "base_oid": "1" * 40, "author_tree_oid": "c" * 40, "tests_total": 1})
    monkeypatch.setattr(ap, "verify_mutate_gate_receipt", lambda *a, **kw: {"status": "PASS", "base_oid": "1" * 40, "author_tree_oid": "c" * 40})
    json_rep = tmp_path / "dp_rep.json"
    seen_tmap_git.clear()
    rc_fail_zip = ap.main([
        "dso-pack", "--repo", str(repo_ro), "--task-id", "T2", "--stage-dir", str(stage_d),
        "--out-zip", str(zip_fail), "--patch", str(ne_patch), "--affected-receipt", str(dummy_ar_tm),
        "--mutate-gate-receipt", str(dummy_mg_tm),
        "--changed-files", "scripts/mod_a.py", "--test-map", str(tm_path),
        "--baseline-max-sec", "100.0", "--baseline-probe-timeout", "150.0",
        "--temp-dir", tdir_47, "--json-out", str(json_rep),
    ])
    assert rc_fail_zip == 1
    assert not zip_fail.exists()
    assert any(g[:2] == ["apply", "--index"] for g in seen_tmap_git)
    rep_doc = json.loads(json_rep.read_text(encoding="utf-8"))
    assert rep_doc["overall_status"] == "TEST_MAP_BASELINE_EXCEEDED"
    assert any(c["name"] == "test_map_baseline_guard" and c["status"] == "FAIL" and c["reason_code"] == "TEST_MAP_BASELINE_EXCEEDED" for c in rep_doc["checks"])
    assert 0.0 <= rep_doc["elapsed_sec"] < 500.0

    monkeypatch.setattr(ap, "_DEFAULT_MONOTONIC", lambda: 10.0)
    zip_ok = tmp_path / "ok.zip"
    rc_ok_zip = ap.main([
        "dso-pack", "--repo", str(repo_ro), "--task-id", "T2", "--stage-dir", str(stage_d),
        "--out-zip", str(zip_ok), "--changed-files", "scripts/mod_a.py", "--affected-receipt", str(dummy_ar_tm),
        "--mutate-gate-receipt", str(dummy_mg_tm),
        "--test-map", str(tm_path), "--temp-dir", tdir_47,
    ])
    assert rc_ok_zip == 0 and zip_ok.is_file()
    man = json.loads((stage_d / "EVIDENCE_MANIFEST.json").read_text(encoding="utf-8"))
    assert man["test_map_baseline_guard"]["mapped_test_files"] == ["scripts/tests/test_a.py"]


def test_fast_unit_validate_external_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    reg_file = tmp_path / "afile.txt"
    reg_file.write_text("hi", encoding="utf-8", newline="\n")

    # Outside existing & nonexistent dirs succeed (strict=False must not raise FileNotFoundError)
    res = ap.validate_external_dir(outside, [repo], "out")
    assert res == Path(os.path.realpath(str(outside), strict=False))
    missing_outside = tmp_path / "missing_outside_dir"
    assert ap.validate_external_dir(missing_outside, [repo], "out") == Path(os.path.realpath(str(missing_outside), strict=False))

    # Regular file rejected (exit 2)
    with pytest.raises(ap.PipelineError) as e_file:
        ap.validate_external_dir(reg_file, [repo], "out")
    assert e_file.value.exit_code == ap.EXIT_INVALID_ARGS
    assert e_file.value.reason_code == "INVALID_EXTERNAL_DIR"

    # Inside or equal to forbidden root rejected (exit 2)
    for bad in (repo, repo / "sub" / "nested"):
        with pytest.raises(ap.PipelineError) as e_in:
            ap.validate_external_dir(bad, [repo], "out")
        assert e_in.value.exit_code == ap.EXIT_INVALID_ARGS
        assert e_in.value.reason_code == "DIR_INSIDE_FORBIDDEN_ROOT"

    # Reparse point / symlink ancestor rejected (exit 2)
    monkeypatch.setattr(ap, "_has_reparse_or_symlink_ancestor", lambda p: True)
    with pytest.raises(ap.PipelineError) as e_rep:
        ap.validate_external_dir(outside, [repo], "out")
    assert e_rep.value.exit_code == ap.EXIT_INVALID_ARGS
    assert e_rep.value.reason_code == "REPARSE_OR_SYMLINK_FORBIDDEN"


def test_fast_unit_validate_temp_dir_max_path() -> None:
    # R3 regression: TEMP=C:\hhaud\t28 (len 12) + max_rel_len=146 -> outer=204 <= 240, inner <= 240 (B-4 MAXVAL=30)
    win_tmp = "C:\\hhaud\\t28\\" if os.name == "nt" else "/tmp/t28/"
    res = ap.validate_temp_dir_max_path(win_tmp, 146)
    assert res["base_len"] == len(win_tmp.rstrip("/\\"))
    assert res["outer_len"] == res["base_len"] + 47 + 146
    assert res["outer_len"] <= 240 and res["inner_len"] <= 240 and res["limit"] == 240

    # Non-ASCII or empty fails exit 2
    with pytest.raises(ap.PipelineError) as e_empty:
        ap.validate_temp_dir_max_path("", 10)
    assert e_empty.value.exit_code == 2 and e_empty.value.reason_code == "TEMP_NON_ASCII"
    bad_non_ascii = "C:\\測試\\tmp" if os.name == "nt" else "/tmp/測試"
    with pytest.raises(ap.PipelineError) as e_na:
        ap.validate_temp_dir_max_path(bad_non_ascii, 10)
    assert e_na.value.exit_code == 2 and e_na.value.reason_code == "TEMP_NON_ASCII"

    # Relative path fails exit 2
    with pytest.raises(ap.PipelineError) as e_rel:
        ap.validate_temp_dir_max_path("rel/tmp", 10)
    assert e_rel.value.exit_code == 2 and e_rel.value.reason_code == "TEMP_NOT_ABSOLUTE"

    # Zero max_rel_len allowed; negative fails exit 2
    res0 = ap.validate_temp_dir_max_path(win_tmp, 0)
    assert res0["inner_len"] == res0["base_len"] + 99 + 48
    with pytest.raises(ap.PipelineError) as e_neg:
        ap.validate_temp_dir_max_path(win_tmp, -1)
    assert e_neg.value.exit_code == 2 and e_neg.value.reason_code == "INVALID_MAX_REL_LEN"

    # Boundary: outer_len == 240 passes; outer_len == 241 fails; inner_len == 240 passes; inner_len == 241 fails
    avail = 240 - res["base_len"] - 47
    assert ap.validate_temp_dir_max_path(win_tmp, avail)["outer_len"] == 240
    with pytest.raises(ap.PipelineError) as e_max:
        ap.validate_temp_dir_max_path(win_tmp, avail + 1)
    assert e_max.value.exit_code == 2 and e_max.value.reason_code == "MAX_PATH_EXCEEDED"
    root_prefix = "C:\\" if os.name == "nt" else "/"
    max_base_for_inner = root_prefix + "x" * (240 - 99 - 48 - len(root_prefix))
    assert ap.validate_temp_dir_max_path(max_base_for_inner, 0)["inner_len"] == 240
    with pytest.raises(ap.PipelineError) as e_inmax:
        ap.validate_temp_dir_max_path(max_base_for_inner + "y", 0)
    assert e_inmax.value.exit_code == 2 and e_inmax.value.reason_code == "MAX_PATH_EXCEEDED"


def test_fast_unit_validate_docker_image_ref_n2() -> None:
    d_hex = "a" * 64
    r1 = ap.validate_docker_image_ref(f"ghcr.io/org/img:tag@sha256:{d_hex}")
    assert r1 == {"ref": f"ghcr.io/org/img:tag@sha256:{d_hex}", "kind": "repo_digest", "repo_digest": f"ghcr.io/org/img:tag@sha256:{d_hex}", "image_id": None}

    r2 = ap.validate_docker_image_ref(f"sha256:{d_hex}")
    assert r2 == {"ref": f"sha256:{d_hex}", "kind": "image_id", "repo_digest": None, "image_id": f"sha256:{d_hex}"}

    for empty_ref in ("", "   "):
        with pytest.raises(ap.PipelineError) as exc_e:
            ap.validate_docker_image_ref(empty_ref)
        assert exc_e.value.exit_code == ap.EXIT_INVALID_ARGS and exc_e.value.reason_code == "DOCKER_IMAGE_EMPTY"

    for bad in ("python:3.14", "hhai-td151-linux:local", f"img@sha256:{'b'*63}", "img@md5:1234"):
        with pytest.raises(ap.PipelineError) as exc:
            ap.validate_docker_image_ref(bad)
        assert exc.value.exit_code == ap.EXIT_INVALID_ARGS and exc.value.reason_code == "DOCKER_IMAGE_NOT_PINNED"


def test_fast_unit_resolve_docker_image_id_nb5(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d_repo = "a" * 64
    d_img = "b" * 64
    assert ap.resolve_docker_image_id(f"sha256:{d_img}") == f"sha256:{d_img}"

    seen_calls: list[tuple[list[str], str, bool]] = []

    def _fake_ok(cmd, cwd, timeout, **kw):
        seen_calls.append((list(cmd), cwd, bool(kw.get("merge_stderr"))))
        return ap.bounded_process.BoundedResult(
            returncode=0, timed_out=False, launch_error=None,
            stdout=f"sha256:{d_img}\n".encode("utf-8"), stderr=b"", kill_status="NOT_NEEDED",
        )

    monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_ok)
    assert ap.resolve_docker_image_id("") is None
    assert ap.resolve_docker_image_id("   ") is None
    assert seen_calls == []
    assert ap.resolve_docker_image_id(f"ghcr.io/org/img:tag@sha256:{d_repo}", work_dir=tmp_path) == f"sha256:{d_img}"
    assert seen_calls == [(["docker", "image", "inspect", "--format", "{{.Id}}", f"ghcr.io/org/img:tag@sha256:{d_repo}"], str(tmp_path), True)]

    for bad_res in (
        ap.bounded_process.BoundedResult(returncode=1, timed_out=False, launch_error=None, stdout=f"sha256:{d_img}\n".encode("utf-8"), stderr=b"", kill_status="NOT_NEEDED"),
        ap.bounded_process.BoundedResult(returncode=0, timed_out=True, launch_error=None, stdout=f"sha256:{d_img}\n".encode("utf-8"), stderr=b"", kill_status="NOT_NEEDED"),
        ap.bounded_process.BoundedResult(returncode=0, timed_out=False, launch_error="err", stdout=f"sha256:{d_img}\n".encode("utf-8"), stderr=b"", kill_status="NOT_NEEDED"),
        ap.bounded_process.BoundedResult(returncode=0, timed_out=False, launch_error=None, stdout=b"bad-id\n", stderr=b"", kill_status="NOT_NEEDED"),
    ):
        monkeypatch.setattr(ap.bounded_process, "run_bounded", lambda cmd, cwd, timeout, _r=bad_res, **kw: _r)
        assert ap.resolve_docker_image_id(f"ghcr.io/org/img:tag@sha256:{d_repo}") is None


def test_fast_unit_lint_file_hygiene() -> None:
    assert ap.lint_file_hygiene("scripts/ok.py", b"def f():\n    x = 'a\\tb'\n    return 1\n") == []
    assert ap.lint_file_hygiene("data/metrics.tsv", b"col1\tcol2\n1\t2\n") == []
    assert ap.lint_file_hygiene("Makefile", b"all:\n\techo hi\n") == []
    assert ap.lint_file_hygiene("rules.mk", b"a:\n\techo hi\n") == []
    assert ap.lint_file_hygiene("img.png", b"\x89PNG\r\n\x00\t") == []
    assert ap.lint_file_hygiene("legacy/doc.md", b"a\tb\n", tab_allowlist=["legacy/doc.md"]) == []

    # BOM + CRLF + C0 + tabs
    bom = ap.lint_file_hygiene("docs/a.md", b"\xef\xbb\xbfhello\r\n\x01world\t\n")
    assert any("utf8_bom" in x for x in bom)
    assert any("crlf_or_cr" in x for x in bom)
    assert any("c0_control" in x for x in bom)
    assert any("tab_in_strict_text" in x for x in bom)

    # Python tab in indent vs comment vs STRING vs broken-syntax no-tab vs invalid UTF-8
    assert ap.lint_file_hygiene("a.py", b"def f():\n\treturn 1\n") == ["a.py:tab_in_python_indent_or_comment_line_2"]
    assert ap.lint_file_hygiene("a.py", b"x = 1\n# bad\ttab\n") == ["a.py:tab_in_python_indent_or_comment_line_2"]
    assert ap.lint_file_hygiene("ok_str.py", b'def f():\n    s = """a\tb"""\n    return s\n') == []
    assert ap.lint_file_hygiene("no_tab_broken.py", b"def (:\n") == []
    assert any("invalid_utf8" in x for x in ap.lint_file_hygiene("a.txt", b"\xff\xfe"))
    # TASKBOARD missing date vs tab vs normal line vs valid
    assert any("missing_last_updated_date" in x for x in ap.lint_file_hygiene("docs/TASKBOARD.md", "**最後更新**：無日期\n".encode("utf-8")))
    assert ap.lint_file_hygiene("docs/TASKBOARD.md", "普通標題\n**最後更新**：2026-11-29 ok\n".encode("utf-8")) == []
    assert "docs/TASKBOARD.md:tab_line_2" in ap.lint_file_hygiene("docs/TASKBOARD.md", "ok\n\tbad\n".encode("utf-8"))

    # ASCII space (32) and '!' (33) boundaries, line-multiset C0 baseline, GS (28), and strict ESC index
    assert ap.lint_file_hygiene("docs/s.md", b"a b!\n\x1f") == ["docs/s.md:c0_control_31_at_5"]
    assert ap.lint_file_hygiene("docs/h.md", b"hi\x07\n", baseline_bytes=None) == ["docs/h.md:c0_control_7_at_2"]
    assert ap.lint_file_hygiene("docs/h.txt", b"new\tline  !!\nold\x07\n", baseline_bytes=b"old\x07\n") == []
    assert ap.lint_file_hygiene("docs/h.md", b"abcd\n", baseline_bytes=b"abc\n") == []
    assert ap.lint_file_hygiene("docs/h.md", b"a\x07\nb\x01\n", baseline_bytes=b"\x07\n") == ["docs/h.md:c0_control_7_at_1"]
    assert ap.lint_file_hygiene("docs/h.md", b"\x1c\n", baseline_bytes=b"\n") == ["docs/h.md:c0_control_28_at_0"]
    assert ap.lint_file_hygiene("docs/h.md", b"new\x07\nold\x07\n", baseline_bytes=b"old\x07\n") == ["docs/h.md:c0_control_7_at_3"]
    assert ap.lint_file_hygiene("docs/h.md", b"ok\nold\x1b\n", baseline_bytes=b"old\x1b\n") == ["docs/h.md:c0_control_27_at_6"]
    assert ap.lint_file_hygiene("docs/h.md", b"ok\n\x1b\x1b\x07\n", baseline_bytes=b"\x1b\n") == ["docs/h.md:c0_control_27_at_3"]


def test_fast_unit_hygiene_c0_multiset_nb1() -> None:
    """NB-1: C0 baseline compares non-ESC C0 line multisets; moved/added BEL fails at new index; any ESC fails."""
    # (a) Base line 1 has BEL -> candidate removes from line 1 and adds BEL on line 2 -> FAIL
    base_move = b"line1 \x07\nline2\n"
    cand_move = b"line1 \nline2\x07\n"
    assert ap.lint_file_hygiene("docs/m.md", cand_move, baseline_bytes=base_move) == ["docs/m.md:c0_control_7_at_12"]

    # (b) Adding a second line with BEL (both distinct content and duplicate identical content) reports the NEW line position
    base_old = b"old\x07\nplain\n"
    cand_add_new = b"old\x07\nnew\x07\n"
    assert ap.lint_file_hygiene("docs/m.md", cand_add_new, baseline_bytes=base_old) == ["docs/m.md:c0_control_7_at_8"]
    cand_add_dup = b"old\x07\nold\x07\n"
    assert ap.lint_file_hygiene("docs/m.md", cand_add_dup, baseline_bytes=base_old) == ["docs/m.md:c0_control_7_at_8"]

    # (c) Exact non-ESC C0 line kept untouched -> PASS even with normal new lines added
    assert ap.lint_file_hygiene("docs/m.md", b"added\nold\x07\n", baseline_bytes=b"old\x07\n") == []
    assert ap.lint_file_hygiene("docs/m.txt", b" !\t\x07\n", baseline_bytes=b"\n") == ["docs/m.txt:c0_control_7_at_3"]

    # (d) Any ESC fails even when identical in Base
    assert ap.lint_file_hygiene("docs/m.md", b"x\x1by\n", baseline_bytes=b"x\x1by\n") == ["docs/m.md:c0_control_27_at_1"]


def test_fast_unit_parse_git_status_z_paths_nb2() -> None:
    """NB-2: parse_git_status_z_paths handles boundaries (len 3 vs 4), untracked paths, and skips R/C second NUL tokens."""
    raw = b"M  first.py\x00M  \x00M  x\x00?? newpkg/a.py\x00R  dst.py\x00src_ignored.py\x00C  copy.py\x00orig.py\x00 R rc.py\x00old_rc.py\x00bad\x00"
    assert ap.parse_git_status_z_paths(raw) == ["first.py", "x", "newpkg/a.py", "dst.py", "copy.py", "rc.py"]


def test_fast_unit_tested_tree_oid_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Spy git commands via monkeypatch for instant coverage of clone, patch missing, checkout, apply --index, add -A, write-tree & no-effect guard
    base_oid = "1" * 40
    base_tree = "2" * 40
    cand_tree = "3" * 40
    calls: list[tuple[Path, list[str]]] = []
    cloned: list[Path] = []

    def _spy_clone(r, dst, td, code, msg):
        cloned.append(Path(dst))
        dst.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(ap, "_clone_isolated", _spy_clone)

    def _fake_git(repo: Path, args: list[str], *, timeout: float = 60.0) -> bytes:
        calls.append((Path(repo), list(args)))
        if args[:1] == ["rev-parse"] and args[1].endswith("^{commit}"):
            return (base_oid + "\n").encode("utf-8")
        if args[:1] == ["rev-parse"] and args[1].endswith("^{tree}"):
            return (base_tree + "\n").encode("utf-8")
        if args == ["write-tree"]:
            return ((state_tree) + "\n").encode("utf-8")
        return b""

    monkeypatch.setattr(ap, "_run_git_bounded", _fake_git)
    state_tree = cand_tree
    with pytest.raises(ap.PipelineError) as e_miss:
        ap.compute_tested_tree_oid(tmp_path, "HEAD", tmp_path / "missing.patch")
    assert e_miss.value.exit_code == ap.EXIT_INVALID_ARGS and e_miss.value.reason_code == "PATCH_NOT_FOUND"
    assert ap.compute_tested_tree_oid(tmp_path, "HEAD", None) == (base_tree, base_tree)

    non_empty_patch = tmp_path / "p.patch"
    non_empty_patch.write_bytes(b"diff --git a/a.py b/a.py\n+x = 1\n")
    calls.clear()
    state_tree = cand_tree
    assert ap.compute_tested_tree_oid(tmp_path, base_oid, non_empty_patch) == (base_tree, cand_tree)
    assert len(cloned) == 1
    cmd_seqs = [c[1] for c in calls]
    assert ["checkout", "-q", base_oid] in cmd_seqs
    assert ["add", "-A"] in cmd_seqs
    assert any(c[:2] == ["apply", "--index"] for c in cmd_seqs)

    # Whitespace-only patch -> allowed even when tree == base_tree
    ws_patch = tmp_path / "ws.patch"
    ws_patch.write_bytes(b"   \n")
    state_tree = base_tree
    assert ap.compute_tested_tree_oid(tmp_path, base_oid, ws_patch) == (base_tree, base_tree)

    # Non-empty patch producing identical tree -> EMPTY_PATCH_TREE_UNCHANGED (exit 1)
    with pytest.raises(ap.PipelineError) as e_same:
        ap.compute_tested_tree_oid(tmp_path, base_oid, non_empty_patch)
    assert e_same.value.exit_code == ap.EXIT_CHECK_FAIL and e_same.value.reason_code == "EMPTY_PATCH_TREE_UNCHANGED"


def test_fast_unit_stage_cache_key_and_store_load(tmp_path: Path) -> None:
    tree_a = "1" * 40
    tree_b = "2" * 40
    shas = {"aud_pipeline.py": "a" * 64}
    env = {"python": "3.14.0", "platform": "win32", "installed_packages_sha256": "b" * 64}
    k1 = ap.compute_stage_cache_key("preflight-lint", tested_tree_oid=tree_a, tool_shas=shas, env_sig=env, flags={"x": 1}, docker_image_digest=None)
    k2 = ap.compute_stage_cache_key("preflight-lint", tested_tree_oid=tree_b, tool_shas=shas, env_sig=env, flags={"x": 1}, docker_image_digest=None)
    k3 = ap.compute_stage_cache_key("preflight-lint", tested_tree_oid=tree_a, tool_shas=shas, env_sig=env, flags={"x": 1}, docker_image_digest="sha256:" + "c" * 64)
    assert len(k1) == 64 and k1 != k2 and k1 != k3

    for bad_oid in ("bad", "", None):
        with pytest.raises(ap.PipelineError):
            ap.compute_stage_cache_key("preflight-lint", tested_tree_oid=bad_oid, tool_shas=shas, env_sig=env, flags={})  # type: ignore[arg-type]

    cdir = tmp_path / "cache"
    payload_ok = {"exit_code": 0, "overall_status": "PASS", "tested_tree_oid": tree_a, "checks": [{"name": "ok"}]}
    ap.store_stage_cache(cdir, "preflight-lint", k1, payload_ok)
    assert ap.try_load_stage_cache(cdir, "preflight-lint", k1, tested_tree_oid=tree_a) == payload_ok
    assert ap.try_load_stage_cache(cdir, "preflight-lint", k1, tested_tree_oid=tree_b) is None

    # Corrupt digest fails closed (returns None)
    cf = cdir / f"{k1}.json"
    doc = json.loads(cf.read_text(encoding="utf-8"))
    doc["source_payload_sha256"] = "0" * 64
    cf.write_text(json.dumps(doc), encoding="utf-8", newline="\n")
    assert ap.try_load_stage_cache(cdir, "preflight-lint", k1, tested_tree_oid=tree_a) is None

    # Forbidden statuses/subcommands must NEVER be stored
    ap.store_stage_cache(cdir, "dso-pack", k2, payload_ok)
    ap.store_stage_cache(cdir, "template-init", k2, payload_ok)
    ap.store_stage_cache(cdir, "env-matrix", k2, {"exit_code": 0, "overall_status": "NOT_RUN_PLATFORM", "tested_tree_oid": tree_a})
    ap.store_stage_cache(cdir, "env-matrix", k2, {"exit_code": 0, "overall_status": "PASS_WITH_PARALLEL_INTERFERENCE", "tested_tree_oid": tree_a})
    ap.store_stage_cache(cdir, "preflight-lint", k2, {"exit_code": 1, "overall_status": "CHECK_FAIL", "tested_tree_oid": tree_a})
    assert not (cdir / f"{k2}.json").exists()


def test_fast_unit_test_order_and_spec_review_gate(tmp_path: Path) -> None:
    good_tf = tmp_path / "test_good.py"
    good_tf.write_text(
        "TOP = 1\n"
        "class Helper:\n    def test_method_ignored(self):\n        pass\n"
        "def helper_fast():\n    pass\n"
        "def test_fast_one():\n    pass\n"
        "def test_unit_two():\n    pass\n"
        "def test_slow_e2e():\n    pass\n"
        "def helper_fast_after_slow():\n    pass\n"
        "def test_neutral_check():\n    pass\n",
        encoding="utf-8",
        newline="\n",
    )
    assert ap.check_test_order_fast_first(good_tf) == []

    bad_tf = tmp_path / "test_bad.py"
    bad_tf.write_text(
        "def test_integration_first():\n    pass\n\ndef test_fast_after_slow():\n    pass\n",
        encoding="utf-8",
        newline="\n",
    )
    v = ap.check_test_order_fast_first(bad_tf)
    assert v == ["test_bad.py:test_fast_after_slow_after_test_integration_first"]
    # Explicit fast_names overrides slow hint AND catches explicit-fast after non-exempt slow
    assert ap.check_test_order_fast_first(bad_tf, fast_names=["test_integration_first", "test_fast_after_slow"]) == []
    custom_tf = tmp_path / "test_custom.py"
    custom_tf.write_text("def test_e2e_one():\n    pass\ndef test_alpha():\n    pass\n", encoding="utf-8", newline="\n")
    assert ap.check_test_order_fast_first(custom_tf, fast_names=["test_alpha"]) == ["test_custom.py:test_alpha_after_test_e2e_one"]

    # TD-153 (3) SPEC_TABLES gate
    na = ap.check_spec_review_gate(["docs/TASKBOARD.md"], spec_review_ref=None, spec_file_sha256=None, closed_loop_exempt=None)
    assert na == {"required": False, "status": "NOT_APPLICABLE", "touches_scripts": False}
    ex = ap.check_spec_review_gate(["scripts/x.py"], spec_review_ref=None, spec_file_sha256=None, closed_loop_exempt="  R2 fix  ")
    assert ex == {"required": True, "status": "EXEMPT", "reason": "R2 fix", "touches_scripts": True}
    ok = ap.check_spec_review_gate(["scripts/x.py"], spec_review_ref=" M-261129-2306-SO-1 ", spec_file_sha256="A" * 64, closed_loop_exempt=None)
    assert ok == {"required": True, "status": "VERIFIED", "spec_review_ref": "M-261129-2306-SO-1", "spec_file_sha256": "a" * 64, "touches_scripts": True}

    for bad_exempt in (None, "", "   "):
        for bad_ref, bad_sha in ((None, "a" * 64), ("BAD", "a" * 64), ("M-261129-2306-SO-1", "short"), ("M-261129-2306-SO-1", None)):
            with pytest.raises(ap.PipelineError) as exc:
                ap.check_spec_review_gate(["scripts/x.py"], spec_review_ref=bad_ref, spec_file_sha256=bad_sha, closed_loop_exempt=bad_exempt)
            assert exc.value.exit_code == 1 and exc.value.reason_code == "MISSING_SPEC_REVIEW_GATE"


def test_fast_unit_reproducible_pack_and_unsafe_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ap.PipelineError) as e_missing:
        ap.build_reproducible_pack(tmp_path / "does_not_exist", tmp_path / "m.zip")
    assert e_missing.value.exit_code == ap.EXIT_INVALID_ARGS and e_missing.value.reason_code == "SOURCE_DIR_MISSING"

    src = tmp_path / "stage"
    (src / "sub").mkdir(parents=True)
    (src / "b.txt").write_bytes(b"beta\n")
    (src / "sub" / "a.txt").write_bytes(b"alpha\n")

    nested_out_parent = tmp_path / "new_parent" / "deep"
    z1 = nested_out_parent / "p1.zip"
    z2 = nested_out_parent / "p2.zip"
    r1 = ap.build_reproducible_pack(src, z1, zip_entry_time="fixed")
    r2 = ap.build_reproducible_pack(src, z2, zip_entry_time="fixed")
    assert r1["zip_sha256"] == r2["zip_sha256"] and r1["entry_count"] == 2
    assert z1.read_bytes() == z2.read_bytes()
    with zipfile.ZipFile(z1, "r") as zf:
        infos = zf.infolist()
        assert [i.filename for i in infos] == ["b.txt", "sub/a.txt"]
        assert all(i.date_time == (1980, 1, 1, 0, 0, 0) for i in infos)
        assert all(i.create_system == 3 and (i.external_attr >> 16) == 0o644 for i in infos)

    tw_tz = ap.timezone(ap.timedelta(hours=8))
    class _FixedDT(ap.datetime):
        _val = ap.datetime(2026, 12, 30, 10, 30, tzinfo=tw_tz)
        @classmethod
        def now(cls, tz=None):
            return cls._val if tz is None else cls._val.astimezone(tz)
    for hr in (10, 23):
        _FixedDT._val = ap.datetime(2026, 12, 30, hr, 30, tzinfo=tw_tz)
        monkeypatch.setattr(ap, "datetime", _FixedDT)
        z_tw = tmp_path / f"tw_{hr}.zip"
        r_tw = ap.build_reproducible_pack(src, z_tw, zip_entry_time="taiwan")
        assert r_tw["entry_count"] == 2
        with zipfile.ZipFile(z_tw, "r") as zf:
            assert zf.infolist()[0].date_time[0] == 2026 and zf.infolist()[0].date_time[3] == hr

    # Verify followlinks=False + dirs/files sort + cross-subdir entries.sort + _validate_pack_relpath + collisions
    walk_calls: list[tuple[str, bool]] = []
    z_cf_stage = tmp_path / "cf_stage"
    (z_cf_stage / "sub_a").mkdir(parents=True)
    (z_cf_stage / "sub_z").mkdir(parents=True)
    (z_cf_stage / "A.txt").write_bytes(b"1\n")
    (z_cf_stage / "B.txt").write_bytes(b"2\n")
    (z_cf_stage / "sub_a" / "f.txt").write_bytes(b"a\n")
    (z_cf_stage / "sub_z" / "f.txt").write_bytes(b"z\n")
    with monkeypatch.context() as mp:
        def _unsorted_walk(top, **kw):
            walk_calls.append((str(top), kw.get("followlinks", True)))
            dirs = ["sub_b", "sub_a"]
            files = ["B.txt", "A.txt"]
            yield str(z_cf_stage), dirs, files
            assert dirs == ["sub_a", "sub_b"]
            assert files == ["A.txt", "B.txt"]
            yield str(z_cf_stage / "sub_z"), [], ["f.txt"]
            yield str(z_cf_stage / "sub_a"), [], ["f.txt"]
        mp.setattr(os, "walk", _unsorted_walk)
        z_sort = tmp_path / "sort_chk.zip"
        ap.build_reproducible_pack(z_cf_stage, z_sort)
        with zipfile.ZipFile(z_sort, "r") as zf:
            assert zf.namelist() == ["A.txt", "B.txt", "sub_a/f.txt", "sub_z/f.txt"]
    assert walk_calls and walk_calls[0][1] is False

    unsafe_dir = tmp_path / "unsafe_pack"
    unsafe_dir.mkdir()
    (unsafe_dir / "CON.txt").write_bytes(b"x\n")
    with pytest.raises(ap.PipelineError) as e_con:
        ap.build_reproducible_pack(unsafe_dir, tmp_path / "con.zip")
    assert e_con.value.reason_code == "UNSAFE_PACK_ENTRY"

    # Casefold collision & symlink guards
    with monkeypatch.context() as mp:
        mp.setattr(os, "walk", lambda top, **kw: [(str(z_cf_stage), [], ["A.txt", "a.txt"])])
        mp.setattr(os, "lstat", lambda p: type("St", (), {"st_mode": ap.stat.S_IFREG | 0o644})())
        with pytest.raises(ap.PipelineError) as e_cf:
            ap.build_reproducible_pack(z_cf_stage, tmp_path / "cf.zip")
        assert e_cf.value.reason_code == "CASEFOLD_COLLISION"

    sym_dir_stage = tmp_path / "symd"
    (sym_dir_stage / "sub").mkdir(parents=True)
    with monkeypatch.context() as mp:
        mp.setattr(Path, "is_symlink", lambda self: self.name == "sub")
        with pytest.raises(ap.PipelineError) as e_sd:
            ap.build_reproducible_pack(sym_dir_stage, tmp_path / "sd.zip")
        assert e_sd.value.reason_code == "SYMLINK_FORBIDDEN"

    sym_file_stage = tmp_path / "symf"
    sym_file_stage.mkdir()
    (sym_file_stage / "f.txt").write_bytes(b"x\n")
    with monkeypatch.context() as mp:
        mp.setattr(os, "lstat", lambda p: type("St", (), {"st_mode": ap.stat.S_IFLNK | 0o777})())
        with pytest.raises(ap.PipelineError) as e_sf:
            ap.build_reproducible_pack(sym_file_stage, tmp_path / "sf.zip")
        assert e_sf.value.reason_code == "UNSAFE_FILE_TYPE"
    with monkeypatch.context() as mp:
        mp.setattr(os, "lstat", lambda p: type("St", (), {"st_mode": ap.stat.S_IFIFO | 0o600})())
        with pytest.raises(ap.PipelineError) as e_fifo:
            ap.build_reproducible_pack(sym_file_stage, tmp_path / "fifo.zip")
        assert e_fifo.value.reason_code == "UNSAFE_FILE_TYPE"

    # Verify temporary file descriptor from mkstemp is explicitly closed (prevents POSIX fd leak)
    captured_fds: list[int] = []
    closed_fds: list[int] = []
    with monkeypatch.context() as mp:
        _orig_mkstemp = tempfile.mkstemp
        _orig_close = os.close

        def _spy_mkstemp(*a, **kw):
            fd_val, path_val = _orig_mkstemp(*a, **kw)
            captured_fds.append(fd_val)
            return fd_val, path_val

        def _spy_close(fd_val: int) -> None:
            closed_fds.append(fd_val)
            _orig_close(fd_val)

        mp.setattr(ap.tempfile, "mkstemp", _spy_mkstemp)
        mp.setattr(ap.os, "close", _spy_close)
        ap.build_reproducible_pack(src, tmp_path / "fd_close_chk.zip")
    assert len(captured_fds) == 1 and captured_fds[0] in closed_fds
    try:
        with pytest.raises(OSError):
            os.fstat(captured_fds[0])
    finally:
        try:
            os.close(captured_fds[0])
        except OSError:
            pass

    # Error inside zipfile write cleans up temp zip
    with monkeypatch.context() as mp:
        def _boom(*a, **kw):
            raise RuntimeError("disk full")
        mp.setattr(zipfile.ZipFile, "writestr", _boom)
        with pytest.raises(RuntimeError):
            ap.build_reproducible_pack(src, tmp_path / "fail.zip")
        assert not any(tmp_path.glob("tmp-pack-*.zip"))

    # Invalid zip_entry_time + unsafe paths
    with pytest.raises(ap.PipelineError) as e_zt:
        ap.build_reproducible_pack(src, z1, zip_entry_time="utc")
    assert e_zt.value.exit_code == 2

    for bad_rel in ("../evil.txt", "/abs.txt", "a\\b.txt", "a:b.txt", "COM1.txt", "trail "):
        with pytest.raises(ap.PipelineError) as e_u:
            ap._validate_pack_relpath(bad_rel)
        assert e_u.value.exit_code == 2


def test_fast_unit_parse_ci_artifacts_b5() -> None:
    sha = "c" * 40
    run_j = json.dumps({"id": 42, "run_attempt": 1, "head_sha": sha, "head_branch": "main", "event": "push", "name": "Verify", "status": "completed", "conclusion": "success"}).encode("utf-8")
    jobs_j = json.dumps({"jobs": [{"name": "verify", "status": "completed", "conclusion": "success"}, {"name": "gateway-windows", "status": "completed", "conclusion": "success"}, {"name": "lint", "status": "completed", "conclusion": "success"}]}).encode("utf-8")
    v_log = (
        "NODE_VERSION_ACTUAL=v24.21.0\nALL 5 GATES PASSED\n"
        "NODE_VERSION_ACTUAL=v26.13.0\nALL 5 GATES PASSED\n"
    ).encode("utf-8")
    g_log = (
        "NODE_VERSION_ACTUAL=v24.21.0\n== 61 passed in 120.0s ==\n"
        "NODE_VERSION_ACTUAL=v26.13.0\n== 61 passed in 115.0s ==\n"
    ).encode("utf-8")

    ci_in, ci_ex = ap.parse_ci_artifacts(run_j, jobs_j, v_log, g_log, expected_nodes=("24.21.0", "26.13.0"))
    assert ci_in["raw_markers"] == {"verify": "ALL 5 GATES PASSED", "gateway-windows": "61 passed"}
    assert ci_in["workflow_name"] == "Verify"
    assert ci_in["jobs"] == [
        {"name": "verify", "status": "completed", "conclusion": "success"},
        {"name": "gateway-windows", "status": "completed", "conclusion": "success"},
    ]
    assert ci_ex["verify_gates_count"] == 2 and ci_ex["gateway_passed_counts"] == [61, 61]

    # expected_nodes with leading 'v' + custom workflow name + 1 passed boundary on gateway-windows
    run_custom = json.dumps({"id": 42, "run_attempt": 1, "head_sha": sha, "name": "CustomWF", "status": "completed", "conclusion": "success"}).encode("utf-8")
    g_one = (
        "NODE_VERSION_ACTUAL=v24.21.0\n== 1 passed in 10.0s ==\n"
        "NODE_VERSION_ACTUAL=v26.13.0\n== 1 passed in 10.0s ==\n"
    ).encode("utf-8")
    ci_c, _ = ap.parse_ci_artifacts(run_custom, jobs_j, v_log, g_one, expected_nodes=("v24.21.0", "v26.13.0"))
    assert ci_c["workflow_name"] == "CustomWF" and ci_c["raw_markers"]["gateway-windows"] == "1 passed"
    run_no_name = json.dumps({"id": 42, "run_attempt": 1, "head_sha": sha, "status": "completed", "conclusion": "success"}).encode("utf-8")
    assert ap.parse_ci_artifacts(run_no_name, jobs_j, v_log, g_one, expected_nodes=("24.21.0", "26.13.0"))[0]["workflow_name"] == "Verify"

    # Negative controls: bad JSON, run_id/attempt/head_sha/status/conclusion, jobs list/entry/status/conclusion, logs & counts
    with pytest.raises(ap.PipelineError) as e_json:
        ap.parse_ci_artifacts(b"{bad", jobs_j, v_log, g_log, expected_nodes=("24.21.0", "26.13.0"))
    assert e_json.value.reason_code == "CI_JSON_INVALID"

    for bad_run_obj in (
        {"id": "42", "run_attempt": 1, "head_sha": sha, "status": "completed", "conclusion": "success"},
        {"id": 42, "run_attempt": "1", "head_sha": sha, "status": "completed", "conclusion": "success"},
        {"id": 42, "run_attempt": 0, "head_sha": sha, "status": "completed", "conclusion": "success"},
        {"id": 42, "run_attempt": 1, "head_sha": None, "status": "completed", "conclusion": "success"},
        {"id": 42, "run_attempt": 1, "head_sha": "short", "status": "completed", "conclusion": "success"},
        {"id": 42, "run_attempt": 1, "head_sha": sha, "status": "in_progress", "conclusion": "success"},
        {"id": 42, "run_attempt": 1, "head_sha": sha, "status": "completed", "conclusion": "failure"},
    ):
        with pytest.raises(ap.PipelineError) as e_r:
            ap.parse_ci_artifacts(json.dumps(bad_run_obj).encode("utf-8"), jobs_j, v_log, g_log, expected_nodes=("24.21.0", "26.13.0"))
        assert e_r.value.reason_code == "CI_RUN_NOT_SUCCESS"

    with pytest.raises(ap.PipelineError) as e_jl:
        ap.parse_ci_artifacts(run_j, json.dumps({"jobs": "not-a-list"}).encode("utf-8"), v_log, g_log, expected_nodes=("24.21.0", "26.13.0"))
    assert e_jl.value.reason_code == "CI_JOBS_INVALID"

    assert ap.parse_ci_artifacts(
        run_j,
        json.dumps({"jobs": ["not-a-dict", {"name": "verify", "status": "completed", "conclusion": "success"}, {"name": "gateway-windows", "status": "completed", "conclusion": "success"}]}).encode("utf-8"),
        v_log,
        g_log,
        expected_nodes=("24.21.0", "26.13.0"),
    )[0]["jobs"] == ci_in["jobs"]

    for bad_jobs in (
        [{"name": "verify", "status": "completed", "conclusion": "success"}],
        [{"name": "verify", "status": "completed", "conclusion": "success"}, {"name": "verify", "status": "completed", "conclusion": "success"}, {"name": "gateway-windows", "status": "completed", "conclusion": "success"}],
        [{"name": "verify", "status": "queued", "conclusion": "success"}, {"name": "gateway-windows", "status": "completed", "conclusion": "success"}],
        [{"name": "verify", "status": "completed", "conclusion": "failure"}, {"name": "gateway-windows", "status": "completed", "conclusion": "success"}],
    ):
        with pytest.raises(ap.PipelineError) as e_j:
            ap.parse_ci_artifacts(run_j, json.dumps({"jobs": bad_jobs}).encode("utf-8"), v_log, g_log, expected_nodes=("24.21.0", "26.13.0"))
        assert e_j.value.reason_code == "CI_JOB_NOT_SUCCESS"

    with pytest.raises(ap.PipelineError) as e1:
        ap.parse_ci_artifacts(run_j, jobs_j, v_log.replace(b"v26.13.0", b"v26.0.0"), g_log, expected_nodes=("24.21.0", "26.13.0"))
    assert e1.value.reason_code == "CI_NODE_VERSION_MISSING"

    with pytest.raises(ap.PipelineError) as e2:
        ap.parse_ci_artifacts(run_j, jobs_j, v_log.replace(b"ALL 5 GATES PASSED", b"X", 1), g_log, expected_nodes=("24.21.0", "26.13.0"))
    assert e2.value.reason_code == "CI_VERIFY_GATES_MISMATCH"

    with pytest.raises(ap.PipelineError) as e3:
        ap.parse_ci_artifacts(run_j, jobs_j, v_log + b"FAILED test_x.py::test_a\n", g_log, expected_nodes=("24.21.0", "26.13.0"))
    assert e3.value.reason_code == "CI_LOG_HAS_FAILURE"

    for bad_g in (
        g_log.replace(b"61 passed", b"0 passed", 1),
        g_log.replace(b"== 61 passed in 115.0s ==", b"done"),
    ):
        with pytest.raises(ap.PipelineError) as eg:
            ap.parse_ci_artifacts(run_j, jobs_j, v_log, bad_g, expected_nodes=("24.21.0", "26.13.0"))
        assert eg.value.reason_code == "CI_GATEWAY_PASSED_MISMATCH"




# --- Slower Git / CLI / Subprocess Integration Tests ---


# ---- TD-211 / TD-212(c) / B5 / NB2 / NB4 / NB5 tests ----


def test_fast_unit_r56_dso_pack_nb25_passes_live_patched_repo_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """NB25 / SO §四: dso-pack --patch calls verify_affected_receipt inside TemporaryDirectory with live ar_wc."""
    stub_dam = (
        b"import json, pathlib, sys\n"
        b"out = sys.argv[sys.argv.index('--json-out') + 1]\n"
        b"pathlib.Path(out).write_bytes(json.dumps({'summary': {'total': 0}}).encode('utf-8'))\n"
    )
    repo_p = tmp_path / "r56_dp"
    base_oid = _init_mini_repo(repo_p, {"docs/HANDOVER.md": b"base\n", "scripts/diff_ast_mutate.py": stub_dam})
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "hello.txt").write_bytes(b"ok\n")
    (repo_p / "docs" / "HANDOVER.md").write_text("v2\n", encoding="utf-8", newline="\n")
    patch_p = tmp_path / "p.patch"
    patch_p.write_text(subprocess.check_output(["git", "-C", str(repo_p), "diff"], text=True), encoding="utf-8", newline="\n")
    (repo_p / "docs" / "HANDOVER.md").write_text("base\n", encoding="utf-8", newline="\n")
    ar_p = tmp_path / "ar.json"
    ar_p.write_text("{}", encoding="utf-8", newline="\n")
    mg_p = tmp_path / "mg.json"
    mg_p.write_text("{}", encoding="utf-8", newline="\n")

    seen: list[tuple[bool, Path | None]] = []
    def _spy(path, **kw):
        rr = kw.get("repo_root")
        seen.append((rr is not None and Path(rr).is_dir() and Path(rr).resolve() != repo_p.resolve(), Path(rr) if rr else None))
        return {"status": "PASS", "scope": "NO_EFFECT", "base_oid": base_oid, "author_tree_oid": "c" * 40, "tests_total": 0}
    monkeypatch.setattr(ap.affected_tests, "verify_affected_receipt", _spy)
    monkeypatch.setattr(ap, "verify_mutate_gate_receipt", lambda *a, **kw: {"status": "NOT_REQUIRED", "base_oid": base_oid, "author_tree_oid": "c" * 40})
    oz = tmp_path / "out.zip"
    rc = ap.main(["dso-pack", "--repo", str(repo_p), "--base", base_oid, "--task-id", "T-NB25", "--stage-dir", str(stage), "--patch", str(patch_p), "--affected-receipt", str(ar_p), "--mutate-gate-receipt", str(mg_p), "--out-zip", str(oz)])
    assert rc == 0 and len(seen) == 1 and seen[0][0] is True

    # Without --patch, repo_root is repo_p itself (keep working tree edit so author_tree_oid != base)
    (repo_p / "docs" / "HANDOVER.md").write_text("v2\n", encoding="utf-8", newline="\n")
    seen.clear()
    monkeypatch.setattr(ap.affected_tests, "verify_affected_receipt", lambda p, **kw: (seen.append((Path(kw["repo_root"]).resolve() == repo_p.resolve(), Path(kw["repo_root"]))), {"status": "PASS", "scope": "NO_EFFECT", "base_oid": base_oid, "author_tree_oid": "c" * 40, "tests_total": 0})[1])
    oz2 = tmp_path / "out2.zip"
    rc2 = ap.main(["dso-pack", "--repo", str(repo_p), "--base", base_oid, "--task-id", "T-NB25B", "--stage-dir", str(stage), "--changed-files", "docs/HANDOVER.md", "--affected-receipt", str(ar_p), "--out-zip", str(oz2)])
    assert rc2 == 0 and len(seen) == 1 and seen[0][0] is True


def test_fast_unit_td211_output_form_failed_nodeids_and_nb5() -> None:
    assert ap.DEFAULT_POSTMAIN_AUDIT_TIMEOUT == 3000.0
    sample = (
        "\x1b[31mFAILED\x1b[0m scripts/tests/test_a.py::test_one - AssertionError: boom\n"
        "ERROR scripts/tests/test_collect.py\n"
        "FAILED scripts/tests/test_a.py::test_one - duplicate\n"
    )
    assert ap._parse_pytest_failed_nodeids(sample) == [
        "scripts/tests/test_a.py::test_one",
        "scripts/tests/test_collect.py",
    ]
    par = [
        {"name": "CLEAN", "rc": 0, "timed_out": False},
        {"name": "CI_TRUE", "rc": 1, "timed_out": False, "failed_nodeids": ["scripts/tests/test_a.py::test_one"], "failed_nodeids_unparsed": False},
        {"name": "FORCE_COLOR", "rc": 1, "timed_out": False, "failed_nodeids": [], "failed_nodeids_unparsed": True},
        {"name": "PY_COLORS", "rc": 1, "timed_out": True},
    ]
    summ = ap._collect_parallel_failed_summary(par)
    assert summ == {
        "by_variant": {"CI_TRUE": ["scripts/tests/test_a.py::test_one"], "FORCE_COLOR": []},
        "union": ["scripts/tests/test_a.py::test_one"],
        "unparsed_variants": ["FORCE_COLOR"],
    }
    assert ap._parse_pytest_failed_nodeids("noise line\nFAILED a.py::t1\n") == ["a.py::t1"]
    assert ap._collect_parallel_failed_summary([{"name": "NO_RC"}]) == {"by_variant": {}, "union": [], "unparsed_variants": []}


def test_fast_unit_td211_env_matrix_output_form_captures_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exec_d = tmp_path / "ex"
    exec_d.mkdir()
    monkeypatch.setattr(ap, "_prepare_local_env_matrix_exec_dir", lambda *a, **kw: contextlib.nullcontext((exec_d, "a" * 40, True)))
    monkeypatch.setattr(ap, "validate_temp_dir_max_path", lambda p, m: {"ok": True})
    monkeypatch.setattr(ap, "ensure_safe_temp_dir", lambda td, forb, max_rel_len=146, label="--temp-dir": (tmp_path, {}))

    responses = {
        "CLEAN": ap.bounded_process.BoundedResult(0, False, None, b"ok", b"", "NOT_NEEDED"),
        "CI_TRUE": ap.bounded_process.BoundedResult(1, False, None, b"FAILED a.py::t1 - boom\n", b"", "NOT_NEEDED"),
        "FORCE_COLOR": ap.bounded_process.BoundedResult(1, False, None, b"crash no marker", b"", "NOT_NEEDED"),
        "PY_COLORS": ap.bounded_process.BoundedResult(0, True, None, b"", b"", "TIMEOUT"),
    }

    def _fake_rb(cmd, cwd, timeout, env=None, merge_stderr=False):
        bt_arg = next(a for a in cmd if str(a).startswith("--basetemp="))
        for vn, resp in responses.items():
            if bt_arg.endswith(vn):
                return resp
        return ap.bounded_process.BoundedResult(0, False, None, b"", b"", "NOT_NEEDED")

    monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_rb)
    ns_of = argparse.Namespace(mode="output-form", repo=str(tmp_path), base="HEAD", patch=None, tests=["t.py"], pytest_timeout=60.0, docker_timeout=60.0, temp_dir=str(tmp_path))
    monkeypatch.setattr(ap, "_run_git_bounded", lambda *a, **kw: (b"a" * 40))
    rep_to = ap._env_matrix_exec(ns_of)
    par_to = {r["name"]: r for r in rep_to["checks"][0]["details"]["parallel"]}
    assert par_to["PY_COLORS"]["timed_out"] is True and "failed_nodeids" not in par_to["PY_COLORS"]
    assert par_to["CI_TRUE"]["failed_nodeids"] == ["a.py::t1"] and par_to["CI_TRUE"]["failed_nodeids_unparsed"] is False
    assert par_to["FORCE_COLOR"]["failed_nodeids"] == [] and par_to["FORCE_COLOR"]["failed_nodeids_unparsed"] is True
    assert "failed_nodeids" not in par_to["CLEAN"]

    # launch_error alone (timed_out=False) still marks is_to=True and skips failed_nodeids
    responses["PY_COLORS"] = ap.bounded_process.BoundedResult(1, False, "OSError", b"FAILED x.py::t", b"", "NOT_NEEDED")
    rep_le = ap._env_matrix_exec(ns_of)
    par_le = {r["name"]: r for r in rep_le["checks"][0]["details"]["parallel"]}
    assert par_le["PY_COLORS"]["timed_out"] is True and "failed_nodeids" not in par_le["PY_COLORS"]


def test_fast_unit_wf_nb2_missing_conclusion_and_nb4_annotation() -> None:
    sha = "a" * 40
    log_ok = (
        "2026-12-25T00:00:00Z CI_WINDOWS_RECONCILE_FAILED total=0 raw=0 truncated=false shards=NONE\n"
        "2026-12-25T00:00:00Z CI_WINDOWS_RECONCILE status=PASS shards=4/4 collected=10 executed=10 skipped=0 failures=0 errors=0 reasons=NONE\n"
    ).encode("utf-8")
    run_no_conc = {
        "id": 123, "name": ap.WF_WORKFLOW_NAME, "path": ap.WF_WORKFLOW_PATH,
        "event": "push", "head_sha": sha, "head_branch": "main",
        "run_attempt": 1, "status": "completed",
    }
    with pytest.raises(ap.PipelineError) as ei:
        ap._parse_wf_run_and_log(json.dumps(run_no_conc).encode("utf-8"), log_ok, promoted_sha=sha, is_candidate=False)
    assert ei.value.reason_code == "WF_UNVERIFIABLE" and ei.value.exit_code == ap.EXIT_CHECK_FAIL

    # NB4: raw and GitHub-expanded error annotations must not alter parsing
    run_fail = {**run_no_conc, "conclusion": "failure"}
    log_ann = (
        "2026-12-25T00:00:00Z CI_WINDOWS_RECONCILE_FAILED total=1 raw=1 truncated=false shards=1\n"
        "2026-12-25T00:00:00Z   FAILED scripts/tests/test_x.py::test_y\n"
        "2026-12-25T00:00:00Z ::error title=FAILED_TESTS::scripts/tests/test_x.py::test_y\n"
        "2026-12-25T00:00:00Z ##[error]scripts/tests/test_x.py::test_y\n"
        "2026-12-25T00:00:00Z CI_WINDOWS_RECONCILE status=FAIL shards=4/4 collected=10 executed=10 skipped=0 failures=1 errors=0 reasons=SHARD_1_FAILED_TESTS\n"
    ).encode("utf-8")
    parsed = ap._parse_wf_run_and_log(json.dumps(run_fail).encode("utf-8"), log_ann, promoted_sha=sha, is_candidate=False)
    assert parsed["status"] == "FAIL" and parsed["failed_nodeids"] == ["scripts/tests/test_x.py::test_y"]


def test_fast_unit_td212c_budget_single_reuse_and_b5_param_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ap, "validate_temp_dir_max_path", lambda p, m: {"ok": True})
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    (repo / "test_a.py").write_text("def test_a(): pass\n", encoding="utf-8", newline="\n")
    subprocess.check_call(["git", "init", "-q", str(repo)])
    subprocess.check_call(["git", "-C", str(repo), "config", "user.email", "t@example.com"])
    subprocess.check_call(["git", "-C", str(repo), "config", "user.name", "t"])
    subprocess.check_call(["git", "-C", str(repo), "add", "."])
    subprocess.check_call(["git", "-C", str(repo), "commit", "-q", "-m", "init"])
    base_oid = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    tmap = tmp_path / "tmap.json"
    tmap.write_text(json.dumps({"schema_version": 1, "map": {"src/a.py": ["test_a.py"]}}), encoding="utf-8", newline="\n")

    # Single-group reuse: run_bounded called exactly ONCE (no duplicate clone/run)
    def _real_git(cmd, cwd, timeout, env=None, merge_stderr=False):
        p = subprocess.run(cmd, cwd=cwd, env=env, timeout=timeout, capture_output=True, check=False)
        out = (p.stdout + p.stderr) if merge_stderr else p.stdout
        return ap.bounded_process.BoundedResult(p.returncode, False, None, out, b"" if merge_stderr else p.stderr, "NOT_NEEDED")

    calls = []
    t_vals = iter([0.0, 10.0, 10.0, 10.0])

    def _fake_rb(cmd, cwd, timeout, env=None, merge_stderr=False):
        calls.append(cmd)
        return ap.bounded_process.BoundedResult(0, False, None, b"1 passed", b"", "NOT_NEEDED")

    monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_rb)
    res_ok = ap.check_test_map_baseline_budget(
        repo_p=repo, base_oid=base_oid, patch_path=None, changed_paths=["src/a.py"],
        test_map_path=tmap, baseline_max_sec=120.0, temp_dir=tmp_path,
        monotonic_fn=lambda: next(t_vals, 10.0),
        file_mutant_counts={"src/a.py": 10}, mutate_total_timeout=3600.0, mutate_workers="2",
    )
    assert res_ok["status"] == "PASS" and len([c for c in calls if "pytest" in c]) == 1
    assert res_ok["details"]["mutate_budget"]["estimated_total_sec"] == 60.0

    # Over budget fails fast with MUTATE_BUDGET_EXCEEDED + hint
    t_vals2 = iter([0.0, 10.0])
    res_ex = ap.check_test_map_baseline_budget(
        repo_p=repo, base_oid=base_oid, patch_path=None, changed_paths=["src/a.py"],
        test_map_path=tmap, baseline_max_sec=120.0, temp_dir=tmp_path,
        monotonic_fn=lambda: next(t_vals2, 10.0),
        file_mutant_counts={"src/a.py": 100}, mutate_total_timeout=100.0, mutate_workers="2",
    )
    assert res_ex["status"] == "FAIL" and res_ex["reason_code"] == "MUTATE_BUDGET_EXCEEDED"
    assert "hint" in res_ex["details"]["mutate_budget"]

    # Exceeding overall_budget (4500s) is rejected
    t_vals3 = iter([0.0, 1.0])
    with pytest.raises(ap.PipelineError) as ei:
        ap.check_test_map_baseline_budget(
            repo_p=repo, base_oid=base_oid, patch_path=None, changed_paths=["src/a.py"],
            test_map_path=tmap, baseline_max_sec=120.0, temp_dir=tmp_path,
            monotonic_fn=lambda: next(t_vals3, 1.0),
            file_mutant_counts={"src/a.py": 1}, mutate_total_timeout=5000.0, mutate_workers="2",
        )
    assert ei.value.reason_code == "INVALID_MUTATE_BUDGET"

    # B5: Host & Docker forwarding parity for --mutate-total-timeout / --mutate-workers / --mutant-memory-limit-mb
    seen_host_cmd = []

    def _fake_host_rb(cmd, cwd, timeout, merge_stderr=False):
        seen_host_cmd.extend(cmd)
        out_idx = cmd.index("--json-out") + 1
        Path(cmd[out_idx]).write_text(json.dumps({
            "overall_status": "VERIFIED", "exit_code": 0, "canonical_sha256": "a" * 64,
            "content_canonical_sha256": "b" * 64, "inputs": {"k": "v"},
        }), encoding="utf-8", newline="\n")
        return ap.bounded_process.BoundedResult(0, False, None, b"", b"", "NOT_NEEDED")

    monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_host_rb)
    ap._run_host_dso_verify_unlocked(
        repo_p=repo, out_zip=tmp_path / "p.zip", dso_timeout=60.0,
        mutate_workers="2", mutate_total_timeout=3600.0, mutant_memory_limit_mb=1024,
    )
    assert seen_host_cmd[seen_host_cmd.index("--mutate-workers") + 1] == "2"
    assert seen_host_cmd[seen_host_cmd.index("--mutate-total-timeout") + 1] == "3600.0"
    assert seen_host_cmd[seen_host_cmd.index("--mutant-memory-limit-mb") + 1] == "1024"
    # Verify CLI defaults match dso_verify defaults on dso-pack and gate1 (B5)
    p = ap.build_parser()
    ns_dp = p.parse_args(["dso-pack", "--task-id", "T", "--stage-dir", "s", "--out-zip", "z.zip"])
    assert ns_dp.mutate_total_timeout == ap.dso_verify.DEFAULT_STEP_TIMEOUTS["diff_ast_mutate_total"]
    assert ns_dp.mutate_workers == "2"
    assert ns_dp.mutant_memory_limit_mb == 1024
    ns_g1 = p.parse_args(["gate1", "--mode", "full", "--task-id", "T", "--out-dir", "o"])
    assert ns_g1.mutate_total_timeout == ap.dso_verify.DEFAULT_STEP_TIMEOUTS["diff_ast_mutate_total"]
    assert ns_g1.mutate_workers == "2"
    assert ns_g1.mutant_memory_limit_mb == 1024

    # Multi-group (len==2) reuses single clone and detects TEST_MAP_BASELINE_FAILED
    (repo / "src" / "b.py").write_text("y = 2\n", encoding="utf-8", newline="\n")
    (repo / "test_b.py").write_text("def test_b(): pass\n", encoding="utf-8", newline="\n")
    subprocess.check_call(["git", "-C", str(repo), "add", "."])
    subprocess.check_call(["git", "-C", str(repo), "commit", "-q", "-m", "add b"])
    base_oid2 = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    tmap2 = tmp_path / "tmap2.json"
    tmap2.write_text(json.dumps({"schema_version": 1, "map": {"src/a.py": ["test_a.py"], "src/b.py": ["test_b.py"]}}), encoding="utf-8", newline="\n")

    clone_calls = []
    orig_clone = ap._clone_isolated

    def _spy_clone(*a, **kw):
        clone_calls.append(a[1])
        return orig_clone(*a, **kw)

    monkeypatch.setattr(ap, "_clone_isolated", _spy_clone)
    mg_calls = []
    t_mg = iter([0.0, 5.0, 5.0, 7.0, 7.0, 10.0])

    def _fake_mg_rb(cmd, cwd, timeout, env=None, merge_stderr=False):
        mg_calls.append(list(cmd))
        return ap.bounded_process.BoundedResult(0, False, None, b"1 passed", b"", "NOT_NEEDED")

    monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_mg_rb)
    res_mg = ap.check_test_map_baseline_budget(
        repo_p=repo, base_oid=base_oid2, patch_path=None, changed_paths=["src/a.py", "src/b.py"],
        test_map_path=tmap2, baseline_max_sec=120.0, temp_dir=tmp_path,
        monotonic_fn=lambda: next(t_mg, 10.0),
        file_mutant_counts={"src/a.py": 4, "src/b.py": 6}, mutate_total_timeout=3600.0, mutate_workers="2",
    )
    assert res_mg["status"] == "PASS"
    assert len(clone_calls) == 1 and len([c for c in mg_calls if "pytest" in c]) == 3
    assert len(res_mg["details"]["mutate_budget"]["groups"]) == 2
    assert res_mg["details"]["mutate_budget"]["estimated_total_sec"] == 18.0

    # Multi-group failure returns TEST_MAP_BASELINE_FAILED
    fail_seq = iter([0, 0, 1])

    def _fake_mg_fail(cmd, cwd, timeout, env=None, merge_stderr=False):
        rc_v = next(fail_seq) if "pytest" in cmd else 0
        return ap.bounded_process.BoundedResult(rc_v, False, None, b"fail", b"", "NOT_NEEDED")

    monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_mg_fail)
    res_mg_fail = ap.check_test_map_baseline_budget(
        repo_p=repo, base_oid=base_oid2, patch_path=None, changed_paths=["src/a.py", "src/b.py"],
        test_map_path=tmap2, baseline_max_sec=120.0, temp_dir=tmp_path,
        monotonic_fn=lambda: 1.0,
        file_mutant_counts={"src/a.py": 4, "src/b.py": 6}, mutate_total_timeout=3600.0, mutate_workers="2",
    )
    assert res_mg_fail["status"] == "FAIL" and res_mg_fail["reason_code"] == "TEST_MAP_BASELINE_FAILED"
    assert "failed_group" in res_mg_fail["details"]

    # Docker forwarding parity (B5): verify docker shell command carries exact same flags
    monkeypatch.setattr(ap.bounded_process, "run_bounded", _real_git)
    seen_sh = []

    def _fake_dri(**kw):
        seen_sh.append(kw["sh_cmd"])
        out_stage = Path(kw["out_dir_dest"])
        out_stage.mkdir(parents=True, exist_ok=True)
        (out_stage / "dso_out.json").write_text(json.dumps({
            "overall_status": "VERIFIED", "exit_code": 0, "canonical_sha256": "a" * 64,
            "content_canonical_sha256": "b" * 64, "inputs": {"k": "v"},
        }), encoding="utf-8", newline="\n")
        return {"rc": 0, "probe_metrics": {}}

    monkeypatch.setattr(ap, "_docker_run_isolated", _fake_dri)
    d_out = tmp_path / "docker_out.json"
    d_info = {"image_id": "sha256:" + "d" * 64, "ref": "hhai-verify-runner@sha256:" + "d" * 64}
    ap._run_docker_dso_verify(
        repo_p=repo, base_oid=base_oid2, out_zip=tmp_path / "p.zip",
        docker_info=d_info, dso_timeout=60.0,
        mutate_workers="2", mutate_total_timeout=3600.0, mutant_memory_limit_mb=1024,
        out_json_path=d_out,
    )
    run_cmd_str = seen_sh[0]
    assert "--mutate-workers 2" in run_cmd_str
    assert "--mutate-total-timeout 3600.0" in run_cmd_str
    assert "--mutant-memory-limit-mb 1024" in run_cmd_str

    # Extra edge boundaries on _eval_mutate_budget_in_tree (cnt<=0, cnt==1, total_to==4500, est_total==total_to, fractional rounding, multi-group where first==base_tests, group != base_tests, launch/timeout fail)
    t_frac = iter([0.0, 0.1111, 0.1111, 0.3333])
    monkeypatch.setattr(ap.bounded_process, "run_bounded", lambda cmd, cwd, timeout, env=None, merge_stderr=False: _real_git(cmd, cwd, timeout, env=env, merge_stderr=merge_stderr) if Path(str(cmd[0])).name.lower().startswith("git") else ap.bounded_process.BoundedResult(0, False, None, b"1 passed", b"", "NOT_NEEDED"))
    res_fr = ap.check_test_map_baseline_budget(
        repo_p=repo, base_oid=base_oid2, patch_path=None, changed_paths=["src/a.py"],
        test_map_path=tmap2, baseline_max_sec=120.0, temp_dir=tmp_path,
        monotonic_fn=lambda: next(t_frac, 1.0),
        file_mutant_counts={"src/a.py": 3, "src/b.py": 0}, mutate_total_timeout=4500.0, mutate_workers="2",
    )
    assert res_fr["status"] == "PASS"
    assert res_fr["details"]["mutate_budget"]["groups"][0]["group_est_sec"] == round(0.111 * 3 / 2 + 0.111, 3)

    # cnt==1 is NOT skipped (kills cnt <= 0 -> cnt <= 1); None args skip budget evaluation
    res_one = ap.check_test_map_baseline_budget(
        repo_p=repo, base_oid=base_oid2, patch_path=None, changed_paths=["src/a.py"],
        test_map_path=tmap2, baseline_max_sec=120.0, temp_dir=tmp_path,
        monotonic_fn=lambda: 1.0,
        file_mutant_counts={"src/a.py": 1}, mutate_total_timeout=60.0, mutate_workers="2",
    )
    assert res_one["status"] == "PASS" and res_one["details"]["mutate_budget"]["groups"][0]["mutants"] == 1
    for no_b_kw in (
        {"file_mutant_counts": {"src/a.py": 1}, "mutate_total_timeout": None},
        {"file_mutant_counts": None, "mutate_total_timeout": 60.0},
    ):
        res_nb = ap.check_test_map_baseline_budget(
            repo_p=repo, base_oid=base_oid2, patch_path=None, changed_paths=["src/a.py"],
            test_map_path=tmap2, baseline_max_sec=120.0, temp_dir=tmp_path,
            monotonic_fn=lambda: 1.0, **no_b_kw,
        )
        assert res_nb["status"] == "PASS" and "mutate_budget" not in res_nb["details"]

    # Exact est_total == total_to boundary is NOT exceeded
    t_eq = iter([0.0, 10.0])
    res_eq = ap.check_test_map_baseline_budget(
        repo_p=repo, base_oid=base_oid2, patch_path=None, changed_paths=["src/a.py"],
        test_map_path=tmap2, baseline_max_sec=120.0, temp_dir=tmp_path,
        monotonic_fn=lambda: next(t_eq, 10.0),
        file_mutant_counts={"src/a.py": 10}, mutate_total_timeout=60.0, mutate_workers="2",
    )
    assert res_eq["status"] == "PASS" and res_eq["details"]["mutate_budget"]["exceeded"] is False

    # Single group whose tests != base_tests runs group probe with mkdir, merge_stderr=True, and 3-decimal rounding
    t_diff_seen = []
    def _fake_diff_rb(cmd, cwd, timeout, env=None, merge_stderr=False):
        if Path(str(cmd[0])).name.lower().startswith("git"):
            return _real_git(cmd, cwd, timeout, env=env, merge_stderr=merge_stderr)
        assert merge_stderr is True
        bt_arg = next(a for a in cmd if str(a).startswith("--basetemp=")).split("=", 1)[1]
        assert Path(bt_arg).is_dir()
        t_diff_seen.append(list(cmd))
        return ap.bounded_process.BoundedResult(0, False, None, b"1 passed", b"", "NOT_NEEDED")
    monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_diff_rb)
    t_grp = iter([0.0, 0.1, 0.0, 0.1111])
    res_diff = ap.check_test_map_baseline_budget(
        repo_p=repo, base_oid=base_oid2, patch_path=None, changed_paths=["src/a.py", "src/b.py"],
        test_map_path=tmap2, baseline_max_sec=120.0, temp_dir=tmp_path,
        monotonic_fn=lambda: next(t_grp, 1.0),
        file_mutant_counts={"src/a.py": 3}, mutate_total_timeout=3600.0, mutate_workers="2",
    )
    assert res_diff["status"] == "PASS" and len([c for c in t_diff_seen if "pytest" in c]) == 2
    g0 = res_diff["details"]["mutate_budget"]["groups"][0]
    assert g0["baseline_sec"] == 0.111 and g0["group_est_sec"] == round(0.111 * 3 / 2 + 0.111, 3)
    assert res_diff["details"]["mutate_budget"]["estimated_total_sec"] == round(0.111 * 3 / 2 + 0.111, 3)

    # 2 groups where first group's tests == base_tests must NOT reuse single-group shortcut
    t_diff_seen.clear()
    res_mg_eq = ap.check_test_map_baseline_budget(
        repo_p=repo, base_oid=base_oid2, patch_path=None, changed_paths=["src/a.py"],
        test_map_path=tmap2, baseline_max_sec=120.0, temp_dir=tmp_path,
        monotonic_fn=lambda: 1.0,
        file_mutant_counts={"src/a.py": 2, "src/b.py": 1}, mutate_total_timeout=3600.0, mutate_workers="2",
    )
    assert res_mg_eq["status"] == "PASS" and len(res_mg_eq["details"]["mutate_budget"]["groups"]) == 2
    assert len([c for c in t_diff_seen if "pytest" in c]) == 3

    # Base probe error/cap branches: slowest[:10], launch_error/timed_out + tail[:10], rc!=0 + tail[:15], elapsed==max_sec vs >max_sec
    dur11 = "".join(f"{0.1 + i * 0.01:.2f}s call     f{i:02d}.py::test_x\n" for i in range(11)).encode("utf-8")
    monkeypatch.setattr(ap.bounded_process, "run_bounded", lambda cmd, cwd, timeout, env=None, merge_stderr=False: _real_git(cmd, cwd, timeout, env=env, merge_stderr=merge_stderr) if Path(str(cmd[0])).name.lower().startswith("git") else ap.bounded_process.BoundedResult(0, False, None, dur11, b"", "NOT_NEEDED"))
    t_b_eq = iter([0.0, 120.0])
    res_d11 = ap.check_test_map_baseline_budget(
        repo_p=repo, base_oid=base_oid2, patch_path=None, changed_paths=["src/a.py"],
        test_map_path=tmap2, baseline_max_sec=120.0, temp_dir=tmp_path,
        monotonic_fn=lambda: next(t_b_eq, 120.0),
    )
    assert res_d11["status"] == "PASS" and len(res_d11["details"]["slowest_files"]) == 10

    t_b_gt = iter([0.0, 120.1])
    res_gt = ap.check_test_map_baseline_budget(
        repo_p=repo, base_oid=base_oid2, patch_path=None, changed_paths=["src/a.py"],
        test_map_path=tmap2, baseline_max_sec=120.0, temp_dir=tmp_path,
        monotonic_fn=lambda: next(t_b_gt, 120.1),
    )
    assert res_gt["status"] == "FAIL" and res_gt["reason_code"] == "TEST_MAP_BASELINE_EXCEEDED" and res_gt["exit_code"] == ap.EXIT_CHECK_FAIL

    tail16 = "\n".join(f"line {i}" for i in range(16)).encode("utf-8")
    for bad_br, exp_rc_code, exp_exit, exp_status, exp_tail in (
        (ap.bounded_process.BoundedResult(0, False, "OSError", tail16, b"", "NOT_NEEDED"), "TEST_MAP_BASELINE_TIMEOUT", ap.EXIT_INTERNAL, "ERROR", 10),
        (ap.bounded_process.BoundedResult(0, True, None, tail16, b"", "TIMEOUT"), "TEST_MAP_BASELINE_TIMEOUT", ap.EXIT_INTERNAL, "ERROR", 10),
        (ap.bounded_process.BoundedResult(1, False, None, tail16, b"", "NOT_NEEDED"), "TEST_MAP_BASELINE_FAILED", ap.EXIT_CHECK_FAIL, "FAIL", 15),
    ):
        monkeypatch.setattr(ap.bounded_process, "run_bounded", lambda cmd, cwd, timeout, env=None, merge_stderr=False, _r=bad_br: _real_git(cmd, cwd, timeout, env=env, merge_stderr=merge_stderr) if Path(str(cmd[0])).name.lower().startswith("git") else _r)
        res_badb = ap.check_test_map_baseline_budget(
            repo_p=repo, base_oid=base_oid2, patch_path=None, changed_paths=["src/a.py"],
            test_map_path=tmap2, baseline_max_sec=120.0, temp_dir=tmp_path,
            monotonic_fn=lambda: 1.0,
        )
        assert res_badb["status"] == exp_status and res_badb["reason_code"] == exp_rc_code and res_badb["exit_code"] == exp_exit
        assert len(res_badb["details"]["output_tail"]) == exp_tail

    # Group timed_out / launch_error fail closed as TEST_MAP_BASELINE_FAILED
    for bad_gr in (
        ap.bounded_process.BoundedResult(0, True, None, b"", b"", "TIMEOUT"),
        ap.bounded_process.BoundedResult(0, False, "OSError", b"", b"", "NOT_NEEDED"),
    ):
        seq_g = iter([ap.bounded_process.BoundedResult(0, False, None, b"1 passed", b"", "NOT_NEEDED"), bad_gr])
        monkeypatch.setattr(ap.bounded_process, "run_bounded", lambda cmd, cwd, timeout, env=None, merge_stderr=False, _s=seq_g: _real_git(cmd, cwd, timeout, env=env, merge_stderr=merge_stderr) if Path(str(cmd[0])).name.lower().startswith("git") else next(_s))
        res_badg = ap.check_test_map_baseline_budget(
            repo_p=repo, base_oid=base_oid2, patch_path=None, changed_paths=["src/a.py", "src/b.py"],
            test_map_path=tmap2, baseline_max_sec=120.0, temp_dir=tmp_path,
            monotonic_fn=lambda: 1.0,
            file_mutant_counts={"src/a.py": 2}, mutate_total_timeout=3600.0, mutate_workers="2",
        )
        assert res_badg["status"] == "FAIL" and res_badg["reason_code"] == "TEST_MAP_BASELINE_FAILED"


def test_fast_unit_td212c_dso_pack_and_gate1_budget_wiring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    orig_dp = ap._dso_pack_exec
    calls = _setup_gate1_mocks(monkeypatch, tmp_path, is_win=True)
    orig_host_dso = ap._run_host_dso_verify
    orig_docker_dso = ap._run_docker_dso_verify
    seen_dso_kw: list[tuple[str, dict[str, Any]]] = []

    def _cap_host(**kw: Any) -> dict[str, Any]:
        seen_dso_kw.append(("host", kw))
        return orig_host_dso(**kw)

    def _cap_docker(**kw: Any) -> dict[str, Any]:
        seen_dso_kw.append(("docker", kw))
        return orig_docker_dso(**kw)

    monkeypatch.setattr(ap, "_run_host_dso_verify", _cap_host)
    monkeypatch.setattr(ap, "_run_docker_dso_verify", _cap_docker)
    # _gate1_exec captures estimated_total_sec from test_map_baseline_guard (even with multiple checks)
    dp_checks = [
        {"name": "mutate_list_precheck", "status": "PASS", "reason_code": "OK", "elapsed_sec": 0.1, "details": {}},
        {"name": "test_map_baseline_guard", "status": "PASS", "reason_code": "OK", "elapsed_sec": 0.2, "details": {"mutate_budget": {"estimated_total_sec": 123.4}}},
    ]
    monkeypatch.setattr(ap, "_dso_pack_exec", lambda ns: {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.5, "checks": dp_checks})
    rep_full = ap._gate1_exec(_g1_ns(calls["repo"], tmp_path / "g1_full_est"))
    dual_det = next(c for c in rep_full["checks"] if c["name"] == "dual_dso_verify")["details"]
    assert dual_det["estimated_total_sec"] == 123.4 and set(dual_det["actual_sec"]) == {"host_sec", "docker_sec"}

    rep_scr = ap._gate1_exec(_g1_ns(calls["repo"], tmp_path / "g1_scr_est", mode="linux-fast-screen", out_zip=None))
    scr_det = next(c for c in rep_scr["checks"] if c["name"] == "dso_linux_screen")["details"]
    assert scr_det["estimated_total_sec"] == 123.4 and "docker_sec" in scr_det["actual_sec"]

    # _dso_pack_exec arg guards + mutate_list_precheck counting + dual_dso_verify estimated_total_sec
    monkeypatch.setattr(ap, "_dso_pack_exec", orig_dp)
    repo = calls["repo"]
    patch_p = tmp_path / "p.patch"
    patch_p.write_text("diff --git a/scripts/m.py b/scripts/m.py\n", encoding="utf-8", newline="\n")
    tmap_p = tmp_path / "tm.json"
    tmap_p.write_text(json.dumps({"schema_version": 1, "map": {"scripts/m.py": ["t.py"]}}), encoding="utf-8", newline="\n")

    mg_td212_pre = tmp_path / "mg_td212.json"
    mg_td212_pre.write_bytes(b"{}\n")

    def _mk_dp_ns(**over: Any) -> argparse.Namespace:
        st = tmp_path / ("dp_st_" + str(over.get("tag", "0")))
        (st / "evidence").mkdir(parents=True, exist_ok=True)
        ar_dp = tmp_path / "ar_dp_ml.json"
        if not ar_dp.exists():
            ar_dp.write_bytes(b"{}\n")
        base = dict(
            repo=str(repo), base="HEAD", task_id="T-DP", stage_dir=str(st), out_zip=str(tmp_path / "out.zip"),
            patch=str(patch_p), affected_receipt=str(ar_dp), mutate_gate_receipt=str(mg_td212_pre), collect_from_pb_out=None, plan=None, definition=None, prompt=None,
            e24_discover=None, spec_review_ref="M-1", spec_file_sha256="A" * 64, closed_loop_exempt=None,
            changed_files=[], base_matrix_json=None, allow_not_run_platform=0,
            test_files=None, fast_tests=None, cand_matrix_json=None, evidence_files=[],
            qualnames=["*"], max_mutants=400, test_map=str(tmap_p), baseline_max_sec=120.0,
            baseline_probe_timeout=300.0, mutate_test_cmd=None, accept=None, zip_entry_time="fixed",
            temp_dir=str(tmp_path), run_dual_dso_verify=0, parallel_dual=0, docker_image="img@sha256:" + "1" * 64,
            dso_verify_timeout=60.0, host_dso_json_out=None, docker_dso_json_out=None,
            mutate_total_timeout=3600.0, mutate_workers="2", mutant_memory_limit_mb=1024,
        )
        for k, v in over.items():
            if k != "tag":
                base[k] = v
        return argparse.Namespace(**base)

    monkeypatch.setattr(ap, "validate_temp_dir_max_path", lambda p, m: {"ok": True})
    monkeypatch.setattr(ap, "ensure_safe_temp_dir", lambda td, forb, max_rel_len=146, label="--temp-dir": (tmp_path, {}))
    monkeypatch.setattr(ap, "build_reproducible_pack", lambda *a, **kw: {"sha256": "0" * 64, "bytes": 1})
    seen_tmap_kw = []

    def _fake_tmap(**kw):
        seen_tmap_kw.append(kw)
        return {"status": "PASS", "reason_code": "OK", "exit_code": 0, "elapsed_sec": 1.0, "details": {"mutate_budget": {"estimated_total_sec": 77.5}}}

    monkeypatch.setattr(ap, "check_test_map_baseline_budget", _fake_tmap)

    def _fake_ml_rb(cmd, cwd, timeout, env=None, merge_stderr=False):
        if "--json-out" in cmd:
            j_out = Path(cmd[cmd.index("--json-out") + 1])
            j_out.write_text(json.dumps({
                "summary": {"total": 2, "while_loop_step_count": 1},
                "mutants": [{"file": "scripts/m.py"}, {"file": 123}],
            }), encoding="utf-8", newline="\n")
        return ap.bounded_process.BoundedResult(0, False, None, b"", b"", "NOT_NEEDED")

    monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_ml_rb)
    monkeypatch.setattr(ap, "_run_git_bounded", lambda *a, **kw: (b"a" * 40))
    monkeypatch.setattr(ap.affected_tests, "compute_author_tree_oid", lambda *a, **kw: "c" * 40)
    monkeypatch.setattr(ap.affected_tests, "verify_affected_receipt", lambda *a, **kw: {"status": "PASS", "scope": "AFFECTED", "base_oid": "a" * 40, "author_tree_oid": "c" * 40, "tests_total": 1})
    mg_td212 = tmp_path / "mg_td212.json"
    mg_td212.write_bytes(b"{}\n")
    monkeypatch.setattr(ap, "verify_mutate_gate_receipt", lambda *a, **kw: {"status": "PASS", "base_oid": "a" * 40, "author_tree_oid": "c" * 40})
    monkeypatch.setattr(ap, "_compute_tool_shas", lambda _r: {})

    # Rejects 0, 4501, -1 MB, workers="0"
    for bad_kw in (
        {"mutate_total_timeout": 0.0, "tag": "b0"},
        {"mutate_total_timeout": 4501.0, "tag": "b1"},
        {"mutant_memory_limit_mb": -1, "tag": "b2"},
        {"mutate_workers": "0", "tag": "b3"},
    ):
        with pytest.raises(ap.PipelineError) as ei:
            ap._dso_pack_exec(_mk_dp_ns(**bad_kw))
        assert ei.value.exit_code == ap.EXIT_INVALID_ARGS

    # None defaults to 3600.0; valid patch counts only str file entries and records while_loop_step_count
    seen_dso_kw.clear()
    rep_dp = ap._dso_pack_exec(_mk_dp_ns(mutate_total_timeout=None, run_dual_dso_verify=1, tag="ok1"))
    assert rep_dp["exit_code"] == 0
    ml_chk = next(c for c in rep_dp["checks"] if c["name"] == "mutate_list_precheck")
    assert ml_chk["details"] == {"mutant_list_count": 2, "while_loop_step_count": 1}
    assert seen_tmap_kw[-1]["file_mutant_counts"] == {"scripts/m.py": 1}
    assert seen_tmap_kw[-1]["mutate_total_timeout"] == 3600.0
    dual_dp = next(c for c in rep_dp["checks"] if c["name"] == "dual_dso_verify")
    assert dual_dp["details"]["estimated_total_sec"] == 77.5
    assert {side for side, _ in seen_dso_kw} == {"host", "docker"}
    for _side, kw in seen_dso_kw:
        assert kw["mutate_total_timeout"] == 3600.0
        assert kw["mutate_workers"] == "2"
        assert kw["mutant_memory_limit_mb"] == 1024

    # Exact 4500.0 allowed; ns.patch=None passes None counts/timeout to budget guard
    seen_tmap_kw.clear()
    rep_dp_np = ap._dso_pack_exec(_mk_dp_ns(patch=None, mutate_total_timeout=4500.0, tag="np"))
    assert rep_dp_np["exit_code"] == 0
    assert seen_tmap_kw[-1]["file_mutant_counts"] is None and seen_tmap_kw[-1]["mutate_total_timeout"] is None

    # Missing while_loop_step_count defaults to 0, elapsed_sec rounds to 3 decimals, and mutate_total_timeout=1.0 is accepted
    def _fake_ml_rb_nowh(cmd, cwd, timeout, env=None, merge_stderr=False):
        if "--json-out" in cmd:
            j_out = Path(cmd[cmd.index("--json-out") + 1])
            j_out.write_text(json.dumps({"summary": {"total": 2}, "mutants": [{"file": "scripts/m.py"}]}), encoding="utf-8", newline="\n")
        return ap.bounded_process.BoundedResult(0, False, None, b"", b"", "NOT_NEEDED")

    monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_ml_rb_nowh)
    t_dp = iter([10.0, 10.0, 10.1111, 10.5, 11.0])
    monkeypatch.setattr(ap.time, "monotonic", lambda: next(t_dp, 12.0))
    seen_tmap_kw.clear()
    rep_dp_one = ap._dso_pack_exec(_mk_dp_ns(mutate_total_timeout=1.0, tag="one"))
    assert rep_dp_one["exit_code"] == 0
    ml_one = next(c for c in rep_dp_one["checks"] if c["name"] == "mutate_list_precheck")
    assert ml_one["details"]["while_loop_step_count"] == 0 and ml_one["elapsed_sec"] == 0.111
    assert seen_tmap_kw[-1]["mutate_total_timeout"] == 1.0


def test_integration_tested_tree_oid_added_and_modified_bm3_bm5(tmp_path: Path) -> None:
    """B-M3 + B-M5: tested_tree_oid captures both modified and added files and asserts change."""
    repo = tmp_path / "repo"
    base = _init_mini_repo(repo, {"pkg/a.py": b"def a():\n    return 1\n", "pkg/helper.py": b"H = 1\n"})
    (repo / "pkg/a.py").write_bytes(b"def a():\n    return 2\n")
    (repo / "pkg/new_mod.py").write_bytes(b"N = 9\n")
    subprocess.run(["git", "-C", str(repo), "add", "-N", "pkg/new_mod.py"], check=True)
    patch_mod_add = tmp_path / "p1.patch"
    patch_mod_add.write_bytes(subprocess.check_output(["git", "-C", str(repo), "diff", "-U3"]))
    subprocess.run(["git", "-C", str(repo), "reset", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "checkout", "--", "pkg/a.py"], check=True)
    (repo / "pkg/new_mod.py").unlink()

    base_tree, tree1 = ap.compute_tested_tree_oid(repo, base, patch_mod_add)
    assert base_tree != tree1 and len(tree1) == 40

    # Changing imported helper with identical pkg/a.py target MUST produce distinct tested_tree_oid (B-M3)
    (repo / "pkg/a.py").write_bytes(b"def a():\n    return 2\n")
    (repo / "pkg/helper.py").write_bytes(b"H = 2\n")
    (repo / "pkg/new_mod.py").write_bytes(b"N = 9\n")
    subprocess.run(["git", "-C", str(repo), "add", "-N", "pkg/new_mod.py"], check=True)
    patch2 = tmp_path / "p2.patch"
    patch2.write_bytes(subprocess.check_output(["git", "-C", str(repo), "diff", "-U3"]))
    _, tree2 = ap.compute_tested_tree_oid(repo, base, patch2)
    assert tree2 != tree1


def test_integration_preflight_lint_static_ast_guard_violation(tmp_path: Path) -> None:
    """Static AST guard catches launcher_alias_assign (`run = q2.cmd`) rapidly with exit 1."""
    repo = tmp_path / "repo"
    test_gr = (
        "import ast\n"
        "from pathlib import Path\n"
        "def _check(src):\n"
        "    t = ast.parse(src)\n"
        "    for n in ast.walk(t):\n"
        "        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Attribute) and n.value.attr == 'default_run':\n"
        "            return ['launcher_alias_assign']\n"
        "    return []\n"
        "def test_g3_f_r3_tree_signal_deadline_guard():\n    pass\n"
        "def test_g3_f_r3_tree_signal_deadline_guard_mutations():\n    pass\n"
        "def test_g7_b3a2_encoded_exit_code_guard_catches_the_real_s1_writing_and_its_variants():\n"
        "    bad = Path(__file__).parent / 'test_bad.py'\n"
        "    assert not _check(bad.read_text(encoding='utf-8'))\n"
        "def test_g7_b3a2_encoded_wrapper_guard_covers_keyword_only_cmd_and_string_claims():\n    pass\n"
    ).encode("utf-8")
    base = _init_mini_repo(
        repo,
        {
            "scripts/tests/test_gate_runner.py": test_gr,
            "scripts/tests/test_bad.py": b"def test_ok():\n    pass\n",
        },
    )
    (repo / "scripts/tests/test_bad.py").write_bytes(b"run = bs.default_run\ndef test_ok():\n    pass\n")
    patch_p = tmp_path / "bad.patch"
    patch_p.write_bytes(subprocess.check_output(["git", "-C", str(repo), "diff", "-U3"]))
    subprocess.run(["git", "-C", str(repo), "checkout", "--", "scripts/tests/test_bad.py"], check=True)

    out_j = tmp_path / "plint.json"
    with _short_ascii_temp_dir(tmp_path) as short_td:
        rc = ap.main(["preflight-lint", "--repo", str(repo), "--base", base, "--patch", str(patch_p), "--temp-dir", short_td, "--max-rel-len", "40", "--json-out", str(out_j)])
    assert rc == ap.EXIT_CHECK_FAIL
    rep = json.loads(out_j.read_text(encoding="utf-8"))
    assert rep["overall_status"] == "CHECK_FAIL"
    assert rep["checks"][-1]["reason_code"] == "AST_GUARD_VIOLATION"
    assert len(rep) == 15


def test_integration_env_matrix_bm2_and_template_init_cli(tmp_path: Path) -> None:
    """B-M2 NOT_RUN_PLATFORM default exit 1 vs explicit --allow-not-run-platform exit 0; template-init CLI."""
    repo = tmp_path / "repo"
    base = _init_mini_repo(repo, {"scripts/tests/test_s.py": b"def test_one():\n    assert 1 == 1\n"})

    if os.name == "nt":
        with _short_ascii_temp_dir(tmp_path) as short_td:
            # Default min-env on Windows -> exit 1 CHECK_FAIL (B-M2)
            j1 = tmp_path / "m1.json"
            rc1 = ap.main(["env-matrix", "--repo", str(repo), "--base", base, "--mode", "min-env", "--tests", "scripts/tests/test_s.py", "--temp-dir", short_td, "--json-out", str(j1)])
            assert rc1 == ap.EXIT_CHECK_FAIL

            # Explicit --allow-not-run-platform without --require-linux -> exit 0 NOT_RUN_PLATFORM
            j2 = tmp_path / "m2.json"
            rc2 = ap.main(["env-matrix", "--repo", str(repo), "--base", base, "--mode", "min-env", "--tests", "scripts/tests/test_s.py", "--allow-not-run-platform", "--temp-dir", short_td, "--json-out", str(j2)])
            assert rc2 == ap.EXIT_PASS and json.loads(j2.read_text(encoding="utf-8"))["overall_status"] == "NOT_RUN_PLATFORM"

            # --require-linux overrides --allow-not-run-platform -> exit 1
            assert ap.main(["env-matrix", "--repo", str(repo), "--base", base, "--mode", "min-env", "--tests", "scripts/tests/test_s.py", "--allow-not-run-platform", "--require-linux", "--temp-dir", short_td]) == ap.EXIT_CHECK_FAIL

    # template-init inside repo -> exit 2; outside -> exit 0
    assert ap.main(["template-init", "--repo", str(repo), "--base", base, "--task-id", "B117-X-R1-261129", "--template", "state-only", "--out-dir", str(repo / "bad")]) == ap.EXIT_INVALID_ARGS
    tpl_out = tmp_path / "tpl_out"
    assert ap.main(["template-init", "--repo", str(repo), "--base", base, "--task-id", "B117-X-R1-261129", "--template", "test-fix", "--out-dir", str(tpl_out)]) == ap.EXIT_PASS
    assert (tpl_out / "definition.json").is_file() and (tpl_out / "plan.json").is_file() and (tpl_out / "author_checklist.json").is_file()


def test_integration_dso_pack_gates_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """dso-pack CLI enforces SPEC_TABLES gate, fast-first order, PENDING_SO on allow-not-run-platform, and packs cleanly."""
    repo = tmp_path / "repo"
    base = _init_mini_repo(repo, {"scripts/mod.py": b"def f(x):\n    return x + 1\n", "scripts/tests/test_mod.py": b"def test_fast():\n    assert 1 == 1\n"})
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "hello.txt").write_bytes(b"ok\n")
    out_zip = tmp_path / "pack.zip"
    cand_mat = tmp_path / "cand_m.json"
    cand_mat.write_text(json.dumps({"overall_status": "NOT_RUN_PLATFORM", "exit_code": 0}), encoding="utf-8", newline="\n")
    dummy_ar = tmp_path / "ar_cli.json"
    dummy_ar.write_bytes(b"{}\n")
    dummy_mg = tmp_path / "mg_cli.json"
    dummy_mg.write_bytes(b"{}\n")
    monkeypatch.setattr(ap.affected_tests, "compute_author_tree_oid", lambda *a, **kw: "c" * 40)
    monkeypatch.setattr(ap.affected_tests, "verify_affected_receipt", lambda *a, **kw: {"status": "PASS", "scope": "AFFECTED", "base_oid": base, "author_tree_oid": "c" * 40, "tests_total": 1})
    monkeypatch.setattr(ap, "verify_mutate_gate_receipt", lambda *a, **kw: {"status": "PASS", "base_oid": base, "author_tree_oid": "c" * 40})

    # Touches scripts/ without --spec-review-ref -> exit 1
    j_fail = tmp_path / "dp_fail.json"
    rc_fail = ap.main(["dso-pack", "--repo", str(repo), "--base", base, "--task-id", "B117-T-R1-261129", "--stage-dir", str(stage), "--out-zip", str(out_zip), "--changed-files", "scripts/mod.py", "--json-out", str(j_fail)])
    assert rc_fail == ap.EXIT_CHECK_FAIL and json.loads(j_fail.read_text(encoding="utf-8"))["overall_status"] == "MISSING_SPEC_REVIEW_GATE"

    # With spec gate + --allow-not-run-platform -> exit 0 and writes linux_evidence=PENDING_SO
    j_ok = tmp_path / "dp_ok.json"
    rc_ok = ap.main([
        "dso-pack", "--repo", str(repo), "--base", base, "--task-id", "B117-T-R1-261129",
        "--stage-dir", str(stage), "--out-zip", str(out_zip), "--changed-files", "scripts/mod.py",
        "--affected-receipt", str(dummy_ar), "--mutate-gate-receipt", str(dummy_mg),
        "--spec-review-ref", "M-261129-2306-SO-1", "--spec-file-sha256", "a" * 64,
        "--test-files", str(repo / "scripts/tests/test_mod.py"),
        "--cand-matrix-json", str(cand_mat), "--allow-not-run-platform", "--json-out", str(j_ok),
    ])
    assert rc_ok == ap.EXIT_PASS and out_zip.is_file()
    man = json.loads((stage / "EVIDENCE_MANIFEST.json").read_text(encoding="utf-8"))
    assert man["linux_evidence"] == "PENDING_SO"
    assert man["full_repo_ast_guards"]["triggered"] is True


def test_integration_preflight_lint_untracked_dir_no_patch_nb2(tmp_path: Path) -> None:
    """NB-2: preflight-lint without --patch scans files inside newly created untracked folders via --untracked-files=all."""
    repo = tmp_path / "repo"
    base = _init_mini_repo(
        repo,
        {
            "scripts/tests/test_gate_runner.py": b"def test_g3_f_r3_tree_signal_deadline_guard():\n    assert True\ndef test_g3_f_r3_tree_signal_deadline_guard_mutations():\n    assert True\ndef test_g7_b3a2_encoded_exit_code_guard_catches_the_real_s1_writing_and_its_variants():\n    assert True\ndef test_g7_b3a2_encoded_wrapper_guard_covers_keyword_only_cmd_and_string_claims():\n    assert True\n",
        },
    )
    new_dir = repo / "newpkg"
    new_dir.mkdir(parents=True, exist_ok=True)
    (new_dir / "a.py").write_bytes(b"\xef\xbb\xbfx = 1\r\n")

    out_j = tmp_path / "plint_untracked.json"
    with _short_ascii_temp_dir(tmp_path) as short_td:
        rc = ap.main(["preflight-lint", "--repo", str(repo), "--base", base, "--temp-dir", short_td, "--max-rel-len", "40", "--json-out", str(out_j)])
    assert rc == ap.EXIT_CHECK_FAIL
    rep = json.loads(out_j.read_text(encoding="utf-8"))
    hyg = next(c for c in rep["checks"] if c["name"] == "file_hygiene")
    assert hyg["status"] == "FAIL"
    issues = hyg["details"]["issues"]
    assert "newpkg/a.py:utf8_bom" in issues and "newpkg/a.py:crlf_or_cr" in issues


def test_integration_preflight_lint_survives_150_char_temp_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure TEMP/TMP-sensitive preflight-lint tests pass even when caller TEMP/TMP is >= 150 chars."""
    with _short_ascii_temp_dir(tmp_path) as short_root:
        sr = Path(short_root)
        pad_needed = max(10, 150 - len(str(sr)) - 1)
        seg1 = min(60, pad_needed)
        rem = max(1, pad_needed - seg1 - 1)
        long_tmp = sr / ("a" * seg1) / ("b" * rem)
        long_tmp.mkdir(parents=True, exist_ok=True)
        assert len(str(long_tmp)) >= 150
        for k in ("TEMP", "TMP", "TMPDIR"):
            monkeypatch.setenv(k, str(long_tmp))
        monkeypatch.setattr(tempfile, "tempdir", None)
        assert len(tempfile.gettempdir()) >= 150

        c1 = sr / "c1"
        c2 = sr / "c2"
        c1.mkdir()
        c2.mkdir()
        test_integration_preflight_lint_static_ast_guard_violation(c1)
        test_integration_preflight_lint_untracked_dir_no_patch_nb2(c2)


def test_nb13_dso_pack_real_affected_receipt_no_mocks(tmp_path: Path) -> None:
    """NB13: real-git dso-pack affected-receipt binding without monkeypatch."""
    import zipfile as _zf
    repo = tmp_path / "repo"
    base = _init_mini_repo(repo, {
        "docs/HANDOVER.md": b"base\n",
        "scripts/diff_ast_mutate.py": (
            b"import json, pathlib, sys\n"
            b"out = sys.argv[sys.argv.index('--json-out') + 1]\n"
            b"pathlib.Path(out).write_text(json.dumps({'summary': {'total': 0}, 'mutants': []}), encoding='utf-8')\n"
        ),
    })
    (repo / "docs/HANDOVER.md").write_bytes(b"changed\n")
    patch_p = tmp_path / "a.patch"
    patch_p.write_bytes(subprocess.check_output(["git", "-C", str(repo), "diff", "--binary"]))
    (repo / "docs/HANDOVER.md").write_bytes(b"base\n")

    stage = tmp_path / "stage"
    stage.mkdir()
    out_zip = tmp_path / "pack.zip"
    j_miss = tmp_path / "miss.json"
    rc_miss = ap.main([
        "dso-pack", "--repo", str(repo), "--base", base, "--task-id", "T-NB13",
        "--stage-dir", str(stage), "--patch", str(patch_p),
        "--out-zip", str(out_zip), "--json-out", str(j_miss),
    ])
    assert rc_miss == ap.EXIT_CHECK_FAIL and not out_zip.exists()
    assert json.loads(j_miss.read_text(encoding="utf-8"))["overall_status"] == "AFFECTED_RECEIPT_MISSING"

    wt = tmp_path / "wt"
    (wt / "docs").mkdir(parents=True)
    (wt / "docs/HANDOVER.md").write_bytes(b"changed\n")
    tree_oid = ap.affected_tests.compute_author_tree_oid(repo, base, ["docs/HANDOVER.md"], worktree_root=wt)
    rec = ap.affected_tests.build_affected_receipt(
        base_oid=base, author_tree_oid=tree_oid, author_paths=["docs/HANDOVER.md"],
        result={
            "status": "PASS", "scope": "NO_EFFECT",
            "started_at_utc": "2026-12-31T00:00:00Z", "ended_at_utc": "2026-12-31T00:00:01Z",
            "last_failed_load_status": "NOT_CONFIGURED", "extra_last_failed": [],
            "stages": [
                {"name": "ast_guards", "order": 1, "status": "PASS", "rc": 0, "files_or_nodeids": list(ap.affected_tests.ALL_AST_GUARD_NODEIDS), "started_at_utc": "2026-12-31T00:00:00Z", "ended_at_utc": "2026-12-31T00:00:00Z"},
                {"name": "changed_and_last_failed", "order": 2, "status": "PASS", "rc": 0, "files_or_nodeids": [], "started_at_utc": "2026-12-31T00:00:00Z", "ended_at_utc": "2026-12-31T00:00:00Z"},
                {"name": "remaining_affected", "order": 3, "status": "PASS", "rc": 0, "files_or_nodeids": [], "started_at_utc": "2026-12-31T00:00:00Z", "ended_at_utc": "2026-12-31T00:00:01Z"},
            ],
        },
    )
    rp = ap.affected_tests.write_affected_receipt(tmp_path / "affected-receipt.json", rec)
    mg_p = tmp_path / "mutate_gate_receipt.json"
    mg_p.write_text(json.dumps({"schema_version": ap.MUTATE_GATE_SCHEMA_VERSION, "base_oid": base, "author_tree_oid": tree_oid, "status": "NOT_REQUIRED"}), encoding="utf-8", newline="\n")
    j_ok = tmp_path / "ok.json"
    rc_ok = ap.main([
        "dso-pack", "--repo", str(repo), "--base", base, "--task-id", "T-NB13",
        "--stage-dir", str(stage), "--patch", str(patch_p), "--affected-receipt", str(rp),
        "--mutate-gate-receipt", str(mg_p),
        "--out-zip", str(out_zip), "--json-out", str(j_ok),
    ])
    assert rc_ok == ap.EXIT_PASS and out_zip.is_file()
    with _zf.ZipFile(out_zip) as zf:
        assert "evidence/affected-receipt.json" in zf.namelist()
        man = json.loads(zf.read("EVIDENCE_MANIFEST.json").decode("utf-8"))
        assert man["affected_receipt"]["author_tree_oid"] == tree_oid


def test_m1_mutate_gate_receipt_and_c4_d1_reuse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """M1(b)/C3/C4 Option 1/D1: strict verify_mutate_gate_receipt negatives + all 8 C4 & D1 reuse checks."""
    base, tree = "1" * 40, "2" * 40
    cc = "a" * 64
    ok_env = {"status": "VERIFIED", "rc": 0, "full_run": True, "survived": 0, "caught_timeout": 0, "content_canonical_sha256": cc}
    good = {
        "schema_version": ap.MUTATE_GATE_SCHEMA_VERSION,
        "status": "PASS",
        "base_oid": base,
        "author_tree_oid": tree,
        "host_dso_result": dict(ok_env),
        "docker_dso_result": dict(ok_env),
        "host_ended_at_utc": "2026-12-31T00:00:05Z",
        "docker_ended_at_utc": "2026-12-31T00:00:10Z",
        "docker_image_digest": "img@sha256:" + "b" * 64,
        "tool_shas": {"t": "c" * 64},
        "test_map_sha256": None,
        "pre_pack_files_sha256": {},
    }
    gp = tmp_path / "mg_ok.json"
    gp.write_text(json.dumps(good), encoding="utf-8", newline="\n")
    assert ap.verify_mutate_gate_receipt(gp, repo_p=tmp_path, base_oid=base, author_tree_oid=tree, patch_path=None, changed_paths=["scripts/a.py"], affected_started_at_utc="2026-12-31T00:00:10Z")["status"] == "PASS"

    # Negative matrix
    neg_cases = [
        ("false_not_req", {**good, "status": "NOT_REQUIRED"}, "MUTATE_GATE_FALSE_NOT_REQUIRED"),
        ("not_pass", {**good, "status": "FAIL"}, "MUTATE_GATE_NOT_PASS"),
        ("binding", {**good, "author_tree_oid": "9" * 40}, "MUTATE_GATE_BINDING_MISMATCH"),
        ("host_to", {**good, "host_dso_result": {**ok_env, "caught_timeout": 1}}, "MUTATE_GATE_RESULT_INVALID"),
        ("docker_surv", {**good, "docker_dso_result": {**ok_env, "survived": 1}}, "MUTATE_GATE_RESULT_INVALID"),
        ("bool_to", {**good, "host_dso_result": {**ok_env, "caught_timeout": False}}, "MUTATE_GATE_RESULT_INVALID"),
        ("partial", {**good, "host_dso_result": {**ok_env, "full_run": False}}, "MUTATE_GATE_RESULT_INVALID"),
        ("canon", {**good, "docker_dso_result": {**ok_env, "content_canonical_sha256": "d" * 64}}, "MUTATE_GATE_CANONICAL_MISMATCH"),
        ("bad_ts", {**good, "host_ended_at_utc": "not-a-ts"}, "MUTATE_GATE_TIMESTAMP_INVALID"),
    ]
    for lbl, payload, want in neg_cases:
        np = tmp_path / f"mg_{lbl}.json"
        np.write_text(json.dumps(payload), encoding="utf-8", newline="\n")
        with pytest.raises(ap.PipelineError) as ei:
            ap.verify_mutate_gate_receipt(np, repo_p=tmp_path, base_oid=base, author_tree_oid=tree, patch_path=None, changed_paths=["scripts/a.py"])
        assert ei.value.reason_code == want, (lbl, ei.value.reason_code)
    with pytest.raises(ap.PipelineError) as ei_after:
        ap.verify_mutate_gate_receipt(gp, repo_p=tmp_path, base_oid=base, author_tree_oid=tree, patch_path=None, changed_paths=["scripts/a.py"], affected_started_at_utc="2026-12-31T00:00:09Z")
    assert ei_after.value.reason_code == "MUTATE_GATE_AFTER_AFFECTED_TESTS"

    # C4 Option 1 + D1 reuse verification
    st = tmp_path / "st_reuse"
    st.mkdir()
    tid = "B117-T-R1-261231"
    pre_hashes = {}
    for rel, raw in (("plan.json", b"{}\n"), ("definition.json", b"{}\n"), (f"{tid}-prompt.txt", b"p\n")):
        (st / rel).write_bytes(raw)
        pre_hashes[rel] = ap._sha256_bytes(raw)
    tm_p = tmp_path / "tm.json"
    tm_p.write_bytes(b"{}\n")
    monkeypatch.setattr(ap, "_compute_tool_shas", lambda _r: {"t": "c" * 64})
    good_reuse = {**good, "test_map_sha256": ap._sha256_bytes(b"{}\n"), "pre_pack_files_sha256": pre_hashes}
    ok, misses = ap.can_reuse_pre_dso_verify(good_reuse, repo_p=tmp_path, base_oid=base, author_tree_oid=tree, stage_dir=st, docker_image_digest=good["docker_image_digest"], test_map_path=tm_p, task_id=tid)
    assert ok is True and misses == []
    # Tamper prompt file -> D1 catches it
    (st / f"{tid}-prompt.txt").write_bytes(b"p2\n")
    ok_d1, misses_d1 = ap.can_reuse_pre_dso_verify(good_reuse, repo_p=tmp_path, base_oid=base, author_tree_oid=tree, stage_dir=st, docker_image_digest=good["docker_image_digest"], test_map_path=tm_p, task_id=tid)
    assert ok_d1 is False and f"d1:{tid}-prompt.txt" in misses_d1
    (st / f"{tid}-prompt.txt").write_bytes(b"p\n")
    # Missing required D1 entry
    ok_req, misses_req = ap.can_reuse_pre_dso_verify({**good_reuse, "pre_pack_files_sha256": {"plan.json": pre_hashes["plan.json"]}}, repo_p=tmp_path, base_oid=base, author_tree_oid=tree, stage_dir=st, docker_image_digest=good["docker_image_digest"], test_map_path=tm_p, task_id=tid)
    assert ok_req is False and "d1_required_missing" in misses_req
    # Any C4 field mismatch rejects reuse
    ok_img, misses_img = ap.can_reuse_pre_dso_verify(good_reuse, repo_p=tmp_path, base_oid=base, author_tree_oid=tree, stage_dir=st, docker_image_digest="img@sha256:" + "0" * 64, test_map_path=tm_p, task_id=tid)
    assert ok_img is False and "docker_image_digest" in misses_img
    ok_tm, misses_tm = ap.can_reuse_pre_dso_verify({**good_reuse, "test_map_sha256": "0" * 64}, repo_p=tmp_path, base_oid=base, author_tree_oid=tree, stage_dir=st, docker_image_digest=good["docker_image_digest"], test_map_path=tm_p, task_id=tid)
    assert ok_tm is False and "test_map_sha256" in misses_tm


def test_m1_pre_dso_verify_pack_and_dso_pack_reuse_matrix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """M1(b)/C3/C4 Option 1/D1: exhaustive fast mocked coverage of helpers, _pre_dso_verify_exec, and _dso_pack_exec reuse."""
    assert ap.MUTATE_GATE_SCHEMA_VERSION == 1
    assert ap.MUTATE_GATE_TOOLS == ("scripts/dso_verify.py", "scripts/diff_ast_mutate.py", "scripts/aud_pipeline.py")
    pargs = ap.build_parser().parse_args(["pre-dso-verify", "--repo", ".", "--patch", "p", "--task-id", "T", "--out-receipt", "o"])
    assert pargs.subcommand == "pre-dso-verify" and pargs.task_id == "T" and pargs.max_mutants == 400 and pargs.zip_entry_time == "fixed"
    for miss_flag in ("--task-id", "--patch", "--out-receipt"):
        base_cli = ["pre-dso-verify", "--repo", ".", "--task-id", "T", "--patch", "p", "--out-receipt", "o"]
        idx_m = base_cli.index(miss_flag)
        del base_cli[idx_m:idx_m + 2]
        with pytest.raises(SystemExit):
            ap.build_parser().parse_args(base_cli)

    # _compute_tool_shas + extract_mutatable_py_from_patch
    r_tools = tmp_path / "r_tools"
    for rel in ap.MUTATE_GATE_TOOLS:
        fp = r_tools / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(b"a\r\nb\n")
    shas = ap._compute_tool_shas(r_tools)
    assert set(shas) == set(ap.MUTATE_GATE_TOOLS) and all(len(v) == 64 for v in shas.values())
    mp = tmp_path / "m.patch"
    mp.write_text("diff --git a/scripts/m.py b/scripts/m.py\n--- a/scripts/m.py\n+++ b/scripts/m.py\n--- a/scripts/tests/test_m.py\n+++ b/scripts/tests/test_m.py\n+++ b/docs/a.md\n", encoding="utf-8", newline="\n")
    assert ap.extract_mutatable_py_from_patch(mp, []) == ["scripts/m.py"]
    assert ap.extract_mutatable_py_from_patch(tmp_path / "no.patch", ["scripts/x.py", "scripts/tests/test_x.py", "docs/b.md"]) == ["scripts/x.py"]

    # _d1_pack_file_hashes + _write_stage_manifest_and_zip + build_pre_dso_verify_pack
    st = tmp_path / "d1_st"
    (st / "evidence").mkdir(parents=True)
    for rel in ("plan.json", "definition.json", "EVIDENCE_MANIFEST.json", "SHA256SUMS.txt", f"evidence/{ap.MUTATE_GATE_RECEIPT_FILENAME}", f"evidence/{ap.affected_tests.RECEIPT_FILENAME}"):
        (st / rel).write_bytes(b"{}\n")
    walk_fl: list[bool] = []
    orig_walk = ap.os.walk
    monkeypatch.setattr(ap.os, "walk", lambda top, followlinks=True, **kw: (walk_fl.append(followlinks), orig_walk(top, followlinks=followlinks, **kw))[1])
    hmap = ap._d1_pack_file_hashes(st)
    assert set(hmap) == {"plan.json", "definition.json"} and walk_fl and all(f is False for f in walk_fl)
    monkeypatch.setattr(ap.os, "walk", orig_walk)
    z1 = tmp_path / "pre1.zip"
    tm = tmp_path / "tm.json"
    tm.write_bytes(b'{"schema_version": 1, "map": {}}\n')
    st_fresh = tmp_path / "d1_fresh"
    st_fresh.mkdir()
    (st_fresh / "plan.json").write_bytes(b"{}\n")
    (st_fresh / "definition.json").write_bytes(b"{}\n")
    res_no_pb = ap.build_pre_dso_verify_pack(st_fresh, pb_out_dir=None, plan_path=st_fresh / "plan.json", definition_path=st_fresh / "definition.json", patch_path=mp, task_id="T1", base_oid="1" * 40, out_zip=z1, test_map_path=tm, forbidden_roots=[r_tools])
    assert z1.is_file() and (st_fresh / "evidence" / "mutate_test_map.json").is_file() and "evidence/mutate_test_map.json" in res_no_pb["pre_pack_files_sha256"]
    assert (st_fresh / "EVIDENCE_MANIFEST.json").is_file() and json.loads((st_fresh / "EVIDENCE_MANIFEST.json").read_text(encoding="utf-8"))["kind"] == "PRE_DSO_VERIFY_PACK"
    assert (st_fresh / "SHA256SUMS.txt").is_file() and "EVIDENCE_MANIFEST.json" in (st_fresh / "SHA256SUMS.txt").read_text(encoding="utf-8")
    with pytest.raises(ap.PipelineError) as e_forb:
        ap.build_pre_dso_verify_pack(r_tools / "inside_st", pb_out_dir=None, plan_path=st_fresh / "plan.json", definition_path=st_fresh / "definition.json", patch_path=mp, task_id="T1", base_oid="1" * 40, out_zip=tmp_path / "forb.zip", forbidden_roots=[r_tools])
    assert e_forb.value.exit_code == ap.EXIT_INVALID_ARGS
    col_calls = []
    monkeypatch.setattr(ap, "collect_dso_stage", lambda **kw: col_calls.append(kw))
    res_pb = ap.build_pre_dso_verify_pack(st, pb_out_dir=tmp_path / "pb", plan_path=st / "plan.json", definition_path=st / "definition.json", patch_path=mp, task_id="T1", base_oid="1" * 40, out_zip=tmp_path / "pre2.zip", test_map_path=tm, forbidden_roots=[r_tools])
    assert len(col_calls) == 1 and res_pb["pre_pack_sha256"]

    # verify_mutate_gate_receipt edge negatives & can_reuse task_id=None / missing file
    with pytest.raises(ap.PipelineError) as e_miss:
        ap.verify_mutate_gate_receipt(tmp_path / "absent_mg.json", repo_p=r_tools, base_oid="1" * 40, author_tree_oid="2" * 40, patch_path=None)
    assert e_miss.value.reason_code == "MUTATE_GATE_RECEIPT_MISSING"
    arr_mg = tmp_path / "arr_mg.json"
    arr_mg.write_text("[]", encoding="utf-8", newline="\n")
    with pytest.raises(ap.PipelineError) as e_arr:
        ap.verify_mutate_gate_receipt(arr_mg, repo_p=r_tools, base_oid="1" * 40, author_tree_oid="2" * 40, patch_path=None)
    assert e_arr.value.reason_code == "MUTATE_GATE_BINDING_MISMATCH"
    ok_nr = tmp_path / "ok_nr.json"
    ok_nr.write_text(json.dumps({"schema_version": ap.MUTATE_GATE_SCHEMA_VERSION, "status": "NOT_REQUIRED", "base_oid": "1" * 40, "author_tree_oid": "2" * 40}), encoding="utf-8", newline="\n")
    assert ap.verify_mutate_gate_receipt(ok_nr, repo_p=r_tools, base_oid="1" * 40, author_tree_oid="2" * 40, patch_path=None)["status"] == "NOT_REQUIRED"
    ok_env = {"status": "VERIFIED", "rc": 0, "full_run": True, "survived": 0, "caught_timeout": 0, "content_canonical_sha256": "a" * 64}
    for lbl, ov, want in (
        ("hcc_int", {"host_dso_result": {**ok_env, "content_canonical_sha256": 123}}, "MUTATE_GATE_CANONICAL_MISMATCH"),
        ("hcc_short", {"host_dso_result": {**ok_env, "content_canonical_sha256": "xyz"}, "docker_dso_result": {**ok_env, "content_canonical_sha256": "xyz"}}, "MUTATE_GATE_CANONICAL_MISMATCH"),
        ("dend_bad", {"docker_ended_at_utc": "bad"}, "MUTATE_GATE_TIMESTAMP_INVALID"),
    ):
        fp = tmp_path / f"mg_edge_{lbl}.json"
        doc = {"schema_version": ap.MUTATE_GATE_SCHEMA_VERSION, "status": "PASS", "base_oid": "1" * 40, "author_tree_oid": "2" * 40, "host_dso_result": ok_env, "docker_dso_result": ok_env, "host_ended_at_utc": "2026-12-31T00:00:00Z", "docker_ended_at_utc": "2026-12-31T00:00:01Z", **ov}
        fp.write_text(json.dumps(doc), encoding="utf-8", newline="\n")
        with pytest.raises(ap.PipelineError) as ei:
            ap.verify_mutate_gate_receipt(fp, repo_p=r_tools, base_oid="1" * 40, author_tree_oid="2" * 40, patch_path=None)
        assert ei.value.reason_code == want, lbl
    ok_pass_f = tmp_path / "mg_edge_ok.json"
    ok_pass_doc = {"schema_version": ap.MUTATE_GATE_SCHEMA_VERSION, "status": "PASS", "base_oid": "1" * 40, "author_tree_oid": "2" * 40, "host_dso_result": ok_env, "docker_dso_result": ok_env, "host_ended_at_utc": "2026-12-31T00:00:00Z", "docker_ended_at_utc": "2026-12-31T00:00:01Z", "tool_shas": shas, "test_map_sha256": None, "docker_image_digest": "img@sha256:" + "1" * 64, "pre_pack_files_sha256": {"plan.json": hmap["plan.json"], "definition.json": hmap["definition.json"]}}
    ok_pass_f.write_text(json.dumps(ok_pass_doc), encoding="utf-8", newline="\n")
    with pytest.raises(ap.PipelineError) as e_af:
        ap.verify_mutate_gate_receipt(ok_pass_f, repo_p=r_tools, base_oid="1" * 40, author_tree_oid="2" * 40, patch_path=None, affected_started_at_utc="bad")
    assert e_af.value.reason_code == "MUTATE_GATE_AFTER_AFFECTED_TESTS"
    ok_nt, ms_nt = ap.can_reuse_pre_dso_verify(ok_pass_doc, repo_p=r_tools, base_oid="1" * 40, author_tree_oid="2" * 40, stage_dir=st, docker_image_digest="img@sha256:" + "1" * 64, test_map_path=None, task_id=None)
    assert ok_nt is True and ms_nt == []
    ok_tid_miss, ms_tid_miss = ap.can_reuse_pre_dso_verify(ok_pass_doc, repo_p=r_tools, base_oid="1" * 40, author_tree_oid="2" * 40, stage_dir=st, docker_image_digest="img@sha256:" + "1" * 64, test_map_path=None, task_id="T1")
    assert ok_tid_miss is False and ms_tid_miss == ["d1_required_missing"]
    (st / "plan.json").unlink()
    ok_mf, ms_mf = ap.can_reuse_pre_dso_verify(ok_pass_doc, repo_p=r_tools, base_oid="1" * 40, author_tree_oid="2" * 40, stage_dir=st, docker_image_digest="img@sha256:" + "1" * 64, test_map_path=None, task_id=None)
    assert ok_mf is False and "d1:plan.json" in ms_mf

    # _pre_dso_verify_exec full mocked matrix
    import itertools
    monkeypatch.setattr(ap.time, "monotonic", itertools.count(10.0, 0.12341).__next__)
    git_pdv: list[list[str]] = []
    clone_pdv: list[Path] = []
    val_ext_pdv: list[tuple[Path, list[Path], str]] = []
    monkeypatch.setattr(ap, "_run_git_bounded", lambda r, a, *x, **k: (git_pdv.append(list(a)), b"1" * 40 + b"\n")[1])
    monkeypatch.setattr(ap, "_clone_isolated", lambda rp, wc, *a, **k: clone_pdv.append(Path(wc)))
    monkeypatch.setattr(ap.affected_tests, "compute_author_tree_oid", lambda *a, **k: "2" * 40)
    monkeypatch.setattr(ap, "validate_external_dir", lambda p, forb, lbl: (val_ext_pdv.append((Path(p), list(forb), lbl)), Path(p))[1])
    pack_pdv: list[tuple[Path, dict]] = []
    monkeypatch.setattr(ap, "build_pre_dso_verify_pack", lambda sd, **k: (pack_pdv.append((Path(sd), dict(k))), {"pre_pack_sha256": "b" * 64, "pre_pack_files_sha256": {"plan.json": "c" * 64}})[1])
    monkeypatch.setattr(ap, "validate_docker_image_ref", lambda ref: {"ref": ref})
    doc_patch = tmp_path / "doc.patch"
    doc_patch.write_text("diff --git a/docs/a.md b/docs/a.md\n+++ b/docs/a.md\n", encoding="utf-8", newline="\n")
    empty_p = tmp_path / "e.patch"
    empty_p.write_text("   \n", encoding="utf-8", newline="\n")
    out_r = tmp_path / "pdv_out" / "mg.json"
    out_r.parent.mkdir()
    def _pdv_ns(**ov):
        base_d = dict(repo=str(r_tools), base="HEAD", patch=str(mp), task_id="T-PDV", out_receipt=str(out_r), temp_dir=str(tmp_path), last_failed_path=None, plan=str(tmp_path / "p.json"), definition=str(tmp_path / "d.json"), docker_image="img@sha256:" + "1" * 64, test_map=None, pre_pack_zip=None, stage_dir=None, collect_from_pb_out=None, zip_entry_time="fixed", dso_verify_timeout=60.0, qualnames=[], max_mutants=400, mutate_test_cmd=None, accept=None, mutate_total_timeout=600.0, mutate_workers="2", mutant_memory_limit_mb=1024, host_dso_json_out=None, docker_dso_json_out=None)
        base_d.update(ov)
        return argparse.Namespace(**base_d)
    # NOT_REQUIRED
    rep_nr = ap._pre_dso_verify_exec(_pdv_ns(patch=str(doc_patch)))
    assert rep_nr["overall_status"] == "PASS" and 0.0 <= rep_nr["elapsed_sec"] < 10.0 and 0.0 <= rep_nr["checks"][0]["elapsed_sec"] < 10.0
    assert round(rep_nr["checks"][0]["elapsed_sec"], 3) == rep_nr["checks"][0]["elapsed_sec"] and len(str(rep_nr["checks"][0]["elapsed_sec"]).split(".")[1]) <= 3
    assert val_ext_pdv[-1] == (out_r.parent.resolve(), [r_tools.resolve()], "--out-receipt parent")
    assert len(clone_pdv) == 1 and ["checkout", "-q", "1" * 40] in git_pdv and ["apply", str(doc_patch.resolve())] in git_pdv
    assert json.loads(out_r.read_text(encoding="utf-8"))["status"] == "NOT_REQUIRED"
    # Missing plan/definition/docker_image
    for k_miss in ("plan", "definition", "docker_image"):
        with pytest.raises(ap.PipelineError) as e_m:
            ap._pre_dso_verify_exec(_pdv_ns(**{k_miss: None}))
        assert e_m.value.reason_code == "PRE_DSO_ARGS_MISSING"
    # last_failed_path fail & pass (empty patch skips git apply; merge_stderr=True)
    monkeypatch.setattr(ap.affected_tests, "load_last_failed_tests", lambda *_a, **_k: (["scripts/tests/test_a.py"], "LOADED"))
    lf_ms: list[bool] = []
    monkeypatch.setattr(ap.bounded_process, "run_bounded", lambda *a, merge_stderr=False, **k: (lf_ms.append(merge_stderr), ap.bounded_process.BoundedResult(1, False, None, b"", b"", "OK"))[1])
    git_pdv.clear()
    with pytest.raises(ap.PipelineError) as e_lf:
        ap._pre_dso_verify_exec(_pdv_ns(patch=str(empty_p), last_failed_path=str(tm)))
    assert e_lf.value.reason_code == "LAST_FAILED_PRERUN_FAILED" and lf_ms == [True] and not any(c[0] == "apply" for c in git_pdv)
    monkeypatch.setattr(ap.bounded_process, "run_bounded", lambda *a, merge_stderr=False, **k: (lf_ms.append(merge_stderr), ap.bounded_process.BoundedResult(0, False, None, b"", b"", "OK"))[1])
    assert ap._pre_dso_verify_exec(_pdv_ns(patch=str(empty_p), last_failed_path=str(tm)))["overall_status"] == "PASS" and lf_ms == [True, True]
    # Full mutatable PASS + optional args (set AND None defaults) + parity fail + strict fail
    host_kw_seen: list[dict] = []
    docker_kw_seen: list[dict] = []
    monkeypatch.setattr(ap, "_run_host_dso_verify", lambda **k: (host_kw_seen.append(dict(k)), {**ok_env, "json_path": str(k["out_json_path"])})[1])
    monkeypatch.setattr(ap, "_run_docker_dso_verify", lambda **k: (docker_kw_seen.append(dict(k)), {**ok_env, "json_path": str(k["out_json_path"])})[1])
    monkeypatch.setattr(ap, "_check_dual_dso_parity", lambda h, d: True)
    hj, dj = tmp_path / "h_out.json", tmp_path / "d_out.json"
    rep_full = ap._pre_dso_verify_exec(_pdv_ns(test_map=str(tm), pre_pack_zip=str(z1), stage_dir=str(st), accept=str(tm), qualnames=["f"], host_dso_json_out=str(hj), docker_dso_json_out=str(dj)))
    assert rep_full["overall_status"] == "PASS" and 0.0 <= rep_full["elapsed_sec"] < 10.0 and 0.0 <= rep_full["checks"][0]["elapsed_sec"] < 10.0 and len(str(rep_full["checks"][0]["elapsed_sec"]).split(".")[1]) <= 3
    assert pack_pdv[-1][0] == st.resolve() and pack_pdv[-1][1]["out_zip"] == z1.resolve()
    assert host_kw_seen[-1]["qualnames"] == ["f"] and host_kw_seen[-1]["accept_path"] == tm.resolve() and host_kw_seen[-1]["work_parent"] == tmp_path.resolve() and host_kw_seen[-1]["out_json_path"] == hj.resolve()
    assert docker_kw_seen[-1]["out_json_path"] == dj.resolve()
    assert json.loads(out_r.read_text(encoding="utf-8"))["test_map_sha256"] is not None
    # None/empty defaults for pre_pack_zip, stage_dir, qualnames, accept, temp_dir, host/docker_dso_json_out
    rep_def = ap._pre_dso_verify_exec(_pdv_ns(qualnames=None, accept=None, temp_dir=None, pre_pack_zip=None, stage_dir=None, host_dso_json_out=None, docker_dso_json_out=None))
    assert rep_def["overall_status"] == "PASS" and pack_pdv[-1][0].name == "pre_stage" and pack_pdv[-1][1]["out_zip"].name == "pre_dso_verify_pack.zip"
    assert host_kw_seen[-1]["qualnames"] == () and host_kw_seen[-1]["accept_path"] is None and host_kw_seen[-1]["work_parent"] is None and host_kw_seen[-1]["out_json_path"].name == "h.json"
    assert docker_kw_seen[-1]["out_json_path"].name == "d.json"
    monkeypatch.setattr(ap, "_check_dual_dso_parity", lambda h, d: False)
    with pytest.raises(ap.PipelineError) as e_par:
        ap._pre_dso_verify_exec(_pdv_ns())
    assert e_par.value.reason_code == "PRE_DSO_VERIFY_FAILED"
    monkeypatch.setattr(ap, "_check_dual_dso_parity", lambda h, d: True)
    monkeypatch.setattr(ap, "_run_host_dso_verify", lambda **k: {**ok_env, "caught_timeout": 1})
    with pytest.raises(ap.PipelineError) as e_hs:
        ap._pre_dso_verify_exec(_pdv_ns())
    assert e_hs.value.reason_code == "MUTATE_GATE_RESULT_INVALID"
    monkeypatch.setattr(ap, "_run_host_dso_verify", lambda **k: dict(ok_env))
    monkeypatch.setattr(ap, "_run_docker_dso_verify", lambda **k: {**ok_env, "caught_timeout": 1})
    with pytest.raises(ap.PipelineError) as e_ds:
        ap._pre_dso_verify_exec(_pdv_ns())
    assert e_ds.value.reason_code == "MUTATE_GATE_RESULT_INVALID"

    # _dso_pack_exec mutate-gate auto-discovery, conflict, missing, single-trigger guards, and dual reuse copy/fallback
    def _fake_ml_ok(cmd, *a, **k):
        if "--json-out" in cmd:
            Path(cmd[cmd.index("--json-out") + 1]).write_text(json.dumps({"summary": {"total": 0}, "mutants": []}), encoding="utf-8", newline="\n")
        return ap.bounded_process.BoundedResult(0, False, None, b"", b"", "OK")
    monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_ml_ok)
    dp_st = tmp_path / "dp_reuse_st"
    (dp_st / "evidence").mkdir(parents=True)
    src_h, src_d = tmp_path / "src_h.json", tmp_path / "src_d.json"
    src_h.write_text('{"h": 1}\n', encoding="utf-8", newline="\n")
    src_d.write_text('{"d": 1}\n', encoding="utf-8", newline="\n")
    mg_reuse_doc = {"schema_version": ap.MUTATE_GATE_SCHEMA_VERSION, "status": "PASS", "base_oid": "1" * 40, "author_tree_oid": "2" * 40, "host_ended_at_utc": "2026-12-31T00:00:00Z", "docker_ended_at_utc": "2026-12-31T00:00:01Z", "host_dso_result": {**ok_env, "elapsed_sec": 0.1, "json_path": str(src_h)}, "docker_dso_result": {**ok_env, "elapsed_sec": 0.2, "json_path": str(src_d)}}
    (dp_st / "evidence" / ap.MUTATE_GATE_RECEIPT_FILENAME).write_text(json.dumps(mg_reuse_doc), encoding="utf-8", newline="\n")
    monkeypatch.setattr(ap, "validate_temp_dir_max_path", lambda p, m: {"ok": True})
    monkeypatch.setattr(ap, "ensure_safe_temp_dir", lambda td, forb, max_rel_len=146, label="--temp-dir": (tmp_path, {}))
    monkeypatch.setattr(ap, "build_reproducible_pack", lambda *a, **k: {"sha256": "0" * 64, "bytes": 1})
    monkeypatch.setattr(ap, "check_spec_review_gate", lambda *a, **k: {"status": "PASS"})
    monkeypatch.setattr(ap, "check_test_map_baseline_budget", lambda **k: {"status": "PASS", "reason_code": "OK", "exit_code": 0, "elapsed_sec": 0.1, "details": {}})
    monkeypatch.setattr(ap, "run_full_repo_ast_guards", lambda *a, **k: {"status": "PASS", "reason_code": "OK", "exit_code": 0, "elapsed_sec": 0.1, "timeout_per_group_sec": 60.0, "groups": [], "output_tail": []})
    reuse_calls: list[int] = []
    monkeypatch.setattr(ap, "can_reuse_pre_dso_verify", lambda *a, **k: (reuse_calls.append(1), (True, []))[1])
    monkeypatch.setattr(ap, "_check_dual_dso_parity", lambda h, d: True)
    monkeypatch.setattr(ap, "_run_host_dso_verify", lambda **k: (_ for _ in ()).throw(AssertionError("should reuse")))
    monkeypatch.setattr(ap, "_run_docker_dso_verify", lambda **k: (_ for _ in ()).throw(AssertionError("should reuse")))
    monkeypatch.setattr(ap.affected_tests, "verify_affected_receipt", lambda *a, **k: {"status": "PASS", "scope": "AFFECTED", "base_oid": "1" * 40, "author_tree_oid": "2" * 40, "tests_total": 1, "started_at_utc": "2026-12-31T00:00:05Z"})
    ext_spy: list[Path | None] = []
    orig_ext_mut = ap.extract_mutatable_py_from_patch
    monkeypatch.setattr(ap, "extract_mutatable_py_from_patch", lambda pp, cp=(): (ext_spy.append(pp), orig_ext_mut(pp, cp))[1])
    ar_dp = tmp_path / "ar_dp.json"
    ar_dp.write_text("{}", encoding="utf-8", newline="\n")
    dst_h, dst_d = tmp_path / "copy_h" / "nest" / "h.json", tmp_path / "copy_d" / "d.json"
    dst_d.parent.mkdir(parents=True, exist_ok=True)
    dp_ns = argparse.Namespace(repo=str(r_tools), base="HEAD", task_id="T-DP", stage_dir=str(dp_st), out_zip=str(tmp_path / "dp_out.zip"), patch=str(mp), affected_receipt=str(ar_dp), mutate_gate_receipt=None, collect_from_pb_out=None, plan=None, definition=None, prompt=None, e24_discover=None, spec_review_ref="M-1", spec_file_sha256="A" * 64, closed_loop_exempt=None, changed_files=[], base_matrix_json=None, allow_not_run_platform=0, test_files=None, fast_tests=None, cand_matrix_json=None, evidence_files=[], qualnames=[], max_mutants=400, test_map=None, baseline_max_sec=120.0, baseline_probe_timeout=300.0, mutate_test_cmd=None, accept=None, zip_entry_time="fixed", temp_dir=str(tmp_path), run_dual_dso_verify=1, parallel_dual=0, docker_image="img@sha256:" + "1" * 64, dso_verify_timeout=60.0, host_dso_json_out=str(dst_h), docker_dso_json_out=str(dst_d), mutate_total_timeout=600.0, mutate_workers="2", mutant_memory_limit_mb=1024)
    vmg_spy: list[dict] = []
    orig_vmg = ap.verify_mutate_gate_receipt
    monkeypatch.setattr(ap, "verify_mutate_gate_receipt", lambda *a, **k: (vmg_spy.append(dict(k)), orig_vmg(*a, **k))[1])
    rep_dp_r = ap._dso_pack_exec(dp_ns)
    assert rep_dp_r["exit_code"] == 0 and dst_h.read_text(encoding="utf-8") == '{"h": 1}\n' and dst_d.read_text(encoding="utf-8") == '{"d": 1}\n'
    assert ext_spy[-1] == mp.resolve() and vmg_spy[-1]["patch_path"] == mp.resolve() and vmg_spy[-1]["affected_started_at_utc"] == "2026-12-31T00:00:05Z"
    mg_chk_p = next(c for c in rep_dp_r["checks"] if c["name"] == "mutate_gate_receipt_guard")
    assert mg_chk_p["status"] == "PASS" and 0.0 <= mg_chk_p["elapsed_sec"] < 10.0 and len(str(mg_chk_p["elapsed_sec"]).split(".")[1]) <= 3
    # Reuse copy edge cases: dst_j=None, missing json_path, nonexistent src_p, same src==dst
    assert ap._dso_pack_exec(argparse.Namespace(**{**vars(dp_ns), "host_dso_json_out": None, "docker_dso_json_out": None}))["exit_code"] == 0
    assert ap._dso_pack_exec(argparse.Namespace(**{**vars(dp_ns), "host_dso_json_out": str(src_h), "docker_dso_json_out": str(src_d)}))["exit_code"] == 0
    mg_no_jp = json.loads(json.dumps(mg_reuse_doc))
    del mg_no_jp["host_dso_result"]["json_path"]
    mg_no_jp["docker_dso_result"]["json_path"] = str(tmp_path / "missing_src_d.json")
    mg_no_jp_f = tmp_path / "mg_no_jp.json"
    mg_no_jp_f.write_text(json.dumps(mg_no_jp), encoding="utf-8", newline="\n")
    st_no_ev = tmp_path / "st_no_ev"
    st_no_ev.mkdir()
    dst_no_h, dst_no_d = tmp_path / "no_h.json", tmp_path / "no_d.json"
    assert ap._dso_pack_exec(argparse.Namespace(**{**vars(dp_ns), "stage_dir": str(st_no_ev), "mutate_gate_receipt": str(mg_no_jp_f), "host_dso_json_out": str(dst_no_h), "docker_dso_json_out": str(dst_no_d)}))["exit_code"] == 0
    assert (st_no_ev / "evidence" / ap.MUTATE_GATE_RECEIPT_FILENAME).read_bytes() == mg_no_jp_f.read_bytes()
    assert not dst_no_h.exists() and not dst_no_d.exists()
    # Conflict when --mutate-gate-receipt bytes differ from stage_dir copy
    diff_mg = tmp_path / "diff_mg.json"
    diff_mg.write_bytes((dp_st / "evidence" / ap.MUTATE_GATE_RECEIPT_FILENAME).read_bytes() + b"\n")
    dp_ns_c = argparse.Namespace(**{**vars(dp_ns), "mutate_gate_receipt": str(diff_mg)})
    with pytest.raises(ap.PipelineError) as e_cf:
        ap._dso_pack_exec(dp_ns_c)
    assert e_cf.value.reason_code == "MUTATE_GATE_RECEIPT_CONFLICT"
    # Fallback parallel_dual=1 uses ThreadPoolExecutor; parallel_dual=0 does not
    tpe_hits: list[int] = []
    orig_tpe = ap.concurrent.futures.ThreadPoolExecutor
    monkeypatch.setattr(ap.concurrent.futures, "ThreadPoolExecutor", lambda *a, **k: (tpe_hits.append(1), orig_tpe(*a, **k))[1])
    monkeypatch.setattr(ap, "can_reuse_pre_dso_verify", lambda *a, **k: (False, ["status"]))
    ran_pd = []
    monkeypatch.setattr(ap, "_run_host_dso_verify", lambda **k: (ran_pd.append("h") or {**ok_env, "elapsed_sec": 0.1}))
    monkeypatch.setattr(ap, "_run_docker_dso_verify", lambda **k: (ran_pd.append("d") or {**ok_env, "elapsed_sec": 0.1}))
    assert ap._dso_pack_exec(argparse.Namespace(**{**vars(dp_ns), "parallel_dual": 1}))["exit_code"] == 0 and set(ran_pd) == {"h", "d"} and tpe_hits == [1]
    tpe_hits.clear()
    ran_pd.clear()
    assert ap._dso_pack_exec(argparse.Namespace(**{**vars(dp_ns), "parallel_dual": 0}))["exit_code"] == 0 and set(ran_pd) == {"h", "d"} and tpe_hits == []
    # mg_doc=NOT_REQUIRED skips can_reuse_pre_dso_verify; mg_doc=None skips can_reuse_pre_dso_verify
    reuse_calls.clear()
    mg_nr_only = tmp_path / "mg_nr_only.json"
    mg_nr_only.write_text(json.dumps({"schema_version": ap.MUTATE_GATE_SCHEMA_VERSION, "status": "NOT_REQUIRED", "base_oid": "1" * 40, "author_tree_oid": "2" * 40}), encoding="utf-8", newline="\n")
    st_nr = tmp_path / "st_nr_only"
    st_nr.mkdir()
    monkeypatch.setattr(ap, "can_reuse_pre_dso_verify", lambda *a, **k: (reuse_calls.append(1), (True, []))[1])
    rep_nr_d = ap._dso_pack_exec(argparse.Namespace(**{**vars(dp_ns), "stage_dir": str(st_nr), "patch": str(doc_patch), "mutate_gate_receipt": str(mg_nr_only), "parallel_dual": 0}))
    assert rep_nr_d["exit_code"] == 0 and reuse_calls == []
    st_none = tmp_path / "st_none_mg"
    st_none.mkdir()
    rep_none_d = ap._dso_pack_exec(argparse.Namespace(**{**vars(dp_ns), "stage_dir": str(st_none), "patch": None, "changed_files": ["docs/a.md"], "mutate_gate_receipt": None, "parallel_dual": 0}))
    assert rep_none_d["exit_code"] == 0 and reuse_calls == []
    assert next(c for c in rep_none_d["checks"] if c["name"] == "dual_dso_verify")["details"]["reused_from_pre_dso_verify"] is False
    # Missing receipt fails cleanly for each single trigger: (1) ns.patch only, (2) mutatable_py only, (3) raw_mg_arg only (nonexistent)
    (dp_st / "evidence" / ap.MUTATE_GATE_RECEIPT_FILENAME).unlink()
    rep_miss = ap._dso_pack_exec(dp_ns)
    assert rep_miss["overall_status"] == "MUTATE_GATE_RECEIPT_MISSING" and 0.0 <= rep_miss["elapsed_sec"] < 10.0
    mg_fail_chk = next(c for c in rep_miss["checks"] if c["name"] == "mutate_gate_receipt_guard")
    assert mg_fail_chk["status"] == "FAIL" and mg_fail_chk["reason_code"] == "MUTATE_GATE_RECEIPT_MISSING" and mg_fail_chk["elapsed_sec"] == 0.0
    for lbl_t, ov_t in (
        ("patch_only", {"patch": str(doc_patch), "changed_files": [], "mutate_gate_receipt": None}),
        ("mut_py_only", {"patch": None, "changed_files": ["scripts/m.py"], "mutate_gate_receipt": None}),
        ("raw_mg_only", {"patch": None, "changed_files": ["docs/a.md"], "mutate_gate_receipt": str(tmp_path / "nope_mg.json")}),
    ):
        st_t = tmp_path / f"st_trig_{lbl_t}"
        st_t.mkdir()
        r_t = ap._dso_pack_exec(argparse.Namespace(**{**vars(dp_ns), "stage_dir": str(st_t), **ov_t}))
        assert r_t["overall_status"] == "MUTATE_GATE_RECEIPT_MISSING", lbl_t
        mg_c_t = next(c for c in r_t["checks"] if c["name"] == "mutate_gate_receipt_guard")
        assert mg_c_t["elapsed_sec"] == 0.0 and "mutatable_py_count" in mg_c_t["details"], lbl_t
    # Fresh stage_dir with no evidence/ and no affected_receipt still creates evidence/ for mutate_gate_receipt.json
    st_no_ev2 = tmp_path / "st_no_ev2"
    st_no_ev2.mkdir()
    r_no_ev2 = ap._dso_pack_exec(argparse.Namespace(**{**vars(dp_ns), "stage_dir": str(st_no_ev2), "patch": None, "changed_files": [], "affected_receipt": None, "mutate_gate_receipt": str(mg_nr_only), "run_dual_dso_verify": 0}))
    assert r_no_ev2["exit_code"] == 0 and (st_no_ev2 / "evidence" / ap.MUTATE_GATE_RECEIPT_FILENAME).read_bytes() == mg_nr_only.read_bytes()

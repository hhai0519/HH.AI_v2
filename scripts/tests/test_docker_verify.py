#!/usr/bin/env python3
"""Deterministic unit & counterexample tests for TD-177a Option A Docker hardening."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import aud_pipeline as ap  # noqa: E402
import docker_verify as dv  # noqa: E402

ORIG_LIST_HOST_PROCS = dv.list_host_processes


@pytest.fixture(autouse=True)
def _isolate_heavy_verify_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HHAI_HEAVY_VERIFY_LOCK", str(tmp_path / "dv_heavy_verify.lock"))
    monkeypatch.setattr(dv, "list_host_processes", lambda **kw: [(os.getpid(), "python pytest")])


def _make_fake_runner(
    *,
    info_outcomes: list[tuple[int | None, bool, str | None, str]] | None = None,
    create_cmds: list[list[str]] | None = None,
    image_id_out: str = "sha256:" + "a" * 64,
    ps_res: tuple[int | None, bool, str | None, str] = (0, False, None, ""),
    ps_all_res: tuple[int | None, bool, str | None, str] = (0, False, None, ""),
    clock_res: tuple[int | None, bool, str | None, str] | None = None,
    start_res: tuple[int | None, bool, str | None, str] = (0, False, None, "ALL OK\n"),
    inspect_res: tuple[int | None, bool, str | None, str] = (0, False, None, '{"OOMKilled": false}'),
    probe_doc: dict[str, Any] | None = None,
    write_probe: bool = True,
    create_out_files: dict[str, str] | None = None,
    call_log: list[list[str]] | None = None,
    on_rm: Any = None,
):
    iq = list(info_outcomes or [(0, False, None, "29.10.1")])
    info_calls = [0]
    last_create: list[list[str]] = []

    def _runner(cmd: list[str], cwd: str, timeout: float):
        if call_log is not None:
            call_log.append(list(cmd))
        if cmd[:2] == ["docker", "info"]:
            info_calls[0] += 1
            assert info_calls[0] <= 5, "unexpected docker info retry loop"
            return iq.pop(0) if len(iq) > 1 else iq[0]
        if cmd[:3] == ["docker", "image", "inspect"]:
            return (0, False, None, image_id_out + "\n")
        if cmd[:3] == ["docker", "ps", "-a"]:
            return ps_all_res
        if cmd[:2] == ["docker", "ps"]:
            return ps_res
        if cmd[:2] == ["docker", "run"]:
            return clock_res if clock_res is not None else (0, False, None, "1700000000\n")
        if cmd[:2] == ["docker", "create"]:
            last_create.append(list(cmd))
            if create_cmds is not None:
                create_cmds.append(list(cmd))
            return (0, False, None, "cid")
        if cmd[:2] == ["docker", "start"]:
            if last_create:
                out_dir = Path([a for a in last_create[-1] if "target=/work_out" in a][0].split("source=", 1)[1].split(",", 1)[0])
                if write_probe:
                    doc = probe_doc if probe_doc is not None else {"memory_events": {"oom_kill": 0}, "memory_peak_bytes": 1024, "pids_peak": 4}
                    (out_dir / "_probe_metrics.json").write_bytes(json.dumps(doc).encode("utf-8"))
                for fn, txt in (create_out_files or {}).items():
                    (out_dir / fn).write_bytes(txt.encode("utf-8"))
            return start_res
        if cmd[:2] == ["docker", "inspect"]:
            return inspect_res
        if cmd[:2] == ["docker", "rm"]:
            if on_rm:
                on_rm(cmd)
            return (0, False, None, cmd[-1])
        return (0, False, None, "")

    return _runner


def test_fast_unit_td180a_n1_tag_validation_and_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """N1 + R3(a) + A_N1_BUNDLE + A_N1_CHECK18: bundle includes audited-* tags, 0 tags fails closed, tag count mismatch rejected."""
    sh = dv.build_verify_all_sh(
        host_tested_tree_oid="a" * 40, tracks=[("nvmrc", "24.21.0", "/opt/node-nvmrc/bin")],
        verify_mode="grouped", expected_audited_tag_count=21,
    )
    assert "python3 -c" in sh

    doc_ok = {
        "schema_version": 1, "verify_mode": "grouped", "tested_tree_oid": "a" * 40,
        "expected_audited_tag_count": 21, "container_audited_tag_count": 21,
        "runs": [{
            "track": "nvmrc", "expected_node_version": "24.21.0", "actual_node_version": "v24.21.0",
            "rc": 0, "attempt_count": 1, "has_all_5_gates_passed": True, "has_gate4_groups_pass": True,
            "check18_audited_tag_info": "audited-* tag 共 21 個", "check18_audited_tag_count": 21,
            "pytest_summary": {"passed": 4109, "skipped": 29, "failed": 0, "errors": 0, "webapp_passed": 13, "reason": "parsed"},
            "pytest_summary_reason": "parsed",
            "skipped_entries": {"scripts/tests/test_uv_admission.py::test_admission_version_from_actual_uv_cli_is_recognized": 1},
            "skipped_entries_count": 1,
        }],
    }
    rj = tmp_path / "n1_res.json"
    rj.write_bytes(json.dumps(doc_ok).encode("utf-8"))
    assert dv.validate_verify_all_result(rj, expected_tracks=[("nvmrc", "24.21.0")], verify_mode="grouped", expected_audited_tag_count=21)["container_audited_tag_count"] == 21
    assert dv._extract_check18_tag_info("  [INFO] audited-* tag 共 21 個\n") == ("audited-* tag 共 21 個", 21)
    assert dv._extract_check18_tag_info("  [INFO] repo 中無 audited-* tag\n") == ("repo 中無 audited-* tag", 0)
    assert dv._extract_check18_tag_info("plain line\n") == (None, None)
    with pytest.raises(dv.DockerVerifyError) as e_nd:
        dv._validate_verify_all_doc([], expected_tracks=[("nvmrc", "24.21.0")], verify_mode="grouped")
    assert e_nd.value.reason_code == "DOCKER_PROBE_FAILED"

    # Negative: missing tags in container or CHECK 18 -> DOCKER_VERIFY_ALL_TAG_MISMATCH
    for mut in (
        {**doc_ok, "container_audited_tag_count": 0},
        {**doc_ok, "runs": [{**doc_ok["runs"][0], "check18_audited_tag_count": 0}]},
    ):
        rj.write_bytes(json.dumps(mut).encode("utf-8"))
        with pytest.raises(dv.DockerVerifyError) as exc:
            dv.validate_verify_all_result(rj, expected_tracks=[("nvmrc", "24.21.0")], verify_mode="grouped", expected_audited_tag_count=21)
        assert exc.value.reason_code == "DOCKER_VERIFY_ALL_TAG_MISMATCH" and exc.value.exit_code == 1

    # R3(a): _docker_verify_all_and_run raises DOCKER_VERIFY_ALL_NO_AUDITED_TAGS when tag -l audited-* is empty
    repo_f = tmp_path / "repo_n1"
    (repo_f / "scripts").mkdir(parents=True)
    shutil.copy2(REPO_ROOT / ".nvmrc", repo_f / ".nvmrc")
    shutil.copy2(REPO_ROOT / ".node-lts-version", repo_f / ".node-lts-version")
    shutil.copy2(REPO_ROOT / "scripts/verify-runner-image-manifest.json", repo_f / "scripts/verify-runner-image-manifest.json")
    mf_p = repo_f / "scripts/verify-runner-image-manifest.json"
    with monkeypatch.context() as mp:
        mp.setattr(ap, "_clone_isolated", lambda r, dst, td, c, m: (Path(dst).mkdir(parents=True, exist_ok=True), shutil.copy2(repo_f / ".nvmrc", Path(dst) / ".nvmrc"), shutil.copy2(repo_f / ".node-lts-version", Path(dst) / ".node-lts-version")))
        mp.setattr(ap, "_run_git_bounded", lambda r, args, timeout=120.0: b"" if args[:2] == ["tag", "-l"] else b"ok\n")
        with pytest.raises(ap.PipelineError) as e_no_tag:
            ap._docker_verify_all_and_run(
                repo_p=repo_f, base_oid="1" * 40, patch_path=None, docker_image=None,
                image_manifest=mf_p, verify_mode="grouped", node_track="nvmrc",
                docker_timeout=60.0, host_tested_tree_oid="2" * 40,
            )
        assert e_no_tag.value.reason_code == "DOCKER_VERIFY_ALL_NO_AUDITED_TAGS"


def test_fast_unit_td180a_c2_parse_skipped_nodeids_and_lineshift() -> None:
    """C2 + A_N2_SKIP_PARSE: Key on pytest nodeid (--no-fold-skipped), slice Gate 4, ignore line shifts."""
    log = (
        "2026-12-11T06:55:20.123456Z [GATE] Running unit_tests: Scripts\n"
        "SKIPPED scripts/tests/pre.py::test_pre - Skipped: before summary\n"
        "2026-12-11T07:00:01.000000Z \x1b[33m=========================== short test summary info ===========================\x1b[0m\n"
        "2026-12-11T07:00:01.000001Z SKIPPED ./scripts\\tests\\test_a.py::test_one - Skipped: reason - extra dash\n"
        "2026-12-11T07:00:01.000002Z SKIPPED scripts/tests/test_b.py::test_param[x-1] - Skipped: p\n"
        "2026-12-11T07:00:01.000003Z 100 passed, 2 skipped in 10.00s\n"
        "SKIPPED scripts/tests/after_num.py::test_n - Skipped: after count\n"
        "=========================== short test summary info ===========================\n"
        "=== 1 passed ===\n"
        "SKIPPED scripts/tests/after_eq.py::test_n2 - Skipped: after eq\n"
        "2026-12-11T07:00:02.000000Z [GATE] Running webapp_tests: Webapp\n"
        "=========================== short test summary info ===========================\n"
        "SKIPPED skills/web/test_ignored.py::test_w - Skipped: must not count in gate 4\n"
    )
    entries, cnt = dv.parse_pytest_skipped_entries(log)
    assert cnt == 2
    assert entries == {
        "scripts/tests/test_a.py::test_one": 1,
        "scripts/tests/test_b.py::test_param[x-1]": 1,
    }
    assert dv._parse_sequential_gate4_counts("[GATE] Running unit_tests: S\n10 passed in 1.00s\n") == (10, 0, 0, 0)
    assert dv._parse_sequential_gate4_counts("[GATE] Running unit_tests: S\n1 skipped in 1.00s\n") == (0, 1, 0, 0)
    with pytest.raises(dv.DockerVerifyError) as e_ms:
        dv._parse_sequential_gate4_counts("[GATE] Running unit_tests: S\nno summary\n")
    assert e_ms.value.reason_code == "PARITY_CI_LOG_INVALID"


def _synth_ci_verify_log(*, sha: str, skipped_items: list[tuple[str, str]], v_pass: int = 4110, v_skip: int | None = None, webapp: int = 13, tags: int = 21, fail_gate: bool = False) -> bytes:
    if v_skip is None:
        v_skip = len(skipped_items)
    lines = [f"2026-12-11T06:55:14.2401444Z [command]/usr/bin/git checkout --progress --force {sha}"]
    for ver in ("v24.21.0", "v26.13.0"):
        lines += [
            f"2026-12-11T06:55:20Z NODE_VERSION_ACTUAL={ver}",
            "2026-12-11T06:55:25Z [GATE] Running check_consistency: ok",
            f"2026-12-11T06:55:26Z   [INFO] audited-* tag 共 {tags} 個",
            "2026-12-11T06:55:27Z [GATE] Running unit_tests: Scripts",
            "=========================== short test summary info ===========================",
            *[f"2026-12-11T07:00:00Z SKIPPED {nid} - Skipped: {rsn}" for nid, rsn in skipped_items],
            f"{v_pass} passed, {v_skip} skipped in 400.00s (0:06:40)",
            "2026-12-11T07:00:01Z [GATE] Running webapp_tests: Webapp",
            f"{webapp} passed in 0.05s",
            "FAILED gates (1): unit_tests" if fail_gate else "ALL 5 GATES PASSED",
        ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _synth_docker_doc(*, tree_oid: str, skipped_entries: dict[str, int], d_pass: int = 4109, d_skip: int | None = None, webapp: int = 13, tags: int = 21, c_tags: int | None = None) -> dict[str, Any]:
    if d_skip is None:
        d_skip = sum(skipped_entries.values())
    if c_tags is None:
        c_tags = tags
    runs = []
    for tname, ever in (("nvmrc", "24.21.0"), ("lts", "26.13.0")):
        runs.append({
            "track": tname, "expected_node_version": ever, "actual_node_version": f"v{ever}",
            "rc": 0, "attempt_count": 1, "has_all_5_gates_passed": True, "has_gate4_groups_pass": True,
            "check18_audited_tag_info": f"audited-* tag 共 {tags} 個", "check18_audited_tag_count": tags,
            "pytest_summary": {"passed": d_pass, "skipped": d_skip, "failed": 0, "errors": 0, "webapp_passed": webapp, "reason": "parsed"},
            "pytest_summary_reason": "parsed",
            "skipped_entries": dict(skipped_entries), "skipped_entries_count": sum(skipped_entries.values()),
        })
    return {
        "schema_version": 1, "verify_mode": "grouped", "tested_tree_oid": tree_oid,
        "expected_audited_tag_count": c_tags, "container_audited_tag_count": c_tags, "runs": runs,
    }


def test_fast_unit_td180a_c1_n2_ci_parity_all_rules_and_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C1 + N2 + A_N2_PARITY + A_N2_BIND: Exact SHA/tree binding, 3 parity rules, zero-delta default + --allow-skip-delta, line-shift PASS, and ci-parity CLI."""
    sha = "a" * 40
    tree = "b" * 40
    uv_nid = "scripts/tests/test_uv_admission.py::test_admission_version_from_actual_uv_cli_is_recognized"
    common_nid = "scripts/tests/test_win.py::test_win_only"

    ci_log = _synth_ci_verify_log(
        sha=sha,
        skipped_items=[(common_nid, "1 error ignored on linux"), (uv_nid, "uv not installed")],
        v_pass=4109,
        v_skip=2,
    )
    d_doc = _synth_docker_doc(tree_oid=tree, skipped_entries={common_nid: 1, uv_nid: 1}, d_pass=4109)

    assert dv.DEFAULT_EXPECTED_SKIP_DELTA == {}
    res = dv.compare_docker_ci_parity(d_doc, ci_log, expected_ci_head_sha=sha, expected_tree_oid=tree, expected_audited_tag_count=21)
    assert res["status"] == "PASS" and res["ci_head_sha"] == sha and res["tested_tree_oid"] == tree

    # Docker-only extra skip fails default parity, passes when explicitly allowed
    ci_one_skip = _synth_ci_verify_log(sha=sha, skipped_items=[(common_nid, "w")], v_pass=4110, v_skip=1)
    d_two_skip = _synth_docker_doc(tree_oid=tree, skipped_entries={common_nid: 1, uv_nid: 1}, d_pass=4109)
    with pytest.raises(dv.DockerVerifyError) as e_extra:
        dv.compare_docker_ci_parity(d_two_skip, ci_one_skip, expected_ci_head_sha=sha, expected_tree_oid=tree)
    assert e_extra.value.reason_code == "PARITY_SKIP_SET_MISMATCH"
    assert dv.compare_docker_ci_parity(
        d_two_skip, ci_one_skip, expected_ci_head_sha=sha, expected_tree_oid=tree, expected_skip_delta={uv_nid: 1},
    )["status"] == "PASS"

    # C1(a): checkout SHA mismatch
    bad_ci = _synth_ci_verify_log(sha="c" * 40, skipped_items=[(common_nid, "w"), (uv_nid, "uv")], v_pass=4109, v_skip=2)
    with pytest.raises(dv.DockerVerifyError) as e_sha:
        dv.compare_docker_ci_parity(d_doc, bad_ci, expected_ci_head_sha=sha, expected_tree_oid=tree)
    assert e_sha.value.reason_code == "PARITY_SHA_MISMATCH"

    # C1(b) + A_N2_BIND: tree OID mismatch
    with pytest.raises(dv.DockerVerifyError) as e_tree:
        dv.compare_docker_ci_parity(d_doc, ci_log, expected_ci_head_sha=sha, expected_tree_oid="d" * 40)
    assert e_tree.value.reason_code == "PARITY_TREE_MISMATCH"

    # C1(c): docker_doc validated before parity (rc!=0 rejected)
    bad_rc = _synth_docker_doc(tree_oid=tree, skipped_entries={common_nid: 1, uv_nid: 1}, d_pass=4109)
    bad_rc["runs"][0]["rc"] = 1
    with pytest.raises(dv.DockerVerifyError) as e_rc:
        dv.compare_docker_ci_parity(bad_rc, ci_log, expected_ci_head_sha=sha, expected_tree_oid=tree)
    assert e_rc.value.reason_code == "DOCKER_VERIFY_ALL_FAILED"

    # Tag mismatch between Docker & CI or vs expected
    with pytest.raises(dv.DockerVerifyError) as e_tag:
        dv.compare_docker_ci_parity(
            _synth_docker_doc(tree_oid=tree, skipped_entries={common_nid: 1, uv_nid: 1}, d_pass=4109, tags=20, c_tags=20),
            ci_log, expected_ci_head_sha=sha, expected_tree_oid=tree,
        )
    assert e_tag.value.reason_code == "PARITY_TAG_COUNT_MISMATCH"

    # Rule 1: total mismatch
    with pytest.raises(dv.DockerVerifyError) as e_tot:
        dv.compare_docker_ci_parity(
            _synth_docker_doc(tree_oid=tree, skipped_entries={common_nid: 1, uv_nid: 1}, d_pass=4110),
            ci_log, expected_ci_head_sha=sha, expected_tree_oid=tree,
        )
    assert e_tot.value.reason_code == "PARITY_TOTAL_MISMATCH"

    # Rule 2(1): incomplete skipped_entries (e.g. old CI log with 0 skipped lines)
    incomplete_ci = _synth_ci_verify_log(sha=sha, skipped_items=[], v_pass=4109, v_skip=2)
    with pytest.raises(dv.DockerVerifyError) as e_inc:
        dv.compare_docker_ci_parity(d_doc, incomplete_ci, expected_ci_head_sha=sha, expected_tree_oid=tree)
    assert e_inc.value.reason_code == "PARITY_SKIPPED_ENTRIES_INCOMPLETE"

    # Rule 2(2): unexpected skip set delta (both directions)
    bad_set_doc = _synth_docker_doc(tree_oid=tree, skipped_entries={common_nid: 1, "scripts/tests/test_other.py::test_x": 1}, d_pass=4109)
    with pytest.raises(dv.DockerVerifyError) as e_set:
        dv.compare_docker_ci_parity(bad_set_doc, ci_log, expected_ci_head_sha=sha, expected_tree_oid=tree)
    assert e_set.value.reason_code == "PARITY_SKIP_SET_MISMATCH"

    # Rule 3: webapp count mismatch
    bad_web = _synth_docker_doc(tree_oid=tree, skipped_entries={common_nid: 1, uv_nid: 1}, d_pass=4109, webapp=12)
    with pytest.raises(dv.DockerVerifyError) as e_web:
        dv.compare_docker_ci_parity(bad_web, ci_log, expected_ci_head_sha=sha, expected_tree_oid=tree)
    assert e_web.value.reason_code == "PARITY_WEBAPP_MISMATCH"

    # Track mismatch, invalid inputs & gate fail in CI / Docker
    for req_flag in ("--docker-result", "--ci-verify-log", "--ci-head-sha"):
        base_args = ["ci-parity", "--docker-result", "d.json", "--ci-verify-log", "v.log", "--ci-head-sha", sha]
        idx_f = base_args.index(req_flag)
        with pytest.raises(SystemExit):
            ap.build_parser().parse_args(base_args[:idx_f] + base_args[idx_f + 2:])

    with pytest.raises(dv.DockerVerifyError) as e_badsha:
        dv.compare_docker_ci_parity(d_doc, ci_log, expected_ci_head_sha="short", expected_tree_oid=tree)
    assert e_badsha.value.reason_code == "PARITY_SHA_MISMATCH"
    with pytest.raises(dv.DockerVerifyError) as e_nd2:
        dv.compare_docker_ci_parity("not-dict", ci_log, expected_ci_head_sha=sha, expected_tree_oid=tree)  # type: ignore[arg-type]
    assert e_nd2.value.reason_code == "PARITY_TREE_MISMATCH"
    for empty_runs in ([], "not-list"):
        with pytest.raises(dv.DockerVerifyError) as e_er:
            dv.compare_docker_ci_parity({**d_doc, "runs": empty_runs}, ci_log, expected_ci_head_sha=sha, expected_tree_oid=tree)
        assert e_er.value.reason_code == "DOCKER_VERIFY_ALL_FAILED"
    with pytest.raises(dv.DockerVerifyError) as e_vm:
        dv.compare_docker_ci_parity({**d_doc, "verify_mode": "bogus"}, ci_log, expected_ci_head_sha=sha, expected_tree_oid=tree)
    assert e_vm.value.reason_code == "DOCKER_PROBE_FAILED"

    with pytest.raises(dv.DockerVerifyError) as e_trk:
        dv.compare_docker_ci_parity({**d_doc, "runs": [d_doc["runs"][0]]}, ci_log, expected_ci_head_sha=sha, expected_tree_oid=tree)
    assert e_trk.value.reason_code == "PARITY_TRACK_MISMATCH"

    for bad_ps in (None, {**d_doc["runs"][0]["pytest_summary"], "failed": 1}, {**d_doc["runs"][0]["pytest_summary"], "errors": 1}):
        bad_dps = _synth_docker_doc(tree_oid=tree, skipped_entries={common_nid: 1, uv_nid: 1}, d_pass=4109)
        bad_dps["runs"][0]["pytest_summary"] = bad_ps
        with pytest.raises(dv.DockerVerifyError) as e_dg:
            dv.compare_docker_ci_parity(bad_dps, ci_log, expected_ci_head_sha=sha, expected_tree_oid=tree)
        assert e_dg.value.reason_code == "PARITY_GATES_FAILED"

    bad_gate_ci = _synth_ci_verify_log(sha=sha, skipped_items=[(common_nid, "w"), (uv_nid, "uv")], v_pass=4109, v_skip=2, fail_gate=True)
    with pytest.raises(dv.DockerVerifyError) as e_gf:
        dv.compare_docker_ci_parity(d_doc, bad_gate_ci, expected_ci_head_sha=sha, expected_tree_oid=tree)
    assert e_gf.value.reason_code == "PARITY_GATES_FAILED"
    for ci_bad_sum in ("4108 passed, 1 failed, 2 skipped in 400.00s", "4108 passed, 1 error, 2 skipped in 400.00s"):
        ci_b = ci_log.replace(b"4109 passed, 2 skipped in 400.00s (0:06:40)", ci_bad_sum.encode("utf-8"), 1)
        with pytest.raises(dv.DockerVerifyError) as e_cgf:
            dv.compare_docker_ci_parity(d_doc, ci_b, expected_ci_head_sha=sha, expected_tree_oid=tree)
        assert e_cgf.value.reason_code == "PARITY_GATES_FAILED"

    # None tags on both sides must reject PARITY_TAG_COUNT_MISMATCH
    no_tag_doc = _synth_docker_doc(tree_oid=tree, skipped_entries={common_nid: 1, uv_nid: 1}, d_pass=4109)
    for rr in no_tag_doc["runs"]:
        rr["check18_audited_tag_count"] = None
    no_tag_ci = ci_log.replace(b"audited-* tag \xe5\x85\xb1 21 \xe5\x80\x8b", b"check18 omitted")
    with pytest.raises(dv.DockerVerifyError) as e_nt:
        dv.compare_docker_ci_parity(no_tag_doc, no_tag_ci, expected_ci_head_sha=sha, expected_tree_oid=tree)
    assert e_nt.value.reason_code == "PARITY_TAG_COUNT_MISMATCH"

    # Docker skipped_entries None or wrong sum -> PARITY_SKIPPED_ENTRIES_INCOMPLETE
    for bad_ent in (None, {}):
        bad_ed = _synth_docker_doc(tree_oid=tree, skipped_entries={common_nid: 1, uv_nid: 1}, d_pass=4109)
        bad_ed["runs"][0]["skipped_entries"] = bad_ent
        with pytest.raises(dv.DockerVerifyError) as e_de:
            dv.compare_docker_ci_parity(bad_ed, ci_log, expected_ci_head_sha=sha, expected_tree_oid=tree)
        assert e_de.value.reason_code == "PARITY_SKIPPED_ENTRIES_INCOMPLETE"

    # Reverse direction extra CI skip -> PARITY_SKIP_SET_MISMATCH
    ci_rev = _synth_ci_verify_log(
        sha=sha,
        skipped_items=[(common_nid, "w"), (uv_nid, "uv"), ("scripts/tests/ci_only.py::test_z", "z")],
        v_pass=4108,
        v_skip=3,
    )
    with pytest.raises(dv.DockerVerifyError) as e_rev:
        dv.compare_docker_ci_parity(d_doc, ci_rev, expected_ci_head_sha=sha, expected_tree_oid=tree)
    assert e_rev.value.reason_code == "PARITY_SKIP_SET_MISMATCH"

    # Webapp edge cases: None, 0 vs 0, 1 vs 1 PASS
    for w_bad in (None, 0):
        bad_w2 = _synth_docker_doc(tree_oid=tree, skipped_entries={common_nid: 1, uv_nid: 1}, d_pass=4109, webapp=0)
        bad_w2["runs"][0]["pytest_summary"]["webapp_passed"] = w_bad
        with pytest.raises(dv.DockerVerifyError) as e_w2:
            dv.compare_docker_ci_parity(
                bad_w2,
                _synth_ci_verify_log(sha=sha, skipped_items=[(common_nid, "w"), (uv_nid, "uv")], v_pass=4109, v_skip=2, webapp=0),
                expected_ci_head_sha=sha, expected_tree_oid=tree,
            )
        assert e_w2.value.reason_code == "PARITY_WEBAPP_MISMATCH"
    assert dv.compare_docker_ci_parity(
        _synth_docker_doc(tree_oid=tree, skipped_entries={common_nid: 1, uv_nid: 1}, d_pass=4109, webapp=1),
        _synth_ci_verify_log(sha=sha, skipped_items=[(common_nid, "w"), (uv_nid, "uv")], v_pass=4109, v_skip=2, webapp=1),
        expected_ci_head_sha=sha, expected_tree_oid=tree,
    )["status"] == "PASS"

    # CLI ci-parity test (mocking rev-parse + monotonic timing, --expected-audited-tag-count, --allow-skip-delta, invalid args)
    dr_p = tmp_path / "dr.json"
    ci_p = tmp_path / "ci.log"
    ci_one_p = tmp_path / "ci_one.log"
    out_p = tmp_path / "parity.json"
    dr_p.write_bytes(json.dumps(d_doc).encode("utf-8"))
    ci_p.write_bytes(ci_log)
    ci_one_p.write_bytes(ci_one_skip)
    assert ap.main(["ci-parity", "--repo", str(tmp_path), "--docker-result", str(dr_p), "--ci-verify-log", str(ci_p), "--ci-head-sha", "short", "--json-out", str(out_p)]) == 2
    assert json.loads(out_p.read_text(encoding="utf-8"))["overall_status"] == "PARITY_SHA_MISMATCH"
    with monkeypatch.context() as mp:
        mp.setattr(ap, "_run_git_bounded", lambda r, args, timeout=120.0: (tree + "\n").encode("utf-8"))
        with monkeypatch.context() as mp_t:
            mp_t.setattr(ap.time, "monotonic", iter([10.0, 20.0, 20.1234, 20.4564]).__next__)
            rc = ap.main(["ci-parity", "--repo", str(tmp_path), "--docker-result", str(dr_p), "--ci-verify-log", str(ci_p), "--ci-head-sha", sha, "--expected-audited-tag-count", "21", "--json-out", str(out_p)])
        rep_ok = json.loads(out_p.read_text(encoding="utf-8"))
        assert rc == 0 and rep_ok["overall_status"] == "PASS" and rep_ok["checks"][0]["elapsed_sec"] == 0.123 and round(rep_ok["elapsed_sec"], 3) == 0.456
        assert rep_ok["cache"]["enabled"] is False and rep_ok["cache"]["hit"] is False
        assert ap.main(["ci-parity", "--repo", str(tmp_path), "--docker-result", str(dr_p), "--ci-verify-log", str(ci_one_p), "--ci-head-sha", sha]) == 1
        assert ap.main(["ci-parity", "--repo", str(tmp_path), "--docker-result", str(dr_p), "--ci-verify-log", str(ci_one_p), "--ci-head-sha", sha, "--allow-skip-delta", f"{uv_nid}=1"]) == 0
        for bad_spec in ("no_eq", " =1", "a::b=abc", "a::b=0"):
            assert ap.main(["ci-parity", "--repo", str(tmp_path), "--docker-result", str(dr_p), "--ci-verify-log", str(ci_p), "--ci-head-sha", sha, "--allow-skip-delta", bad_spec, "--json-out", str(out_p)]) == 2
            assert json.loads(out_p.read_text(encoding="utf-8"))["overall_status"] == "PARITY_INPUT_INVALID"


def test_fast_unit_td180a_r1_parse_ci_artifacts_skipped_and_ts_failed() -> None:
    """R1 + A_R1_CI_PARSE: parse_ci_artifacts ignores SKIPPED reason text containing '1 error' and catches timestamped FAILED."""
    sha = "a" * 40
    run_j = json.dumps({"id": 1, "run_attempt": 1, "head_sha": sha, "status": "completed", "conclusion": "success", "event": "push", "head_branch": "main", "name": "Verify"}).encode("utf-8")
    jobs_j = json.dumps({"jobs": [
        {"name": "verify", "status": "completed", "conclusion": "success"},
        {"name": "gateway-windows", "status": "completed", "conclusion": "success"},
    ]}).encode("utf-8")
    g_log = b"NODE_VERSION_ACTUAL=v24.21.0\n61 passed in 10.00s\nNODE_VERSION_ACTUAL=v26.13.0\n61 passed in 10.00s\n"
    v_ok = _synth_ci_verify_log(sha=sha, skipped_items=[("scripts/tests/test_bundle_after_push.py::test_err", "[Errno 1] 1 error happened")])
    ci_in, _ = ap.parse_ci_artifacts(run_j, jobs_j, v_ok, g_log, expected_nodes=("24.21.0", "26.13.0"))
    assert ci_in["run_id"] == 1

    # Timestamped FAILED line without numeric 'N failed' must still raise CI_LOG_HAS_FAILURE
    v_bad = v_ok + b"2026-12-11T07:05:00.123456Z FAILED scripts/tests/test_x.py::test_y - AssertionError\n"
    with pytest.raises(ap.PipelineError) as e_fail:
        ap.parse_ci_artifacts(run_j, jobs_j, v_bad, g_log, expected_nodes=("24.21.0", "26.13.0"))
    assert e_fail.value.reason_code == "CI_LOG_HAS_FAILURE"


def test_fast_unit_c1_posix_identity_permissions_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C1 + A_C1: non-root POSIX uses host uid:gid + 0o700 so host teardown removes outputs; root chowns 1000:1000."""
    assert dv.resolve_container_identity(is_windows=True) == (1000, 1000, "windows")
    assert dv.resolve_container_identity(is_windows=False, uid_gid_fn=lambda: (0, 0)) == (1000, 1000, "posix_root")
    assert dv.resolve_container_identity(is_windows=False, uid_gid_fn=lambda: (1001, 1001)) == (1001, 1001, "posix_nonroot")
    with monkeypatch.context() as mp:
        mp.setattr(dv.os, "name", "nt")
        assert dv.resolve_container_identity(uid_gid_fn=lambda: (1001, 1001)) == (1000, 1000, "windows")
        mp.setattr(dv.os, "name", "posix")
        assert dv.resolve_container_identity(uid_gid_fn=lambda: (1001, 1001)) == (1001, 1001, "posix_nonroot")

    in_f = tmp_path / "src.txt"
    in_f.write_bytes(b"ok")
    chowned: list[tuple[Path, int, int]] = []
    chmodded: list[tuple[str, int]] = []
    with monkeypatch.context() as mp:
        mp.setattr(dv.os, "chown", lambda p, u, g: chowned.append((Path(p), u, g)), raising=False)
        mp.setattr(dv.os, "chmod", lambda p, m, **_kw: chmodded.append((Path(p).name, m)))

        r_root = tmp_path / "r_root"
        (r_root / "in").mkdir(parents=True, exist_ok=True)
        (r_root / "out").mkdir(parents=True, exist_ok=True)
        _, out_r, uid_r, gid_r = dv.prepare_bind_dirs(r_root, [(in_f, "src.txt")], is_windows=False, uid_gid_fn=lambda: (0, 0))
        assert (uid_r, gid_r) == (1000, 1000) and chowned == [(out_r, 1000, 1000)]
        assert dict(chmodded) == {"src.txt": 0o644, "r_root": 0o711, "in": 0o755, "out": 0o700}

        chmodded.clear()
        exp_c: list[tuple[Path, int, int]] = []
        dv.prepare_bind_dirs(tmp_path / "p1" / "r_nr", [(in_f, "src.txt")], is_windows=False, uid_gid_fn=lambda: (1001, 1001))
        assert dict(chmodded) == {"src.txt": 0o600, "r_nr": 0o700, "in": 0o700, "out": 0o700}
        dv.prepare_bind_dirs(tmp_path / "r_ex_chown", [(in_f, "src.txt")], is_windows=False, uid_gid_fn=lambda: (0, 0), chown_fn=lambda p, u, g: exp_c.append((p, u, g)))
        assert len(exp_c) == 1 and exp_c[0][1:] == (1000, 1000)

    with monkeypatch.context() as mp:
        orig_is_sym = Path.is_symlink
        mp.setattr(Path, "is_symlink", lambda self: True if self.name == "out" else orig_is_sym(self))
        with pytest.raises(dv.DockerVerifyError) as e_sym:
            dv.prepare_bind_dirs(tmp_path / "r_sym", [])
        assert e_sym.value.reason_code == "DOCKER_UNSAFE_MOUNT" and e_sym.value.exit_code == 2

    create_cmds: list[list[str]] = []
    res = dv.run_isolated_container(
        docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "w1", timeout=90.0,
        in_files=[(in_f, "src.txt")], required_outputs=["r.json"], out_dir_dest=tmp_path / "dst",
        host_lock_path=tmp_path / "c1.lock",
        runner_fn=_make_fake_runner(create_cmds=create_cmds, create_out_files={"r.json": "{}"}),
        wall_fn=lambda: 1700000000.0, is_windows=False, uid_gid_fn=lambda: (1001, 1001),
    )
    assert "--user 1001:1001" in " ".join(create_cmds[0]) and "--cpuset-cpus=0,1" in create_cmds[0]
    assert "uid=1001,gid=1001" in " ".join(create_cmds[0])
    run_root = Path(res["out_dir"]).parent
    assert not run_root.exists()


def test_fast_unit_c3_timeout_inequality_and_inner_124_no_retry(tmp_path: Path) -> None:
    """Slip #4 + C3 + A4 + A_C3: inner + 40 <= host; rc=124 fails closed without retry; host timeout runs rm -f before unlock."""
    err0 = dv.DockerVerifyError("CODE_X", "msg_x")
    assert err0.exit_code == 3 and str(err0) == "msg_x"
    assert dv.compute_inner_timeout(120.0) == 75
    assert dv.compute_inner_timeout(60.0) == 15
    assert dv.compute_inner_timeout(100.0, 60) == 60
    assert dv.compute_inner_timeout(41.0, 1) == 1
    for args in ((0.0,), (59.0,), (80.0, 41), (80.0, 0), (0.9, 0)):
        with pytest.raises(dv.DockerVerifyError) as e_sm:
            dv.compute_inner_timeout(*args)
        assert e_sm.value.reason_code == "DOCKER_TIMEOUT_TOO_SMALL" and e_sm.value.exit_code == 2

    calls: list[list[str]] = []
    with pytest.raises(dv.DockerVerifyError) as exc:
        dv.run_isolated_container(
            docker_ref="sha256:" + "a" * 64, sh_cmd="sleep 9", work_dir=tmp_path / "w124", timeout=90.0,
            host_lock_path=tmp_path / "l124.lock", runner_fn=_make_fake_runner(start_res=(124, False, None, ""), call_log=calls),
            wall_fn=lambda: 1700000000.0,
        )
    assert exc.value.reason_code == "DOCKER_INNER_TIMEOUT"
    assert sum(1 for c in calls if c[:2] == ["docker", "start"]) == 1

    # Host timeout must run docker rm -f BEFORE releasing host_heavy_lock
    events: list[str] = []
    lp_to = tmp_path / "lto.lock"

    def _on_rm(cmd):
        with pytest.raises(dv.DockerVerifyError) as e_busy:
            with dv.host_heavy_lock(lp_to):
                pass
        assert e_busy.value.reason_code == "HOST_HEAVY_VERIFY_BUSY"
        events.append("rm_while_locked")

    with pytest.raises(dv.DockerVerifyError) as e_to:
        dv.run_isolated_container(
            docker_ref="sha256:" + "a" * 64, sh_cmd="sleep", work_dir=tmp_path / "wto", timeout=90.0,
            host_lock_path=lp_to, runner_fn=_make_fake_runner(start_res=(None, True, None, "TIMEOUT"), on_rm=_on_rm),
            wall_fn=lambda: 1700000000.0,
        )
    assert e_to.value.reason_code == "DOCKER_TIMEOUT"
    assert events == ["rm_while_locked"]
    with dv.host_heavy_lock(lp_to):
        pass


def test_fast_unit_oom_killed_and_oom_events_fail_even_on_rc0(tmp_path: Path) -> None:
    """Slip #5 + A5: State.OOMKilled or memory.events.oom_kill > 0 fails even on rc == 0."""
    ref = "sha256:" + "a" * 64
    with pytest.raises(dv.DockerVerifyError) as e1:
        dv.run_isolated_container(
            docker_ref=ref, sh_cmd="true", work_dir=tmp_path / "w1", timeout=90.0,
            host_lock_path=tmp_path / "l1.lock",
            runner_fn=_make_fake_runner(inspect_res=(0, False, None, '{"OOMKilled": true}')),
            wall_fn=lambda: 1700000000.0,
        )
    assert e1.value.reason_code == "DOCKER_OOM_KILLED"
    with pytest.raises(dv.DockerVerifyError) as e2:
        dv.run_isolated_container(
            docker_ref=ref, sh_cmd="true", work_dir=tmp_path / "w2", timeout=90.0,
            host_lock_path=tmp_path / "l2.lock",
            runner_fn=_make_fake_runner(probe_doc={"memory_events": {"oom_kill": 1}}),
            wall_fn=lambda: 1700000000.0,
        )
    assert e2.value.reason_code == "DOCKER_OOM_KILLED"


def test_fast_unit_vanished_container_fails_closed(tmp_path: Path) -> None:
    """Slip #6 + A6: container disappeared or inspect invalid fails closed."""
    for insp, exp_code in (
        ((1, False, None, "Error: No such object: c"), "DOCKER_CONTAINER_VANISHED"),
        ((1, False, None, "daemon error"), "DOCKER_PROBE_FAILED"),
        ((0, False, None, "not-json"), "DOCKER_PROBE_FAILED"),
    ):
        with pytest.raises(dv.DockerVerifyError) as exc:
            dv.run_isolated_container(
                docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "wv", timeout=90.0,
                host_lock_path=tmp_path / "lv.lock", runner_fn=_make_fake_runner(inspect_res=insp),
                wall_fn=lambda: 1700000000.0,
            )
        assert exc.value.reason_code == exp_code


def test_fast_unit_docker_unavailable_fails_within_30s_no_restart() -> None:
    """Slip #7 + A7: fail within 30s without restarting Docker Desktop."""
    t = [0.0]
    seen: list[list[str]] = []

    def _run(cmd: list[str], cwd: str, to: float):
        seen.append(list(cmd))
        assert len(seen) <= 50, "wait_docker_ready loop did not terminate"
        return (1, False, None, "daemon down")

    with pytest.raises(dv.DockerVerifyError) as exc:
        dv.wait_docker_ready(_run, max_wait_sec=30.0, clock_fn=lambda: t[0], sleep_fn=lambda d: t.__setitem__(0, t[0] + d))
    assert exc.value.reason_code == "DOCKER_UNAVAILABLE"
    assert not any("restart" in " ".join(c).lower() for c in seen)
    assert t[0] >= 30.0

    # Exact deadline boundary & malformed docker info responses
    assert dv.wait_docker_ready(lambda c, w, to: (0, False, None, "info\n29.10.1\n"), max_wait_sec=0.0, clock_fn=lambda: 5.0) == "29.10.1"
    for bad_res in ((0, True, None, "29"), (0, False, "err", "29"), (0, False, None, "   ")):
        cnt = [0]
        def _run_once(c, w, to, br=bad_res, cnt=cnt):
            cnt[0] += 1
            assert cnt[0] <= 2, "wait_docker_ready exceeded max deadline boundary"
            return br
        with pytest.raises(dv.DockerVerifyError):
            dv.wait_docker_ready(_run_once, max_wait_sec=0.0, clock_fn=lambda: 5.0, sleep_fn=lambda d: None)


def test_fast_unit_image_id_mismatch_and_manifest_c2b(tmp_path: Path) -> None:
    """Slip #8 + A8 + C2(b) + A_C2 + S2 + S3: image ID mismatch, manifest/Dockerfile SHA parity, tampered tarball, 46-tool closure."""
    good_id = "sha256:" + "a" * 64
    assert dv.verify_image_id(good_id, _make_fake_runner(image_id_out=good_id)) == good_id
    assert dv.verify_image_id("repo/img@sha256:" + "c" * 64, _make_fake_runner(image_id_out=good_id), expected_image_id=good_id) == good_id
    assert dv.verify_image_id("repo/img@sha256:" + "c" * 64, _make_fake_runner(image_id_out=good_id)) == good_id
    with pytest.raises(dv.DockerVerifyError):
        dv.verify_image_id("repo/img@sha256:" + "c" * 64, _make_fake_runner(image_id_out="invalid"))
    with pytest.raises(dv.DockerVerifyError):
        dv.verify_image_id("repo/img@sha256:" + "c" * 64, _make_fake_runner(image_id_out=good_id), expected_image_id="sha256:" + "d" * 64)

    for bad_kw in (
        {"image_id_out": "sha256:" + "b" * 64},
        {"image_id_out": "invalid"},
    ):
        with pytest.raises(dv.DockerVerifyError) as exc:
            dv.verify_image_id(good_id, _make_fake_runner(**bad_kw))
        assert exc.value.reason_code == "DOCKER_IMAGE_ID_MISMATCH" and exc.value.exit_code == 1
    for insp_bad in ((1, False, None, good_id), (0, True, None, good_id), (0, False, "err", good_id)):
        with pytest.raises(dv.DockerVerifyError) as e_i:
            dv.verify_image_id(good_id, lambda c, w, to, r=insp_bad: r)
        assert e_i.value.reason_code == "DOCKER_IMAGE_ID_MISMATCH"

    mf_path = REPO_ROOT / "scripts/verify-runner-image-manifest.json"
    mf = dv.load_image_manifest(mf_path)
    assert mf["node_nvmrc"] == (REPO_ROOT / ".nvmrc").read_text(encoding="utf-8").strip()
    assert mf["node_lts"] == (REPO_ROOT / ".node-lts-version").read_text(encoding="utf-8").strip()
    for key, rel in (("pyproject_sha256", "pyproject.toml"), ("uv_lock_sha256", "uv.lock"), ("requirements_sha256", "requirements.txt")):
        assert mf[key] == hashlib.sha256((REPO_ROOT / rel).read_bytes()).hexdigest().upper()
    df_txt = (REPO_ROOT / "scripts/verify-runner.Dockerfile").read_text(encoding="utf-8")
    assert mf["node_nvmrc_xz_sha256"] in df_txt and mf["node_lts_xz_sha256"] in df_txt

    valid_mf = dict(mf)
    for bad_mod in (
        {"schema_version": 2},
        {"base_image_ref": "python:latest"},
        {"verify_runner": {"tag": "t", "image_id": "bad"}},
        {"node_nvmrc_xz_sha256": "abc"},
        {"node_lts_xz_sha256": "xyz"},
    ):
        bad_mf = tmp_path / "bad_mf.json"
        m2 = dict(valid_mf, **bad_mod)
        bad_mf.write_bytes(json.dumps(m2).encode("utf-8"))
        with pytest.raises(dv.DockerVerifyError) as e_mf:
            dv.load_image_manifest(bad_mf)
        assert e_mf.value.reason_code == "DOCKER_IMAGE_MANIFEST_INVALID" and e_mf.value.exit_code == 2

    tb = tmp_path / "node.tar.xz"
    tb.write_bytes(b"real")
    exp = hashlib.sha256(b"real").hexdigest()
    assert dv.verify_tarball_sha256(tb, exp) == exp
    tb.write_bytes(b"tampered")
    with pytest.raises(dv.DockerVerifyError) as e_tb:
        dv.verify_tarball_sha256(tb, exp)
    assert e_tb.value.reason_code == "DOCKER_TARBALL_SHA_MISMATCH"

    assert "scripts/docker_verify.py" in ap.VERIFIER_TOOLS
    assert ap.check_verifier_tools_closure(REPO_ROOT) == []


def test_fast_unit_probe_failures_and_s1_null_peaks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Slip #9 + A9 + S1: missing/corrupt oom_kill fails; null memory_peak_bytes/pids_peak allowed."""
    ref = "sha256:" + "a" * 64
    res_ok = dv.run_isolated_container(
        docker_ref=ref, sh_cmd="true", work_dir=tmp_path / "wok", timeout=90.0,
        host_lock_path=tmp_path / "ok.lock",
        runner_fn=_make_fake_runner(probe_doc={"memory_events": {"oom_kill": 0}, "memory_peak_bytes": None, "pids_peak": None}),
        wall_fn=lambda: 1700000000.0,
    )
    assert res_ok["probe_metrics"]["memory_events"]["oom_kill"] == 0 and res_ok["rc"] == 0
    for kw in (
        {"write_probe": False},
        {"probe_doc": {}},
        {"probe_doc": {"memory_events": {"oom_kill": -1}}},
        {"probe_doc": {"memory_events": {"oom_kill": True}}},
    ):
        with pytest.raises(dv.DockerVerifyError) as exc:
            dv.run_isolated_container(
                docker_ref=ref, sh_cmd="true", work_dir=tmp_path / "wbad", timeout=90.0,
                host_lock_path=tmp_path / "bad.lock", runner_fn=_make_fake_runner(**kw),
                wall_fn=lambda: 1700000000.0,
            )
        assert exc.value.reason_code == "DOCKER_PROBE_FAILED"

    p_sym = tmp_path / "psym"
    p_sym.mkdir()
    (p_sym / "_probe_metrics.json").write_bytes(b'{"memory_events":{"oom_kill":0}}')
    with monkeypatch.context() as mp:
        orig_sym = Path.is_symlink
        mp.setattr(Path, "is_symlink", lambda self: True if self.name == "_probe_metrics.json" else orig_sym(self))
        with pytest.raises(dv.DockerVerifyError) as e_ps:
            dv._read_probe_metrics(p_sym)
        assert e_ps.value.reason_code == "DOCKER_PROBE_FAILED"


def test_fast_unit_host_heavy_lock_rejects_concurrent_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Slip #11 + A11 + flock cross-platform: OS lock rejects concurrent runs and unlocks/closes deterministically."""
    real_path_cls = type(tmp_path)
    tmp_base = dv.tempfile.gettempdir()
    with monkeypatch.context() as mp:
        mp.setattr(dv, "Path", real_path_cls)
        mp.setattr(dv.tempfile, "gettempdir", lambda: tmp_base)
        mp.delenv("HHAI_HEAVY_VERIFY_LOCK", raising=False)
        mp.setattr(dv.os, "name", "nt")
        mp.delenv("LOCALAPPDATA", raising=False)
        assert dv.default_host_lock_path() == real_path_cls(tmp_base) / "hhai-heavy-verify" / "heavy_verify.lock"
        mp.setenv("LOCALAPPDATA", str(tmp_path / "la"))
        assert dv.default_host_lock_path() == real_path_cls(tmp_path / "la") / "hhai-heavy-verify" / "heavy_verify.lock"
        mp.setattr(dv.os, "name", "posix")
        assert dv.default_host_lock_path() == real_path_cls(tmp_base) / "heavy_verify.lock"
    lp = tmp_path / "nested" / "heavy.lock"
    monkeypatch.setenv("HHAI_HEAVY_VERIFY_LOCK", str(lp))
    assert dv.default_host_lock_path() == lp
    with dv.host_heavy_lock():
        with pytest.raises(dv.DockerVerifyError) as exc:
            with dv.host_heavy_lock(lp):
                pass
        assert exc.value.reason_code == "HOST_HEAVY_VERIFY_BUSY"
        with pytest.raises(ap.PipelineError) as exc_ap:
            ap._run_host_dso_verify(repo_p=tmp_path, out_zip=tmp_path / "x.zip", dso_timeout=60.0)
        assert exc_ap.value.reason_code == "HOST_HEAVY_VERIFY_BUSY"
    with dv.host_heavy_lock(lp):
        pass

    # Cross-platform _flock_op + open mode 0o600 + symlink rejection + unlock-only-when-locked
    import types
    ops: list[Any] = []
    with monkeypatch.context() as mp:
        ops.clear()
        mp.setattr(dv.os, "name", "nt")
        mp.setattr(dv.os, "lseek", lambda fd, pos, how: ops.append(("lseek", fd, pos, how)))
        fake_msvcrt = types.SimpleNamespace(LK_NBLCK=6, LK_UNLCK=0, locking=lambda fd, mode, n: ops.append(("msvcrt", fd, mode, n)))
        mp.setitem(sys.modules, "msvcrt", fake_msvcrt)
        dv._flock_op(7, True)
        dv._flock_op(7, False)
        assert ops == [("lseek", 7, 0, os.SEEK_SET), ("msvcrt", 7, 6, 1), ("lseek", 7, 0, os.SEEK_SET), ("msvcrt", 7, 0, 1)]

        ops.clear()
        mp.setattr(dv.os, "name", "posix")
        fake_fcntl = types.SimpleNamespace(LOCK_EX=2, LOCK_NB=4, LOCK_UN=8, flock=lambda fd, fl: ops.append(("fcntl", fd, fl)))
        mp.setitem(sys.modules, "fcntl", fake_fcntl)
        dv._flock_op(9, True)
        dv._flock_op(9, False)
        assert ops == [("fcntl", 9, 6), ("fcntl", 9, 8)]

    open_modes: list[int] = []
    closed_fds: list[int] = []
    flock_calls: list[bool] = []
    lp2 = tmp_path / "m1" / "m2" / "l.lock"
    orig_open = os.open
    orig_close = os.close
    with monkeypatch.context() as mp:
        mp.setattr(dv.os, "open", lambda path, flags, mode=0o777: open_modes.append(mode) or orig_open(path, flags, mode))
        mp.setattr(dv.os, "close", lambda fd: closed_fds.append(fd) or orig_close(fd))
        def _fail_lock(fd, lk):
            flock_calls.append(lk)
            if lk:
                raise OSError("busy")

        mp.setattr(dv, "_flock_op", _fail_lock)
        with pytest.raises(dv.DockerVerifyError):
            with dv.host_heavy_lock(lp2):
                pass
        assert open_modes == [0o600] and flock_calls == [True] and len(closed_fds) == 1

    flock_ok: list[bool] = []
    closed_ok: list[int] = []
    with monkeypatch.context() as mp:
        mp.setattr(dv.os, "close", lambda fd: closed_ok.append(fd) or orig_close(fd))
        mp.setattr(dv, "_flock_op", lambda fd, lk: flock_ok.append(lk))
        with dv.host_heavy_lock(lp2):
            pass
        assert flock_ok == [True, False] and len(closed_ok) == 1
        flock_ok.clear()
        closed_ok.clear()
        with pytest.raises(RuntimeError):
            with dv.host_heavy_lock(lp2):
                raise RuntimeError("boom")
        assert flock_ok == [True, False] and len(closed_ok) == 1

    with monkeypatch.context() as mp:
        orig_sym = Path.is_symlink
        mp.setattr(Path, "is_symlink", lambda self: True if self.name == "sym.lock" else orig_sym(self))
        with pytest.raises(dv.DockerVerifyError) as e_ls:
            with dv.host_heavy_lock(tmp_path / "sym.lock"):
                pass
        assert e_ls.value.reason_code == "DOCKER_UNSAFE_MOUNT" and e_ls.value.exit_code == 2


def test_fast_unit_option_a_mounts_readonly_and_missing_output_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Slip #12 + A12 + container edge paths + ap integration."""
    calls: list[list[str]] = []
    create_cmds: list[list[str]] = []
    in_f = tmp_path / "in.bin"
    in_f.write_bytes(b"hello")
    wd = tmp_path / "nested_w" / "w1"
    dst_d = tmp_path / "nested_d" / "dst"
    res = dv.run_isolated_container(
        docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=wd, timeout=90.0,
        in_files=[(in_f, "in.bin")], required_outputs=["out.json"], out_dir_dest=dst_d,
        deps_volume="deps_v", cpus=4, host_lock_path=tmp_path / "l1.lock",
        runner_fn=_make_fake_runner(
            call_log=calls, create_cmds=create_cmds, create_out_files={"out.json": "{}"},
            start_res=(None, False, None, "ok"), inspect_res=(0, False, None, 'warn\n{"OOMKilled": false}'),
        ),
        wall_fn=lambda: 1700000000.0,
    )
    assert res["rc"] == 0 and Path(res["outputs"]["out.json"]).is_file()
    assert len(res["container_name"].rsplit("-", 1)[-1]) == 8
    sess_lbl = [a for a in create_cmds[0] if a.startswith("hhai.session=")][0]
    assert len(sess_lbl.rsplit("-", 1)[-1]) == 8
    assert not any(c[:2] == ["docker", "cp"] for c in calls)
    cc = " ".join(create_cmds[0])
    assert "--read-only" in create_cmds[0] and "--cpus=4" in create_cmds[0] and "--cpuset-cpus=0,1" not in create_cmds[0]
    assert "type=bind" in cc and "readonly" in cc and "target=/work_out" in cc and "target=/opt/deps,readonly" in cc

    # Default wall_fn=None uses time.time, clock_skew_sec rounds to 3 decimals, pre-create error does NOT docker rm -f
    with monkeypatch.context() as mp:
        mp.setattr(dv.time, "time", iter([1700000000.0, 1700000002.12349, 1700000002.2, 1700000002.2]).__next__)
        r_wf = dv.run_isolated_container(
            docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "wwf", timeout=90.0,
            host_lock_path=tmp_path / "lwf.lock",
            runner_fn=_make_fake_runner(clock_res=(0, False, None, "1700000001\n")),
        )
        assert r_wf["clock_skew_sec"] == 1.123
    pre_calls: list[list[str]] = []
    with pytest.raises(dv.DockerVerifyError) as e_pre:
        dv.run_isolated_container(
            docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "wpre", timeout=90.0,
            host_lock_path=tmp_path / "lpre.lock",
            runner_fn=_make_fake_runner(call_log=pre_calls, clock_res=(0, False, None, "1700000099\n")),
            wall_fn=lambda: 1700000000.0,
        )
    assert e_pre.value.reason_code == "DOCKER_CLOCK_SKEW" and not any(c[:2] == ["docker", "rm"] for c in pre_calls)

    # Re-running with already-existing work_dir & out_dir_dest + default cpus=2 + explicit session_id + rc=2
    c2: list[list[str]] = []
    r2 = dv.run_isolated_container(
        docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=wd, timeout=90.0,
        session_id="my-sess-42", required_outputs=["out.json"], out_dir_dest=dst_d, host_lock_path=tmp_path / "l1b.lock",
        runner_fn=_make_fake_runner(create_cmds=c2, create_out_files={"out.json": "{}"}),
        wall_fn=lambda: 1700000000.0,
    )
    assert "--cpuset-cpus=0,1" in c2[0] and "hhai.session=my-sess-42" in c2[0] and r2["rc"] == 0
    r_rc2 = dv.run_isolated_container(
        docker_ref="sha256:" + "a" * 64, sh_cmd="false", work_dir=wd, timeout=90.0,
        host_lock_path=tmp_path / "l1c.lock",
        runner_fn=_make_fake_runner(start_res=(2, False, None, "err2")),
        wall_fn=lambda: 1700000000.0,
    )
    assert r_rc2["rc"] == 2

    def _bad_cr_runner(bad_r):
        def _fn(c, w, to):
            if c[:2] == ["docker", "info"]:
                return (0, False, None, "29.1")
            if c[:2] == ["docker", "image"]:
                return (0, False, None, "sha256:" + "a" * 64)
            if c[:2] == ["docker", "ps"]:
                return (0, False, None, "")
            if c[:2] == ["docker", "run"]:
                return (0, False, None, "1700000000\n")
            return bad_r
        return _fn

    for bad_cr in ((1, False, None, "bad"), (0, True, None, "to"), (0, False, "err", "e")):
        with pytest.raises(dv.DockerVerifyError) as e_cr:
            dv.run_isolated_container(
                docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "wcr", timeout=90.0,
                host_lock_path=tmp_path / "lcr.lock", runner_fn=_bad_cr_runner(bad_cr), wall_fn=lambda: 1700000000.0,
            )
        assert e_cr.value.reason_code == "DOCKER_UNAVAILABLE"

    with pytest.raises(dv.DockerVerifyError) as e_se:
        dv.run_isolated_container(
            docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "wse", timeout=90.0,
            host_lock_path=tmp_path / "lse.lock",
            runner_fn=_make_fake_runner(start_res=(0, False, "boom", "")),
            wall_fn=lambda: 1700000000.0,
        )
    assert e_se.value.reason_code == "DOCKER_TIMEOUT"

    for bad_insp in ((0, True, None, "{}"), (0, False, "e", "{}")):
        with pytest.raises(dv.DockerVerifyError) as e_bi:
            dv.run_isolated_container(
                docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "wbi", timeout=90.0,
                host_lock_path=tmp_path / "lbi.lock",
                runner_fn=_make_fake_runner(inspect_res=bad_insp),
                wall_fn=lambda: 1700000000.0,
            )
        assert e_bi.value.reason_code == "DOCKER_PROBE_FAILED"

    with pytest.raises(dv.DockerVerifyError) as e_out:
        dv.run_isolated_container(
            docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "w2", timeout=90.0,
            required_outputs=["missing.json"], host_lock_path=tmp_path / "l2.lock",
            runner_fn=_make_fake_runner(), wall_fn=lambda: 1700000000.0,
        )
    assert e_out.value.reason_code == "DOCKER_OUTPUT_MISSING"

    with monkeypatch.context() as mp:
        orig_sym = Path.is_symlink
        mp.setattr(Path, "is_symlink", lambda self: True if self.name == "out.json" else orig_sym(self))
        with pytest.raises(dv.DockerVerifyError) as e_osym:
            dv.run_isolated_container(
                docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "wsym", timeout=90.0,
                required_outputs=["out.json"], host_lock_path=tmp_path / "lsym.lock",
                runner_fn=_make_fake_runner(create_out_files={"out.json": "{}"}),
                wall_fn=lambda: 1700000000.0,
            )
        assert e_osym.value.reason_code == "DOCKER_OUTPUT_MISSING"

    with monkeypatch.context() as mp:
        seen_rb: list[tuple[Any, ...]] = []
        mp.setattr(dv.bounded_process, "run_bounded", lambda cmd, cwd, to, merge_stderr=False: seen_rb.append((cmd, cwd, to, merge_stderr)) or ap.bounded_process.BoundedResult(0, False, None, b"ok\n", b"", "NOT_NEEDED"))
        assert dv.default_runner(["echo"], ".", 5.0) == (0, False, None, "ok\n")
        assert seen_rb == [(["echo"], ".", 5.0, True)]

    # aud_pipeline Option A integration coverage (fast single-module test for mutation budget)
    cap_run: list[dict[str, Any]] = []
    monkeypatch.setattr(dv, "run_isolated_container", lambda **kw: cap_run.append(kw) or {"rc": 0, "stdout": "", "container_name": "c", "image_id": "sha256:" + "b" * 64})
    ap._docker_run_isolated(docker_ref="repo/img@sha256:" + "d" * 64, sh_cmd="true", work_dir=tmp_path, timeout=90.0, expected_image_id="sha256:" + "e" * 64)
    assert cap_run[0]["cpus"] == 2 and cap_run[0]["expected_image_id"] == "sha256:" + "e" * 64

    git_cmds: list[list[str]] = []
    monkeypatch.setattr(ap, "_clone_isolated", lambda r, dst, td, c, m: Path(dst).mkdir(parents=True, exist_ok=True))
    def _fake_dar_git(repo, args, timeout=120.0):
        cmd_list = list(args)
        git_cmds.append(cmd_list)
        if cmd_list[:2] == ["rev-parse", "--is-shallow-repository"]:
            return b"false\n"
        if cmd_list[:2] == ["rev-parse", "HEAD"]:
            return ("1" * 40 + "\n").encode("utf-8")
        if cmd_list[:2] == ["rev-list", "--count"]:
            return b"3\n"
        return b""

    monkeypatch.setattr(ap, "_run_git_bounded", _fake_dar_git)
    monkeypatch.setattr(ap, "_docker_run_isolated", lambda **kw: (kw["out_dir_dest"].mkdir(parents=True, exist_ok=True) or (kw["out_dir_dest"] / "env_matrix_result.json").write_bytes(b"{}")) if kw.get("out_dir_dest") else None or {"rc": 0, "stdout": "ok\n", "container_name": "c", "image_id": "sha256:" + "b" * 64})
    dar_calls: list[dict[str, Any]] = []
    def _fake_dar_ctr(**kw):
        dar_calls.append(kw)
        if kw.get("out_dir_dest") is not None:
            kw["out_dir_dest"].mkdir(parents=True, exist_ok=True)
            (kw["out_dir_dest"] / "env_matrix_result.json").write_bytes(b'{"rc":0}')
        return {"rc": 0, "stdout": "ok\n", "container_name": "c", "image_id": "sha256:" + "b" * 64}
    monkeypatch.setattr(ap, "_docker_run_isolated", _fake_dar_ctr)
    monkeypatch.setattr(ap.time, "monotonic", iter([10.0, 10.1234, 20.0, 20.1234, 25.0, 25.1234]).__next__)

    d1 = ap._docker_archive_and_run(
        repo_p=tmp_path, base_oid="1" * 40, patch_path=None,
        docker_info={"ref": "sha256:" + "a" * 64, "image_id": None, "repo_digest": None},
        test_targets=["scripts/tests/t.py"], docker_timeout=90.0, host_tested_tree_oid="2" * 40,
    )
    assert d1["elapsed_sec"] == 0.123 and d1["docker_image_digest"] == "sha256:" + "b" * 64 and "env_matrix_result_json" not in d1
    assert dar_calls[0]["out_dir_dest"] is None and dar_calls[0]["required_outputs"] == [] and "exec env -i" in dar_calls[0]["sh_cmd"]
    assert ["rev-parse", "--is-shallow-repository"] in git_cmds
    assert ["checkout", "-q", "-B", "main", "1" * 40] in git_cmds
    assert any(c[:2] == ["bundle", "create"] and "HEAD" in c and "refs/heads/main" in c for c in git_cmds)
    assert not any(c[:1] == ["apply"] or c[:1] == ["commit"] for c in git_cmds)
    assert dar_calls[0]["in_files"][0][1] == "repo.bundle"
    assert all(tok in dar_calls[0]["sh_cmd"] for tok in ("TREE_OID_MISMATCH", "HEAD_OID_MISMATCH", "COMMIT_COUNT_MISMATCH", "AUDITED_TAG_COUNT_MISMATCH"))
    art_nested = tmp_path / "p1" / "p2" / "res.json"
    d2 = ap._docker_archive_and_run(
        repo_p=tmp_path, base_oid="1" * 40, patch_path=None,
        docker_info={"ref": "repo/img@sha256:" + "a" * 64, "image_id": None, "repo_digest": "repo/img@sha256:" + "a" * 64},
        test_targets=["scripts/tests/t.py"], docker_timeout=90.0, host_tested_tree_oid="2" * 40,
        docker_artifact_json_out=art_nested,
    )
    assert d2["elapsed_sec"] == 0.123 and d2["docker_image_digest"] == "repo/img@sha256:" + "a" * 64 and art_nested.is_file() and d2["env_matrix_result_json"] == str(art_nested)
    assert dar_calls[1]["out_dir_dest"] is not None and dar_calls[1]["required_outputs"] == ["env_matrix_result.json"] and "/work_out/env_matrix_result.json" in dar_calls[1]["sh_cmd"]
    ap._docker_archive_and_run(
        repo_p=tmp_path, base_oid="1" * 40, patch_path=None,
        docker_info={"ref": "sha256:" + "a" * 64, "image_id": None, "repo_digest": None},
        test_targets=["scripts/tests/t.py"], docker_timeout=90.0, host_tested_tree_oid="2" * 40,
        docker_artifact_json_out=art_nested,
    )

    dso_calls: list[dict[str, Any]] = []
    def _fake_dso(**kw):
        dso_calls.append(kw)
        kw["out_dir_dest"].mkdir(parents=True, exist_ok=True)
        (kw["out_dir_dest"] / "dso_out.json").write_bytes(b'{"overall_status":"VERIFIED","canonical_sha256":"c","content_canonical_sha256":"cc","mutation":{"summary":{"survived":0,"caught_timeout":0}}}')
        return {"rc": 0, "stdout": "", "container_name": "d"}
    monkeypatch.setattr(ap, "_docker_run_isolated", _fake_dso)
    monkeypatch.setattr(ap.time, "monotonic", iter([30.0, 30.1234, 40.0, 40.1234]).__next__)
    oz = tmp_path / "p.zip"; oz.write_bytes(b"PK")
    tm = tmp_path / "tm.json"; tm.write_bytes(b"{}")
    ac = tmp_path / "ac.json"; ac.write_bytes(b"{}")
    dj = tmp_path / "d1" / "d2" / "out.json"
    r_dso = ap._run_docker_dso_verify(
        repo_p=tmp_path, base_oid="1" * 40, out_zip=oz,
        docker_info={"ref": "sha256:" + "a" * 64}, dso_timeout=90.0,
        test_map_path=tm, accept_path=ac, out_json_path=dj,
    )
    assert r_dso["elapsed_sec"] == 0.123 and dj.is_file()
    assert "--test-map /work_in/test_map.json" in dso_calls[0]["sh_cmd"] and "--accept /work_in/accept.json" in dso_calls[0]["sh_cmd"]
    assert [n for _, n in dso_calls[0]["in_files"]] == ["base.bundle", "pack.zip", "test_map.json", "accept.json"]
    ap._run_docker_dso_verify(
        repo_p=tmp_path, base_oid="1" * 40, out_zip=oz,
        docker_info={"ref": "sha256:" + "a" * 64}, dso_timeout=90.0, out_json_path=dj,
    )
    with monkeypatch.context() as mp:
        mp.setattr(ap, "_run_host_dso_verify_unlocked", lambda **kw: {"ok": 42})
        assert ap._run_host_dso_verify(repo_p=tmp_path, out_zip=oz, dso_timeout=60.0) == {"ok": 42}


def test_fast_unit_slip1_busy_bench_containers() -> None:
    """Slip #1 + A1: non-bench hhai-dashboard allowed; hhai.bench=1 or bench prefix -> DOCKER_VERIFY_BUSY."""
    dv.check_busy_bench_containers(lambda c, w, to: (0, False, None, "\n9f\t/hhai-dashboard\t\n23\thhai-hub\t0\n"))
    for line in (
        "1a\t/custom_worker\t1\n",
        "2b\t/hhai-ctr-123\t\n",
        "3c\thhai-dso-9\t\n",
        "4d\thhai-envm-1\t\n",
        "5e\thhai-bench-2\t\n",
    ):
        with pytest.raises(dv.DockerVerifyError) as exc:
            dv.check_busy_bench_containers(lambda c, w, to, l=line: (0, False, None, l))
        assert exc.value.reason_code == "DOCKER_VERIFY_BUSY" and exc.value.exit_code == 1
    for bad in ((1, False, None, "err"), (0, True, None, ""), (0, False, "enoent", "")):
        with pytest.raises(dv.DockerVerifyError) as e_p:
            dv.check_busy_bench_containers(lambda c, w, to, b=bad: b)
        assert e_p.value.reason_code == "DOCKER_PROBE_FAILED" and e_p.value.exit_code == 3


def test_fast_unit_slip2_sweep_stale_bench_containers() -> None:
    """Slip #2 + A2: sweep ONLY hhai.bench=1 own session, >7200s, or invalid started; keep active & unlabeled."""
    rm_ids: list[str] = []
    ps_rows = "\n".join([
        "",
        "c_own\thhai-ctr-1\trunning\t1\tsess-me\t1700000000",
        "c_stale\thhai-dso-2\texited\t1\tsess-other\t1699992799",
        "c_bad_ts\thhai-ctr-3\texited\t1\tsess-other\tabc",
        "c_no_ts\thhai-ctr-4\texited\t1\tsess-other\t",
        "c_active\thhai-ctr-5\trunning\t1\tsess-other\t1699992800",
        "c_unlbl\thhai-ctr-6\trunning\t\tsess-me\t100",
        "\thhai-ctr-nocid\texited\t1\tsess-me\t100",
    ])

    def _sweep_run(c, w, to):
        if c[:3] == ["docker", "ps", "-a"]:
            return (0, False, None, ps_rows)
        if c[:2] == ["docker", "rm"]:
            rm_ids.append(c[-1])
            return (0, False, None, c[-1])
        return (0, False, None, "")

    removed = dv.sweep_stale_bench_containers(_sweep_run, session_id="sess-me", now_epoch=1700000000.0)
    assert removed == ["c_own", "c_stale", "c_bad_ts", "c_no_ts"] and rm_ids == ["c_own", "c_stale", "c_bad_ts", "c_no_ts"]
    for bad in ((1, False, None, "ps_err"), (0, True, None, ""), (0, False, "e", "")):
        with pytest.raises(dv.DockerVerifyError) as e_ps:
            dv.sweep_stale_bench_containers(lambda c, w, to, b=bad: b, session_id="s", now_epoch=100.0)
        assert e_ps.value.reason_code == "DOCKER_PROBE_FAILED"
    for rm_bad in ((1, False, None, "rm_err"), (0, True, None, ""), (0, False, "e", "")):
        with pytest.raises(dv.DockerVerifyError) as e_rm:
            dv.sweep_stale_bench_containers(
                lambda c, w, to, b=rm_bad: (0, False, None, "c1\tn\trunning\t1\ts\t1") if c[:2] == ["docker", "ps"] else b,
                session_id="s", now_epoch=100.0,
            )
        assert e_rm.value.reason_code == "DOCKER_PROBE_FAILED"


def test_fast_unit_c1_sweep_runs_before_busy_check(tmp_path: Path) -> None:
    """C1 + A_C1_ORDER: running stale (>7200s) hhai.bench=1 orphan is swept BEFORE #1 busy check."""
    state = {"rows": [("c_stale_run", "hhai-ctr-old", "running", "1", "other-sess", "1699992799")]}
    cmds: list[list[str]] = []

    def _c1_runner(c, w, to):
        cmds.append(list(c))
        if c[:2] == ["docker", "info"]:
            return (0, False, None, "29.10.1")
        if c[:3] == ["docker", "image", "inspect"]:
            return (0, False, None, "sha256:" + "a" * 64)
        if c[:3] == ["docker", "ps", "-a"]:
            return (0, False, None, "\n".join("\t".join(r) for r in state["rows"]))
        if c[:2] == ["docker", "ps"]:
            return (0, False, None, "\n".join(f"{r[0]}\t{r[1]}\t{r[3]}" for r in state["rows"] if r[2] == "running"))
        if c[:2] == ["docker", "rm"]:
            state["rows"] = [r for r in state["rows"] if r[0] != c[-1]]
            return (0, False, None, c[-1])
        if c[:2] == ["docker", "run"]:
            return (0, False, None, "1700000000\n")
        if c[:2] == ["docker", "create"]:
            out_dir = Path([a for a in c if "target=/work_out" in a][0].split("source=", 1)[1].split(",", 1)[0])
            (out_dir / "_probe_metrics.json").write_bytes(b'{"memory_events":{"oom_kill":0}}')
            return (0, False, None, "cid")
        if c[:2] == ["docker", "inspect"]:
            return (0, False, None, '{"OOMKilled": false}')
        return (0, False, None, "")

    res = dv.run_isolated_container(
        docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "wc1a", timeout=90.0,
        session_id="my-sess", host_lock_path=tmp_path / "lc1a.lock", runner_fn=_c1_runner, wall_fn=lambda: 1700000000.0,
    )
    assert res["rc"] == 0 and state["rows"] == []
    ps_a_idx = next(i for i, c in enumerate(cmds) if c[:3] == ["docker", "ps", "-a"])
    ps_idx = next(i for i, c in enumerate(cmds) if c[:2] == ["docker", "ps"] and "-a" not in c)
    assert ps_a_idx < ps_idx

    # Active (<= 7200s) other-session running container is NOT swept and blocks via DOCKER_VERIFY_BUSY
    state["rows"] = [("c_active_run", "hhai-ctr-act", "running", "1", "other-sess", "1699999400")]
    with pytest.raises(dv.DockerVerifyError) as e_act:
        dv.run_isolated_container(
            docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "wc1b", timeout=90.0,
            session_id="my-sess", host_lock_path=tmp_path / "lc1b.lock", runner_fn=_c1_runner, wall_fn=lambda: 1700000000.0,
        )
    assert e_act.value.reason_code == "DOCKER_VERIFY_BUSY" and len(state["rows"]) == 1


def test_fast_unit_slip3_clock_skew_fails_closed() -> None:
    """Slip #3 + A3: interval clock skew <= 5.0s passes even under slow cold start; > 5.0s or probe error fails."""
    t_slow = iter([1000.0, 1012.0]).__next__
    assert dv.check_container_clock_skew("img", lambda c, w, to: (0, False, None, "1006\n"), wall_fn=t_slow) == 0.0
    assert dv.check_container_clock_skew("img", lambda c, w, to: (0, False, None, "1005\n"), wall_fn=iter([1000.0, 1000.0]).__next__) == 5.0
    seen_cmd: list[list[str]] = []
    assert dv.check_container_clock_skew("img", lambda c, w, to: seen_cmd.append(list(c)) or (0, False, None, "1003\n"), wall_fn=iter([1000.0, 1000.0]).__next__, session_id="s-clk") == 3.0
    assert "--rm" in seen_cmd[0] and "--network=none" in seen_cmd[0] and "hhai.bench=1" in seen_cmd[0] and "hhai.session=s-clk" in seen_cmd[0]
    assert seen_cmd[0][seen_cmd[0].index("--user") + 1] == "1000:1000"
    for ctr_out, wt in (("1060\n", (1000.0, 1000.0)), ("994\n", (1000.0, 1000.0))):
        with pytest.raises(dv.DockerVerifyError) as exc:
            dv.check_container_clock_skew("img", lambda c, w, to, o=ctr_out: (0, False, None, o), wall_fn=iter(wt).__next__)
        assert exc.value.reason_code == "DOCKER_CLOCK_SKEW" and exc.value.exit_code == 1
    for bad in ((1, False, None, "1000"), (0, True, None, "1000"), (0, False, "e", "1000"), (0, False, None, "not-int"), (0, False, None, "")):
        with pytest.raises(dv.DockerVerifyError) as e_p:
            dv.check_container_clock_skew("img", lambda c, w, to, b=bad: b, wall_fn=lambda: 1000.0)
        assert e_p.value.reason_code == "DOCKER_PROBE_FAILED" and e_p.value.exit_code == 3


def test_fast_unit_c4a_host_executor_busy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C4(a) + A_C4A: host executor guard across Windows/POSIX /proc/ps, run_isolated_container & _run_host_dso_verify."""
    win_out = "111\tC:\\py.exe scripts\\batch_runner.py run\nnotint\tbad\n999\n222\tpython scripts/tests/test_batch_runner.py\n"
    assert ORIG_LIST_HOST_PROCS(is_windows=True, runner_fn=lambda c, w, to: (0, False, None, win_out)) == [
        (111, "C:\\py.exe scripts\\batch_runner.py run"), (222, "python scripts/tests/test_batch_runner.py"),
    ]
    for bad in ((1, False, None, "fail"), (0, True, None, ""), (0, False, "e", "")):
        with pytest.raises(dv.DockerVerifyError) as ew:
            ORIG_LIST_HOST_PROCS(is_windows=True, runner_fn=lambda c, w, to, b=bad: b)
        assert ew.value.reason_code == "DOCKER_PROBE_FAILED"

    proc_dir = tmp_path / "proc"
    (proc_dir / "333").mkdir(parents=True)
    (proc_dir / "333" / "cmdline").write_bytes(b"python3\x00scripts/prompt_intake.py\x00")
    (proc_dir / "notnum").mkdir()
    (proc_dir / "444").mkdir()  # missing cmdline triggers OSError -> tolerated
    assert ORIG_LIST_HOST_PROCS(is_windows=False, proc_root=proc_dir) == [(333, "python3 scripts/prompt_intake.py")]
    with monkeypatch.context() as mp:
        mp.setattr(dv.os, "name", "nt")
        assert ORIG_LIST_HOST_PROCS(runner_fn=lambda c, w, to: (0, False, None, win_out) if c[0] == "powershell.exe" else (1, False, None, ""))[0][0] == 111
        mp.setattr(dv.os, "name", "posix")
        assert ORIG_LIST_HOST_PROCS(proc_root=proc_dir) == [(333, "python3 scripts/prompt_intake.py")]

    ps_out = "  555 python3 -B scripts/batch_runner.py run\n  bad x\n"
    assert ORIG_LIST_HOST_PROCS(is_windows=False, proc_root=tmp_path / "no_proc", runner_fn=lambda c, w, to: (0, False, None, ps_out)) == [
        (555, "python3 -B scripts/batch_runner.py run"),
    ]
    for ps_bad in ((1, False, None, "err"), (0, True, None, "ok"), (0, False, "e", "ok")):
        with pytest.raises(dv.DockerVerifyError) as eps:
            ORIG_LIST_HOST_PROCS(is_windows=False, proc_root=tmp_path / "no_proc", runner_fn=lambda c, w, to, b=ps_bad: b)
        assert eps.value.reason_code == "DOCKER_PROBE_FAILED"

    with monkeypatch.context() as mp:
        mp.setattr(dv, "list_host_processes", lambda **kw: [(os.getpid(), "python scripts/batch_runner.py"), (901, "pytest scripts/tests/test_batch_runner.py"), (902, "pytest scripts/tests/test_prompt_intake.py")])
        dv.check_host_executor_busy()
    dv.check_host_executor_busy(proc_list_fn=lambda: [(99, "python scripts/batch_runner.py")], current_pid=99)

    for bad_cmd in ("python scripts/batch_runner.py run", "C:\\x\\py.exe prompt_intake.py --file a"):
        with pytest.raises(dv.DockerVerifyError) as e_bus:
            dv.check_host_executor_busy(proc_list_fn=lambda bc=bad_cmd: [(1, "python self"), (999999, bc)], current_pid=1)
        assert e_bus.value.reason_code == "HOST_EXECUTOR_BUSY" and e_bus.value.exit_code == 1
        with pytest.raises(dv.DockerVerifyError) as e_ctr:
            dv.run_isolated_container(
                docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "wc4", timeout=90.0,
                host_lock_path=tmp_path / "lc4.lock", proc_list_fn=lambda bc=bad_cmd: [(os.getpid(), "python self"), (999999, bc)],
            )
        assert e_ctr.value.reason_code == "HOST_EXECUTOR_BUSY"
        with pytest.raises(ap.PipelineError) as e_hdso:
            ap._run_host_dso_verify(repo_p=tmp_path, out_zip=tmp_path / "x.zip", dso_timeout=60.0, proc_list_fn=lambda bc=bad_cmd: [(os.getpid(), "python self"), (999999, bc)])
        assert e_hdso.value.reason_code == "HOST_EXECUTOR_BUSY"


def test_fast_unit_nb1_lock_body_oserror_propagates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """NB #1 + A_NB1: OSError/FileNotFoundError inside with host_heavy_lock propagates untouched & releases lock."""
    lp = tmp_path / "nb1.lock"
    ops: list[bool] = []
    orig_flock = dv._flock_op
    with monkeypatch.context() as mp:
        mp.setattr(dv, "_flock_op", lambda fd, lk: (ops.append(lk), orig_flock(fd, lk))[-1])
        with pytest.raises(FileNotFoundError, match="copy failed: no such file"):
            with dv.host_heavy_lock(lp):
                raise FileNotFoundError("copy failed: no such file")
    assert ops == [True, False]
    with dv.host_heavy_lock(lp):
        with pytest.raises(dv.DockerVerifyError) as e_busy:
            with dv.host_heavy_lock(lp):
                pass
        assert e_busy.value.reason_code == "HOST_HEAVY_VERIFY_BUSY"


def test_fast_unit_obs1_run_dir_auto_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """OBS #1 + A_OBS1: clean run_dir on out_dir_dest, empty required_outputs, or error; keep when out_dir_dest=None & required_outputs."""
    w = tmp_path / "wobs"
    # 1. out_dir_dest provided -> cleaned up
    r1 = dv.run_isolated_container(
        docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=w, timeout=90.0,
        required_outputs=["a.json"], out_dir_dest=tmp_path / "dst1", host_lock_path=tmp_path / "lo1.lock",
        runner_fn=_make_fake_runner(create_out_files={"a.json": "{}"}), wall_fn=lambda: 1700000000.0,
    )
    assert not Path(r1["out_dir"]).parent.exists()
    # 2. required_outputs empty -> cleaned up
    r2 = dv.run_isolated_container(
        docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=w, timeout=90.0,
        required_outputs=[], out_dir_dest=None, host_lock_path=tmp_path / "lo2.lock",
        runner_fn=_make_fake_runner(), wall_fn=lambda: 1700000000.0,
    )
    assert not Path(r2["out_dir"]).parent.exists()
    # 3. failure path -> cleaned up with ignore_errors=True so OSError never masks original DockerVerifyError
    w_err = tmp_path / "werr"
    seen_ig: list[bool] = []
    orig_rmtree = dv.shutil.rmtree
    with monkeypatch.context() as mp:
        def _chk_rm(p, ignore_errors=False):
            seen_ig.append(ignore_errors)
            if not ignore_errors:
                raise OSError("masked")
            orig_rmtree(p, ignore_errors=True)
        mp.setattr(dv.shutil, "rmtree", _chk_rm)
        with pytest.raises(dv.DockerVerifyError) as e_obs:
            dv.run_isolated_container(
                docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=w_err, timeout=90.0,
                required_outputs=["missing.json"], out_dir_dest=None, host_lock_path=tmp_path / "lo3.lock",
                runner_fn=_make_fake_runner(), wall_fn=lambda: 1700000000.0,
            )
    assert e_obs.value.reason_code == "DOCKER_OUTPUT_MISSING" and seen_ig == [True] and list(w_err.glob("hhai-run-*")) == []
    # 4. out_dir_dest=None + non-empty required_outputs -> preserved so caller can read output
    r4 = dv.run_isolated_container(
        docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=w, timeout=90.0,
        required_outputs=["keep.json"], out_dir_dest=None, host_lock_path=tmp_path / "lo4.lock",
        runner_fn=_make_fake_runner(create_out_files={"keep.json": "{}"}), wall_fn=lambda: 1700000000.0,
    )
    assert Path(r4["outputs"]["keep.json"]).is_file()
    shutil.rmtree(Path(r4["out_dir"]).parent)


def test_fast_unit_slip10_docker_verify_all_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Slip #10 + R2 + A10: validate_verify_all_result, build_verify_all_sh & _env_matrix_exec docker-verify-all."""
    sh_seq = dv.build_verify_all_sh(host_tested_tree_oid="a" * 40, tracks=[("nvmrc", "24.21.0", "/opt/node-nvmrc/bin")], verify_mode="sequential")
    sh_grp = dv.build_verify_all_sh(host_tested_tree_oid="a" * 40, tracks=[("lts", "26.13.0", "/opt/node-lts/bin")], verify_mode="grouped")
    assert "python3 -c" in sh_seq and "python3 -c" in sh_grp and sh_seq != sh_grp

    rj = tmp_path / "res.json"
    base_doc = {
        "schema_version": 1, "verify_mode": "sequential", "tested_tree_oid": "a" * 40,
        "runs": [
            {"track": "nvmrc", "expected_node_version": "24.21.0", "actual_node_version": "v24.21.0", "rc": 0, "attempt_count": 1, "has_all_5_gates_passed": True, "has_gate4_groups_pass": False, "pytest_summary": {"passed": 4101, "skipped": 28, "failed": 0, "errors": 0, "webapp_passed": 13, "reason": "parsed"}, "pytest_summary_reason": "parsed"},
            {"track": "lts", "expected_node_version": "26.13.0", "actual_node_version": "v26.13.0", "rc": 0, "attempt_count": 1, "has_all_5_gates_passed": True, "has_gate4_groups_pass": False, "pytest_summary": None, "pytest_summary_reason": "unparsed"},
        ],
    }
    rj.write_bytes(json.dumps(base_doc).encode("utf-8"))
    v_ok = dv.validate_verify_all_result(rj, expected_tracks=[("nvmrc", "24.21.0"), ("lts", "26.13.0")], verify_mode="sequential")
    assert v_ok["runs"][0]["pytest_summary"]["passed"] == 4101 and v_ok["runs"][1]["pytest_summary"] is None

    # R2: grouped requires GATE4_GROUPS_RESULT status=PASS; missing ALL 5 GATES PASSED even when rc=0 fails
    rj.write_bytes(json.dumps({**base_doc, "runs": [{**base_doc["runs"][0], "has_all_5_gates_passed": False}]}).encode("utf-8"))
    with pytest.raises(dv.DockerVerifyError) as e_mk:
        dv.validate_verify_all_result(rj, expected_tracks=[("nvmrc", "24.21.0")], verify_mode="sequential")
    assert e_mk.value.reason_code == "DOCKER_VERIFY_ALL_MARKER_MISSING" and e_mk.value.exit_code == 1

    rj.write_bytes(json.dumps({**base_doc, "runs": [{**base_doc["runs"][0], "has_gate4_groups_pass": False}]}).encode("utf-8"))
    with pytest.raises(dv.DockerVerifyError) as e_gm:
        dv.validate_verify_all_result(rj, expected_tracks=[("nvmrc", "24.21.0")], verify_mode="grouped")
    assert e_gm.value.reason_code == "DOCKER_VERIFY_ALL_MARKER_MISSING"

    for bad_run, exp_code in (
        ({**base_doc["runs"][0], "rc": 1}, "DOCKER_VERIFY_ALL_FAILED"),
        ({**base_doc["runs"][0], "attempt_count": 2}, "DOCKER_VERIFY_ALL_FAILED"),
        ({**base_doc["runs"][0], "actual_node_version": "v99.0.0"}, "DOCKER_VERIFY_ALL_FAILED"),
        ({**base_doc["runs"][0], "track": "wrong"}, "DOCKER_VERIFY_ALL_FAILED"),
    ):
        rj.write_bytes(json.dumps({**base_doc, "runs": [bad_run]}).encode("utf-8"))
        with pytest.raises(dv.DockerVerifyError) as e_br:
            dv.validate_verify_all_result(rj, expected_tracks=[("nvmrc", "24.21.0")], verify_mode="sequential")
        assert e_br.value.reason_code == exp_code

    rj.write_bytes(json.dumps({**base_doc, "runs": []}).encode("utf-8"))
    with pytest.raises(dv.DockerVerifyError) as e_len:
        dv.validate_verify_all_result(rj, expected_tracks=[("nvmrc", "24.21.0")], verify_mode="sequential")
    assert e_len.value.reason_code == "DOCKER_VERIFY_ALL_FAILED"

    for bad_doc in (b"{bad", json.dumps({"schema_version": 2, "runs": []}).encode("utf-8"), json.dumps({"schema_version": 1, "runs": "bad"}).encode("utf-8")):
        rj.write_bytes(bad_doc)
        with pytest.raises(dv.DockerVerifyError) as e_cor:
            dv.validate_verify_all_result(rj, expected_tracks=[("nvmrc", "24.21.0")], verify_mode="sequential")
        assert e_cor.value.reason_code == "DOCKER_PROBE_FAILED"

    rj.write_bytes(json.dumps(base_doc).encode("utf-8"))
    with monkeypatch.context() as mp:
        orig_sym = Path.is_symlink
        mp.setattr(Path, "is_symlink", lambda self: True if self == rj else orig_sym(self))
        with pytest.raises(dv.DockerVerifyError) as e_sym:
            dv.validate_verify_all_result(rj, expected_tracks=[("nvmrc", "24.21.0")], verify_mode="sequential")
        assert e_sym.value.reason_code == "DOCKER_PROBE_FAILED"

    # CLI parser contract + Non-docker-verify-all --tests check
    with pytest.raises(SystemExit):
        ap.build_parser().parse_args(["env-matrix", "--repo", "."])
    ns_hl = ap.build_parser().parse_args(["env-matrix", "--repo", ".", "--mode", "docker-verify-all", "--host-lock-path", str(tmp_path / "hl.lock")])
    assert ns_hl.host_lock_path == str(tmp_path / "hl.lock")

    em_tmp = ("C:\\t\\em10" if os.name == "nt" else "/tmp/em10")
    repo_fake = tmp_path / "repo10"
    (repo_fake / "scripts").mkdir(parents=True)
    shutil.copy2(REPO_ROOT / ".nvmrc", repo_fake / ".nvmrc")
    shutil.copy2(REPO_ROOT / ".node-lts-version", repo_fake / ".node-lts-version")
    shutil.copy2(REPO_ROOT / "scripts/verify-runner-image-manifest.json", repo_fake / "scripts/verify-runner-image-manifest.json")
    img_id = json.loads((repo_fake / "scripts/verify-runner-image-manifest.json").read_text(encoding="utf-8"))["verify_runner"]["image_id"]

    with monkeypatch.context() as mp:
        git_logs: list[list[str]] = []
        mp.setattr(ap, "_run_git_bounded", lambda r, args, timeout=120.0: (git_logs.append(list(args)), ("1" * 40 + "\n").encode("utf-8"))[-1])
        mp.setattr(ap, "compute_tested_tree_oid", lambda r, b, p: ("2" * 40, "2" * 40))
        def _fake_clone(r, dst, td, c, m):
            Path(dst).mkdir(parents=True, exist_ok=True)
            shutil.copy2(repo_fake / ".nvmrc", Path(dst) / ".nvmrc")
            shutil.copy2(repo_fake / ".node-lts-version", Path(dst) / ".node-lts-version")
        mp.setattr(ap, "_clone_isolated", _fake_clone)

        ns_no_t = ap.build_parser().parse_args(["env-matrix", "--repo", str(repo_fake), "--mode", "docker-linux", "--temp-dir", em_tmp])
        with pytest.raises(ap.PipelineError) as e_nt:
            ap._env_matrix_exec(ns_no_t)
        assert e_nt.value.reason_code == "NO_TESTS_SPECIFIED" and e_nt.value.exit_code == 2

        with monkeypatch.context() as mp_dl:
            mp_dl.setattr(ap, "validate_docker_image_ref", lambda r: {"ref": img_id, "image_id": img_id, "repo_digest": None})
            mp_dl.setattr(ap, "_docker_archive_and_run", lambda **kw: {"rc": 0, "elapsed_sec": 0.1})
            res_dl = ap._env_matrix_exec(ap.build_parser().parse_args(["env-matrix", "--repo", str(repo_fake), "--mode", "docker-linux", "--tests", "scripts/tests/t.py", "--temp-dir", em_tmp]))
            assert res_dl["exit_code"] == 0

        dva_calls: list[dict[str, Any]] = []
        def _fake_dva_ctr(**kw):
            dva_calls.append(kw)
            kw["out_dir_dest"].mkdir(parents=True, exist_ok=True)
            is_single = kw.get("expected_image_id") == img_id and len(dva_calls) >= 2
            runs_ok = [{"track": "nvmrc", "expected_node_version": "24.21.0", "actual_node_version": "v24.21.0", "rc": 0, "attempt_count": 1, "has_all_5_gates_passed": True, "has_gate4_groups_pass": False, "pytest_summary": {"passed": 4101, "skipped": 28, "failed": 0, "errors": 0, "webapp_passed": 13, "reason": "parsed"}, "pytest_summary_reason": "parsed"}]
            if not is_single:
                runs_ok.append({"track": "lts", "expected_node_version": "26.13.0", "actual_node_version": "v26.13.0", "rc": 0, "attempt_count": 1, "has_all_5_gates_passed": True, "has_gate4_groups_pass": True, "pytest_summary": {"passed": 4101, "skipped": 28, "failed": 0, "errors": 0, "webapp_passed": 13, "reason": "parsed"}, "pytest_summary_reason": "parsed"})
                runs_ok[0]["has_gate4_groups_pass"] = True
            for rr in runs_ok:
                rr["check18_audited_tag_count"] = 1
            out_doc = {"schema_version": 1, "verify_mode": "sequential" if is_single else "grouped", "tested_tree_oid": "2" * 40, "expected_audited_tag_count": 1, "container_audited_tag_count": 1, "runs": runs_ok}
            (kw["out_dir_dest"] / "verify_all_result.json").write_bytes(json.dumps(out_doc).encode("utf-8"))
            return {"rc": 0, "stdout": "", "container_name": "dva", "image_id": img_id, "probe_metrics": {"memory_events": {"oom_kill": 0}}, "clock_skew_sec": 0.1}

        mp.setattr(ap, "_docker_run_isolated", _fake_dva_ctr)
        art_p = tmp_path / "d1" / "d2" / "result.json"
        ns_dva = ap.build_parser().parse_args(["env-matrix", "--repo", str(repo_fake), "--mode", "docker-verify-all", "--verify-mode", "grouped", "--node-track", "both", "--temp-dir", em_tmp, "--docker-artifact-json-out", str(art_p)])
        with monkeypatch.context() as mp_t:
            mp_t.setattr(ap.time, "monotonic", iter([10.0, 20.0, 20.1234, 10.4564]).__next__)
            res_dva = ap._env_matrix_exec(ns_dva)
        assert res_dva["exit_code"] == 0 and res_dva["overall_status"] == "PASS" and art_p.is_file()
        assert round(res_dva["elapsed_sec"], 3) == 0.456 and res_dva["checks"][0]["details"]["elapsed_sec"] == 0.123
        assert res_dva["cache"]["enabled"] is False and res_dva["cache"]["hit"] is False
        assert res_dva["checks"][0]["details"]["env_matrix_result_json"] == str(art_p.resolve())
        assert dva_calls[0]["cpus"] == 4 and dva_calls[0]["name_prefix"] == "hhai-envm" and dva_calls[0]["docker_ref"] == img_id and dva_calls[0]["expected_image_id"] == img_id and dva_calls[0]["required_outputs"] == ["verify_all_result.json"]
        assert any(c[:3] == ["checkout", "-q", "-B"] and c[3] == "main" for c in git_logs)
        assert any(c[:2] == ["bundle", "create"] and "HEAD" in c and "refs/heads/main" in c and any(x.startswith("refs/tags/") for x in c) for c in git_logs)

        # Re-run to existing nested art_p (exist_ok=True) with whitespace-only patch (skips git apply)
        patch_empty = tmp_path / "empty.patch"
        patch_empty.write_bytes(b"   \n")
        git_logs.clear()
        res_empty = ap._env_matrix_exec(ap.build_parser().parse_args(["env-matrix", "--repo", str(repo_fake), "--patch", str(patch_empty), "--mode", "docker-verify-all", "--verify-mode", "sequential", "--node-track", "nvmrc", "--temp-dir", em_tmp, "--docker-artifact-json-out", str(art_p)]))
        assert res_empty["exit_code"] == 0 and not any(c[:1] == ["apply"] for c in git_logs)

        patch_f = tmp_path / "p.patch"
        patch_f.write_bytes(b"diff --git a/x b/x\n")
        git_logs.clear()
        ns_p = ap.build_parser().parse_args(["env-matrix", "--repo", str(repo_fake), "--patch", str(patch_f), "--mode", "docker-verify-all", "--verify-mode", "sequential", "--node-track", "nvmrc", "--docker-image", "repo/img@sha256:" + "c" * 64, "--temp-dir", em_tmp])
        res_p = ap._env_matrix_exec(ns_p)
        assert res_p["exit_code"] == 0 and "env_matrix_result_json" not in res_p["checks"][0]["details"]
        assert dva_calls[-1]["docker_ref"] == "repo/img@sha256:" + "c" * 64 and dva_calls[-1]["expected_image_id"] == img_id
        assert any(c[:1] == ["apply"] for c in git_logs) and any(c[:1] == ["add"] for c in git_logs) and any("commit" in c for c in git_logs)

        # Bad manifest & validation failure paths in _docker_verify_all_and_run
        bad_mf = tmp_path / "bad_dva_mf.json"
        bad_mf.write_bytes(b"{}")
        ns_bmf = ap.build_parser().parse_args(["env-matrix", "--repo", str(repo_fake), "--mode", "docker-verify-all", "--image-manifest", str(bad_mf), "--temp-dir", em_tmp])
        with pytest.raises(ap.PipelineError) as e_bmf:
            ap._env_matrix_exec(ns_bmf)
        assert e_bmf.value.reason_code == "DOCKER_IMAGE_MANIFEST_INVALID" and e_bmf.value.exit_code == 2

        mp.setattr(dv, "validate_verify_all_result", lambda *a, **k: (_ for _ in ()).throw(dv.DockerVerifyError("DOCKER_VERIFY_ALL_MARKER_MISSING", "no marker", exit_code=1)))
        with pytest.raises(ap.PipelineError) as e_vm:
            ap._env_matrix_exec(ns_dva)
        assert e_vm.value.reason_code == "DOCKER_VERIFY_ALL_MARKER_MISSING" and e_vm.value.exit_code == 1


def test_fast_unit_nb2_dso_pack_includes_test_map(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """NB #2 + A_NB2: dso-pack copies exact --test-map into evidence/mutate_test_map.json & manifests it."""
    ext_repo = tmp_path / "repo_nb2"
    ext_repo.mkdir()
    stg = tmp_path / "stg_nb2"
    stg.mkdir()
    tm_p = tmp_path / "tm_src.json"
    tm_bytes = b'{\n  "files": {"scripts/a.py": ["scripts/tests/test_a.py"]}\n}\n'
    tm_p.write_bytes(tm_bytes)
    oz = tmp_path / "pack_nb2.zip"
    rep_j = tmp_path / "rep_nb2.json"

    with monkeypatch.context() as mp:
        mp.setattr(ap, "_run_git_bounded", lambda r, a, timeout=120.0: ("1" * 40 + "\n").encode("utf-8"))
        mp.setattr(ap, "check_spec_review_gate", lambda *a, **kw: {"status": "EXEMPT"})
        mp.setattr(ap, "check_test_map_baseline_budget", lambda **kw: {"status": "PASS", "reason_code": "OK", "exit_code": 0, "elapsed_sec": 0.1, "details": {"mapped_test_files": ["scripts/tests/test_a.py"]}})
        mp.setattr(ap, "evaluate_d5_eligibility", lambda *a, **kw: {"eligible": True, "reasons": []})
        mp.setattr(ap, "compute_verifier_tools", lambda *a, **kw: set())
        assert ap.main(["dso-pack", "--repo", str(ext_repo), "--task-id", "T-NB2", "--stage-dir", str(stg), "--out-zip", str(oz), "--test-map", str(tm_p), "--json-out", str(rep_j)]) == 0
        import zipfile as zf
        with zf.ZipFile(oz) as z:
            assert z.read("evidence/mutate_test_map.json") == tm_bytes
            mf_doc = json.loads(z.read("EVIDENCE_MANIFEST.json").decode("utf-8"))
            sums_txt = z.read("SHA256SUMS.txt").decode("utf-8")
        exp_sha = hashlib.sha256(tm_bytes).hexdigest()
        assert mf_doc["files"]["evidence/mutate_test_map.json"]["sha256"] == exp_sha
        assert f"{exp_sha}  evidence/mutate_test_map.json" in sums_txt
        assert mf_doc["test_map_baseline_guard"]["test_map_pack_relpath"] == "evidence/mutate_test_map.json"
        assert mf_doc["test_map_baseline_guard"]["test_map_sha256"] == exp_sha

        # Identical existing file succeeds; conflicting existing file raises TEST_MAP_CONFLICT
        assert ap.main(["dso-pack", "--repo", str(ext_repo), "--task-id", "T-NB2", "--stage-dir", str(stg), "--out-zip", str(oz), "--test-map", str(tm_p)]) == 0
        (stg / "evidence" / "mutate_test_map.json").write_bytes(b"{}")
        assert ap.main(["dso-pack", "--repo", str(ext_repo), "--task-id", "T-NB2", "--stage-dir", str(stg), "--out-zip", str(oz), "--test-map", str(tm_p)]) == 2

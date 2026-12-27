#!/usr/bin/env python3
"""TD-167 (full-history docker bundle + N1 container history/tag verification) &
NO_MUTANTS fail-closed checks (N2 author_manifest + _dso_verified_ok + dual parity).
All tests are fast unit/local-git checks placed with test_fast_unit_* prefix, 0 skipped.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import aud_pipeline as ap  # noqa: E402
import draft_precheck as q2  # noqa: E402
from tests.test_child_pytest_helper import assert_child_returncode  # noqa: E402


def _git_init_multi_commit_repo(repo_dir: Path, *, with_tags: bool = True) -> tuple[str, str]:
    repo_dir.mkdir(parents=True, exist_ok=True)
    for args in (
        ["init", "-q", "-b", "main"],
        ["config", "user.name", "Tester"],
        ["config", "user.email", "tester@example.test"],
        ["config", "core.autocrlf", "false"],
    ):
        assert_child_returncode(subprocess.run(["git", "-C", str(repo_dir), *args], capture_output=True, text=True), 0)

    (repo_dir / "a.txt").write_bytes(b"v1\n")
    assert_child_returncode(subprocess.run(["git", "-C", str(repo_dir), "add", "-A"], capture_output=True, text=True), 0)
    assert_child_returncode(subprocess.run(["git", "-C", str(repo_dir), "commit", "-q", "-m", "c1"], capture_output=True, text=True), 0)
    if with_tags:
        assert_child_returncode(subprocess.run(["git", "-C", str(repo_dir), "tag", "audited-c1"], capture_output=True, text=True), 0)

    (repo_dir / "b.txt").write_bytes(b"v2\n")
    assert_child_returncode(subprocess.run(["git", "-C", str(repo_dir), "add", "-A"], capture_output=True, text=True), 0)
    assert_child_returncode(subprocess.run(["git", "-C", str(repo_dir), "commit", "-q", "-m", "c2"], capture_output=True, text=True), 0)
    if with_tags:
        assert_child_returncode(subprocess.run(["git", "-C", str(repo_dir), "tag", "audited-c2"], capture_output=True, text=True), 0)
        assert_child_returncode(subprocess.run(["git", "-C", str(repo_dir), "tag", "unrelated-tag"], capture_output=True, text=True), 0)

    head_p = subprocess.run(["git", "-C", str(repo_dir), "rev-parse", "HEAD"], capture_output=True, text=True)
    assert_child_returncode(head_p, 0)
    tree_p = subprocess.run(["git", "-C", str(repo_dir), "rev-parse", "HEAD^{tree}"], capture_output=True, text=True)
    assert_child_returncode(tree_p, 0)
    return head_p.stdout.strip(), tree_p.stdout.strip()


def _valid_no_mutants_doc(*, author_manifest=None) -> dict:
    return {
        "overall_status": "VERIFIED",
        "exit_code": 0,
        "skip_fast": False,
        "mutation": None,
        "canonical_sha256": "c" * 64,
        "content_canonical_sha256": "d" * 64,
        "inputs": {"pack.zip": "e" * 64},
        "author_manifest": (
            [
                {"path": "docs/TASKBOARD.md", "sha256": "a" * 64, "match": True},
                {"path": "scripts/tests/test_only_helper.py", "sha256": "b" * 64, "match": True},
            ]
            if author_manifest is None
            else author_manifest
        ),
        "checks": [
            {"name": "safe_archive", "status": "PASS", "reason_code": "OK", "details": {}},
            {
                "name": "diff_ast_mutate",
                "status": "PASS",
                "reason_code": "NO_MUTANTS",
                "details": {"changed_non_test_py": []},
            },
        ],
    }


def test_fast_unit_td167_docker_bundle_rejects_shallow_repo_and_verifies_n1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD-167 + N1: Shallow clones fail-closed; container script checks TREE/HEAD/COMMIT_COUNT/AUDITED_TAG."""
    with monkeypatch.context() as mp:
        mp.setattr(ap, "_run_git_bounded", lambda repo, args, timeout=120.0: b"TRUE\n")
        with pytest.raises(ap.PipelineError) as exc_sh:
            ap._stage_docker_repo_bundle(
                repo_p=tmp_path,
                base_oid="1" * 40,
                patch_path=None,
                work_dir=tmp_path,
                clone_fail_msg="fail",
                require_audited_tags=False,
            )
        assert exc_sh.value.exit_code == ap.EXIT_CHECK_FAIL and exc_sh.value.reason_code == "DOCKER_SHALLOW_REPO"

    git_calls: list[list[str]] = []
    ctr_calls: list[dict] = []

    def _fake_git(repo, args, timeout=120.0):
        cmd = list(args)
        git_calls.append(cmd)
        if cmd[:2] == ["rev-parse", "--is-shallow-repository"]:
            return b"false\n"
        if cmd[:2] == ["rev-parse", "HEAD"]:
            return ("1" * 40 + "\n").encode("utf-8")
        if cmd[:2] == ["rev-list", "--count"]:
            return b"1\n"
        if cmd[:2] == ["tag", "-l"]:
            return b"audited-a\naudited-b\n"
        return b""

    with monkeypatch.context() as mp:
        mp.setattr(ap, "_clone_isolated", lambda r, dst, td, c, m: Path(dst).mkdir(parents=True, exist_ok=True))
        mp.setattr(ap, "_run_git_bounded", _fake_git)
        mp.setattr(
            ap,
            "_docker_run_isolated",
            lambda **kw: ctr_calls.append(kw) or {"rc": 0, "stdout": "ok\n", "image_id": "sha256:" + "f" * 64},
        )
        res = ap._docker_archive_and_run(
            repo_p=tmp_path,
            base_oid="1" * 40,
            patch_path=None,
            docker_info={"ref": "sha256:" + "a" * 64, "repo_digest": None, "image_id": None},
            test_targets=["scripts/tests/t.py"],
            docker_timeout=90.0,
            host_tested_tree_oid="2" * 40,
        )

    assert res["rc"] == 0
    assert res["head_oid"] == "1" * 40
    assert res["commit_count"] == 1
    assert res["expected_audited_tag_count"] == 2
    sh_cmd = ctr_calls[0]["sh_cmd"]
    assert "/work_in/repo.bundle /tmp/work" in sh_cmd
    assert ctr_calls[0]["in_files"][0][1] == "repo.bundle"
    assert f'[ "$OID" = "{"2" * 40}" ] || {{ echo TREE_OID_MISMATCH; exit 9; }}' in sh_cmd
    assert f'[ "$HOID" = "{"1" * 40}" ] || {{ echo HEAD_OID_MISMATCH; exit 10; }}' in sh_cmd
    assert '[ "$CNT" = "1" ] || { echo COMMIT_COUNT_MISMATCH; exit 11; }' in sh_cmd
    assert '[ "$TCNT" = "2" ] || { echo AUDITED_TAG_COUNT_MISMATCH; exit 12; }' in sh_cmd
    assert "exec env -i " in sh_cmd
    assert any(c[:2] == ["bundle", "create"] and "refs/tags/audited-a" in c and "refs/tags/audited-b" in c for c in git_calls)


def test_fast_unit_td167_archive_patch_path_and_meta_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD-167: Non-empty patch creates snapshot commit; bad meta or clean-base head drift fail-closed."""
    git_calls: list[list[str]] = []
    p_non_empty = tmp_path / "cand.patch"
    p_non_empty.write_bytes(b"diff --git a/x b/x\n")

    def _fake_git_patch(repo, args, timeout=120.0):
        cmd = list(args)
        git_calls.append(cmd)
        if cmd[:2] == ["rev-parse", "--is-shallow-repository"]:
            return b"false\n"
        if cmd[:2] == ["rev-parse", "HEAD"]:
            return ("9" * 40 + "\n").encode("utf-8")
        if cmd[:2] == ["rev-list", "--count"]:
            return b"42\n"
        return b""

    with monkeypatch.context() as mp:
        mp.setattr(ap, "_clone_isolated", lambda r, dst, td, c, m: Path(dst).mkdir(parents=True, exist_ok=True))
        mp.setattr(ap, "_run_git_bounded", _fake_git_patch)
        mp.setattr(ap, "_docker_run_isolated", lambda **kw: {"rc": 0, "stdout": "", "image_id": "sha256:" + "b" * 64})
        res = ap._docker_archive_and_run(
            repo_p=tmp_path,
            base_oid="1" * 40,
            patch_path=p_non_empty,
            docker_info={"ref": "sha256:" + "a" * 64, "repo_digest": None, "image_id": None},
            test_targets=["scripts/tests/t.py"],
            docker_timeout=90.0,
            host_tested_tree_oid="3" * 40,
        )
    assert res["commit_count"] == 42 and res["expected_audited_tag_count"] == 0
    assert any(c[:2] == ["apply", "--index"] for c in git_calls)
    assert ["add", "-A"] in git_calls
    assert any("commit" in c and "snapshot" in c for c in git_calls)

    # Whitespace-only patch must NOT create a snapshot commit and must match base_oid
    p_blank = tmp_path / "blank.patch"
    p_blank.write_bytes(b"  \n\n")
    git_calls.clear()
    with monkeypatch.context() as mp:
        mp.setattr(ap, "_clone_isolated", lambda r, dst, td, c, m: Path(dst).mkdir(parents=True, exist_ok=True))
        mp.setattr(
            ap,
            "_run_git_bounded",
            lambda r, a, timeout=120.0: git_calls.append(list(a))
            or (
                b"false\n" if list(a)[:2] == ["rev-parse", "--is-shallow-repository"]
                else (("1" * 40 + "\n").encode() if list(a)[:2] == ["rev-parse", "HEAD"] else b"2\n")
            ),
        )
        mp.setattr(ap, "_docker_run_isolated", lambda **kw: {"rc": 0, "stdout": "", "image_id": "sha256:" + "b" * 64})
        res_blank = ap._docker_archive_and_run(
            repo_p=tmp_path,
            base_oid="1" * 40,
            patch_path=p_blank,
            docker_info={"ref": "sha256:" + "a" * 64, "repo_digest": None, "image_id": None},
            test_targets=["scripts/tests/t.py"],
            docker_timeout=90.0,
            host_tested_tree_oid="2" * 40,
        )
    assert res_blank["expected_audited_tag_count"] == 1  # tag -l returned single line "2"
    assert not any("commit" in c for c in git_calls)

    # Clean base with head != base_oid -> DOCKER_HEAD_MISMATCH
    with monkeypatch.context() as mp:
        mp.setattr(ap, "_clone_isolated", lambda r, dst, td, c, m: Path(dst).mkdir(parents=True, exist_ok=True))
        mp.setattr(
            ap,
            "_run_git_bounded",
            lambda r, a, timeout=120.0: (
                b"false\n" if list(a)[:2] == ["rev-parse", "--is-shallow-repository"]
                else (("9" * 40 + "\n").encode() if list(a)[:2] == ["rev-parse", "HEAD"] else (b"2\n" if list(a)[:2] == ["rev-list", "--count"] else b""))
            ),
        )
        with pytest.raises(ap.PipelineError) as exc_hm:
            ap._docker_archive_and_run(
                repo_p=tmp_path,
                base_oid="1" * 40,
                patch_path=None,
                docker_info={"ref": "sha256:" + "a" * 64, "repo_digest": None, "image_id": None},
                test_targets=["scripts/tests/t.py"],
                docker_timeout=90.0,
                host_tested_tree_oid="2" * 40,
            )
        assert exc_hm.value.exit_code == ap.EXIT_CHECK_FAIL and exc_hm.value.reason_code == "DOCKER_HEAD_MISMATCH"

    # Bad commit count (0 or non-digit) or bad HEAD OID -> DOCKER_BUNDLE_META_INVALID
    for bad_head, bad_cnt in (("badhex", "1"), ("1" * 40, "0"), ("1" * 40, "nan")):
        with monkeypatch.context() as mp:
            mp.setattr(ap, "_clone_isolated", lambda r, dst, td, c, m: Path(dst).mkdir(parents=True, exist_ok=True))
            mp.setattr(
                ap,
                "_run_git_bounded",
                lambda r, a, timeout=120.0: (
                    b"false\n" if list(a)[:2] == ["rev-parse", "--is-shallow-repository"]
                    else (bad_head.encode() if list(a)[:2] == ["rev-parse", "HEAD"] else (bad_cnt.encode() if list(a)[:2] == ["rev-list", "--count"] else b""))
                ),
            )
            with pytest.raises(ap.PipelineError) as exc_meta:
                ap._docker_archive_and_run(
                    repo_p=tmp_path,
                    base_oid="1" * 40,
                    patch_path=None,
                    docker_info={"ref": "sha256:" + "a" * 64, "repo_digest": None, "image_id": None},
                    test_targets=["scripts/tests/t.py"],
                    docker_timeout=90.0,
                    host_tested_tree_oid="2" * 40,
                )
            assert exc_meta.value.exit_code == ap.EXIT_INTERNAL and exc_meta.value.reason_code == "DOCKER_BUNDLE_META_INVALID"


def test_fast_unit_td167_docker_verify_all_bundle_and_missing_tags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_stage_docker_repo_bundle preserves DOCKER_VERIFY_ALL_NO_AUDITED_TAGS when require_audited_tags=True."""
    with monkeypatch.context() as mp:
        mp.setattr(ap, "_clone_isolated", lambda r, dst, td, c, m: Path(dst).mkdir(parents=True, exist_ok=True))
        mp.setattr(
            ap,
            "_run_git_bounded",
            lambda r, a, timeout=120.0: b"false\n" if list(a)[:2] == ["rev-parse", "--is-shallow-repository"] else b"",
        )
        with pytest.raises(ap.PipelineError) as exc_nt:
            ap._stage_docker_repo_bundle(
                repo_p=tmp_path,
                base_oid="1" * 40,
                patch_path=None,
                work_dir=tmp_path,
                clone_fail_msg="fail",
                require_audited_tags=True,
            )
        assert exc_nt.value.exit_code == ap.EXIT_CHECK_FAIL and exc_nt.value.reason_code == "DOCKER_VERIFY_ALL_NO_AUDITED_TAGS"

        # With audited-* tag present, require_audited_tags=True succeeds (kills BOOL_DROP_OPERAND on require_audited_tags)
        with monkeypatch.context() as mp_ok:
            mp_ok.setattr(ap, "_clone_isolated", lambda r, dst, td, c, m: Path(dst).mkdir(parents=True, exist_ok=True))
            mp_ok.setattr(
                ap,
                "_run_git_bounded",
                lambda r, a, timeout=120.0: (
                    b"false\n" if list(a)[:2] == ["rev-parse", "--is-shallow-repository"]
                    else (b"audited-a\n" if list(a)[:3] == ["tag", "-l", "audited-*"] else b"")
                ),
            )
            _, _, tags_ok, _ = ap._stage_docker_repo_bundle(
                repo_p=tmp_path,
                base_oid="1" * 40,
                patch_path=None,
                work_dir=tmp_path / "ok_tag",
                clone_fail_msg="fail",
                require_audited_tags=True,
            )
            assert tags_ok == ["audited-a"]

        # _docker_verify_all_and_run must pass require_audited_tags=True to _stage_docker_repo_bundle
        mf_p = tmp_path / "mf.json"
        mp.setattr(ap.docker_verify, "load_image_manifest", lambda p: {"verify_runner": {"image_id": "sha256:" + ("a" * 64)}})
        with pytest.raises(ap.PipelineError) as exc_dva:
            ap._docker_verify_all_and_run(
                repo_p=tmp_path,
                base_oid="1" * 40,
                patch_path=None,
                docker_image="sha256:" + ("a" * 64),
                image_manifest=mf_p,
                verify_mode="sequential",
                node_track="both",
                docker_timeout=90.0,
                host_tested_tree_oid="2" * 40,
            )
        assert exc_dva.value.reason_code == "DOCKER_VERIFY_ALL_NO_AUDITED_TAGS"


def test_fast_unit_td165_is_no_mutants_dso_doc_n2_cross_check_and_negatives() -> None:
    """N2: _is_no_mutants_dso_doc accepts genuine NO_MUTANTS docs (incl. test .py via dso_verify._is_test_rel) and rejects every forged/inconsistent case."""
    assert ap._is_no_mutants_dso_doc(_valid_no_mutants_doc()) is True

    # Test files using backslash or /tests/ helper path are still classified as test via dso_verify._is_test_rel
    doc_win_test = _valid_no_mutants_doc(
        author_manifest=[
            {"path": "docs/TASKBOARD.md", "sha256": "a" * 64, "match": True},
            {"path": r"scripts\tests\helper_module.py", "sha256": "b" * 64, "match": True},
        ]
    )
    assert ap._is_no_mutants_dso_doc(doc_win_test) is True

    # N2 critical negative: doc claims NO_MUTANTS, but author_manifest contains a non-test .py file
    doc_forged_py = _valid_no_mutants_doc(
        author_manifest=[
            {"path": "docs/TASKBOARD.md", "sha256": "a" * 64, "match": True},
            {"path": "scripts/aud_pipeline.py", "sha256": "b" * 64, "match": True},
        ]
    )
    assert ap._is_no_mutants_dso_doc(doc_forged_py) is False

    # Empty author_manifest (e.g. docs check with empty list) is valid, but missing/non-list/malformed manifest is rejected
    assert ap._is_no_mutants_dso_doc(_valid_no_mutants_doc(author_manifest=[])) is True
    for bad_mf in (None, "not-a-list", ["bad-item"], [{"path": ""}], [{"path": 123}], [{}]):
        bad_doc = _valid_no_mutants_doc()
        bad_doc["author_manifest"] = bad_mf
        assert ap._is_no_mutants_dso_doc(bad_doc) is False

    # All structural fail-closed checks (including A4, A5, A6)
    base = _valid_no_mutants_doc()
    assert ap._is_no_mutants_dso_doc("not-a-dict") is False  # type: ignore[arg-type]
    assert ap._is_no_mutants_dso_doc({}) is False
    for key, bad_val in (
        ("overall_status", "BLOCKING"),
        ("exit_code", 1),
        ("exit_code", None),
        ("skip_fast", True),
        ("skip_fast", None),
        ("mutation", {"summary": {"survived": 0, "caught_timeout": 0}}),
        ("checks", []),
        ("checks", None),
        ("checks", "not-a-list"),
        ("checks", ({"name": "diff_ast_mutate", "status": "PASS", "reason_code": "NO_MUTANTS", "details": {"changed_non_test_py": []}},)),
        ("checks", [{"name": "safe_archive", "status": "PASS"}]),
        ("checks", ["bad-check"]),
        ("checks", [
            {"name": "safe_archive", "status": "FAIL", "reason_code": "X", "details": {}},
            {"name": "diff_ast_mutate", "status": "PASS", "reason_code": "NO_MUTANTS", "details": {"changed_non_test_py": []}},
        ]),
        ("checks", [
            {"name": "diff_ast_mutate", "status": "PASS", "reason_code": "NO_MUTANTS", "details": {"changed_non_test_py": []}},
            {"name": "diff_ast_mutate", "status": "PASS", "reason_code": "NO_MUTANTS", "details": {"changed_non_test_py": []}},
        ]),
        ("checks", [
            {"name": "diff_ast_mutate", "status": "PASS", "reason_code": "OK", "details": {"changed_non_test_py": []}},
        ]),
        ("checks", [
            {"name": "diff_ast_mutate", "status": "PASS", "reason_code": "NO_MUTANTS", "details": None},
        ]),
        ("checks", [
            {"name": "diff_ast_mutate", "status": "PASS", "reason_code": "NO_MUTANTS", "details": {"changed_non_test_py": ["scripts/x.py"]}},
        ]),
    ):
        cand = dict(base)
        cand[key] = bad_val
        assert ap._is_no_mutants_dso_doc(cand) is False, f"Should fail for {key}={bad_val!r}"


def test_fast_unit_td165_no_mutants_verified_ok_parity_gate1_and_dso_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_format_dso_result, _dso_verified_ok (A7), _check_dual_dso_parity (A8), gate1, and dso-pack handle NO_MUTANTS fail-closed."""
    doc_nm = _valid_no_mutants_doc()
    res_nm = ap._format_dso_result(0, doc_nm, 0.25, None)
    assert res_nm["no_mutants"] is True and res_nm["survived"] is None and res_nm["caught_timeout"] is None
    assert ap._dso_verified_ok(res_nm) is True

    # Contradictory state (A7): no_mutants=True with non-None survived or caught_timeout MUST be False
    assert ap._dso_verified_ok({"rc": 0, "status": "VERIFIED", "no_mutants": True, "survived": 0, "caught_timeout": None}) is False
    assert ap._dso_verified_ok({"rc": 0, "status": "VERIFIED", "no_mutants": True, "survived": None, "caught_timeout": 0}) is False
    assert ap._dso_verified_ok({"rc": 1, "status": "VERIFIED", "no_mutants": True, "survived": None, "caught_timeout": None}) is False
    assert ap._dso_verified_ok({"rc": 0, "status": "BLOCKING", "no_mutants": True, "survived": None, "caught_timeout": None}) is False
    # Forged NO_MUTANTS without no_mutants=True flag MUST still be False
    assert ap._dso_verified_ok({"rc": 0, "status": "VERIFIED", "no_mutants": False, "survived": None, "caught_timeout": None}) is False

    # Normal mutation result still works
    res_mut = {"rc": 0, "status": "VERIFIED", "no_mutants": False, "survived": 0, "caught_timeout": 0, "canonical_sha256": "c" * 64, "content_canonical_sha256": "d" * 64, "inputs": {"pack.zip": "e" * 64}}
    assert ap._dso_verified_ok(res_mut) is True
    # Asymmetric parity (A8): one no_mutants=True, one no_mutants=False (explicit or omitted) -> False even if hashes match!
    assert ap._check_dual_dso_parity(res_nm, res_mut) is False
    assert ap._check_dual_dso_parity(res_mut, res_nm) is False
    res_mut_omitted = {k: v for k, v in res_mut.items() if k != "no_mutants"}
    assert ap._dso_verified_ok(res_mut_omitted) is True
    assert ap._check_dual_dso_parity(res_nm, res_mut_omitted) is False
    assert ap._check_dual_dso_parity(res_mut_omitted, res_nm) is False
    assert ap._check_dual_dso_parity(res_mut_omitted, dict(res_mut_omitted)) is True
    # Symmetric NO_MUTANTS -> True!
    assert ap._check_dual_dso_parity(res_nm, dict(res_nm)) is True

    # End-to-end gate1 (linux-fast-screen & full) and dso-pack --run-dual-dso-verify with genuine NO_MUTANTS
    fake_repo = tmp_path / "repo"
    fake_repo.mkdir()
    stage_d = tmp_path / "stage_d"
    stage_d.mkdir()
    pb_out = tmp_path / "pb_out"
    pb_out.mkdir()
    patch_p = tmp_path / "doc.patch"
    patch_p.write_text("diff --git a/docs/X.md b/docs/X.md\n", encoding="utf-8", newline="\n")
    plan_p = tmp_path / "plan.json"
    plan_p.write_text('{"allowed_paths":["docs/X.md"]}', encoding="utf-8", newline="\n")
    def_p = tmp_path / "def.json"
    def_p.write_text("{}", encoding="utf-8", newline="\n")
    prm_p = tmp_path / "prompt.txt"
    prm_p.write_text("prompt\n", encoding="utf-8", newline="\n")
    valid_ref = "sha256:" + "a" * 64
    em_tmp = "C:\\hhaud\\t08\\test_nm_g1" if os.name == "nt" else "/tmp/test_nm_g1"

    with monkeypatch.context() as mp:
        mp.setattr(ap, "_run_git_bounded", lambda r, a, timeout=120.0: ("1" * 40 + "\n").encode())
        mp.setattr(ap, "ensure_safe_temp_dir", lambda p, *a, **kw: Path(p).mkdir(parents=True, exist_ok=True) or (Path(p), 10))
        mp.setattr(ap, "_preflight_lint_exec", lambda ns: {"overall_status": "PASS", "exit_code": 0, "elapsed_sec": 0.1, "checks": []})
        mp.setattr(ap, "_run_gate1_affected_fast", lambda *a, **kw: {"exit_code": 0, "overall_status": "NOT_APPLICABLE", "elapsed_sec": 0.1, "checks": [{"status": "PASS", "reason_code": "NOT_APPLICABLE", "cleanup_error": None}]})
        mp.setattr(ap, "_env_matrix_exec", lambda ns: {"overall_status": "PASS", "exit_code": 0, "elapsed_sec": 0.1, "checks": [{"name": "windows_analogue", "status": "PASS", "details": {"skipped_count": 0}}, {"name": "linux_min_env", "status": "PASS", "details": {"skipped_count": 0}}]})
        mp.setattr(ap, "_dso_pack_exec", lambda ns: {"overall_status": "PASS", "exit_code": 0, "elapsed_sec": 0.1, "checks": []})
        mp.setattr(ap, "validate_docker_image_ref", lambda r: {"ref": valid_ref, "repo_digest": None, "image_id": valid_ref})
        mp.setattr(ap, "_run_docker_dso_verify", lambda **kw: dict(res_nm))
        mp.setattr(ap, "_run_host_dso_verify", lambda **kw: dict(res_nm))

        ns_scr = ap.build_parser().parse_args([
            "gate1", "--mode", "linux-fast-screen", "--repo", str(fake_repo), "--task-id", "T-NM",
            "--out-dir", str(tmp_path / "g1_scr"), "--stage-dir", str(stage_d), "--pb-out", str(pb_out),
            "--patch", str(patch_p), "--plan", str(plan_p), "--definition", str(def_p), "--prompt", str(prm_p),
            "--tests", "scripts/tests/test_td167_docker_history_no_mutants.py",
            "--temp-dir", em_tmp, "--docker-image", valid_ref,
        ])
        rep_scr = ap._gate1_exec(ns_scr)
        assert rep_scr["exit_code"] == 0 and rep_scr["overall_status"] == "SCREEN_PASS_NOT_DELIVERY_READY"

        ns_full = ap.build_parser().parse_args([
            "gate1", "--mode", "full", "--repo", str(fake_repo), "--task-id", "T-NM",
            "--out-zip", str(tmp_path / "out.zip"), "--out-dir", str(tmp_path / "g1_full"), "--stage-dir", str(stage_d),
            "--pb-out", str(pb_out), "--patch", str(patch_p), "--plan", str(plan_p), "--definition", str(def_p),
            "--prompt", str(prm_p), "--tests", "scripts/tests/test_td167_docker_history_no_mutants.py",
            "--temp-dir", em_tmp, "--docker-image", valid_ref, "--require-delivery-ready",
        ])
        rep_full = ap._gate1_exec(ns_full)
        assert rep_full["exit_code"] == 0 and rep_full["overall_status"] == "PASS"

    # dso-pack --run-dual-dso-verify passes with NO_MUTANTS
    dp_stage = tmp_path / "dp_stage"
    dp_stage.mkdir()
    dp_ar = tmp_path / "dp_affected_receipt.json"
    dp_ar.write_bytes(b"{}\n")
    with monkeypatch.context() as mp_dp:
        mp_dp.setattr(ap, "_run_git_bounded", lambda r, a, timeout=120.0: ("1" * 40 + "\n").encode())
        mp_dp.setattr(ap, "validate_external_dir", lambda p, forb, lbl="dir": Path(p).resolve())
        mp_dp.setattr(ap, "check_spec_review_gate", lambda *a, **kw: {"status": "EXEMPT"})
        mp_dp.setattr(ap, "build_reproducible_pack", lambda *a, **kw: {"zip": "ok"})
        mp_dp.setattr(ap, "compute_verifier_tools", lambda r: {"scripts/aud_pipeline.py"})
        mp_dp.setattr(ap, "evaluate_d5_eligibility", lambda *a, **kw: {"eligible": True, "reasons": [], "so_cadence_check": "SO_RESPONSIBILITY_EVERY_5TH"})
        mp_dp.setattr(ap, "check_test_order_fast_first", lambda *a, **kw: {"status": "PASS", "checked_files": 0})
        mp_dp.setattr(ap, "validate_docker_image_ref", lambda r: {"ref": valid_ref, "repo_digest": None, "image_id": valid_ref})
        mp_dp.setattr(ap.affected_tests, "compute_author_tree_oid", lambda *a, **kw: "2" * 40)
        mp_dp.setattr(ap.affected_tests, "verify_affected_receipt", lambda *a, **kw: {"status": "PASS", "scope": "NO_EFFECT", "base_oid": "1" * 40, "author_tree_oid": "2" * 40, "tests_total": 0})
        mp_dp.setattr(ap, "_run_host_dso_verify", lambda **kw: dict(res_nm))
        mp_dp.setattr(ap, "_run_docker_dso_verify", lambda **kw: dict(res_nm))
        ns_dp = ap.build_parser().parse_args([
            "dso-pack", "--repo", str(fake_repo), "--task-id", "T-NM", "--stage-dir", str(dp_stage),
            "--changed-files", "docs/X.md", "--affected-receipt", str(dp_ar),
            "--out-zip", str(tmp_path / "dp.zip"), "--allow-not-run-platform",
            "--run-dual-dso-verify", "--docker-image", valid_ref,
        ])
        rep_dp = ap._dso_pack_exec(ns_dp)
        assert rep_dp["exit_code"] == 0 and rep_dp["overall_status"] == "PASS"

        # Asymmetric NO_MUTANTS vs normal result -> CHECK_FAIL DUAL_CANONICAL_MISMATCH_OR_FAIL
        mp_dp.setattr(ap, "_run_docker_dso_verify", lambda **kw: {**res_mut, "elapsed_sec": 0.1})
        rep_dp_asym = ap._dso_pack_exec(ns_dp)
        assert rep_dp_asym["exit_code"] == 1 and rep_dp_asym["checks"][-1]["reason_code"] == "DUAL_CANONICAL_MISMATCH_OR_FAIL"


def test_fast_unit_td167_real_git_bundle_preserves_history_tags_and_beta2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real multi-commit git repo: _stage_docker_repo_bundle + _docker_archive_and_run preserves 2+ commits, exact audited-* tags (A2), and HEAD^{tree}; plus beta2 cap_count check on real repo."""
    src_repo = tmp_path / "real_repo"
    head_oid, tree_oid = _git_init_multi_commit_repo(src_repo, with_tags=True)

    captured_bundles: list[Path] = []

    def _inspect_ctr(**kw):
        bundle_src, in_name = kw["in_files"][0]
        assert in_name == "repo.bundle"
        saved = tmp_path / "captured.bundle"
        saved.write_bytes(bundle_src.read_bytes())
        captured_bundles.append(saved)
        return {"rc": 0, "stdout": "passed\n", "image_id": "sha256:" + "d" * 64}

    with monkeypatch.context() as mp:
        mp.setattr(ap, "_docker_run_isolated", _inspect_ctr)
        res = ap._docker_archive_and_run(
            repo_p=src_repo,
            base_oid=head_oid,
            patch_path=None,
            docker_info={"ref": "sha256:" + "e" * 64, "repo_digest": None, "image_id": None},
            test_targets=["scripts/tests/t.py"],
            docker_timeout=90.0,
            host_tested_tree_oid=tree_oid,
        )

    assert res["head_oid"] == head_oid and res["commit_count"] == 2 and res["expected_audited_tag_count"] == 2
    assert res["docker_image_digest"] == "sha256:" + "d" * 64
    clone_out = tmp_path / "unpacked_work"
    assert_child_returncode(
        subprocess.run(["git", "clone", "-q", str(captured_bundles[0]), str(clone_out)], capture_output=True, text=True),
        0,
    )
    cnt_p = subprocess.run(["git", "-C", str(clone_out), "rev-list", "--count", "HEAD"], capture_output=True, text=True)
    assert_child_returncode(cnt_p, 0)
    assert int(cnt_p.stdout.strip()) == 2
    tags_p = subprocess.run(["git", "-C", str(clone_out), "tag", "-l"], capture_output=True, text=True)
    assert_child_returncode(tags_p, 0)
    assert sorted(t.strip() for t in tags_p.stdout.splitlines() if t.strip()) == ["audited-c1", "audited-c2"]
    clone_tree_p = subprocess.run(["git", "-C", str(clone_out), "rev-parse", "HEAD^{tree}"], capture_output=True, text=True)
    assert_child_returncode(clone_tree_p, 0)
    assert clone_tree_p.stdout.strip() == tree_oid

    # Checkout an older commit base_oid=HEAD~1 and provide repo_digest to test checkout -B and digest precedence
    c1_oid = subprocess.run(["git", "-C", str(src_repo), "rev-parse", "HEAD~1"], capture_output=True, text=True, check=True).stdout.strip()
    c1_tree = subprocess.run(["git", "-C", str(src_repo), "rev-parse", "HEAD~1^{tree}"], capture_output=True, text=True, check=True).stdout.strip()
    with monkeypatch.context() as mp2:
        mp2.setattr(ap, "_docker_run_isolated", _inspect_ctr)
        res2 = ap._docker_archive_and_run(
            repo_p=src_repo,
            base_oid=c1_oid,
            patch_path=None,
            docker_info={"ref": "sha256:" + "e" * 64, "repo_digest": "repo@sha256:" + "f" * 64, "image_id": None},
            test_targets=["scripts/tests/t.py"],
            docker_timeout=90.0,
            host_tested_tree_oid=c1_tree,
        )
    assert res2["head_oid"] == c1_oid and res2["commit_count"] == 1
    assert res2["docker_image_digest"] == "repo@sha256:" + "f" * 64

    # Verify q2._collect_cap_count_summary on real repo when git HEAD exists (pre-TD-167 tar+git-init has unborn HEAD)
    if (REPO_ROOT / ".git").exists() and (REPO_ROOT / "docs" / "TASKBOARD.md").is_file():
        head_chk = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "--verify", "HEAD"], capture_output=True, text=True)
        cap_res = q2._collect_cap_count_summary(REPO_ROOT)
        assert cap_res is not None
        if head_chk.returncode == 0:
            assert cap_res[0]["d6"]["match"] is True
            assert cap_res[0]["d6"]["source"] == "repo"
        else:
            assert cap_res[0]["status"] == "UNAVAILABLE"

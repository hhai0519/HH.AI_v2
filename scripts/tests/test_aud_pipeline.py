# -*- coding: utf-8 -*-
"""Tests for scripts/aud_pipeline.py (TD-144b / TD-138 / TD-092 / TD-147 / TD-150 / TD-153 / TD-127).

Fast unit tests are placed at the top; slower git/CLI/subprocess integration tests follow at the bottom (TD-153).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import aud_pipeline as ap  # noqa: E402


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


# --- Fast In-Memory / Local Unit Tests (placed first per TD-153 (1)) ---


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

    z_tw = tmp_path / "tw.zip"
    r_tw = ap.build_reproducible_pack(src, z_tw, zip_entry_time="taiwan")
    assert r_tw["entry_count"] == 2
    tw_expected_hr = ap.datetime.now(ap.timezone(ap.timedelta(hours=8))).hour
    with zipfile.ZipFile(z_tw, "r") as zf:
        assert zf.infolist()[0].date_time[0] >= 2026 and zf.infolist()[0].date_time[3] == tw_expected_hr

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
        "def test_g7_b3a2_encoded():\n"
        "    bad = Path(__file__).parent / 'test_bad.py'\n"
        "    assert not _check(bad.read_text(encoding='utf-8'))\n"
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
    with tempfile.TemporaryDirectory(prefix="ap_") as short_td:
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
        with tempfile.TemporaryDirectory(prefix="ap_") as short_td:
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


def test_integration_dso_pack_gates_cli(tmp_path: Path) -> None:
    """dso-pack CLI enforces SPEC_TABLES gate, fast-first order, PENDING_SO on allow-not-run-platform, and packs cleanly."""
    repo = tmp_path / "repo"
    base = _init_mini_repo(repo, {"scripts/mod.py": b"def f(x):\n    return x + 1\n", "scripts/tests/test_mod.py": b"def test_fast():\n    assert 1 == 1\n"})
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "hello.txt").write_bytes(b"ok\n")
    out_zip = tmp_path / "pack.zip"
    cand_mat = tmp_path / "cand_m.json"
    cand_mat.write_text(json.dumps({"overall_status": "NOT_RUN_PLATFORM", "exit_code": 0}), encoding="utf-8", newline="\n")

    # Touches scripts/ without --spec-review-ref -> exit 1
    j_fail = tmp_path / "dp_fail.json"
    rc_fail = ap.main(["dso-pack", "--repo", str(repo), "--base", base, "--task-id", "B117-T-R1-261129", "--stage-dir", str(stage), "--out-zip", str(out_zip), "--changed-files", "scripts/mod.py", "--json-out", str(j_fail)])
    assert rc_fail == ap.EXIT_CHECK_FAIL and json.loads(j_fail.read_text(encoding="utf-8"))["overall_status"] == "MISSING_SPEC_REVIEW_GATE"

    # With spec gate + --allow-not-run-platform -> exit 0 and writes linux_evidence=PENDING_SO
    j_ok = tmp_path / "dp_ok.json"
    rc_ok = ap.main([
        "dso-pack", "--repo", str(repo), "--base", base, "--task-id", "B117-T-R1-261129",
        "--stage-dir", str(stage), "--out-zip", str(out_zip), "--changed-files", "scripts/mod.py",
        "--spec-review-ref", "M-261129-2306-SO-1", "--spec-file-sha256", "a" * 64,
        "--test-files", str(repo / "scripts/tests/test_mod.py"),
        "--cand-matrix-json", str(cand_mat), "--allow-not-run-platform", "--json-out", str(j_ok),
    ])
    assert rc_ok == ap.EXIT_PASS and out_zip.is_file()
    man = json.loads((stage / "EVIDENCE_MANIFEST.json").read_text(encoding="utf-8"))
    assert man["linux_evidence"] == "PENDING_SO"


def test_integration_preflight_lint_untracked_dir_no_patch_nb2(tmp_path: Path) -> None:
    """NB-2: preflight-lint without --patch scans files inside newly created untracked folders via --untracked-files=all."""
    repo = tmp_path / "repo"
    base = _init_mini_repo(
        repo,
        {
            "scripts/tests/test_gate_runner.py": b"def test_g7_b3a2_encoded():\n    assert True\n",
        },
    )
    new_dir = repo / "newpkg"
    new_dir.mkdir(parents=True, exist_ok=True)
    (new_dir / "a.py").write_bytes(b"\xef\xbb\xbfx = 1\r\n")

    out_j = tmp_path / "plint_untracked.json"
    with tempfile.TemporaryDirectory(prefix="ap_") as short_td:
        rc = ap.main(["preflight-lint", "--repo", str(repo), "--base", base, "--temp-dir", short_td, "--max-rel-len", "40", "--json-out", str(out_j)])
    assert rc == ap.EXIT_CHECK_FAIL
    rep = json.loads(out_j.read_text(encoding="utf-8"))
    hyg = next(c for c in rep["checks"] if c["name"] == "file_hygiene")
    assert hyg["status"] == "FAIL"
    issues = hyg["details"]["issues"]
    assert "newpkg/a.py:utf8_bom" in issues and "newpkg/a.py:crlf_or_cr" in issues

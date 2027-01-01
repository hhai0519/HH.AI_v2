# -*- coding: utf-8 -*-
"""Fast unit controls for Rank 4 (D5/TD-037, TD-172, TD-175, C1-C4) — 0 skips on Windows & Linux."""

from __future__ import annotations

import ast
import base64
import builtins
import errno
import hashlib
import itertools
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import aud_pipeline as ap  # noqa: E402
import delivery_pack as dp  # noqa: E402
import draft_precheck as q2  # noqa: E402
import dso_verify as dv  # noqa: E402


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    return env


def _run_git(repo: Path, *args: str) -> bytes:
    proc = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.autocrlf=false", "-C", str(repo), *args],
        env=_git_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=60,
    )
    if proc.returncode != 0:
        raise AssertionError(f"git {args} failed ({proc.returncode}): {proc.stdout.decode('utf-8', 'replace')}")
    return proc.stdout


def _init_mini_repo(repo: Path, files: dict[str, bytes]) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _run_git(repo, "init", "-q", "-b", "main")
    _run_git(repo, "config", "user.name", "Tester")
    _run_git(repo, "config", "user.email", "tester@example.com")
    _run_git(repo, "config", "core.autocrlf", "false")
    for rel, raw in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
    _run_git(repo, "add", "-A")
    _run_git(repo, "commit", "-q", "-m", "init")
    return _run_git(repo, "rev-parse", "HEAD").decode("utf-8").strip()


def _temp_root_fits_max_path(cand: Path) -> bool:
    try:
        resolved = Path(os.path.realpath(str(cand), strict=False))
        ap.validate_temp_dir_max_path(
            os.path.join(str(resolved), "d5u-" + ("x" * 8)),
            ap.EMX_PATCH_MAX_REL_LEN,
        )
        return True
    except (ap.PipelineError, OSError):
        return False


def _choose_short_ascii_root(
    fallback_root: Path,
    *,
    is_nt: bool | None = None,
    hhaud_root: Path | None = None,
    system_temp: str | Path | None = None,
) -> Path:
    nt = (os.name == "nt") if is_nt is None else bool(is_nt)
    if nt:
        hh = Path("C:/hhaud") if hhaud_root is None else Path(hhaud_root)
        candidates: list[Path] = []
        if hh.exists():
            candidates.append(hh / "t04")
        candidates.append(Path(tempfile.gettempdir()) if system_temp is None else Path(system_temp))
        for cand in candidates:
            if _temp_root_fits_max_path(cand):
                try:
                    cand.mkdir(parents=True, exist_ok=True)
                    return cand
                except OSError:
                    continue
        return fallback_root
    return Path("/tmp") if Path("/tmp").is_dir() else fallback_root


@contextmanager
def _short_ascii_temp_dir(fallback_root: Path):
    base_parent = _choose_short_ascii_root(fallback_root)
    base_parent.mkdir(parents=True, exist_ok=True)
    td = Path(tempfile.mkdtemp(prefix="d5u-", dir=str(base_parent)))
    try:
        yield str(td)
    finally:
        def _onexc(func, p, _exc):
            os.chmod(p, stat.S_IWRITE)
            func(p)

        shutil.rmtree(td, onexc=_onexc)


def _snapshot_git_dir(git_dir: Path) -> dict[str, tuple[str, int, int]]:
    snap: dict[str, tuple[str, int, int]] = {}
    for root, dirs, files in os.walk(git_dir):
        dirs.sort()
        files.sort()
        rp = Path(root)
        for fn in files:
            fp = rp / fn
            st = fp.stat()
            rel = fp.relative_to(git_dir).as_posix()
            snap[rel] = (hashlib.sha256(fp.read_bytes()).hexdigest(), st.st_size, st.st_mtime_ns)
    return snap


def _build_valid_d5_pack(
    tmp_path: Path,
    *,
    rel_path: str = "docs/notes.md",
    base_bytes: bytes = b"# Notes\nold line\n",
    new_bytes: bytes = b"# Notes\nnew line\n",
    runner_update: bool = False,
    allow_linux_skips: bool = False,
) -> dict[str, Any]:
    repo = tmp_path / "repo"
    base_oid = _init_mini_repo(
        repo,
        {
            rel_path: base_bytes,
            "scripts/bounded_process.py": (REPO_ROOT / "scripts/bounded_process.py").read_bytes(),
            "scripts/diff_ast_mutate.py": (REPO_ROOT / "scripts/diff_ast_mutate.py").read_bytes(),
            "scripts/tests/test_sample.py": b"def test_ok():\n    assert True\n",
        },
    )
    cand_work = tmp_path / "cand_work"
    _run_git(tmp_path, "clone", "-q", str(repo), str(cand_work))
    _run_git(cand_work, "checkout", "-q", base_oid)
    tgt = cand_work / rel_path
    tgt.parent.mkdir(parents=True, exist_ok=True)
    tgt.write_bytes(new_bytes)
    _run_git(cand_work, "add", "-A")
    patch_bytes = _run_git(cand_work, "diff", "--cached", "--binary", base_oid)

    task_id = "B117-D5-TEST-R1-261207"
    stage = tmp_path / "stage"
    (stage / "authors" / Path(rel_path).parent).mkdir(parents=True, exist_ok=True)
    (stage / "authors" / rel_path).write_bytes(new_bytes)
    patch_p = tmp_path / "author.patch"
    patch_p.write_bytes(patch_bytes)
    (stage / "author.patch").write_bytes(patch_bytes)

    plan_doc = {"task_id": task_id, "base_oid": base_oid, "allowed_paths": [rel_path], "required_paths": [rel_path]}
    defn_doc = {"task_id": task_id, "base_oid": base_oid, "kind": "production", "runner_update": runner_update}
    authors_doc = {
        "task_id": task_id,
        "base_oid": base_oid,
        "authors": [{"path": rel_path, "sha256": hashlib.sha256(new_bytes).hexdigest()}],
    }
    plan_p = stage / "plan.json"
    defn_p = stage / "definition.json"
    plan_p.write_bytes((json.dumps(plan_doc, indent=2) + "\n").encode("utf-8"))
    defn_p.write_bytes((json.dumps(defn_doc, indent=2) + "\n").encode("utf-8"))
    (stage / "authors.json").write_bytes((json.dumps(authors_doc, indent=2) + "\n").encode("utf-8"))
    (stage / f"{task_id}-prompt.txt").write_bytes(f"TASK={task_id}\nBASE={base_oid}\n".encode("utf-8"))

    mat_p = tmp_path / "mat.json"
    mat_doc = {"overall_status": "NOT_RUN_PLATFORM" if allow_linux_skips else "PASS", "exit_code": 0}
    mat_p.write_bytes((json.dumps(mat_doc) + "\n").encode("utf-8"))

    out_zip = tmp_path / "pack.zip"
    ar_tree_oid = ap.affected_tests.compute_author_tree_oid(repo, base_oid, [rel_path], worktree_root=cand_work)
    ar_sel = ap.affected_tests.select_affected_tests(cand_work, [rel_path])
    ts0, ts1 = "2026-12-31T00:00:00Z", "2026-12-31T00:00:01Z"
    ar_doc = ap.affected_tests.build_affected_receipt(
        base_oid=base_oid,
        author_tree_oid=ar_tree_oid,
        author_paths=[rel_path],
        result={
            "status": "PASS",
            "scope": ar_sel["scope"],
            "selected_files": ar_sel["selected_files"],
            "executed_files": ar_sel["selected_files"],
            "groups": [{"name": "g1", "files": ar_sel["selected_files"], "rc": 0, "tests": 1, "failures": 0, "errors": 0}],
            "tests_total": 1,
            "failures": 0,
            "errors": 0,
            "skipped": 0,
            "started_at_utc": ts0,
            "ended_at_utc": ts1,
            "last_failed_load_status": "NOT_CONFIGURED",
            "extra_last_failed": [],
            "stages": [
                {"name": "ast_guards", "order": 1, "files_or_nodeids": list(ap.affected_tests.ALL_AST_GUARD_NODEIDS), "started_at_utc": ts0, "ended_at_utc": ts0, "elapsed_sec": 0.0, "status": "PASS", "rc": 0},
                {"name": "changed_and_last_failed", "order": 2, "files_or_nodeids": [], "started_at_utc": ts0, "ended_at_utc": ts0, "elapsed_sec": 0.0, "status": "PASS", "rc": 0},
                {"name": "remaining_affected", "order": 3, "files_or_nodeids": list(ar_sel["selected_files"]), "started_at_utc": ts0, "ended_at_utc": ts1, "elapsed_sec": 0.0, "status": "PASS", "rc": 0},
            ],
        },
    )
    ar_p = ap.affected_tests.write_affected_receipt(tmp_path / "affected-receipt.json", ar_doc)
    mg_p = tmp_path / "mutate_gate_receipt.json"
    if ap.extract_mutatable_py_from_patch(patch_p, [rel_path]):
        ok_env = {"status": "VERIFIED", "rc": 0, "full_run": True, "survived": 0, "caught_timeout": 0, "content_canonical_sha256": "a" * 64}
        mg_doc = {"schema_version": ap.MUTATE_GATE_SCHEMA_VERSION, "status": "PASS", "base_oid": base_oid, "author_tree_oid": ar_tree_oid, "host_dso_result": ok_env, "docker_dso_result": ok_env, "host_ended_at_utc": ts0, "docker_ended_at_utc": ts0}
    else:
        mg_doc = {"schema_version": ap.MUTATE_GATE_SCHEMA_VERSION, "status": "NOT_REQUIRED", "base_oid": base_oid, "author_tree_oid": ar_tree_oid}
    mg_p.write_text(json.dumps(mg_doc), encoding="utf-8", newline="\n")
    args = [
        "dso-pack", "--repo", str(repo), "--base", base_oid, "--task-id", task_id,
        "--stage-dir", str(stage), "--out-zip", str(out_zip),
        "--patch", str(patch_p), "--definition", str(defn_p),
        "--affected-receipt", str(ar_p), "--mutate-gate-receipt", str(mg_p),
        "--zip-entry-time", "taiwan",
    ]
    if rel_path.startswith("scripts/"):
        args.extend(["--spec-review-ref", "M-261207-1546-SO-1", "--spec-file-sha256", "a" * 64])
    if allow_linux_skips:
        args.extend(["--cand-matrix-json", str(mat_p), "--allow-not-run-platform"])
    pack_json = tmp_path / "dso_pack.json"
    args.extend(["--json-out", str(pack_json)])
    rc = ap.main(args)
    assert rc == 0 and out_zip.is_file()
    return {"repo": repo, "base_oid": base_oid, "task_id": task_id, "stage": stage, "out_zip": out_zip, "affected_receipt": ar_p}


def _repack_zip_with_sums(src_dir: Path, out_zip: Path, *, drop_sums: bool = False, extra_file: tuple[str, bytes] | None = None, tamper_sums: bool = False) -> None:
    lines = []
    entries = []
    for root, dirs, files in os.walk(src_dir):
        dirs.sort()
        files.sort()
        for fn in files:
            if fn == "SHA256SUMS.txt":
                continue
            fp = Path(root) / fn
            rel = fp.relative_to(src_dir).as_posix()
            raw = fp.read_bytes()
            entries.append((rel, raw))
            h = hashlib.sha256(raw).hexdigest()
            if tamper_sums and rel == "plan.json":
                h = "0" * 64
            lines.append(f"{h}  {rel}")
    lines.sort(key=lambda ln: ln.split("  ", 1)[1])
    if not drop_sums:
        entries.append(("SHA256SUMS.txt", ("\n".join(lines) + "\n").encode("utf-8")))
    if extra_file is not None:
        entries.append(extra_file)
    entries.sort(key=lambda it: it[0])
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, raw in entries:
            zi = zipfile.ZipInfo(filename=rel, date_time=(1980, 1, 1, 0, 0, 0))
            zf.writestr(zi, raw)


# ---- C1 + TD-037 fast unit controls ----

def test_fast_unit_short_ascii_temp_dir_boundary_34_vs_35(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B3 / S1C-031: validate_temp_dir_max_path probe accepts 34-char root and rejects 35-char / 40-char / non-ASCII."""
    fallback = tmp_path / "fb"
    absent_hh = tmp_path / "no_hhaud"
    monkeypatch.setattr(Path, "mkdir", lambda self, *a, **k: None)

    prefix = "D:\\" if os.name == "nt" else "/"
    root_34 = Path(prefix + "a" * (34 - len(prefix)))
    root_35 = Path(prefix + "a" * (35 - len(prefix)))
    root_40 = Path(prefix + "a" * (40 - len(prefix)))
    root_non_ascii = Path(prefix + "中")
    assert len(str(root_34)) == 34
    assert len(str(root_35)) == 35
    assert len(str(root_40)) == 40

    assert _choose_short_ascii_root(fallback, is_nt=True, hhaud_root=absent_hh, system_temp=root_34) == root_34
    assert _choose_short_ascii_root(fallback, is_nt=True, hhaud_root=absent_hh, system_temp=root_35) == fallback
    assert _choose_short_ascii_root(fallback, is_nt=True, hhaud_root=absent_hh, system_temp=root_40) == fallback
    assert _choose_short_ascii_root(fallback, is_nt=True, hhaud_root=absent_hh, system_temp=root_non_ascii) == fallback


def test_fast_unit_short_ascii_temp_dir_absent_hhaud_real(tmp_path: Path) -> None:
    """S1C-031 / NB1: clean up self-created empty short root; never remove pre-existing or non-empty dirs."""
    fallback = tmp_path / "fallback_long"
    absent_hh = tmp_path / "absent_hhaud"
    real_short = Path(tempfile.gettempdir())
    if not _temp_root_fits_max_path(real_short):
        real_short = Path("C:/t17") if os.name == "nt" else Path("/tmp")
    created_root = not real_short.exists()
    real_short.mkdir(parents=True, exist_ok=True)
    td = None
    try:
        chosen = _choose_short_ascii_root(fallback, is_nt=True, hhaud_root=absent_hh, system_temp=real_short)
        assert chosen == real_short
        td = Path(tempfile.mkdtemp(prefix="d5u-", dir=str(chosen)))
        resolved, _info = ap.ensure_safe_temp_dir(str(td), [REPO_ROOT], max_rel_len=ap.EMX_PATCH_MAX_REL_LEN)
        assert resolved.is_dir()
    finally:
        if td is not None:
            shutil.rmtree(td, ignore_errors=True)
        if created_root:
            try:
                real_short.rmdir()
            except OSError:
                pass


def test_fast_unit_c1_verifier_tools_ast_closure_and_guard(tmp_path: Path) -> None:
    """C1(a)(b)(c): mechanical AST+subprocess closure matches VERIFIER_TOOLS, catches omissions, normalizes paths."""
    assert ap.check_verifier_tools_closure(REPO_ROOT) == []
    for required_dep in (
        "scripts/dso_verify.py",
        "scripts/diff_ast_mutate.py",
        "scripts/aud_pipeline.py",
        "scripts/draft_precheck.py",
        "scripts/prompt_builder.py",
        "scripts/batch_runner.py",
        "scripts/impact_scan.py",
        "scripts/bounded_process.py",
        "scripts/batch_sim.py",
        "scripts/gate4_groups.py",
        "scripts/production_template.py",
        "scripts/audit_packet.py",
    ):
        assert required_dep in ap.VERIFIER_TOOLS

    # C1(b) deletion guard: removing bounded_process from declared set MUST be caught.
    missing = ap.check_verifier_tools_closure(REPO_ROOT, ap.VERIFIER_TOOLS - {"scripts/bounded_process.py"})
    assert missing == ["scripts/bounded_process.py"]

    # C1(b) synthetic new local import & dso_verify subprocess target detection.
    fake_repo = tmp_path / "fake_repo"
    (fake_repo / "scripts").mkdir(parents=True)
    for root_rel in ap.VERIFIER_TOOL_ROOTS:
        (fake_repo / root_rel).write_text("x = 1\n", encoding="utf-8", newline="\n")
    (fake_repo / "scripts/dso_verify.py").write_text(
        "from pathlib import Path\nimport new_helper\np = Path('repo') / 'scripts/sub_helper.py'\n",
        encoding="utf-8",
        newline="\n",
    )
    (fake_repo / "scripts/new_helper.py").write_text("import transitive_helper\n", encoding="utf-8", newline="\n")
    (fake_repo / "scripts/transitive_helper.py").write_text("y = 2\n", encoding="utf-8", newline="\n")
    (fake_repo / "scripts/sub_helper.py").write_text("z = 3\n", encoding="utf-8", newline="\n")

    new_missing = ap.check_verifier_tools_closure(fake_repo, ap.VERIFIER_TOOLS)
    assert new_missing == ["scripts/new_helper.py", "scripts/sub_helper.py", "scripts/transitive_helper.py"]

    # C1(c) path normalization handles backslashes and ./ prefixes uniformly.
    elig_bs = ap.evaluate_d5_eligibility(
        ["scripts\\aud_pipeline.py", "./scripts\\bounded_process.py"],
        {"runner_update": False},
        linux_evidence="VERIFIED",
        spec_review_gate={"status": "VERIFIED"},
    )
    assert elig_bs["eligible"] is False
    assert elig_bs["reasons"] == ["TOUCHES_VERIFIER_TOOL"]
    assert elig_bs["touched_verifier_tools"] == ["scripts/aud_pipeline.py", "scripts/bounded_process.py"]

    # Direct _collect_verifier_deps AST/subprocess coverage + empty scripts dir compute_verifier_tools
    dep_tree = ast.parse(
        "import scripts.mod_a\n"
        "from scripts import mod_b\n"
        "from scripts.mod_c import fn\n"
        "from mod_d import fn2\n"
        "from . import rel_mod\n"
        "p1 = b / 'scripts/sub_x.py'\n"
        "p2 = b / 'sub_y.py'\n"
        "p3 = b / 'other/sub_z.py'\n"
        "p4 = b / 'scripts/sub_w.md'\n"
        "p5 = b / 'sub_w'\n"
        "p6 = b + 'scripts/sub_plus.py'\n"
    )
    avail = {n: f"scripts/{n}.py" for n in ("mod_a", "mod_b", "mod_c", "mod_d", "rel_mod", "sub_x", "sub_y", "sub_z", "sub_w", "sub_plus")}
    assert ap._collect_verifier_deps(dep_tree, avail, include_dso_subprocs=False) == {
        "scripts/mod_a.py", "scripts/mod_b.py", "scripts/mod_c.py", "scripts/mod_d.py",
    }
    assert ap._collect_verifier_deps(dep_tree, avail, include_dso_subprocs=True) == {
        "scripts/mod_a.py", "scripts/mod_b.py", "scripts/mod_c.py", "scripts/mod_d.py",
        "scripts/sub_x.py", "scripts/sub_y.py",
    }
    assert ap.compute_verifier_tools(tmp_path / "no_scripts_dir") == frozenset(ap.VERIFIER_TOOL_ROOTS)


def test_fast_unit_d5_eligibility_matrix_16_and_exempt_states() -> None:
    """Matrix 1 (16 combos): deterministic eligibility truth table + EXEMPT/NOT_APPLICABLE statuses."""
    combos = list(itertools.product(
        (False, True),
        (False, True),
        ("VERIFIED", "PENDING_SO"),
        ("VERIFIED", "MISSING"),
    ))
    assert len(combos) == 16
    for touches, ru, lin_ev, spec_st in combos:
        changed = ["scripts/bounded_process.py"] if touches else ["docs/TASKBOARD.md"]
        res = ap.evaluate_d5_eligibility(
            changed,
            {"runner_update": ru},
            linux_evidence=lin_ev,
            spec_review_gate={"status": spec_st},
        )
        want_reasons = []
        if touches:
            want_reasons.append("TOUCHES_VERIFIER_TOOL")
        if ru:
            want_reasons.append("RUNNER_UPDATE")
        if lin_ev != "VERIFIED":
            want_reasons.append("LINUX_EVIDENCE_NOT_VERIFIED")
        if spec_st not in ("VERIFIED", "EXEMPT", "NOT_APPLICABLE"):
            want_reasons.append("SPEC_REVIEW_NOT_VERIFIED")
        assert res["reasons"] == want_reasons
        assert res["eligible"] is (not want_reasons)
        assert res["so_cadence_check"] == "SO_RESPONSIBILITY_EVERY_5TH"
        assert res["verifier_tools_checked"] == sorted(ap.VERIFIER_TOOLS)
        assert "scripts/bounded_process.py" in res["verifier_tools_checked"]

    for ok_status in ("EXEMPT", "NOT_APPLICABLE"):
        ok_res = ap.evaluate_d5_eligibility(
            ["docs/notes.md"], {"runner_update": False},
            linux_evidence="VERIFIED", spec_review_gate={"status": ok_status},
        )
        assert ok_res["eligible"] is True and ok_res["reasons"] == []
    assert ap.evaluate_d5_eligibility(
        [None, "docs/notes.md"], None, linux_evidence="VERIFIED", spec_review_gate={"status": "VERIFIED"},
    )["eligible"] is True


def test_fast_unit_t1a_t1c_dso_pack_d5_check_parity_and_c2_readonly_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T1a+T1c+C2: dso-pack manifest + Base dso_verify compatibility + read-only d5-check (.git untouched)."""
    built = _build_valid_d5_pack(tmp_path / "eligible")
    repo, out_zip = built["repo"], built["out_zip"]

    # Base dso_verify._check_pack_integrity compatibility
    unpack = tmp_path / "unpack"
    extracted = dv.safe_extract_zip(out_zip, unpack)
    ok_pi, reason_pi, _det, _ = dv._check_pack_integrity(unpack, extracted)
    assert ok_pi is True and reason_pi == "OK"

    em = json.loads((unpack / "EVIDENCE_MANIFEST.json").read_text(encoding="utf-8"))
    assert em["schema_version"] == 1
    assert em["d5_eligibility"]["eligible"] is True
    assert em["d5_eligibility"]["so_cadence_check"] == "SO_RESPONSIBILITY_EVERY_5TH"
    assert em["d5_provenance"]["command"] == ["scripts/aud_pipeline.py", "dso-pack"]
    assert em["d5_provenance"]["tool"] == ap.TOOL_NAME
    assert em["d5_provenance"]["tool_version"] == ap.TOOL_VERSION
    assert em["d5_provenance"]["output_sha256"] == ap._canonical_sha256(em["files"])
    assert em["d5_provenance"]["result"] == "PASS"
    for r in em["runs"]:
        assert {"step", "elapsed_sec", "status", "tool", "tool_version", "result"} <= set(r)
        assert r["tool"] == ap.TOOL_NAME and r["result"] == r["status"]

    # C2(a)(b): Snapshot repo/.git before & after d5-check; assert byte+mtime equality.
    before_git = _snapshot_git_dir(repo / ".git")
    chk_json = tmp_path / "d5_chk.json"
    with _short_ascii_temp_dir(tmp_path) as short_td:
        rc = ap.main(["d5-check", "--repo", str(repo), "--pack", str(out_zip), "--temp-dir", short_td, "--json-out", str(chk_json)])
    after_git = _snapshot_git_dir(repo / ".git")
    assert rc == ap.EXIT_PASS
    assert after_git == before_git
    chk_doc = json.loads(chk_json.read_text(encoding="utf-8"))
    assert chk_doc["overall_status"] == "PASS" and chk_doc["task_id"] == built["task_id"]
    assert 0.0 <= chk_doc["elapsed_sec"] < 60.0
    assert [c["name"] for c in chk_doc["checks"]] == ["safe_archive", "sha256sums", "manifest_provenance", "patch_authors_parity", "d5_eligibility"]

    # Direct verify_d5_pack monotonic elapsed_sec + clone_fn + apply --check spy
    clone_calls: list[Path] = []
    git_cmds: list[list[str]] = []
    real_rgb = ap._run_git_bounded

    def _spy_clone(rp: Path, dst: Path, cwd: str) -> None:
        ap._default_d5_clone(rp, dst, cwd)
        clone_calls.append(rp)

    def _spy_rgb(cwd_p: Path, args_list: list[str], **_kw):
        git_cmds.append(list(args_list))
        return real_rgb(cwd_p, args_list)

    with monkeypatch.context() as mp, _short_ascii_temp_dir(tmp_path) as short_td:
        mp.setattr(ap.time, "monotonic", lambda: 1000.25 if clone_calls else 1000.0)
        mp.setattr(ap, "_run_git_bounded", _spy_rgb)
        spy_rep = ap.verify_d5_pack(repo=repo, pack_path=out_zip, temp_dir=short_td, clone_fn=_spy_clone)
    assert spy_rep["elapsed_sec"] == 0.25 and len(clone_calls) == 1
    assert any(c[:2] == ["apply", "--check"] for c in git_cmds)

    # _dso_pack_exec definition.json resolution paths (stage/definition.json only, external --definition only, neither)
    def_true = tmp_path / "ext_def_ru.json"
    def_true.write_bytes((json.dumps({"task_id": built["task_id"], "base_oid": built["base_oid"], "kind": "production", "runner_update": True}) + "\n").encode("utf-8"))
    for case_name, mut_stage, extra_cli, want_ru in (
        ("stage_only", lambda sd: (sd / "definition.json").write_bytes(def_true.read_bytes()), [], True),
        ("ext_only", lambda sd: (sd / "definition.json").unlink(), ["--definition", str(def_true)], True),
        ("neither", lambda sd: None, [], False),
    ):
        c_dir = tmp_path / f"defn_{case_name}"
        c_built = _build_valid_d5_pack(c_dir)
        st_sub = tmp_path / f"st_{case_name}"
        shutil.copytree(c_built["stage"], st_sub)
        for rm_name in ("EVIDENCE_MANIFEST.json", "SHA256SUMS.txt"):
            if (st_sub / rm_name).exists():
                (st_sub / rm_name).unlink()
        mut_stage(st_sub)
        z_out = tmp_path / f"{case_name}.zip"
        assert ap.main([
            "dso-pack", "--repo", str(c_built["repo"]), "--base", c_built["base_oid"],
            "--task-id", c_built["task_id"], "--stage-dir", str(st_sub),
            "--patch", str(st_sub / "author.patch"), "--affected-receipt", str(c_built["affected_receipt"]),
            "--out-zip", str(z_out), *extra_cli,
        ]) == 0
        with zipfile.ZipFile(z_out) as zf:
            em_case = json.loads(zf.read("EVIDENCE_MANIFEST.json").decode("utf-8"))
        assert ("RUNNER_UPDATE" in em_case["d5_eligibility"]["reasons"]) is want_ru
        assert em_case["d5_eligibility"]["eligible"] is (not want_ru)
    # NB1 negative: omitting --affected-receipt on a patched pack fails closed
    z_miss_ar = tmp_path / "missing_ar.zip"
    st_miss = tmp_path / "st_missing_ar"
    shutil.copytree(built["stage"], st_miss)
    for rm_name in ("EVIDENCE_MANIFEST.json", "SHA256SUMS.txt"):
        if (st_miss / rm_name).exists():
            (st_miss / rm_name).unlink()
    if (st_miss / "evidence" / "affected-receipt.json").exists():
        (st_miss / "evidence" / "affected-receipt.json").unlink()
    assert ap.main([
        "dso-pack", "--repo", str(built["repo"]), "--base", built["base_oid"],
        "--task-id", built["task_id"], "--stage-dir", str(st_miss),
        "--patch", str(st_miss / "author.patch"), "--out-zip", str(z_miss_ar),
    ]) == ap.EXIT_CHECK_FAIL and not z_miss_ar.exists()

    # C2(b) negative: writing into repo/.git would mutate snapshot and be caught by the guard.
    (repo / ".git" / "c2_probe.tmp").write_bytes(b"dirty")
    assert _snapshot_git_dir(repo / ".git") != before_git

    # Verifier-touching pack marks d5_eligibility eligible=False with TOUCHES_VERIFIER_TOOL + RUNNER_UPDATE
    v_built = _build_valid_d5_pack(
        tmp_path / "verifier_mod",
        rel_path="scripts/bounded_process.py",
        base_bytes=b"def x():\n    return 1\n",
        new_bytes=b"def x():\n    return 2\n",
        runner_update=True,
    )
    with zipfile.ZipFile(v_built["out_zip"]) as zf:
        v_em = json.loads(zf.read("EVIDENCE_MANIFEST.json").decode("utf-8"))
    assert v_em["d5_eligibility"]["eligible"] is False
    assert v_em["d5_eligibility"]["reasons"] == ["TOUCHES_VERIFIER_TOOL", "RUNNER_UPDATE"]
    with _short_ascii_temp_dir(tmp_path) as short_td:
        assert ap.main(["d5-check", "--repo", str(v_built["repo"]), "--pack", str(v_built["out_zip"]), "--temp-dir", short_td]) == 0


def test_fast_unit_t1c_d5_check_fail_closed_negatives(tmp_path: Path) -> None:
    """T1c negatives: missing/tampered manifest, provenance, eligibility, sums, author parity, unsafe ZIP, cache."""
    base_built = _build_valid_d5_pack(tmp_path / "base")
    repo = base_built["repo"]

    def _run_bad_dir(name: str, src_dir: Path, **repack_kw) -> str:
        zp = tmp_path / f"{name}.zip"
        _repack_zip_with_sums(src_dir, zp, **repack_kw)
        out_j = tmp_path / f"{name}.json"
        with _short_ascii_temp_dir(tmp_path) as short_td:
            rc = ap.main(["d5-check", "--repo", str(repo), "--pack", str(zp), "--temp-dir", short_td, "--json-out", str(out_j)])
        assert rc == ap.EXIT_CHECK_FAIL
        return json.loads(out_j.read_text(encoding="utf-8"))["overall_status"]

    def _copy_stage(name: str) -> Path:
        dst = tmp_path / name
        shutil.copytree(base_built["stage"], dst)
        return dst

    # 1. Missing EVIDENCE_MANIFEST.json
    d1 = _copy_stage("s_missing_man")
    (d1 / "EVIDENCE_MANIFEST.json").unlink()
    assert _run_bad_dir("m1", d1) == "MANIFEST_MISSING"

    # 2. d5_provenance missing output_sha256
    d2 = _copy_stage("s_no_outsha")
    em2 = json.loads((d2 / "EVIDENCE_MANIFEST.json").read_text(encoding="utf-8"))
    em2["d5_provenance"].pop("output_sha256")
    (d2 / "EVIDENCE_MANIFEST.json").write_bytes((json.dumps(em2) + "\n").encode("utf-8"))
    assert _run_bad_dir("m2", d2) == "MANIFEST_INVALID"

    # 3. d5_provenance input_shas missing prompt
    d3 = _copy_stage("s_no_prompt_sha")
    em3 = json.loads((d3 / "EVIDENCE_MANIFEST.json").read_text(encoding="utf-8"))
    em3["d5_provenance"]["input_shas"].pop("prompt")
    (d3 / "EVIDENCE_MANIFEST.json").write_bytes((json.dumps(em3) + "\n").encode("utf-8"))
    assert _run_bad_dir("m3", d3) == "MANIFEST_INVALID"

    # 4. d5_provenance tampered output_sha256 & non-hex tool_sha256
    d4 = _copy_stage("s_tamper_outsha")
    em4 = json.loads((d4 / "EVIDENCE_MANIFEST.json").read_text(encoding="utf-8"))
    em4["d5_provenance"]["output_sha256"] = "0" * 64
    (d4 / "EVIDENCE_MANIFEST.json").write_bytes((json.dumps(em4) + "\n").encode("utf-8"))
    assert _run_bad_dir("m4", d4) == "MANIFEST_INVALID"

    d4b = _copy_stage("s_bad_hex")
    em4b = json.loads((d4b / "EVIDENCE_MANIFEST.json").read_text(encoding="utf-8"))
    em4b["d5_provenance"]["tool_sha256"] = "z" * 64
    (d4b / "EVIDENCE_MANIFEST.json").write_bytes((json.dumps(em4b) + "\n").encode("utf-8"))
    assert _run_bad_dir("m4b", d4b) == "MANIFEST_INVALID"

    # 5. manifest files mismatch (tampered size)
    d5 = _copy_stage("s_file_mismatch")
    em5 = json.loads((d5 / "EVIDENCE_MANIFEST.json").read_text(encoding="utf-8"))
    em5["files"]["plan.json"]["bytes"] += 1
    (d5 / "EVIDENCE_MANIFEST.json").write_bytes((json.dumps(em5) + "\n").encode("utf-8"))
    assert _run_bad_dir("m5", d5) == "MANIFEST_FILE_MISMATCH"

    # 6. Forged d5_eligibility
    d6 = _copy_stage("s_forged_elig")
    em6 = json.loads((d6 / "EVIDENCE_MANIFEST.json").read_text(encoding="utf-8"))
    em6["d5_eligibility"]["eligible"] = False
    (d6 / "EVIDENCE_MANIFEST.json").write_bytes((json.dumps(em6) + "\n").encode("utf-8"))
    assert _run_bad_dir("m6", d6) == "ELIGIBILITY_MISMATCH"

    # 7. Ghost file in ZIP & tampered SHA256SUMS & missing SHA256SUMS
    assert _run_bad_dir("m7_ghost", _copy_stage("s_ghost"), extra_file=("ghost.txt", b"boo")) == "SHA256_MISMATCH"
    assert _run_bad_dir("m7_badsum", _copy_stage("s_badsum"), tamper_sums=True) == "SHA256_MISMATCH"
    assert _run_bad_dir("m7_nosum", _copy_stage("s_nosum"), drop_sums=True) == "SHA256SUMS_INVALID"

    # 8. authors/ file bytes altered with internally consistent manifest & sums -> PATCH_OR_AUTHORS_MISMATCH
    d8 = _copy_stage("s_author_drift")
    (d8 / "authors" / "docs" / "notes.md").write_bytes(b"# Notes\ndrift!\n")
    em8 = json.loads((d8 / "EVIDENCE_MANIFEST.json").read_text(encoding="utf-8"))
    em8["files"]["authors/docs/notes.md"] = {"sha256": hashlib.sha256(b"# Notes\ndrift!\n").hexdigest(), "bytes": 15}
    em8["d5_provenance"]["output_sha256"] = ap._canonical_sha256(em8["files"])
    (d8 / "EVIDENCE_MANIFEST.json").write_bytes((json.dumps(em8) + "\n").encode("utf-8"))
    assert _run_bad_dir("m8", d8) == "PATCH_OR_AUTHORS_MISMATCH"

    # 9. Unsafe traversal / bytecode (.pyc and .pyo) in ZIP + missing --pack arg
    z_trav = tmp_path / "trav.zip"
    with zipfile.ZipFile(z_trav, "w") as zf:
        zf.writestr("../evil.txt", b"x")
    with _short_ascii_temp_dir(tmp_path) as short_td:
        j_trav = tmp_path / "trav.json"
        rc_t = ap.main(["d5-check", "--repo", str(repo), "--pack", str(z_trav), "--temp-dir", short_td, "--json-out", str(j_trav)])
        assert rc_t == ap.EXIT_CHECK_FAIL and json.loads(j_trav.read_text(encoding="utf-8"))["overall_status"] == "UNSAFE_ARCHIVE"

    for bc_idx, bc_rel in enumerate(("scripts/__pycache__/x.pyc", "scripts/x.pyo")):
        z_pyc = tmp_path / f"pyc_{bc_idx}.zip"
        with zipfile.ZipFile(z_pyc, "w") as zf:
            zf.writestr(bc_rel, b"x")
        with _short_ascii_temp_dir(tmp_path) as short_td:
            j_pyc = tmp_path / f"pyc_{bc_idx}.json"
            rc_p = ap.main(["d5-check", "--repo", str(repo), "--pack", str(z_pyc), "--temp-dir", short_td, "--json-out", str(j_pyc)])
            assert rc_p == ap.EXIT_CHECK_FAIL and json.loads(j_pyc.read_text(encoding="utf-8"))["overall_status"] == "BYTECODE_IN_PACK"

    assert ap.main(["d5-check", "--repo", str(repo)]) == ap.EXIT_INVALID_ARGS

    # 9b. Direct _verify_d5_manifest_and_provenance fail-closed matrix
    valid_em = json.loads((base_built["stage"] / "EVIDENCE_MANIFEST.json").read_text(encoding="utf-8"))
    valid_shas = {rel: meta["sha256"] for rel, meta in valid_em["files"].items()}
    valid_shas["EVIDENCE_MANIFEST.json"] = "c" * 64
    for bad_kind, mut_em, want_rc in (
        ("schema_v2", lambda d: d.__setitem__("schema_version", 2), "MANIFEST_INVALID"),
        ("files_list", lambda d: d.__setitem__("files", []), "MANIFEST_INVALID"),
        ("files_missing_plan", lambda d: d["files"].pop("plan.json"), "MANIFEST_FILE_MISMATCH"),
        ("files_meta_not_dict", lambda d: d["files"].__setitem__("plan.json", "not_dict"), "MANIFEST_FILE_MISMATCH"),
        ("prov_not_dict", lambda d: d.__setitem__("d5_provenance", "not_dict"), "MANIFEST_INVALID"),
        ("cmd_not_list", lambda d: d["d5_provenance"].__setitem__("command", "not_list"), "MANIFEST_INVALID"),
        ("tool_empty", lambda d: d["d5_provenance"].__setitem__("tool", ""), "MANIFEST_INVALID"),
        ("tool_ver_empty", lambda d: d["d5_provenance"].__setitem__("tool_version", ""), "MANIFEST_INVALID"),
        ("result_fail", lambda d: d["d5_provenance"].__setitem__("result", "FAIL"), "MANIFEST_INVALID"),
    ):
        em_mut = json.loads(json.dumps(valid_em))
        mut_em(em_mut)
        with pytest.raises(ap.PipelineError) as exc_mp:
            ap._verify_d5_manifest_and_provenance(em_mut, base_built["stage"], valid_shas, task_id=base_built["task_id"])
        assert exc_mp.value.reason_code == want_rc, bad_kind

    # 9c. verify_d5_pack parity negatives: undeclared patch change, missing authors file, deleted patched target, wrong authors.json sha
    def _rebuild_em(st_dir: Path) -> None:
        files_meta = {}
        for root_p, dirs_p, fns in os.walk(st_dir):
            dirs_p.sort()
            fns.sort()
            for fn in fns:
                if fn in ("EVIDENCE_MANIFEST.json", "SHA256SUMS.txt"):
                    continue
                fp = Path(root_p) / fn
                rel = fp.relative_to(st_dir).as_posix()
                raw = fp.read_bytes()
                files_meta[rel] = {"sha256": ap._sha256_bytes(raw), "bytes": len(raw)}
        em_new = json.loads((st_dir / "EVIDENCE_MANIFEST.json").read_text(encoding="utf-8"))
        em_new["files"] = files_meta
        em_new["d5_provenance"] = ap._build_d5_provenance(files_meta, base_built["task_id"])
        (st_dir / "EVIDENCE_MANIFEST.json").write_bytes((json.dumps(em_new) + "\n").encode("utf-8"))

    # Missing authors/docs/notes.md -> PATCH_OR_AUTHORS_MISMATCH
    d_miss_au = _copy_stage("s_miss_au")
    (d_miss_au / "authors" / "docs" / "notes.md").unlink()
    _rebuild_em(d_miss_au)
    assert _run_bad_dir("m9_miss_au", d_miss_au) == "PATCH_OR_AUTHORS_MISMATCH"

    # Extra file modified by author.patch not in authors.json -> PATCH_OR_AUTHORS_MISMATCH
    d_extra_p = _copy_stage("s_extra_p")
    extra_clone = tmp_path / "extra_p_clone"
    _run_git(tmp_path, "clone", "-q", str(repo), str(extra_clone))
    _run_git(extra_clone, "checkout", "-q", base_built["base_oid"])
    (extra_clone / "docs/notes.md").write_bytes(b"# Notes\nnew line\n")
    (extra_clone / "docs/extra.md").write_bytes(b"extra\n")
    _run_git(extra_clone, "add", "-A")
    (d_extra_p / "author.patch").write_bytes(_run_git(extra_clone, "diff", "--cached", "--binary", base_built["base_oid"]))
    _rebuild_em(d_extra_p)
    assert _run_bad_dir("m9_extra_p", d_extra_p) == "PATCH_OR_AUTHORS_MISMATCH"

    # Patch deletes docs/notes.md while authors.json declares it -> PATCH_OR_AUTHORS_MISMATCH
    d_del_p = _copy_stage("s_del_p")
    del_clone = tmp_path / "del_p_clone"
    _run_git(tmp_path, "clone", "-q", str(repo), str(del_clone))
    _run_git(del_clone, "checkout", "-q", base_built["base_oid"])
    (del_clone / "docs/notes.md").unlink()
    _run_git(del_clone, "add", "-A")
    (d_del_p / "author.patch").write_bytes(_run_git(del_clone, "diff", "--cached", "--binary", base_built["base_oid"]))
    _rebuild_em(d_del_p)
    assert _run_bad_dir("m9_del_p", d_del_p) == "PATCH_OR_AUTHORS_MISMATCH"

    # authors.json wrong sha256 -> PATCH_OR_AUTHORS_MISMATCH
    d_bad_au_sha = _copy_stage("s_bad_au_sha")
    au_doc = json.loads((d_bad_au_sha / "authors.json").read_text(encoding="utf-8"))
    au_doc["authors"][0]["sha256"] = "0" * 64
    (d_bad_au_sha / "authors.json").write_bytes((json.dumps(au_doc) + "\n").encode("utf-8"))
    _rebuild_em(d_bad_au_sha)
    assert _run_bad_dir("m9_bad_au_sha", d_bad_au_sha) == "PATCH_OR_AUTHORS_MISMATCH"

    # 10. store_stage_cache refuses d5-check
    cdir = tmp_path / "cache"
    k = "a" * 64
    ap.store_stage_cache(cdir, "d5-check", k, {"exit_code": 0, "overall_status": "PASS", "tested_tree_oid": "b" * 40})
    assert not (cdir / f"{k}.json").exists()


# ---- TD-172 + C3 fast unit controls ----

def test_fast_unit_td172_drive_norm_matrix_12_and_c3_whitelist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """TD-172 + C3(a)(b)(c): drive normalization without Path.resolve, runtime_env whitelist parity, Matrix 2 (12 combos) & secret scrubbing."""
    # Never rely on Path.resolve() for drive-case normalization
    def _forbid_resolve(self, *a, **kw):
        raise AssertionError("Path.resolve must not be called")

    monkeypatch.setattr(Path, "resolve", _forbid_resolve)
    assert q2._normalize_python_executable("c:\\nonexistent\\venv\\Scripts\\python.exe", is_windows=True) == "C:\\nonexistent\\venv\\Scripts\\python.exe"
    assert q2._normalize_python_executable("C:\\nonexistent\\venv\\Scripts\\python.exe", is_windows=True) == "C:\\nonexistent\\venv\\Scripts\\python.exe"
    assert q2._normalize_python_executable("c:\\x", is_windows=False) == "c:\\x"
    assert q2._normalize_python_executable("/usr/bin/python3", is_windows=True) == "/usr/bin/python3"
    assert q2._normalize_python_executable("1:\\x", is_windows=True) == "1:\\x"
    assert q2._normalize_python_executable(None, is_windows=True) is None
    monkeypatch.undo()
    assert q2._extract_runtime_env_summary(None) == {}
    assert q2._format_runtime_env_diff_lines([
        {"key": "encoding_env", "cached": {"z": "中文", "a": 1}, "current": {"a": 2, "z": "中文"}},
    ]) == ['BASE_CACHE_RUNTIME_ENV_DIFF key=encoding_env cached={"a":1,"z":"中文"} current={"a":2,"z":"中文"}']

    # _diagnose_runtime_env_diffs unit boundaries (missing/empty/dir-named/txt/sort order/bad summary/size cap)
    assert q2._diagnose_runtime_env_diffs(tmp_path / "no_cdir", tree_oid if False else "a" * 40, {}) == []
    empty_cdir = tmp_path / "empty_cdir"
    empty_cdir.mkdir()
    assert q2._diagnose_runtime_env_diffs(empty_cdir, "a" * 40, {}) == []

    diag_cdir = tmp_path / "diag_cdir"
    diag_cdir.mkdir()
    (diag_cdir / f"{'a' * 64}.json").mkdir()
    (diag_cdir / "notes.txt").write_text("ignore\n", encoding="utf-8", newline="\n")
    t_oid = "d" * 40
    wrong_oid_f = diag_cdir / f"{'1' * 64}.json"
    wrong_oid_f.write_bytes((json.dumps({"payload": {"base_tree_oid": "e" * 40, "runtime_env_summary": {"python_version": "3.0.0"}}}) + "\n").encode("utf-8"))
    assert q2._diagnose_runtime_env_diffs(diag_cdir, t_oid, {"python_version": "3.14.0"}) == []

    older_f = diag_cdir / f"{'2' * 64}.json"
    older_raw = (json.dumps({"payload": {"base_tree_oid": t_oid, "runtime_env_summary": {"python_version": "3.11.0"}}}) + "\n").encode("utf-8")
    older_f.write_bytes(older_raw)
    newer_f = diag_cdir / f"{'3' * 64}.json"
    newer_raw = (json.dumps({"payload": {"base_tree_oid": t_oid, "runtime_env_summary": {"python_version": "3.12.0"}}}) + "\n").encode("utf-8")
    newer_f.write_bytes(newer_raw)
    now_s = 1767091200.0
    os.utime(older_f, (now_s - 20, now_s - 20))
    os.utime(newer_f, (now_s - 10, now_s - 10))
    os.utime(wrong_oid_f, (now_s + 50, now_s + 50))

    real_is_file = Path.is_file
    follow_calls: list[bool | None] = []

    def _spy_is_file(self, *a, **kw):
        if self.parent == diag_cdir:
            follow_calls.append(kw.get("follow_symlinks"))
        return real_is_file(self, *a, **kw)

    with monkeypatch.context() as mp_d:
        mp_d.setattr(Path, "is_file", _spy_is_file)
        diffs_pick = q2._diagnose_runtime_env_diffs(diag_cdir, t_oid, {"python_version": "3.14.0"})
    assert diffs_pick == [{"key": "python_version", "cached": "3.12.0", "current": "3.14.0"}]
    assert any(fc is False for fc in follow_calls)

    # Newest non-dict runtime_env_summary is skipped in favor of next valid entry
    bad_sum_f = diag_cdir / f"{'4' * 64}.json"
    bad_sum_f.write_bytes((json.dumps({"payload": {"base_tree_oid": t_oid, "runtime_env_summary": "bad"}}) + "\n").encode("utf-8"))
    os.utime(bad_sum_f, (now_s + 20, now_s + 20))
    assert q2._diagnose_runtime_env_diffs(diag_cdir, t_oid, {"python_version": "3.14.0"}) == [{"key": "python_version", "cached": "3.12.0", "current": "3.14.0"}]
    bad_sum_f.unlink()

    # Exact MAX_BASE_CACHE_BYTES boundary (size == limit passes; size - 1 fails closed to [])
    older_f.unlink()
    with monkeypatch.context() as mp_sz:
        mp_sz.setattr(q2, "MAX_BASE_CACHE_BYTES", len(newer_raw))
        assert len(q2._diagnose_runtime_env_diffs(diag_cdir, t_oid, {"python_version": "3.14.0"})) == 1
        mp_sz.setattr(q2, "MAX_BASE_CACHE_BYTES", len(newer_raw) - 1)
        assert q2._diagnose_runtime_env_diffs(diag_cdir, t_oid, {"python_version": "3.14.0"}) == []

    # C3(a)(b)(c): whitelist uses clone_git_config (not git_config) and includes env_vars; every key present in runtime_env
    assert "clone_git_config" in q2.RUNTIME_ENV_SAFE_DIFF_KEYS
    assert "env_vars" in q2.RUNTIME_ENV_SAFE_DIFF_KEYS
    assert "git_config" not in q2.RUNTIME_ENV_SAFE_DIFF_KEYS

    bc = tmp_path / "bc"
    base_oid = _init_mini_repo(bc, {"README.md": b"hi\n"})
    tree_oid = _run_git(bc, "rev-parse", "HEAD^{tree}").decode("utf-8").strip()
    verify_env = q2._build_verify_all_env({"CI": "false", "TEST_SECRET_TOKEN": "SUPER_SECRET_XYZ"}, work=tmp_path, clone_name="baseclone", gate4_mode="sequential")
    parts = q2._base_cache_key_parts(
        base_oid=base_oid, base_tree_oid=tree_oid, baseclone=bc,
        gate4_mode="sequential", groups_n=1, effective_timeout=1800, verify_env=verify_env,
    )
    assert set(q2.RUNTIME_ENV_SAFE_DIFF_KEYS) <= set(parts["runtime_env"])
    assert "TEST_SECRET_TOKEN" not in json.dumps(q2._extract_runtime_env_summary(parts["runtime_env"]))

    # Matrix 2 (2 x 2 x 3 = 12 combinations); mock static q2.cmd inside matrix loop only
    def _static_cmd(args, cwd, **_kw):
        if args[:1] == ["node"]:
            return 0, b"v24.21.0\n"
        if args[:2] == ["git", "--version"]:
            return 0, b"git version 2.47.0\n"
        return 0, b"false\n"

    m2_combos = list(itertools.product((False, True), ("lower", "upper"), ("hit", "diff_runtime_env", "no_matching_base")))
    assert len(m2_combos) == 12
    assert q2._base_cache_miss_hint("NO_MATCHING_BASE_TREE") == "NO_WARM_CACHE_FOR_BASE_TREE"
    assert q2._base_cache_miss_hint("DIFF_COMPONENTS:runtime_env") is None
    assert q2._base_cache_miss_hint(None) is None

    def _fake_verify_clone(w, name, *, eff_timeout, env, gate4_mode):
        lp = w / f"base_diff_verify_all-{name}.log"
        lp.write_bytes(b"ALL 5 GATES PASSED\n")
        return 0, q2._parse_gate_bytes(b"ALL 5 GATES PASSED\n"), lp

    monkeypatch.setattr(q2, "_run_verify_clone", _fake_verify_clone)
    with monkeypatch.context() as mp:
        mp.setattr(q2, "cmd", _static_cmd)
        for idx, (is_win, dcase, outcome) in enumerate(m2_combos):
            py_lower = "c:\\x\\venv\\python.exe"
            py_upper = "C:\\x\\venv\\python.exe"
            sub = tmp_path / f"m2_{idx}"
            cdir = sub / "cache"
            wd = sub / "work"
            wd.mkdir(parents=True)
            chosen_py = py_lower if dcase == "lower" else py_upper

            mp.setattr(sys, "platform", "win32" if is_win else "linux")
            mp.setattr(sys, "executable", py_lower)
            k_lower = q2.compute_base_cache_key(
                base_oid=base_oid, base_tree_oid=tree_oid, baseclone=bc,
                gate4_mode="sequential", groups_n=1, effective_timeout=1800, verify_env=verify_env,
            )
            mp.setattr(sys, "executable", py_upper)
            k_upper = q2.compute_base_cache_key(
                base_oid=base_oid, base_tree_oid=tree_oid, baseclone=bc,
                gate4_mode="sequential", groups_n=1, effective_timeout=1800, verify_env=verify_env,
            )
            assert (k_lower == k_upper) is is_win

            mp.setattr(sys, "executable", chosen_py)
            cur_parts = q2._base_cache_key_parts(
                base_oid=base_oid, base_tree_oid=tree_oid, baseclone=bc,
                gate4_mode="sequential", groups_n=1, effective_timeout=1800, verify_env=verify_env,
            )
            cur_key = q2._canonical_sha256(cur_parts)
            cur_comp = q2._key_component_shas(cur_parts)

            fake_log_bytes = b"ALL 5 GATES PASSED\n"
            fake_gate = q2._parse_gate_bytes(fake_log_bytes)
            if outcome in ("hit", "diff_runtime_env"):
                stored_runtime = dict(cur_parts["runtime_env"])
                if outcome == "diff_runtime_env":
                    stored_runtime["python_version"] = "3.13.9"
                    stored_parts = dict(cur_parts, runtime_env=stored_runtime)
                    store_key = q2._canonical_sha256(stored_parts)
                    store_comp = q2._key_component_shas(stored_parts)
                else:
                    store_key = cur_key
                    store_comp = cur_comp
                q2.store_base_cache(cdir, store_key, payload={
                    "base_oid": base_oid, "base_tree_oid": tree_oid,
                    "gate4_mode": "sequential", "gate4_groups_n": 1,
                    "key_component_shas": store_comp,
                    "runtime_env_summary": q2._extract_runtime_env_summary(stored_runtime),
                    "base_rc": 0, "base_gate": fake_gate,
                    "base_log_sha256": fake_gate["LOG_SHA256"],
                    "base_log_b64": base64.b64encode(fake_log_bytes).decode("ascii"),
                })
            else:
                q2.store_base_cache(cdir, "b" * 64, payload={
                    "base_oid": "f" * 40, "base_tree_oid": "9" * 40,
                    "gate4_mode": "sequential", "gate4_groups_n": 1,
                    "key_component_shas": cur_comp,
                    "runtime_env_summary": q2._extract_runtime_env_summary(cur_parts["runtime_env"]),
                    "base_rc": 0, "base_gate": fake_gate,
                    "base_log_sha256": fake_gate["LOG_SHA256"],
                    "base_log_b64": base64.b64encode(fake_log_bytes).decode("ascii"),
                })

            shutil.copytree(bc, wd / "baseclone")

            _rc, _g, info = q2._run_or_load_base_verify(
                wd, base_oid, tree_oid, verify_env,
                gate4_mode="sequential", groups_n=1, eff_timeout=1800,
                cache_dir=cdir, lock_wait_sec=0, caller="precheck",
            )
            if outcome == "hit":
                assert info["hit"] is True and info["miss_reason"] is None and info["miss_hint"] is None
            elif outcome == "diff_runtime_env":
                assert info["hit"] is False and "runtime_env" in str(info["miss_reason"])
                assert info["miss_hint"] is None
                assert any(d["key"] == "python_version" and d["cached"] == "3.13.9" for d in info["runtime_env_diffs"])
                lines = q2._format_runtime_env_diff_lines(info["runtime_env_diffs"])
                assert any(ln.startswith('BASE_CACHE_RUNTIME_ENV_DIFF key=python_version cached="3.13.9"') for ln in lines)
                assert "SUPER_SECRET_XYZ" not in "\n".join(lines)
            else:
                assert info["hit"] is False and info["miss_reason"] == "NO_MATCHING_BASE_TREE"
                assert info["miss_hint"] == "NO_WARM_CACHE_FOR_BASE_TREE"

            for jp in cdir.glob("*.json"):
                assert "SUPER_SECRET_XYZ" not in jp.read_text(encoding="utf-8")

    # End-to-end stdout check on execute_warm_base_cache printing BASE_CACHE_HINT
    warm_src = tmp_path / "warm_src"
    w_base = _init_mini_repo(warm_src, {"a.txt": b"1\n"})
    warm_cdir = tmp_path / "warm_cache"
    warm_wd = tmp_path / "warm_wd"
    q2.store_base_cache(warm_cdir, "c" * 64, payload={
        "base_oid": "e" * 40, "base_tree_oid": "1" * 40,
        "gate4_mode": "sequential", "gate4_groups_n": 1,
        "key_component_shas": {"base_oid": "x"},
        "base_rc": 0, "base_gate": q2._parse_gate_bytes(b"ALL 5 GATES PASSED\n"),
        "base_log_sha256": q2.sha(b"ALL 5 GATES PASSED\n"),
        "base_log_b64": base64.b64encode(b"ALL 5 GATES PASSED\n").decode("ascii"),
    })
    capsys.readouterr()
    assert q2.main([
        "--warm-base-cache", "--source", str(warm_src), "--base-cache-dir", str(warm_cdir),
        "--workdir", str(warm_wd), "--gate4-mode", "sequential",
    ]) == 0
    warm_out = capsys.readouterr().out
    assert "BASE_CACHE_HINT=NO_WARM_CACHE_FOR_BASE_TREE" in warm_out

    # miss_reason DIFF_COMPONENTS:tool_shas (without runtime_env) leaves runtime_env_diffs empty even if summary differs
    ts_sub = tmp_path / "tool_sha_miss"
    ts_cdir = ts_sub / "cache"
    ts_wd = ts_sub / "work"
    ts_wd.mkdir(parents=True)
    shutil.copytree(bc, ts_wd / "baseclone")
    with monkeypatch.context() as mp_ts:
        mp_ts.setattr(q2, "cmd", _static_cmd)
        ts_parts = q2._base_cache_key_parts(
            base_oid=base_oid, base_tree_oid=tree_oid, baseclone=bc,
            gate4_mode="sequential", groups_n=1, effective_timeout=1800, verify_env=verify_env,
        )
        ts_comp = q2._key_component_shas(ts_parts)
        ts_comp_diff = dict(ts_comp, tool_shas="0" * 64)
        fake_b = b"ALL 5 GATES PASSED\n"
        q2.store_base_cache(ts_cdir, "9" * 64, payload={
            "base_oid": base_oid, "base_tree_oid": tree_oid,
            "gate4_mode": "sequential", "gate4_groups_n": 1,
            "key_component_shas": ts_comp_diff,
            "runtime_env_summary": {"python_version": "0.0.0"},
            "base_rc": 0, "base_gate": q2._parse_gate_bytes(fake_b),
            "base_log_sha256": q2.sha(fake_b), "base_log_b64": base64.b64encode(fake_b).decode("ascii"),
        })
        _r_ts, _g_ts, info_ts = q2._run_or_load_base_verify(
            ts_wd, base_oid, tree_oid, verify_env,
            gate4_mode="sequential", groups_n=1, eff_timeout=1800,
            cache_dir=ts_cdir, lock_wait_sec=0, caller="precheck",
        )
    assert info_ts["miss_reason"] == "DIFF_COMPONENTS:tool_shas" and info_ts["runtime_env_diffs"] == []

    # End-to-end q2.execute BASE_CACHE_HINT present on cold miss and absent on cache hit
    ex_src = tmp_path / "ex_src"
    ex_base = _init_mini_repo(ex_src, {
        "docs/notes.md": b"old\n",
        "docs/fingerprints/exec-latest.json": b"{}\n",
        "docs/governance/execution-record.json": b"{}\n",
    })
    ex_work_tmp = tmp_path / "ex_make_patch"
    _run_git(tmp_path, "clone", "-q", str(ex_src), str(ex_work_tmp))
    (ex_work_tmp / "docs/notes.md").write_bytes(b"new\n")
    _run_git(ex_work_tmp, "add", "-A")
    ex_patch = tmp_path / "ex.patch"
    ex_patch.write_bytes(_run_git(ex_work_tmp, "diff", "--cached", "--binary", ex_base))
    ex_allowed = ["docs/notes.md", *q2.GENERATED]
    ex_plan = tmp_path / "ex_plan.json"
    ex_plan.write_bytes((json.dumps({
        "task_id": "T-EX-R1-261207", "base_oid": ex_base,
        "allowed_paths": ex_allowed, "required_paths": ex_allowed,
    }) + "\n").encode("utf-8"))
    ex_cdir = tmp_path / "ex_cache"
    q2.store_base_cache(ex_cdir, "e" * 64, payload={
        "base_oid": "e" * 40, "base_tree_oid": "1" * 40,
        "gate4_mode": "sequential", "gate4_groups_n": 1,
        "key_component_shas": {"base_oid": "x"},
        "base_rc": 0, "base_gate": q2._parse_gate_bytes(b"ALL 5 GATES PASSED\n"),
        "base_log_sha256": q2.sha(b"ALL 5 GATES PASSED\n"),
        "base_log_b64": base64.b64encode(b"ALL 5 GATES PASSED\n").decode("ascii"),
    })
    with monkeypatch.context() as mp_ex, _short_ascii_temp_dir(tmp_path) as s_ex1, _short_ascii_temp_dir(tmp_path) as s_ex2:
        mp_ex.setattr(q2, "verify_stage", lambda _repo, st, _res, *, timeout: {"GENERATED_SHA256": {}} if st == "generate" else {"STATUS": "PASS"})
        capsys.readouterr()
        assert q2.main([
            "--source", str(ex_src), "--patch", str(ex_patch), "--plan", str(ex_plan),
            "--workdir", s_ex1, "--base-cache-dir", str(ex_cdir),
            "--gate4-mode", "sequential", "--lock-wait", "0",
        ]) == 0
        out_cold = capsys.readouterr().out
        assert "BASE_CACHE_HINT=NO_WARM_CACHE_FOR_BASE_TREE\n" in out_cold
        capsys.readouterr()
        assert q2.main([
            "--source", str(ex_src), "--patch", str(ex_patch), "--plan", str(ex_plan),
            "--workdir", s_ex2, "--base-cache-dir", str(ex_cdir),
            "--gate4-mode", "sequential", "--lock-wait", "0",
        ]) == 0
        out_hit = capsys.readouterr().out
        assert "BASE_CACHE_HINT=" not in out_hit


# ---- T2c fast unit control ----

def test_fast_unit_t2c_postmain_next_warm_cmd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """T2c: postmain-verify emits next_warm_cmd in JSON summary & POSTMAIN_NEXT_WARM_CMD= on PASS, omitted on FAIL."""
    repo = tmp_path / "repo"
    b_sha = _init_mini_repo(repo, {".nvmrc": b"24.21.0\n", ".node-lts-version": b"26.13.0\n"})
    cmd_parts = ap._build_postmain_next_warm_cmd(repo)
    assert cmd_parts == [
        "python", "scripts/draft_precheck.py", "--warm-base-cache",
        "--source", str(repo), "--base-cache-dir", "<BASE_CACHE_DIR>",
        "--workdir", "<WARM_WORKDIR>", "--gate4-mode", "grouped",
    ]
    assert "--uv-cache-dir" not in cmd_parts

    # Minimal mock run of main(["postmain-verify", ...]) on PASS and FAIL
    in_dir = tmp_path / "inputs"
    in_dir.mkdir()
    in_files = {}
    for flag, fn in (
        ("--prod-prompt", "prod-prompt.txt"), ("--promote-prompt", "promo-prompt.txt"),
        ("--promote-reply", "promo-reply.txt"), ("--remote-refs", "refs.txt"),
        ("--run-json", "run.json"), ("--jobs-json", "jobs.json"),
        ("--verify-log", "v.log"), ("--gateway-log", "g.log"),
    ):
        fp = in_dir / fn
        fp.write_bytes(b"{}\n")
        in_files[flag] = str(fp)

    monkeypatch.setattr(ap, "_parse_and_bind_postmain_prompts", lambda _a, _b: {
        "task_id": "T-R1-261207", "promote_task_id": "PROMOTE-T-R1-261207",
        "base_oid": b_sha, "branch": "batch/t", "promoted_sha": b_sha,
        "prod_prompt_sha256": "a" * 64, "promote_prompt_sha256": "b" * 64,
    })
    monkeypatch.setattr(ap, "_run_postmain_reply_check", lambda *a, **kw: {"rc": 0, "lines": []})
    monkeypatch.setattr(ap, "_extract_reply_postmain_ci", lambda *a, **kw: {"run_id": 1, "run_attempt": 1, "branch": "main", "head_sha": b_sha})
    monkeypatch.setattr(ap, "_verify_postmain_ci_bindings", lambda **kw: ({"ci": 1}, {"ext": 1}))
    monkeypatch.setattr(ap, "_run_postmain_audit_packet", lambda *a, **kw: {"packet": {"p": 1}, "k_focused": {"totals": "1 passed"}})
    monkeypatch.setattr(ap, "_run_postmain_cap_count", lambda *a, **kw: {"d6": {"match": True, "count": 15, "declared": 15}, "cap2": {}})

    out_dir = tmp_path / "pm_out"
    json_out = tmp_path / "pm_rep.json"
    cli = ["postmain-verify", "--repo", str(repo), "--out-dir", str(out_dir), "--json-out", str(json_out)]
    for k, v in in_files.items():
        cli.extend([k, v])
    with _short_ascii_temp_dir(tmp_path) as short_td:
        capsys.readouterr()
        rc_ok = ap.main([*cli, "--temp-dir", short_td])
    stdout_ok = capsys.readouterr().out
    assert rc_ok == 0
    assert "POSTMAIN_NEXT_WARM_CMD=" + " ".join(ap._build_postmain_next_warm_cmd(repo.resolve())) in stdout_ok
    pm_sum = json.loads((out_dir / "postmain_summary.json").read_text(encoding="utf-8"))
    assert pm_sum["next_warm_cmd"] == ap._build_postmain_next_warm_cmd(repo.resolve())
    pm_rep = json.loads(json_out.read_text(encoding="utf-8"))
    assert any(c["name"] == "closeout_stage" and c["details"]["next_warm_cmd"] == ap._build_postmain_next_warm_cmd(repo.resolve()) for c in pm_rep["checks"])

    # FAIL case must NOT emit POSTMAIN_NEXT_WARM_CMD=
    def _fail_bind(*_a):
        raise ap.PipelineError(ap.EXIT_CHECK_FAIL, "POSTMAIN_PROMPT_BINDING_MISMATCH", "boom")

    monkeypatch.setattr(ap, "_parse_and_bind_postmain_prompts", _fail_bind)
    with _short_ascii_temp_dir(tmp_path) as short_td:
        capsys.readouterr()
        rc_fail = ap.main(["postmain-verify", "--repo", str(repo), *(item for pair in in_files.items() for item in pair), "--temp-dir", short_td])
    stdout_fail = capsys.readouterr().out
    assert rc_fail == ap.EXIT_CHECK_FAIL and "POSTMAIN_NEXT_WARM_CMD=" not in stdout_fail


# ---- TD-175 + C4 fast unit controls ----

def test_fast_unit_td175_ledger_concurrent_atomic_link_and_c4(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-175 + C4(a)(b)(c): deterministic delay-injected race, 8-thread race, PermissionError retry, hardlink OSError, orphan .tmp."""
    task = "B117-TD175-TEST-R1-261207"
    sha1 = "A" * 64
    sha2 = "B" * 64

    # C4(b): Deterministic delay between open('xb') and write() proves old direct-open window fails, os.link passes 100%
    ledger_det = tmp_path / "det_race"
    real_open = builtins.open
    open_barrier = threading.Barrier(2)

    class _SlowWriteFile:
        def __init__(self, f):
            self._f = f

        def __enter__(self):
            self._f.__enter__()
            return self

        def __exit__(self, *a):
            return self._f.__exit__(*a)

        def write(self, data):
            time.sleep(0.10)
            return self._f.write(data)

        def flush(self):
            return self._f.flush()

        def fileno(self):
            return self._f.fileno()

    def _delayed_xb_open(path, mode="r", *a, **kw):
        f = real_open(path, mode, *a, **kw)
        if "xb" in mode and str(path).endswith((".tmp", ".sha256")):
            return _SlowWriteFile(f)
        return f

    monkeypatch.setattr(builtins, "open", _delayed_xb_open)
    det_results: list[str] = []

    def _det_worker(s_hex: str) -> None:
        open_barrier.wait(timeout=5)
        try:
            dp.record_delivery_ledger(str(ledger_det), task, s_hex)
            det_results.append("OK")
        except dp.PackError as exc:
            det_results.append(str(exc))

    ts = [threading.Thread(target=_det_worker, args=(sha1,)), threading.Thread(target=_det_worker, args=(sha2,))]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=10)
    monkeypatch.undo()
    assert sorted(det_results) == ["OK", "TASK_ID_SHA_CONFLICT"]
    assert list(ledger_det.glob("*.tmp")) == []
    assert dp._read_ledger_entry(ledger_det / f"{task}.sha256") in (sha1, sha2)

    # 8-thread Barrier(8) diff-SHA race & same-SHA race
    for mode_same in (False, True):
        lg = tmp_path / f"b8_{mode_same}"
        b8 = threading.Barrier(8)
        res8: list[str] = []

        def _w8(idx: int) -> None:
            b8.wait(timeout=5)
            s = sha1 if mode_same else f"{idx:064X}"
            try:
                dp.record_delivery_ledger(str(lg), task, s)
                res8.append("OK")
            except dp.PackError as exc:
                res8.append(str(exc))

        t8 = [threading.Thread(target=_w8, args=(i,)) for i in range(8)]
        for t in t8:
            t.start()
        for t in t8:
            t.join(timeout=10)
        if mode_same:
            assert res8 == ["OK"] * 8
        else:
            assert sorted(res8) == ["OK"] + ["TASK_ID_SHA_CONFLICT"] * 7
        assert list(lg.glob("*.tmp")) == []

    # C4(a): PermissionError bounded retry (5 x 50ms)
    transient_p = tmp_path / "transient.tmp"
    transient_p.write_bytes(b"x")
    real_unlink = Path.unlink
    attempts_seen = {"n": 0}
    sleeps: list[float] = []
    monkeypatch.setattr(dp.time, "sleep", lambda s: sleeps.append(s))

    def _flaky_unlink(self, *a, **kw):
        if self == transient_p:
            attempts_seen["n"] += 1
            if attempts_seen["n"] <= 3:
                raise PermissionError("AV lock")
        return real_unlink(self, *a, **kw)

    monkeypatch.setattr(Path, "unlink", _flaky_unlink)
    assert dp._unlink_temp_with_retry(transient_p) is True
    assert attempts_seen["n"] == 4 and not transient_p.exists() and sleeps == [0.05, 0.05, 0.05]

    # Persistent PermissionError stops cleanly after 5 attempts without masking caller
    perm_p = tmp_path / "perm.tmp"
    perm_p.write_bytes(b"x")
    sleeps.clear()
    monkeypatch.setattr(Path, "unlink", lambda self, *a, **kw: (_ for _ in ()).throw(PermissionError("locked")))
    assert dp._unlink_temp_with_retry(perm_p) is False
    assert len(sleeps) == 4
    monkeypatch.setattr(Path, "unlink", lambda self, *a, **kw: (_ for _ in ()).throw(FileNotFoundError("gone")))
    assert dp._unlink_temp_with_retry(perm_p) is True
    monkeypatch.setattr(Path, "unlink", lambda self, *a, **kw: (_ for _ in ()).throw(OSError("io")))
    assert dp._unlink_temp_with_retry(perm_p) is False
    monkeypatch.undo()
    real_unlink(perm_p)

    # C4(c): Non-FileExistsError OSError from os.link (e.g., exFAT) -> LEDGER_CORRUPT + .tmp cleaned
    lg_exfat = tmp_path / "exfat_lg"
    monkeypatch.setattr(os, "link", lambda _src, _dst: (_ for _ in ()).throw(OSError(errno.ENOTSUP, "no link")))
    with pytest.raises(dp.PackError) as exc_ex:
        dp.record_delivery_ledger(str(lg_exfat), task, sha1)
    assert str(exc_ex.value) == "LEDGER_CORRUPT"
    assert list(lg_exfat.glob("*.tmp")) == [] and not (lg_exfat / f"{task}.sha256").exists()
    monkeypatch.undo()

    # C4(c): Orphan .tmp from killed writer never blocks valid ledger write/verify; pre-existing 0-byte .sha256 stays LEDGER_CORRUPT
    lg_orphan = tmp_path / "orphan_lg"
    lg_orphan.mkdir()
    (lg_orphan / f".{task}.999.tmp").write_bytes(b"partial")
    ep = dp.record_delivery_ledger(str(lg_orphan), task, sha1)
    assert ep.is_file() and dp.verify_delivery_ledger(str(lg_orphan), task, sha1) is True
    assert list(lg_orphan.glob(f".{task}.*.tmp")) != []  # unrelated orphan left untouched; only own tmp cleaned

    lg_zero = tmp_path / "zero_lg"
    lg_zero.mkdir()
    (lg_zero / f"{task}.sha256").write_bytes(b"")
    with pytest.raises(dp.PackError) as exc_z:
        dp.record_delivery_ledger(str(lg_zero), task, sha1)
    assert str(exc_z.value) == "LEDGER_CORRUPT"
    assert list(lg_zero.glob("*.tmp")) == []

    # Verify f.flush() and os.fsync() are both called once on temp file creation
    flushed = {"n": 0}
    fsynced = {"n": 0}
    orig_open_ff = builtins.open
    orig_fsync_ff = dp.os.fsync

    class _FlushSpyFile:
        def __init__(self, f):
            self._f = f

        def __enter__(self):
            self._f.__enter__()
            return self

        def __exit__(self, *a):
            return self._f.__exit__(*a)

        def write(self, data):
            return self._f.write(data)

        def flush(self):
            flushed["n"] += 1
            return self._f.flush()

        def fileno(self):
            return self._f.fileno()

    def _spy_open_ff(path, mode="r", *a, **kw):
        f = orig_open_ff(path, mode, *a, **kw)
        if "xb" in mode and str(path).endswith(".tmp"):
            return _FlushSpyFile(f)
        return f

    def _spy_fsync_ff(fd):
        fsynced["n"] += 1
        return orig_fsync_ff(fd)

    lg_ff = tmp_path / "ff_lg"
    with monkeypatch.context() as mp_ff:
        mp_ff.setattr(builtins, "open", _spy_open_ff)
        mp_ff.setattr(dp.os, "fsync", _spy_fsync_ff)
        dp.record_delivery_ledger(str(lg_ff), task, sha1)
    assert flushed["n"] == 1 and fsynced["n"] == 1

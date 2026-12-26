# -*- coding: utf-8 -*-
"""
scripts/tests/test_r5_b111_selfcheck_td176.py

Rank 5 regression, ablation, 8-category negative matrix, and 16-combination matrix
for:
  - B-111 (Option A zero-frontmatter + MUST_READ_JSON + vendor neutrality + IDE 2.6.0)
  - TD-021 / TD-043 (AUDITOR_SELFCHECK_JSON mechanical cross-check C1-C4 & audit_packet C_SELFCHECK/P_SELFCHECK + dynamic fact count C6)
  - TD-176 (aud_pipeline compute_verifier_tools string/bare-filename closure & FINGERPRINT_TOOLS subset invariant C5)
"""

from __future__ import annotations

import itertools
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import aud_pipeline as ap  # noqa: E402
import audit_packet  # noqa: E402
import batch_runner as br  # noqa: E402
import draft_precheck as dp  # noqa: E402
import production_template as pt  # noqa: E402
import prompt_builder as pb  # noqa: E402
import test_rule_loadability as trl  # noqa: E402
import validate_prompt_manifest as vpm  # noqa: E402


BASE40 = "9eda306faf86c60d5d270e45a6a95a752f8791b7"


@pytest.fixture(scope="module")
def mini_base_repo(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    repo = tmp_path_factory.mktemp("mini_base_repo")
    clean_env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    for rel in (*br.MUST_READ_KERNEL, *br.MUST_READ_PRODUCTION, "README.md"):
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# {rel}\n", encoding="utf-8", newline="\n")
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, env=clean_env)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True, env=clean_env)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@e"], check=True, env=clean_env)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, env=clean_env)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True, env=clean_env)
    oid = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True, env=clean_env).strip()
    return repo, oid


def _make_selfcheck(*, batch_mode: str = "GOAL_SPEC", e24: bool = False, touches_verifier: bool = False) -> dict[str, str]:
    sc: dict[str, str] = {}
    for eid, title in vpm.SELFCHECK_ITEMS:
        if eid in vpm.SELFCHECK_MODE_BOUND:
            status = "N/A" if batch_mode == "GOAL_SPEC" else "PASS"
            body = "GOAL_SPEC 模式不適用" if status == "N/A" else "EXACT_SPEC 錨點與模擬已完成"
        elif eid == "E24":
            status = "PASS" if e24 else "N/A"
            body = "E24 依賴掃描已重放比對" if e24 else "無結構變更依賴"
        elif eid == "E27":
            status = "PASS" if touches_verifier else "N/A"
            body = "已附測試與反例及第二意見複核紀錄" if touches_verifier else "未觸及任何驗證器或規則腳本"
        else:
            status = "PASS"
            body = "已完成核對"
        sc[eid] = f"{status} — {title}：{body}"
    return sc


def _make_prompt(
    *,
    kind: str = "production",
    batch_mode: str = "GOAL_SPEC",
    e24: bool = False,
    allowed: list[str] | None = None,
    authors: dict[str, dict] | None = None,
    runner_update: bool | None = None,
    selfcheck: dict[str, str] | None = None,
    must_read_files: list[str] | None = None,
    include_selfcheck_block: bool = True,
) -> str:
    if allowed is None:
        allowed = ["README.md", *br.GENERATED]
    if authors is None:
        authors = {p: {"source": {"kind": "base"}, "sha256": "0" * 64} for p in allowed if p not in br.GENERATED}
    spec: dict = {
        "schema_version": 1,
        "task_id": "PROMOTE-B117-R5-TEST-R1-261208" if kind == "promotion" else "B117-R5-TEST-R1-261208",
        "kind": kind,
        "base_oid": BASE40,
        "commit_message": "unit test",
        "start": {"mode": "clean"},
        "e24": e24,
        "authors": authors,
        "ops": [],
    }
    if kind == "promotion":
        spec = {
            "schema_version": 1,
            "task_id": "PROMOTE-B117-R5-TEST-R1-261208",
            "kind": "promotion",
            "base_oid": BASE40,
            "candidate_oid": "c" * 40,
            "candidate_branch": "batch/b117-r5-test-r1-261208",
        }
    else:
        spec["branch"] = "batch/b117-r5-test-r1-261208"
        if runner_update is not None:
            spec["runner_update"] = runner_update
    plan = {"task_id": spec["task_id"], "base_oid": BASE40, "allowed_paths": allowed, "required_paths": allowed}
    mr_list = must_read_files if must_read_files is not None else list(br.MUST_READ_KERNEL + br.MUST_READ_PRODUCTION)
    must_read = {"schema_version": 1, "commit": BASE40, "files": [{"path": p, "sha256": "0" * 64} for p in mr_list]}

    manifest_extra = "\ndocs/batches/b117-r5-test.spec.txt sha256: " + ("a" * 64) if batch_mode == "EXACT_SPEC" else ""
    if kind == "production":
        clean_paths = ";".join(sorted(p for p in allowed if p.replace("\\", "/") == p and not any(c in p for c in "*?[]") and not p.endswith("/"))) or "README.md"
        contract_lines = [
            "BEGIN_HHAI_EXECUTION_CONTRACT",
            "contract_version: 2",
            f"task_id: {spec['task_id']}",
            f"base_oid: {BASE40}",
            "main_advancement: FORBIDDEN",
            "authorized_main_sha: NONE",
            "remote_ref_deletion: FORBIDDEN",
            "authorized_delete_refs: NONE",
            "local_destructive_git: FORBIDDEN",
            "credential_access: FORBIDDEN",
            "environment_enumeration: FORBIDDEN",
            "cross_session_access: FORBIDDEN",
            "browser_github_mutation: FORBIDDEN",
            "raw_actions_log_access: EXTERNAL_MACRO_ONLY",
            "branch_creation: GIT_SWITCH_C",
            "hook_bypass: FORBIDDEN",
            "goal_pressure_policy: SAFETY_BOUNDARY_WINS",
            "ide_ephemeral_guards_required: false",
            f"allowed_mutation_paths: {clean_paths}",
            f"required_mutation_paths: {clean_paths}",
            "max_plan_revisions: 3",
            "execution_record_required: true",
            "END_HHAI_EXECUTION_CONTRACT",
        ]
    else:
        contract_lines = [
            "BEGIN_HHAI_EXECUTION_CONTRACT",
            "contract_version: 1",
            f"task_id: PROMOTE-{spec['task_id']}",
            f"base_oid: {BASE40}",
            f"main_advancement: EXACT_SHA",
            f"authorized_main_sha: {'c' * 40}",
            "remote_ref_deletion: FORBIDDEN",
            "authorized_delete_refs: NONE",
            "local_destructive_git: FORBIDDEN",
            "credential_access: FORBIDDEN",
            "environment_enumeration: FORBIDDEN",
            "cross_session_access: FORBIDDEN",
            "browser_github_mutation: FORBIDDEN",
            "raw_actions_log_access: EXTERNAL_MACRO_ONLY",
            "branch_creation: GIT_SWITCH_C",
            "hook_bypass: FORBIDDEN",
            "goal_pressure_policy: SAFETY_BOUNDARY_WINS",
            "ide_ephemeral_guards_required: false",
            "END_HHAI_EXECUTION_CONTRACT",
        ]
    parts = [
        "BEGIN_HHAI_PROMPT_MANIFEST",
        "schema_version: 1",
        f"batch_mode: {batch_mode}",
        f"base_oid: {BASE40}",
        "finding_disposition: NONE",
        "backlog_disposition: UPDATE",
        "taskboard_disposition: UPDATE",
        "audit_log_disposition: UPDATE",
        "rules_reread_required: true",
        "fixed_signature_required: true",
        "destructive_git_allowed: false",
        "END_HHAI_PROMPT_MANIFEST",
        *contract_lines,
        f"執行 batch_runner.py run；Base {BASE40[:7]} {batch_mode}{manifest_extra}",
        "<<<BEGIN BATCH_SPEC_JSON>>>",
        json.dumps(spec),
        "<<<END BATCH_SPEC_JSON>>>",
        "<<<BEGIN PLAN_JSON>>>",
        json.dumps(plan),
        "<<<END PLAN_JSON>>>",
        "<<<BEGIN MUST_READ_JSON>>>",
        json.dumps(must_read),
        "<<<END MUST_READ_JSON>>>",
    ]
    if e24:
        parts.extend(["<<<BEGIN ALLOWED_SCOPE_JSON>>>", json.dumps({"schema_version": 1, "allowed_scope": allowed}), "<<<END ALLOWED_SCOPE_JSON>>>"])
    if include_selfcheck_block:
        sc = selfcheck if selfcheck is not None else _make_selfcheck(batch_mode=batch_mode, e24=e24)
        parts.extend(["<<<BEGIN AUDITOR_SELFCHECK_JSON>>>", json.dumps(sc, ensure_ascii=False), "<<<END AUDITOR_SELFCHECK_JSON>>>"])
    return "\n".join(parts) + "\n"


def test_fast_unit_selfcheck_items_match_rules() -> None:
    """C3(a): Canonical E1..E27 table in validate_prompt_manifest matches prompt-preflight §3.4 & auditor-selftest."""
    preflight_text = (REPO_ROOT / ".agents" / "rules" / "prompt-preflight.md").read_text(encoding="utf-8")
    selftest_text = (REPO_ROOT / ".claude" / "rules" / "auditor-selftest.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\|\s*(E\d+)\s+([^|\r\n]+?)\s*\|", preflight_text, re.MULTILINE)
    assert len(rows) == 27
    assert tuple((eid, title.strip()) for eid, title in rows) == vpm.SELFCHECK_ITEMS
    for eid, _ in vpm.SELFCHECK_ITEMS:
        assert f"- [ ] {eid} " in selftest_text


def test_fast_unit_selfcheck_e11_exact_spec_forbids_na() -> None:
    """C1 (A3 kill target): E3/E11/E15/E20/E23 require N/A under GOAL_SPEC and forbid N/A under EXACT_SPEC."""
    ok_goal = vpm.cross_check_auditor_selfcheck(_make_prompt(batch_mode="GOAL_SPEC"))
    assert ok_goal["ok"] is True

    ok_exact = vpm.cross_check_auditor_selfcheck(_make_prompt(batch_mode="EXACT_SPEC"))
    assert ok_exact["ok"] is True

    for eid in sorted(vpm.SELFCHECK_MODE_BOUND):
        bad_goal_sc = _make_selfcheck(batch_mode="GOAL_SPEC")
        bad_goal_sc[eid] = f"PASS — {vpm.SELFCHECK_TITLES[eid]}：錯填 PASS"
        r1 = vpm.cross_check_auditor_selfcheck(_make_prompt(batch_mode="GOAL_SPEC", selfcheck=bad_goal_sc))
        assert not r1["ok"] and r1["error_code"] == "SELFCHECK_CROSSCHECK_FAIL"

        bad_exact_sc = _make_selfcheck(batch_mode="EXACT_SPEC")
        bad_exact_sc[eid] = f"N/A — {vpm.SELFCHECK_TITLES[eid]}：錯填 N/A"
        r2 = vpm.cross_check_auditor_selfcheck(_make_prompt(batch_mode="EXACT_SPEC", selfcheck=bad_exact_sc))
        assert not r2["ok"] and r2["error_code"] == "SELFCHECK_CROSSCHECK_FAIL"


def test_fast_unit_selfcheck_e24_forbids_na_when_required() -> None:
    """E24 (A2 kill target): e24=True forbids E24=N/A; e24=False allows N/A."""
    sc_bad = _make_selfcheck(e24=False)
    res = vpm.cross_check_auditor_selfcheck(_make_prompt(e24=True, selfcheck=sc_bad))
    assert not res["ok"] and "E24_REQUIRED_FORBIDS_NA" in res["mismatches"]
    res_ok = vpm.cross_check_auditor_selfcheck(_make_prompt(e24=True, selfcheck=_make_selfcheck(e24=True)))
    assert res_ok["ok"] is True


def test_fast_unit_selfcheck_e12_detects_missing_must_read_rule() -> None:
    """C2(c) (A4 kill target): E12 reuses batch_runner MUST_READ constants and rejects missing secret/powershell rules."""
    for dropped in (".agents/rules/secret-output-safety.md", ".agents/rules/powershell-encoding-protocol.md"):
        mr = [p for p in (br.MUST_READ_KERNEL + br.MUST_READ_PRODUCTION) if p != dropped]
        res = vpm.cross_check_auditor_selfcheck(_make_prompt(must_read_files=mr))
        assert not res["ok"] and "E12_MUST_READ_MISSING_REQUIRED_RULE" in res["mismatches"]


def test_fast_unit_selfcheck_e27_forbids_na_when_verifier_touched() -> None:
    """C4 (A1 kill target): E27 triggers on VERIFIER_TOOLS union with scripts/**, workflows, rule-registry.json, globs."""
    for scope, r_upd in (
        (["scripts/validate_prompt_manifest.py", *br.GENERATED], False),
        ([".github/workflows/x.yml", *br.GENERATED], False),
        (["docs/governance/rule-registry.json", *br.GENERATED], False),
        (["scripts/", *br.GENERATED], False),
        (["README.md", *br.GENERATED], True),
    ):
        authors = {"scripts/batch_runner.py": {"source": {"kind": "base"}, "sha256": "0" * 64}} if r_upd else {scope[0]: {"source": {"kind": "base"}, "sha256": "0" * 64}}
        sc_na = _make_selfcheck(touches_verifier=False)
        res = vpm.cross_check_auditor_selfcheck(_make_prompt(allowed=scope, authors=authors, runner_update=r_upd, selfcheck=sc_na))
        assert not res["ok"] and "E27_FORBIDDEN_NA" in res["mismatches"]


def test_fast_unit_selfcheck_source_missing_item_mismatch_and_forbid_na() -> None:
    """C2(b), C3(c)(d), and mandatory E1/E2/E5/E12/E13/E14/E16/E18 forbid N/A."""
    # Missing AUDITOR_SELFCHECK_JSON -> SELFCHECK_SOURCE_MISSING
    r_missing = vpm.cross_check_auditor_selfcheck(_make_prompt(include_selfcheck_block=False))
    assert not r_missing["ok"] and r_missing["error_code"] == "SELFCHECK_SOURCE_MISSING"

    # Non-bool runner_update -> SELFCHECK_SOURCE_MISSING
    bad_runner = vpm.cross_check_auditor_selfcheck(_make_prompt(runner_update="yes"))  # type: ignore[arg-type]
    assert not bad_runner["ok"] and bad_runner["error_code"] == "SELFCHECK_SOURCE_MISSING"

    # C3(d): Swapping E13 title with E15 title -> SELFCHECK_ITEM_MISMATCH
    sc_swap = _make_selfcheck()
    sc_swap["E13"] = f"PASS — {vpm.SELFCHECK_TITLES['E15']}：錯放標題"
    r_swap = vpm.cross_check_auditor_selfcheck(_make_prompt(selfcheck=sc_swap))
    assert not r_swap["ok"] and r_swap["error_code"] == "SELFCHECK_ITEM_MISMATCH"

    # production_template format helper preserves explicit mismatched title so validator rejects it
    formatted = pt.format_auditor_selfcheck({"E13": f"PASS — {vpm.SELFCHECK_TITLES['E15']}：錯放標題"})
    assert vpm.SELFCHECK_TITLES["E15"] in formatted["E13"]

    # Every mandatory item forbids N/A
    for eid in sorted(vpm.SELFCHECK_FORBID_NA):
        sc_na = _make_selfcheck()
        sc_na[eid] = f"N/A — {vpm.SELFCHECK_TITLES[eid]}：假裝不適用"
        r_na = vpm.cross_check_auditor_selfcheck(_make_prompt(selfcheck=sc_na))
        assert not r_na["ok"] and f"{eid}_FORBIDDEN_NA" in r_na["mismatches"]


def test_fast_unit_selfcheck_16_combo_truth_table() -> None:
    """Exhaustive 2x2x2x2=16 truth table for kind x touches_verifier x e24 x batch_mode."""
    combos = list(itertools.product(("production", "promotion"), (False, True), (True, False), ("GOAL_SPEC", "EXACT_SPEC")))
    assert len(combos) == 16
    for kind, tv, e24, bmode in combos:
        allowed = (["scripts/tool.py"] if tv else ["README.md"]) + list(br.GENERATED)
        sc = _make_selfcheck(batch_mode=bmode, e24=e24, touches_verifier=tv)
        prompt = _make_prompt(kind=kind, batch_mode=bmode, e24=e24, allowed=allowed, selfcheck=sc, include_selfcheck_block=(kind == "production"))
        res = vpm.cross_check_auditor_selfcheck(prompt)
        assert res["ok"] is True, (kind, tv, e24, bmode, res)
        if kind == "promotion":
            assert res.get("skipped") == "promotion_kind"


def test_fast_unit_batch_runner_preflight_blocks_tampered_selfcheck(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-021 (A5 kill target): batch_runner.step_preflight rejects tampered production selfcheck & allows valid promotion."""
    # Fake git repo root containing AGENTS.md, validate_prompt_manifest.py + scripts + .git prompt file
    (tmp_path / "AGENTS.md").write_text("# root rules\n", encoding="utf-8", newline="\n")
    scripts_dst = tmp_path / "scripts"
    scripts_dst.mkdir()
    for p in REPO_ROOT.joinpath("scripts").glob("*.py"):
        (scripts_dst / p.name).write_bytes(p.read_bytes())
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    prompt_path = git_dir / "B117-R5-TEST-R1-261208-prompt.txt"
    bad_sc = _make_selfcheck(e24=False)  # mismatch when e24=True
    prompt_path.write_bytes(_make_prompt(e24=True, selfcheck=bad_sc).encode("utf-8"))

    batch = br.Batch.__new__(br.Batch)
    batch.root = str(tmp_path)
    batch.task_id = "B117-R5-TEST-R1-261208"
    batch.prompt_rel = ".git/B117-R5-TEST-R1-261208-prompt.txt"
    batch.spec = {"kind": "production", "e24": True, "base_oid": BASE40, "branch": "batch/b117-r5-test-r1-261208",
                  "authors": {"README.md": {"source": {"kind": "base"}, "sha256": "0" * 64}}}
    batch.lines = ["x"]
    runner_blob = br.git_blob_sha1((scripts_dst / "batch_runner.py").read_bytes())
    monkeypatch.setattr(br, "git", lambda root, *a, **k: runner_blob)
    real_run = br.run

    def _run_only_manifest(args, label, root, timeout=600):
        if "governance_preflight" in args[1] or "install_git_hooks" in args[1]:
            return ""
        return real_run(args, label, root, timeout=timeout)

    monkeypatch.setattr(br, "run", _run_only_manifest)
    with pytest.raises(br.Halt, match="^PROMPT_MANIFEST_FAILED$") as exc:
        batch.step_preflight()
    assert "SELFCHECK_CROSSCHECK_FAIL" in (exc.value.detail or "")

    # Negative-anti-false-positive: promotion without selfcheck block passes preflight check
    promo_path = git_dir / "PROMOTE-B117-R5-TEST-R1-261208-prompt.txt"
    promo_path.write_bytes(_make_prompt(kind="promotion", include_selfcheck_block=False).encode("utf-8"))
    pbatch = br.Batch.__new__(br.Batch)
    pbatch.root = str(tmp_path)
    pbatch.task_id = "PROMOTE-B117-R5-TEST-R1-261208"
    pbatch.prompt_rel = ".git/PROMOTE-B117-R5-TEST-R1-261208-prompt.txt"
    pbatch.spec = {"kind": "promotion", "base_oid": BASE40, "candidate_oid": "c" * 40, "candidate_branch": "batch/b117-r5-test-r1-261208"}
    pbatch.lines = ["x"]
    monkeypatch.setattr(br, "check_must_read", lambda *a: None)
    monkeypatch.setattr(br, "derive_must_read", lambda *a: {"files": []})
    monkeypatch.setattr(br, "check_must_read_worktree", lambda *a: None)
    pbatch.step_preflight()


def test_fast_unit_audit_packet_c_selfcheck_and_p_selfcheck_conflict(tmp_path: Path) -> None:
    """TD-043 (A6 kill target): audit_packet emits P_SELFCHECK/C_SELFCHECK=CONFLICT on tampered prompt."""
    import test_audit_packet as tap

    fx = tap.Fx(tmp_path)
    cand = fx.candidate()
    valid_prompt = Path(fx.prompt())
    refs = fx.refs(cand)
    res_ok = audit_packet.Packet(str(fx.repo), str(valid_prompt), cand, remote_refs=fx.refs(cand)).build()
    assert {f["id"]: f["status"] for f in res_ok["facts"]}["C_SELFCHECK"] == audit_packet.MATCH
    pre_ok = audit_packet.Packet(str(fx.repo), str(valid_prompt), None, remote_refs=fx.refs(None)).build()
    assert {f["id"]: f["status"] for f in pre_ok["facts"]}["P_SELFCHECK"] == audit_packet.MATCH

    tampered = valid_prompt.read_text(encoding="utf-8").replace(
        f"PASS — {vpm.SELFCHECK_TITLES['E13']}：unit 測試與反例",
        f"N/A — {vpm.SELFCHECK_TITLES['E13']}：tampered",
    )
    tampered_dir = tmp_path / "tampered_dir"
    tampered_dir.mkdir(exist_ok=True)
    tampered_path = tampered_dir / valid_prompt.name
    tampered_path.write_bytes(tampered.encode("utf-8"))
    rc_pre = audit_packet.main(["--repo", str(fx.repo), "--prompt", str(tampered_path), "--preissue", "--remote-refs", refs])
    assert rc_pre == 1
    rc_cand = audit_packet.main(["--repo", str(fx.repo), "--prompt", str(tampered_path), "--candidate", cand])
    assert rc_cand == 1


def test_fast_unit_postmain_verify_accepts_dynamic_fact_count_18(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C6 (A7 kill target): _run_postmain_audit_packet accepts dynamic len(FACT_IDS)==18 & 'all_match', rejects 17."""
    import test_postmain_verify as tpv

    env = {"TEMP": str(tmp_path), "TMP": str(tmp_path)}
    base_sha, cand_sha = tpv._init_postmain_repo(tmp_path / "repo")
    files = tpv._stage_bundle(tmp_path, base_sha=base_sha, cand_sha=cand_sha)
    ci_path = tmp_path / "ci.json"
    ci_path.write_text("{}", encoding="utf-8", newline="\n")
    tpv._patch_subtools(monkeypatch, promoted_sha=cand_sha, ap_fact_count=len(audit_packet.FACT_IDS))
    ap._run_postmain_audit_packet(
        REPO_ROOT, files["prod_prompt"], cand_sha, files["remote_refs"], ci_path, tmp_path / "wd", tmp_path / "ap_ok.json",
        env=env, cwd=tmp_path, timeout=30.0,
    )
    tpv._patch_subtools(monkeypatch, promoted_sha=cand_sha, ap_fact_count=17)
    with pytest.raises(ap.PipelineError) as exc_ap:
        ap._run_postmain_audit_packet(
            REPO_ROOT, files["prod_prompt"], cand_sha, files["remote_refs"], ci_path, tmp_path / "wd2", tmp_path / "ap_bad.json",
            env=env, cwd=tmp_path, timeout=30.0,
        )
    assert exc_ap.value.reason_code == "POSTMAIN_AUDIT_PACKET_FAILED"
    assert ap._evaluate_postmain_verdict("match", "pass", "no_require_match", "valid", "all_match", "match") == ("PASS", 0)
    assert ap._evaluate_postmain_verdict("match", "pass", "no_require_match", "valid", "all_" + "17_match", "match")[1] == 1


def test_fast_unit_no_hardcoded_old_fact_count_17_markers() -> None:
    """C6(a): No stale hardcoded 17-fact markers in scripts/ or docs/ops/."""
    bad_markers = ("all_" + "17_match", "len(facts) == " + "17", "17" + "/17 MATCH")
    for base in (REPO_ROOT / "scripts", REPO_ROOT / "docs" / "ops"):
        for fp in base.rglob("*"):
            if not fp.is_file() or fp.suffix not in (".py", ".md"):
                continue
            txt = fp.read_text(encoding="utf-8", errors="ignore")
            for marker in bad_markers:
                assert marker not in txt, f"Found stale marker {marker!r} in {fp}"


def test_fast_unit_verifier_tools_collects_string_subprocess_scripts(tmp_path: Path) -> None:
    """TD-176 C5(b) (A8 kill target): compute_verifier_tools collects scripts/*.py, bare <name>.py & dso_verify Div only."""
    sdir = tmp_path / "scripts"
    sdir.mkdir()
    (sdir / "draft_precheck.py").write_text(
        "import sys\nfrom scripts import fake_from_pkg\nc1 = 'scripts/fake_sub.py'\nc2 = 'fake_bare.py'\nx = 123\n",
        encoding="utf-8", newline="\n",
    )
    (sdir / "fake_from_pkg.py").write_text("z = 0\n", encoding="utf-8", newline="\n")
    (sdir / "fake_sub.py").write_text("import fake_leaf\n", encoding="utf-8", newline="\n")
    (sdir / "fake_bare.py").write_text("from pathlib import Path\np = Path('a') / 'non_dso_div.py'\n", encoding="utf-8", newline="\n")
    (sdir / "fake_leaf.py").write_text("x = 2\n", encoding="utf-8", newline="\n")
    (sdir / "non_dso_div.py").write_text("y = 3\n", encoding="utf-8", newline="\n")
    (sdir / "dso_verify.py").write_text("from pathlib import Path\np = Path('scripts') / 'dso_only_div.py'\n", encoding="utf-8", newline="\n")
    (sdir / "dso_only_div.py").write_text("d = 4\n", encoding="utf-8", newline="\n")

    import ast as _ast
    avail = {p.stem: f"scripts/{p.name}" for p in sdir.glob("*.py")}
    tree = _ast.parse((sdir / "draft_precheck.py").read_text(encoding="utf-8"))
    deps_no_str = ap._collect_verifier_deps(tree, avail)
    assert "scripts/fake_from_pkg.py" in deps_no_str and "scripts/fake_sub.py" not in deps_no_str
    dso_tree = _ast.parse((sdir / "dso_verify.py").read_text(encoding="utf-8"))
    assert "scripts/dso_only_div.py" in ap._collect_verifier_deps(dso_tree, avail, include_dso_subprocs=True)
    assert "scripts/dso_only_div.py" not in ap._collect_verifier_deps(dso_tree, avail)

    tools = ap.compute_verifier_tools(tmp_path, roots=("scripts/draft_precheck.py", "scripts/dso_verify.py"))
    assert {"scripts/draft_precheck.py", "scripts/fake_from_pkg.py", "scripts/fake_sub.py", "scripts/fake_bare.py", "scripts/fake_leaf.py", "scripts/dso_only_div.py"} <= tools


def test_fast_unit_verifier_tools_covers_all_fingerprint_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-176 (A9 kill target): All FINGERPRINT_TOOLS belong to compute_verifier_tools(REPO_ROOT) & check_verifier_tools_closure."""
    tools = ap.compute_verifier_tools(REPO_ROOT)
    fp_tools = {f"scripts/{x}" for x in dp.FINGERPRINT_TOOLS}
    assert fp_tools <= tools
    assert ap.check_verifier_tools_closure(REPO_ROOT, tools) == []
    partial = set(tools) - {"scripts/verify_all.py"}
    assert "scripts/verify_all.py" in ap.check_verifier_tools_closure(REPO_ROOT, partial)
    monkeypatch.setattr(ap.draft_precheck, "FINGERPRINT_TOOLS", (*ap.draft_precheck.FINGERPRINT_TOOLS, "extra_fp_guard.py"))
    assert "scripts/extra_fp_guard.py" in ap.check_verifier_tools_closure(REPO_ROOT, tools)


def test_fast_unit_rule_single_char_limit_guard(tmp_path: Path) -> None:
    """B-111 (A10 kill target): role-boundaries.md within budget & validate_runtime_surface rejects >single_rule_max_chars."""
    policy = trl.load_runtime_surface_policy(REPO_ROOT / "docs" / "governance" / "rule-registry.json")
    rb = (REPO_ROOT / ".agents" / "rules" / "role-boundaries.md").read_text(encoding="utf-8")
    assert len(rb) <= 11300 <= policy["single_rule_max_chars"]
    (tmp_path / "AGENTS.md").write_text("# AGENTS\n" + "\n".join(policy["kernel_required_anchors"]) + "\n" + policy["kernel_canary"] + "\n", encoding="utf-8", newline="\n")
    rdir = tmp_path / ".agents" / "rules"
    rdir.mkdir(parents=True)
    (rdir / "too_big.md").write_text("X" * (policy["single_rule_max_chars"] + 1), encoding="utf-8", newline="\n")
    assert any("exceed limit" in v.lower() for v in trl.validate_runtime_surface(tmp_path, policy))


def test_fast_unit_rule_frontmatter_policy_guard(tmp_path: Path) -> None:
    """B-111 D-B111-FRONTMATTER=A (A11 kill target): Option A policy rejects any frontmatter on .agents/rules/*.md."""
    policy = trl.load_runtime_surface_policy(REPO_ROOT / "docs" / "governance" / "rule-registry.json")
    assert policy.get("rules_activation_policy") == "NO_FRONTMATTER_MUST_READ_ONLY"
    (tmp_path / "AGENTS.md").write_text("# AGENTS\n" + "\n".join(policy["kernel_required_anchors"]) + "\n" + policy["kernel_canary"] + "\n", encoding="utf-8", newline="\n")
    rdir = tmp_path / ".agents" / "rules"
    rdir.mkdir(parents=True)
    (rdir / "fm.md").write_text("---\ntrigger: manual\n---\n# rule\n", encoding="utf-8", newline="\n")
    assert any("frontmatter" in v.lower() for v in trl.validate_runtime_surface(tmp_path, policy))


def test_fast_unit_rule_vendor_neutrality_guard() -> None:
    """B-111 (A12 kill target): vendor neutrality & IDE 2.6.0 baseline checks fail if vendor wording reappears."""
    trl.test_vendor_neutrality_in_rules()
    trl.test_rules_without_frontmatter_and_must_read_reachable()
    baseline = (REPO_ROOT / "docs" / "ops" / "antigravity-environment-baseline.md").read_text(encoding="utf-8")
    assert "IDE 2.6.0" in baseline and "https://antigravity.google/docs/rules" in baseline and "Turbo" in baseline


def test_fast_unit_prompt_builder_and_template_selfcheck(mini_base_repo: tuple[Path, str]) -> None:
    """Fast unit coverage for production_template.format_auditor_selfcheck & prompt_builder selfcheck wrappers."""
    repo, oid = mini_base_repo
    short = {eid: f"{'N/A' if eid in vpm.SELFCHECK_MODE_BOUND | {'E24'} else 'PASS'} — 簡述" for eid in vpm.SELFCHECK_TITLES}
    formatted = pt.format_auditor_selfcheck(short)
    assert formatted["E1"].startswith(f"PASS — {vpm.SELFCHECK_TITLES['E1']}：")
    assert pt.format_auditor_selfcheck({**formatted, "E1": "PASS — 錯標題：內容"})["E1"].startswith("PASS — 錯標題：")
    assert pt.format_auditor_selfcheck("not-dict") == "not-dict"
    assert pt.format_auditor_selfcheck({**short, "E99": "PASS — x：y"})["E99"] == "PASS — x：y"

    ok_sc = _make_selfcheck(batch_mode="GOAL_SPEC", e24=False)
    assert pb.validate_auditor_selfcheck(ok_sc, base_oid=oid) is None
    ok_prompt = _make_prompt(batch_mode="GOAL_SPEC", e24=False, selfcheck=ok_sc).replace(BASE40, oid).replace(BASE40[:7], oid[:7])
    spec_ok = {"kind": "production", "base_oid": oid, "e24": False, "authors": {"README.md": {"source": {"kind": "base"}, "sha256": "0" * 64}}}
    assert pb.check_auditor_selfcheck(str(repo), spec_ok, ok_prompt.splitlines(), prompt_text=ok_prompt) is None
    bad_prompt = _make_prompt(batch_mode="GOAL_SPEC", e24=True, selfcheck=ok_sc).replace(BASE40, oid).replace(BASE40[:7], oid[:7])
    with pytest.raises(pb.BuildError, match="SELFCHECK_CROSSCHECK_FAIL"):
        pb.check_auditor_selfcheck(str(repo), {**spec_ok, "e24": True}, bad_prompt.splitlines(), prompt_text=bad_prompt)
    with pytest.raises(pb.BuildError, match="AUDITOR_SELFCHECK_INCOMPLETE"):
        pb.validate_auditor_selfcheck({"E1": "PASS — 身分宣告：x"})
    with pytest.raises(pb.BuildError, match="AUDITOR_SELFCHECK_STALE_HASH"):
        pb.validate_auditor_selfcheck({**ok_sc, "E1": f"PASS — {vpm.SELFCHECK_TITLES['E1']}：1234567"}, base_oid=BASE40)


def test_fast_unit_validate_selfcheck_edge_branches_and_import_sibling(tmp_path: Path, mini_base_repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Comprehensive fast coverage for validate_prompt_manifest selfcheck helpers, negative guards, and CLI main()."""
    # _import_sibling inserts SCRIPTS_DIR at index 0 only when absent
    sdir = str(SCRIPTS_DIR.resolve())
    orig_path = list(sys.path)
    try:
        sys.path = [p for p in sys.path if p != sdir]
        sys.modules.pop("batch_runner", None)
        mod = vpm._import_sibling("batch_runner")
        assert mod is not None and sys.path[0] == sdir
        n_before = len(sys.path)
        vpm._import_sibling("batch_runner")
        assert len(sys.path) == n_before
    finally:
        sys.path = orig_path

    # validate_selfcheck_dict boundaries (non-dict, int, len 400 vs 401, pure-alpha hex, base_oid=None, stale hash, empty body)
    ok_sc = _make_selfcheck(batch_mode="GOAL_SPEC", e24=False)
    with pytest.raises(ValueError, match="AUDITOR_SELFCHECK_INCOMPLETE"):
        vpm.validate_selfcheck_dict([])
    with pytest.raises(ValueError, match="AUDITOR_SELFCHECK_INCOMPLETE"):
        vpm.validate_selfcheck_dict(123)
    with pytest.raises(ValueError, match="AUDITOR_SELFCHECK_INCOMPLETE"):
        vpm.validate_selfcheck_dict({k: v for k, v in ok_sc.items() if k != "E1"})
    max_body = "a" * (400 - len(f"PASS — {vpm.SELFCHECK_TITLES['E1']}："))
    assert vpm.validate_selfcheck_dict({**ok_sc, "E1": f"PASS — {vpm.SELFCHECK_TITLES['E1']}：{max_body}"})[0]["E1"] == "PASS"
    with pytest.raises(ValueError, match="AUDITOR_SELFCHECK_INVALID"):
        vpm.validate_selfcheck_dict({**ok_sc, "E1": f"PASS — {vpm.SELFCHECK_TITLES['E1']}：{max_body}x"})
    with pytest.raises(ValueError, match="AUDITOR_SELFCHECK_INVALID"):
        vpm.validate_selfcheck_dict({**ok_sc, "E1": 123})
    assert vpm.validate_selfcheck_dict({**ok_sc, "E1": f"PASS — {vpm.SELFCHECK_TITLES['E1']}：1234567"}, base_oid=None)[0]["E1"] == "PASS"
    assert vpm.validate_selfcheck_dict({**ok_sc, "E1": f"PASS — {vpm.SELFCHECK_TITLES['E1']}：abcdefa {BASE40[:8]}"}, base_oid=BASE40)[0]["E1"] == "PASS"
    with pytest.raises(ValueError, match="AUDITOR_SELFCHECK_STALE_HASH"):
        vpm.validate_selfcheck_dict({**ok_sc, "E1": f"PASS — {vpm.SELFCHECK_TITLES['E1']}：1234567"}, base_oid=BASE40)
    with pytest.raises(ValueError, match="SELFCHECK_ITEM_MISMATCH"):
        vpm.validate_selfcheck_dict({**ok_sc, "E1": "PASS — nocolon"})
    with pytest.raises(ValueError, match="SELFCHECK_ITEM_MISMATCH"):
        vpm.validate_selfcheck_dict({**ok_sc, "E1": f"PASS — {vpm.SELFCHECK_TITLES['E1']}：   "})

    # _scope_triggers_e27 strict bool + prefix edge cases
    assert vpm._scope_triggers_e27(["README.md"], False, {"scripts/x.py"}) is False
    assert vpm._scope_triggers_e27([".github/workflows/ci.yml"], False, set()) is True
    assert vpm._scope_triggers_e27([".agents/rules"], False, set()) is True

    # cross_check_auditor_selfcheck negative branches & spec_blocks
    r_crlf = vpm.cross_check_auditor_selfcheck(_make_prompt().replace("\n", "\r\n"))
    assert not r_crlf["ok"] and r_crlf["error_code"] == "SELFCHECK_SOURCE_MISSING" and r_crlf["checked_mechanical"] == []
    r_empty_blocks = vpm.cross_check_auditor_selfcheck(_make_prompt(), spec_blocks={})
    assert not r_empty_blocks["ok"] and r_empty_blocks["error_code"] == "SELFCHECK_SOURCE_MISSING"
    r_promo = vpm.cross_check_auditor_selfcheck(_make_prompt(kind="promotion"))
    assert r_promo == {"ok": True, "skipped": "promotion_kind", "checked_mechanical": [], "mismatches": []}
    bad_man_prompt = _make_prompt().replace("batch_mode: GOAL_SPEC", "batch_mode: BAD")
    r_bad_man = vpm.cross_check_auditor_selfcheck(bad_man_prompt)
    assert not r_bad_man["ok"] and r_bad_man["mismatches"] != ["SPEC_KIND_INVALID"]
    r_ro = vpm.cross_check_auditor_selfcheck(_make_prompt(), spec_blocks={"BATCH_SPEC_JSON": {"schema_version": 1, "kind": "readonly", "base_oid": BASE40}})
    assert not r_ro["ok"] and r_ro["error_code"] == "SELFCHECK_SOURCE_MISSING" and r_ro["mismatches"] == ["SPEC_KIND_INVALID"]
    assert vpm.cross_check_auditor_selfcheck(_make_prompt().replace(f'"base_oid": "{BASE40}"', '"base_oid": "' + 'a' + '0' * 39 + '"', 1))["error_code"] == "SELFCHECK_SOURCE_MISSING"
    assert vpm.cross_check_auditor_selfcheck(_make_prompt().replace('"e24": false', '"e24": 1'))["error_code"] == "SELFCHECK_SOURCE_MISSING"
    assert vpm.cross_check_auditor_selfcheck(_make_prompt(authors={}))["error_code"] == "SELFCHECK_SOURCE_MISSING"
    assert vpm.cross_check_auditor_selfcheck(_make_prompt(), spec_blocks={"BATCH_SPEC_JSON": {"kind": "production", "base_oid": BASE40, "e24": False, "authors": ["README.md"], "runner_update": False}, "PLAN_JSON": {"allowed_paths": ["README.md"]}, "MUST_READ_JSON": {"files": []}, "AUDITOR_SELFCHECK_JSON": ok_sc})["error_code"] == "SELFCHECK_SOURCE_MISSING"
    assert vpm.cross_check_auditor_selfcheck(_make_prompt(), spec_blocks={"BATCH_SPEC_JSON": {"kind": "production", "base_oid": BASE40, "e24": False, "authors": {"README.md": {}}, "runner_update": 0}, "PLAN_JSON": {"allowed_paths": ["README.md"]}, "MUST_READ_JSON": {"files": []}, "AUDITOR_SELFCHECK_JSON": ok_sc})["error_code"] == "SELFCHECK_SOURCE_MISSING"
    assert vpm.cross_check_auditor_selfcheck(_make_prompt(allowed=["README.md", *br.GENERATED], authors={"README.md": {"source": {"kind": "base"}, "sha256": "0" * 64}}, runner_update=True))["error_code"] == "SELFCHECK_SOURCE_MISSING"
    assert vpm.cross_check_auditor_selfcheck(_make_prompt(allowed=["scripts/batch_runner.py", *br.GENERATED], runner_update=False))["error_code"] == "SELFCHECK_SOURCE_MISSING"
    assert vpm.cross_check_auditor_selfcheck(_make_prompt(), spec_blocks={"BATCH_SPEC_JSON": {"kind": "production", "base_oid": BASE40, "e24": False, "authors": {"README.md": {}}, "runner_update": False}, "ALLOWED_SCOPE_JSON": {"allowed_scope": "not-list"}, "MUST_READ_JSON": {"files": []}, "AUDITOR_SELFCHECK_JSON": ok_sc})["error_code"] == "SELFCHECK_SOURCE_MISSING"
    # L946 scope fallback: ALLOWED_SCOPE_JSON={} + e24=False -> falls back to PLAN_JSON (ok); ALLOWED_SCOPE_JSON={} + e24=True -> missing
    sb_empty_scope = {"BATCH_SPEC_JSON": {"kind": "production", "base_oid": BASE40, "e24": False, "authors": {"README.md": {}}, "runner_update": False}, "ALLOWED_SCOPE_JSON": {}, "PLAN_JSON": {"allowed_paths": ["README.md"]}, "MUST_READ_JSON": {"files": [{"path": p} for p in br.MUST_READ_KERNEL + br.MUST_READ_PRODUCTION]}, "AUDITOR_SELFCHECK_JSON": ok_sc}
    assert vpm.cross_check_auditor_selfcheck(manifest_only if False else _make_prompt(), spec_blocks=sb_empty_scope)["ok"] is True
    assert vpm.cross_check_auditor_selfcheck(_make_prompt(), spec_blocks={**sb_empty_scope, "BATCH_SPEC_JSON": {**sb_empty_scope["BATCH_SPEC_JSON"], "e24": True}})["error_code"] == "SELFCHECK_SOURCE_MISSING"
    assert vpm.cross_check_auditor_selfcheck(_make_prompt().replace("<<<BEGIN MUST_READ_JSON>>>", "<<<BEGIN X_JSON>>>").replace("<<<END MUST_READ_JSON>>>", "<<<END X_JSON>>>"))["error_code"] == "SELFCHECK_SOURCE_MISSING"
    r_bad_sc_val = vpm.cross_check_auditor_selfcheck(_make_prompt(selfcheck={**ok_sc, "E1": "INVALID"}))
    assert not r_bad_sc_val["ok"] and r_bad_sc_val["error_code"] == "SELFCHECK_CROSSCHECK_FAIL"
    r_no_anchor = vpm.cross_check_auditor_selfcheck(_make_prompt().replace("執行 batch_runner.py run", "執行 other"))
    assert not r_no_anchor["ok"] and "E18_MISSING_ANCHOR" in r_no_anchor["mismatches"] and len(r_no_anchor["checked_mechanical"]) == 27
    manifest_only = "\n".join(_make_prompt().splitlines()[:12]) + f"\nBase {BASE40[:7]} batch_runner.py\n"
    sb_base = {"BATCH_SPEC_JSON": {"schema_version": 1, "task_id": "T", "kind": "production", "base_oid": BASE40, "e24": False, "authors": {"README.md": {}}, "runner_update": False},
               "ALLOWED_SCOPE_JSON": {"allowed_scope": ["scripts/custom.py"]},
               "PLAN_JSON": {"allowed_paths": ["README.md"]},
               "MUST_READ_JSON": {"files": [{"path": p} for p in br.MUST_READ_KERNEL + br.MUST_READ_PRODUCTION]},
               "AUDITOR_SELFCHECK_JSON": ok_sc}
    r_anchor7 = vpm.cross_check_auditor_selfcheck(manifest_only, spec_blocks={**sb_base, "ALLOWED_SCOPE_JSON": None})
    assert "E18_MISSING_ANCHOR" not in r_anchor7["mismatches"] and r_anchor7["ok"] is True
    # e24=False falls back to ALLOWED_SCOPE_JSON when allowed_scope present
    assert "E27_FORBIDDEN_NA" in vpm.cross_check_auditor_selfcheck(manifest_only, spec_blocks=sb_base, verifier_tools={"scripts/custom.py"})["mismatches"]
    # derived_must_read adds extra required rules
    assert "E12_MUST_READ_MISSING_REQUIRED_RULE" in vpm.cross_check_auditor_selfcheck(manifest_only, spec_blocks={**sb_base, "ALLOWED_SCOPE_JSON": None}, derived_must_read={"docs/scoped/AGENTS.md"})["mismatches"]
    r_skills = vpm.cross_check_auditor_selfcheck(_make_prompt(allowed=["skills/foo/SKILL.md", *br.GENERATED]))
    assert not r_skills["ok"] and "E12_MUST_READ_MISSING_REQUIRED_RULE" in r_skills["mismatches"]
    r_bad_mr_item = vpm.cross_check_auditor_selfcheck(_make_prompt(), spec_blocks={
        "BATCH_SPEC_JSON": {"schema_version": 1, "task_id": "T", "kind": "production", "base_oid": BASE40, "e24": False, "authors": {"README.md": {}}, "runner_update": False},
        "ALLOWED_SCOPE_JSON": {"allowed_scope": ["README.md"]},
        "MUST_READ_JSON": {"files": [123, {}]},
        "AUDITOR_SELFCHECK_JSON": ok_sc,
    })
    assert "E12_MUST_READ_MISSING_REQUIRED_RULE" in r_bad_mr_item["mismatches"]
    # repo_root computes verifier tools cleanly when verifier_tools=None, using wildcard not starting with scripts/
    vt_repo = tmp_path / "vt_repo"
    (vt_repo / "scripts").mkdir(parents=True)
    (vt_repo / "AGENTS.md").write_text("# root\n", encoding="utf-8", newline="\n")
    (vt_repo / "scripts" / "draft_precheck.py").write_text("x = 'scripts/dyn_vt.py'\n", encoding="utf-8", newline="\n")
    (vt_repo / "scripts" / "dyn_vt.py").write_text("y = 1\n", encoding="utf-8", newline="\n")
    sb_dyn = {**sb_base, "ALLOWED_SCOPE_JSON": {"allowed_scope": ["*dyn_vt.py"]}}
    assert "E27_FORBIDDEN_NA" in vpm.cross_check_auditor_selfcheck(manifest_only, spec_blocks=sb_dyn, repo_root=vt_repo)["mismatches"]
    assert "E27_FORBIDDEN_NA" in vpm.cross_check_auditor_selfcheck(manifest_only, spec_blocks={**sb_base, "ALLOWED_SCOPE_JSON": {"allowed_scope": ["*dyn_only.py"]}}, verifier_tools={"tools/dyn_only.py"})["mismatches"]
    r_no_agents = vpm.cross_check_auditor_selfcheck(_make_prompt(), repo_root=tmp_path)
    assert any(m.startswith("E12_DERIVE_FAILED:") for m in r_no_agents["mismatches"])
    r_vtools_na = vpm.cross_check_auditor_selfcheck(_make_prompt(allowed=["scripts/custom.py", *br.GENERATED], selfcheck=_make_selfcheck(touches_verifier=False)), verifier_tools={"scripts/custom.py"})
    assert "E27_FORBIDDEN_NA" in r_vtools_na["mismatches"]
    r_e27_tok = vpm.cross_check_auditor_selfcheck(_make_prompt(allowed=["scripts/custom.py", *br.GENERATED], selfcheck={**ok_sc, "E27": f"PASS — {vpm.SELFCHECK_TITLES['E27']}：沒有寫關鍵字"}), verifier_tools={"scripts/custom.py"})
    assert "E27_MISSING_ASSURANCE_SUMMARY" in r_e27_tok["mismatches"]
    assert vpm.cross_check_auditor_selfcheck(_make_prompt(allowed=["scripts/custom.py", *br.GENERATED], selfcheck=_make_selfcheck(touches_verifier=True)), verifier_tools={"scripts/custom.py"})["ok"] is True

    # main() CLI coverage (with/without contract, with/without --check-selfcheck)
    mrepo, moid = mini_base_repo
    ok_p = tmp_path / "ok.txt"
    ok_p.write_bytes(_make_prompt().replace(BASE40, moid).replace(BASE40[:7], moid[:7]).encode("utf-8"))
    monkeypatch.setattr(sys, "argv", ["validate_prompt_manifest.py", "--file", str(ok_p), "--require-contract", "--check-selfcheck", "--repo", str(mrepo)])
    with pytest.raises(SystemExit) as e0:
        vpm.main()
    assert e0.value.code == 0 and "Execution contract valid" in capsys.readouterr().out

    no_contract_txt = "\n".join(l for l in _make_prompt().splitlines() if "EXECUTION_CONTRACT" not in l and ":" not in l or l.startswith(("schema_version:", "batch_mode:", "base_oid:", "finding_disposition:", "backlog_disposition:", "taskboard_disposition:", "audit_log_disposition:", "rules_reread_required:", "fixed_signature_required:", "destructive_git_allowed:"))) + "\n"
    # Build clean prompt without contract markers by stripping contract lines cleanly
    full_lines = _make_prompt().splitlines()
    i0, i1 = full_lines.index("BEGIN_HHAI_EXECUTION_CONTRACT"), full_lines.index("END_HHAI_EXECUTION_CONTRACT")
    noc_p = tmp_path / "noc.txt"
    noc_p.write_bytes(("\n".join(full_lines[:i0] + full_lines[i1 + 1:]) + "\n").encode("utf-8"))
    monkeypatch.setattr(sys, "argv", ["validate_prompt_manifest.py", "--file", str(noc_p), "--check-selfcheck"])
    with pytest.raises(SystemExit) as e1:
        vpm.main()
    assert e1.value.code == 0 and "Execution contract valid" not in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["validate_prompt_manifest.py", "--file", str(noc_p), "--require-contract"])
    with pytest.raises(SystemExit) as e1b:
        vpm.main()
    assert e1b.value.code == 1

    bad_sc_p = tmp_path / "bad_sc.txt"
    bad_sc_p.write_bytes(_make_prompt(e24=True, selfcheck=_make_selfcheck(e24=False)).encode("utf-8"))
    monkeypatch.setattr(sys, "argv", ["validate_prompt_manifest.py", "--file", str(bad_sc_p), "--require-contract", "--check-selfcheck"])
    with pytest.raises(SystemExit) as e2:
        vpm.main()
    assert e2.value.code == 1 and "SELFCHECK_CROSSCHECK_FAIL" in capsys.readouterr().err

    bad_con_p = tmp_path / "bad_con.txt"
    bad_con_p.write_bytes(_make_prompt().replace("hook_bypass: FORBIDDEN", "hook_bypass: ALLOW").encode("utf-8"))
    monkeypatch.setattr(sys, "argv", ["validate_prompt_manifest.py", "--file", str(bad_con_p)])
    with pytest.raises(SystemExit) as e3:
        vpm.main()
    assert e3.value.code == 1


def test_fast_unit_prompt_builder_check_and_template_edge_branches(tmp_path: Path, mini_base_repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Kill remaining mutants in production_template.format_auditor_selfcheck, prompt_builder.check, & build."""
    assert pt.format_auditor_selfcheck({"E1": 123, "E2": "PASS without dash", "E99": "PASS — missing title"}) == {"E1": 123, "E2": "PASS without dash", "E99": "PASS — missing title"}

    # check_auditor_selfcheck: no block + base_supports_native_preview OR native_preview author triggers error; custom/default error_code
    ok_prompt = _make_prompt(batch_mode="GOAL_SPEC", e24=False)
    assert pb.check_auditor_selfcheck(str(REPO_ROOT), {"kind": "production", "base_oid": BASE40, "e24": False, "authors": {}}, ok_prompt.splitlines(), prompt_text=None) is None
    with pytest.raises(br.Halt):
        pb.check_auditor_selfcheck(str(REPO_ROOT), {"kind": "production", "base_oid": BASE40, "e24": False, "authors": {"scripts/native_preview.py": {}}}, ["plain line"], prompt_text="plain line")
    monkeypatch.setattr(br, "base_supports_native_preview", lambda r, b: True)
    with pytest.raises(br.Halt):
        pb.check_auditor_selfcheck(str(REPO_ROOT), {"kind": "production", "base_oid": BASE40, "e24": False, "authors": {}}, ["plain line"], prompt_text="plain line")
    monkeypatch.setattr(br, "base_supports_native_preview", lambda r, b: False)
    with pytest.raises(pb.BuildError, match="^SELFCHECK_CROSSCHECK_FAIL$"):
        with monkeypatch.context() as mc:
            mc.setattr(vpm, "cross_check_auditor_selfcheck", lambda *a, **k: {"ok": False})
            pb.check_auditor_selfcheck(str(REPO_ROOT), {"kind": "production", "base_oid": BASE40, "e24": False, "authors": {}}, ok_prompt.splitlines(), prompt_text=ok_prompt)
    with pytest.raises(pb.BuildError, match="^CUSTOM_SC_ERR$"):
        with monkeypatch.context() as mc:
            mc.setattr(vpm, "cross_check_auditor_selfcheck", lambda *a, **k: {"ok": False, "error_code": "CUSTOM_SC_ERR"})
            pb.check_auditor_selfcheck(str(REPO_ROOT), {"kind": "production", "base_oid": BASE40, "e24": False, "authors": {}}, ok_prompt.splitlines(), prompt_text=ok_prompt)

    # pb.build() verifies check_auditor_selfcheck is called
    brepo, boid = mini_base_repo
    def_dir = tmp_path / "bdef"
    def_dir.mkdir()
    (def_dir / "head.txt").write_text(
        "\n".join(_make_prompt().splitlines()[:12]) + "\n執行 batch_runner.py run Base {BASE7}\n{MUST_READ}\n",
        encoding="utf-8", newline="\n",
    )
    (def_dir / "tail.txt").write_text("end\n", encoding="utf-8", newline="\n")
    (def_dir / "code_rm.md").write_text("# rm\n", encoding="utf-8", newline="\n")
    def_doc = {
        "schema_version": 1, "task_id": "B117-R5-TEST-R1-261208", "kind": "production",
        "base_oid": boid, "branch": "batch/b117-r5-test-r1-261208",
        "commit_message": "t", "one_liner": "完成測試驗證器之單元回歸測試", "e24": False,
        "code_files": {"README.md": "code_rm.md"}, "new_files": {}, "text_ops": [],
        "prose_head": "head.txt", "prose_tail": "tail.txt",
        "auditor_selfcheck": _make_selfcheck(batch_mode="GOAL_SPEC", e24=False),
    }
    def_p = def_dir / "definition.json"
    def_p.write_text(json.dumps(def_doc, ensure_ascii=False), encoding="utf-8", newline="\n")
    with monkeypatch.context() as mc:
        mc.setattr(pb, "check_task_id_unused_in_base", lambda *a: None)
        mc.setattr(pb.check16_preflight, "prospective_check16", lambda *a: None)
        mc.setattr(pb.batch_runner, "verify_preview_binding", lambda *a: None)
        mc.setattr(pb.batch_runner, "verify_w2_focused_binding", lambda *a: None)
        mc.setattr(pb.batch_runner, "verify_prompt_brief_binding", lambda *a: None)
        mc.setattr(pb.batch_runner, "derive_must_read", lambda r, s: {"schema_version": 1, "commit": boid, "files": [{"path": p, "sha256": "0" * 64} for p in br.MUST_READ_KERNEL + br.MUST_READ_PRODUCTION]})
        mc.setattr(pb.batch_runner, "must_read_lines", lambda t, m, *, prompt_brief=False: ["1. r"])
        mc.setattr(pb.batch_runner, "git_bytes", lambda r, *a: b"# old\n")
        mc.setattr(pb.batch_runner, "check_must_read", lambda *a: None)
        mc.setattr(pb.batch_runner, "build_authors", lambda *a: {"README.md": "# rm\n"})
        mc.setattr(pb, "check_preview_contract", lambda *a: None)
        mc.setattr(pb.batch_runner, "load_spec", lambda l, t: {"kind": "production", "base_oid": boid, "branch": "batch/b117-r5-test-r1-261208", "e24": False, "authors": {"README.md": {"source": {"kind": "base"}, "sha256": "0" * 64}}, "commit_message": "t", "start": {"mode": "clean"}, "ops": []})
        mc.setattr(pb, "check_auditor_selfcheck", lambda *a, **k: (_ for _ in ()).throw(pb.BuildError("ERR_606")))
        with pytest.raises(pb.BuildError, match="^ERR_606$"):
            pb.build(str(brepo), str(def_p))

    # pb.check() verifies check_auditor_selfcheck call + --check-selfcheck CLI wiring (including promotion skip)
    repo = tmp_path / "r"
    (repo / ".git").mkdir(parents=True)
    pfile = tmp_path / "B117-R5-TEST-R1-261208-prompt.txt"
    pfile.write_bytes(ok_prompt.encode("utf-8"))
    seen_cmds: list[list[str]] = []

    def _fake_runner(args, **kw):
        seen_cmds.append(list(args))
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(pb.batch_runner, "load_spec", lambda l, t: {"kind": "production", "base_oid": BASE40, "branch": "batch/b117-r5-test-r1-261208", "e24": False, "authors": {"README.md": {"source": {"kind": "base"}, "sha256": "0" * 64}}})
    monkeypatch.setattr(pb, "check_task_id_unused_in_base", lambda *a: None)
    monkeypatch.setattr(pb.batch_runner, "check_must_read", lambda *a: None)
    monkeypatch.setattr(pb.batch_runner, "verify_preview_binding", lambda *a: None)
    monkeypatch.setattr(pb.batch_runner, "verify_w2_focused_binding", lambda *a: None)
    monkeypatch.setattr(pb.batch_runner, "verify_prompt_brief_binding", lambda *a: None)
    monkeypatch.setattr(pb, "check_preview_contract", lambda *a: None)
    monkeypatch.setattr(pb.batch_runner, "build_authors", lambda *a: {})
    monkeypatch.setattr(pb.check16_preflight, "prospective_check16", lambda *a: None)
    with monkeypatch.context() as mc:
        mc.setattr(vpm, "cross_check_auditor_selfcheck", lambda *a, **k: {"ok": False, "error_code": "ERR_801"})
        with pytest.raises(pb.BuildError, match="^ERR_801$"):
            pb.check(str(repo), str(pfile), runner=_fake_runner)
    monkeypatch.setattr(vpm, "cross_check_auditor_selfcheck", lambda *a, **k: {"ok": True})
    pb.check(str(repo), str(pfile), runner=_fake_runner)
    assert any("--check-selfcheck" in c and "--repo" in c for c in seen_cmds)
    seen_cmds.clear()
    no_sc_dir = tmp_path / "nosc"
    no_sc_dir.mkdir()
    no_sc_p = no_sc_dir / "B117-R5-TEST-R1-261208-prompt.txt"
    no_sc_p.write_bytes(_make_prompt(include_selfcheck_block=False).encode("utf-8"))
    monkeypatch.setattr(pb, "check_auditor_selfcheck", lambda *a, **k: None)
    pb.check(str(repo), str(no_sc_p), runner=_fake_runner)
    assert not any("--check-selfcheck" in c for c in seen_cmds)
    seen_cmds.clear()
    promo_dir = tmp_path / "promo_chk"
    promo_dir.mkdir()
    promo_p = promo_dir / "PROMOTE-B117-R5-TEST-R1-261208-prompt.txt"
    promo_p.write_bytes(_make_prompt(kind="promotion", include_selfcheck_block=True).encode("utf-8"))
    monkeypatch.setattr(pb.batch_runner, "load_spec", lambda l, t: {"kind": "promotion", "base_oid": BASE40, "candidate_oid": "c" * 40, "candidate_branch": "batch/b117-r5-test-r1-261208"})
    pb.check(str(repo), str(promo_p), runner=_fake_runner)
    assert not any("--check-selfcheck" in c for c in seen_cmds)


def test_fast_unit_audit_packet_selfcheck_detail_and_pbase_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kill remaining mutants in audit_packet.Packet.selfcheck_fact & aud_pipeline _run_postmain_audit_packet."""
    import test_audit_packet as tap
    import test_postmain_verify as tpv

    fx = tap.Fx(tmp_path)
    cand = fx.candidate()
    valid_prompt = Path(fx.prompt())
    refs = fx.refs(cand)
    res_ok = audit_packet.Packet(str(fx.repo), str(valid_prompt), cand, remote_refs=refs).build()
    c_fact = next(f for f in res_ok["facts"] if f["id"] == "C_SELFCHECK")
    assert c_fact["detail"]["checked"] == 27

    # Preissue with real scoped AGENTS.md omitted from MUST_READ_JSON detects E12 conflict via tree_files
    scoped_fx_p = tmp_path / "scoped_dir" / "B117-R5-TEST-R1-261208-prompt.txt"
    scoped_fx_p.parent.mkdir(parents=True)
    # Use a real git repo containing sub/AGENTS.md governing sub/x.txt
    scoped_repo = tmp_path / "srepo"
    scoped_repo.mkdir()
    subprocess.run(["git", "-C", str(scoped_repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(scoped_repo), "config", "user.email", "t@e"], check=True)
    subprocess.run(["git", "-C", str(scoped_repo), "config", "user.name", "T"], check=True)
    (scoped_repo / "sub").mkdir()
    (scoped_repo / "sub" / "AGENTS.md").write_text("# scoped\n", encoding="utf-8", newline="\n")
    (scoped_repo / "sub" / "x.txt").write_text("hi\n", encoding="utf-8", newline="\n")
    subprocess.run(["git", "-C", str(scoped_repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(scoped_repo), "commit", "-q", "-m", "init"], check=True)
    s_base = subprocess.check_output(["git", "-C", str(scoped_repo), "rev-parse", "HEAD"], text=True).strip()
    s_refs = tmp_path / "s_refs.txt"
    s_refs.write_text(f"{s_base}\tHEAD\n{s_base}\trefs/heads/main\n", encoding="utf-8", newline="\n")
    s_prompt = _make_prompt(allowed=["sub/x.txt", *br.GENERATED]).replace(BASE40, s_base).replace(BASE40[:7], s_base[:7])
    scoped_fx_p.write_bytes(s_prompt.encode("utf-8"))
    pre_scoped = audit_packet.Packet(str(scoped_repo), str(scoped_fx_p), None, remote_refs=str(s_refs)).build()
    ps_fact = next(f for f in pre_scoped["facts"] if f["id"] == "P_SELFCHECK")
    assert ps_fact["status"] == audit_packet.CONFLICT and "E12_MUST_READ_MISSING_REQUIRED_RULE" in ps_fact["detail"]["mismatches"]

    # Missing P_BASE in preissue does not crash selfcheck_fact with TREE_UNREADABLE
    bad_base = "f" * 40
    bad_base_p = tmp_path / "bad_base" / f"B117-R5-BADBASE-R1-261208-prompt.txt"
    bad_base_p.parent.mkdir(parents=True)
    bad_txt = valid_prompt.read_text(encoding="utf-8").replace(fx.base, bad_base).replace("B117-AP-TEST-R1-261201", "B117-R5-BADBASE-R1-261208")
    # Update base_oid via exact fx.base -> bad_base on fx prompt
    bad_base_p.write_bytes(_make_prompt().replace(BASE40, bad_base).encode("utf-8"))
    bad_base_name = tmp_path / "bad_base" / "B117-R5-TEST-R1-261208-prompt.txt"
    bad_base_name.write_bytes(_make_prompt().replace(BASE40, bad_base).encode("utf-8"))
    pre_bad = audit_packet.Packet(str(fx.repo), str(bad_base_name), None, remote_refs=refs).build()
    pre_by_id = {f["id"]: f for f in pre_bad["facts"]}
    assert pre_by_id["P_BASE"]["status"] == audit_packet.CONFLICT

    # Non-ok empty mismatches / checked=[] branch coverage in selfcheck_fact
    monkeypatch.setattr(vpm, "cross_check_auditor_selfcheck", lambda *a, **k: {"ok": False, "error_code": "ERR_X"})
    res_emp = audit_packet.Packet(str(fx.repo), str(valid_prompt), None, remote_refs=refs).build()
    pf = next(f for f in res_emp["facts"] if f["id"] == "P_SELFCHECK")
    assert pf["status"] == audit_packet.CONFLICT and pf["detail"] == {"code": "ERR_X", "mismatches": []}
    monkeypatch.setattr(vpm, "cross_check_auditor_selfcheck", lambda *a, **k: {"ok": True})
    res_z = audit_packet.Packet(str(fx.repo), str(valid_prompt), None, remote_refs=refs).build()
    assert next(f for f in res_z["facts"] if f["id"] == "P_SELFCHECK")["detail"] == {"checked": 0}

    # aud_pipeline: 18 facts where 1 is CONFLICT still raises POSTMAIN_AUDIT_PACKET_FAILED (kills L2856 all(MATCH) mutant)
    env = {"TEMP": str(tmp_path), "TMP": str(tmp_path)}
    p_dir = tmp_path / "pm"
    b_sha, c_sha = tpv._init_postmain_repo(p_dir / "repo")
    files = tpv._stage_bundle(p_dir, base_sha=b_sha, cand_sha=c_sha)
    ci_p = p_dir / "ci.json"
    ci_p.write_text("{}", encoding="utf-8", newline="\n")
    ap_out_p = p_dir / "ap_conflict.json"

    def _fake_rb_conflict(cmd, cwd, timeout, env=None, merge_stderr=False):
        cmd_l = list(cmd)
        out_p = Path(cmd_l[cmd_l.index("--out") + 1])
        facts = [{"id": fid, "status": "MATCH", "detail": {"at": "candidate", "expect": "candidate"} if fid == "R_MAIN" else ({"branch": "main"} if fid == "I_RUN" else {})} for fid in audit_packet.FACT_IDS]
        facts[0]["status"] = "CONFLICT"
        out_p.write_bytes(json.dumps({"facts": facts, "summary": {"conflicts": [], "missing": []}}).encode("utf-8"))
        return ap.bounded_process.BoundedResult(0, False, None, b"", b"", "NOT_NEEDED")

    monkeypatch.setattr(ap.bounded_process, "run_bounded", _fake_rb_conflict)
    with pytest.raises(ap.PipelineError) as exc_c:
        ap._run_postmain_audit_packet(REPO_ROOT, files["prod_prompt"], c_sha, files["remote_refs"], ci_p, p_dir / "wd", ap_out_p, env=env, cwd=p_dir, timeout=30.0)
    assert exc_c.value.reason_code == "POSTMAIN_AUDIT_PACKET_FAILED"

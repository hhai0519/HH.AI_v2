# -*- coding: utf-8 -*-
"""TD-190/TD-191/N2/N3/N4: Comprehensive regression and A1-A11 ablation suite."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import types

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import affected_tests as af  # noqa: E402
import aud_pipeline as ap  # noqa: E402
import draft_precheck as q2  # noqa: E402
import gate4_groups  # noqa: E402


def _make_min_repo(tmp_path: Path, test_files: dict[str, str]) -> Path:
    tdir = tmp_path / "scripts" / "tests"
    tdir.mkdir(parents=True, exist_ok=True)
    for name, content in test_files.items():
        (tdir / name).write_text(content, encoding="utf-8", newline="\n")
    return tmp_path


def _add_three_probes(files: dict[str, str]) -> dict[str, str]:
    files["test_s1_registry.py"] = (
        "from pathlib import Path\n"
        "REPO_ROOT = Path(__file__).resolve().parents[2]\n"
        "def test_real_repo_registry_passes_check_and_summary():\n"
        "    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
        "    assert p.name == 's1-registry.json'\n"
    )
    files["test_check_consistency.py"] = (
        "import os\n"
        "def test_check_31_real_repo_passes():\n"
        "    root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))\n"
        "    p = os.path.join(root, 'docs', 'governance', 's1-registry.json')\n"
        "    assert p.endswith('.json')\n"
    )
    files["test_draft_precheck.py"] = (
        "from pathlib import Path\n"
        "def test_beta1_s1_registry_summary_printed_when_present_and_omitted_when_absent(tmp_path):\n"
        "    p = Path(__file__).resolve().parents[2] / 'docs' / 'governance' / 's1-registry.json'\n"
        "    f = tmp_path / 'docs' / 'governance' / 's1-registry.json'\n"
        "    assert str(p) != str(f)\n"
    )
    return files


def test_a8_draft_precheck_q2_option1_and_e17_negative_controls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """A8: draft_precheck runs affected_fast before Gate 4, stops on FAIL/TIMEOUT, continues on PASS/NA, and uses named lookup."""
    assert q2._stage_entry({"completed": [{"stage": "x", "details": {"STATUS": "A"}}, {"stage": "base_diff_verify_all", "details": {"STATUS": "VERIFY_ALL_PASS"}}]}, "base_diff_verify_all")["details"]["STATUS"] == "VERIFY_ALL_PASS"
    with pytest.raises(q2.DraftError):
        q2._stage_entry({"completed": []}, "base_diff_verify_all")

    work = tmp_path / "work"
    (work / "candclone" / "scripts" / "tests").mkdir(parents=True)
    (work / "plan.json").write_text('{"allowed_paths": ["scripts/affected_tests.py"]}', encoding="utf-8", newline="\n")
    calls = {"base": 0, "cand": 0, "af": []}
    monkeypatch.setattr(q2, "assert_baseclone", lambda *a, **kw: "t" * 40)
    monkeypatch.setattr(q2, "_build_verify_all_env", lambda *a, **kw: {})
    monkeypatch.setattr(q2, "_run_or_load_base_verify", lambda *a, **kw: calls.__setitem__("base", calls["base"] + 1) or (0, {"FAIL_IDS": [], "FAILED_GATES": [], "LOG_SHA256": "a"}, {"status": "HIT"}))
    monkeypatch.setattr(q2, "_run_verify_clone", lambda *a, **kw: calls.__setitem__("cand", calls["cand"] + 1) or (0, {"FAIL_IDS": [], "FAILED_GATES": [], "LOG_SHA256": "b"}, None))
    monkeypatch.setattr(q2, "classify_base_candidate", lambda *a, **kw: "VERIFY_ALL_PASS")

    # Case 1: FAIL stops before Gate 4
    monkeypatch.setattr(q2.affected_tests, "run_affected_tests", lambda root, cp, **kw: calls["af"].append((cp, kw["timeout"])) or {"status": "FAIL", "reason_code": "AFFECTED_TESTS_FAILED", "selected_files": ["x.py"]})
    with pytest.raises(q2.DraftError) as ei:
        q2._run_base_diff_verify_all(work, "b" * 40, {}, gate4_mode="grouped", groups_n=4, eff_timeout=120, cache_dir=tmp_path)
    assert "AFFECTED_TESTS_FAILED" in str(ei.value) and calls["base"] == 0 and calls["cand"] == 0
    assert calls["af"][0] == (["scripts/affected_tests.py"], af.DEFAULT_AFFECTED_TIMEOUT_SEC)
    assert "DRAFT_PRECHECK AFFECTED_FAST selected=1" in capsys.readouterr().out

    # Case 2: PASS / NOT_APPLICABLE_* all continue to Gate 4 (E17 negative control), forwarding explicit changed_paths & timeout
    for idx, st_val in enumerate(("PASS", "NOT_APPLICABLE_NO_AFFECTED", "NOT_APPLICABLE_GLOBAL"), 1):
        monkeypatch.setattr(q2.affected_tests, "run_affected_tests", lambda root, cp, _s=st_val, **kw: calls["af"].append((cp, kw["timeout"])) or {"status": _s, "reason_code": _s, "selected_files": []})
        det, _ = q2._run_base_diff_verify_all(work, "b" * 40, {}, gate4_mode="grouped", groups_n=4, eff_timeout=120, cache_dir=tmp_path, changed_paths=["a.py"], affected_timeout=45.0)
        assert det["AFFECTED_FAST"]["status"] == st_val and calls["base"] == idx and calls["cand"] == idx
        assert calls["af"][-1] == (["a.py"], 45.0)

    # Case 3: Absent plan.json still invokes run_affected_tests with [] and proceeds; absent scripts/tests dir skips cleanly
    (work / "plan.json").unlink()
    det_no_plan, _ = q2._run_base_diff_verify_all(work, "b" * 40, {}, gate4_mode="grouped", groups_n=4, eff_timeout=120, cache_dir=tmp_path)
    assert calls["af"][-1][0] == [] and det_no_plan["AFFECTED_FAST"]["status"] == "NOT_APPLICABLE_GLOBAL"
    (work / "candclone" / "scripts" / "tests").rmdir()
    det_no_tests, _ = q2._run_base_diff_verify_all(work, "b" * 40, {}, gate4_mode="grouped", groups_n=4, eff_timeout=120, cache_dir=tmp_path)
    assert det_no_tests["AFFECTED_FAST"]["status"] == "NOT_APPLICABLE_NO_AFFECTED"

    # Case 4: execute() uses named _stage_entry(state, 'base_diff_verify_all') for SIX_STEPS_PASS vs BASE_EQUIVALENT_NONZERO
    exec_work = tmp_path / "exec_w"
    src_d = tmp_path / "src_d"
    exec_work.mkdir()
    src_d.mkdir()
    hashes_stub = {k: k.lower() for k in ("BASE_OID", "AUTHOR_SHA256", "PLAN_SHA256", "TOOL_SHA256", "ENV_SHA256", "CACHE_KEY_SHA256")}
    monkeypatch.setattr(q2, "_validate_inputs", lambda ns: (src_d, None, None, exec_work, None, None, True, "b" * 40, {}, [], hashes_stub))
    monkeypatch.setattr(q2, "resolve_gate4_mode", lambda *a, **kw: ("grouped", 4))
    monkeypatch.setattr(q2, "resolve_effective_timeout", lambda *a, **kw: (120, "default"))
    monkeypatch.setattr(q2, "_validate_lock_wait", lambda *a, **kw: 0)
    monkeypatch.setattr(q2, "_prepare_clones", lambda *a, **kw: (exec_work / "candclone").mkdir(parents=True, exist_ok=True))
    monkeypatch.setattr(q2, "git", lambda r, *a, **kw: "b" * 40 if a[0] == "rev-parse" and "^{tree}" not in str(a) else ("t" * 40 if a[0] == "rev-parse" else ""))
    monkeypatch.setattr(q2, "candidate_digest", lambda *a, **kw: "cdig")
    monkeypatch.setattr(q2, "verify_stage", lambda *a, **kw: {"STATUS": "PASS", "GENERATED_SHA256": {}})
    monkeypatch.setattr(q2, "_collect_s1_registry_summary", lambda *a, **kw: None)
    monkeypatch.setattr(q2, "_collect_cap_count_summary", lambda *a, **kw: None)
    monkeypatch.setattr(q2, "_collect_todo_ledger_review", lambda *a, **kw: None)
    for bd_status, expected_overall in (("VERIFY_ALL_PASS", "SIX_STEPS_PASS"), ("BASE_EQUIVALENT_NONZERO", "BASE_EQUIVALENT_NONZERO")):
        monkeypatch.setattr(q2, "_run_base_diff_verify_all", lambda *a, _s=bd_status, **kw: ({"STATUS": _s}, {"status": "HIT"}))
        q2.execute(argparse.Namespace(warm_base_cache=False, fast=False, resume=False, gate4_mode=None, timeout=None, lock_wait=None, no_cache=True, base_cache_dir=None))
        assert q2.json.loads((exec_work / "draft-result.json").read_text(encoding="utf-8"))["overall"] == expected_overall


def test_a9_gate1_n3_no_hardlinks_and_e17_negative_controls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A9: aud_pipeline gate1 runs affected_fast with --no-hardlinks before ablate, aborts on fail, continues to ablate on PASS/NA."""
    repo_d = tmp_path / "repo"
    (repo_d / "scripts").mkdir(parents=True)
    patch_p = tmp_path / "a.patch"
    patch_p.write_text("diff --git a/x b/x\n", encoding="utf-8", newline="\n")
    plan_p = tmp_path / "plan.json"
    plan_p.write_text('{"allowed_paths": ["scripts/affected_tests.py"]}', encoding="utf-8", newline="\n")
    out_d = tmp_path / "out"
    td_d = tmp_path / "td"
    td_d.mkdir()
    rec: dict = {"clones": [], "git_cmds": [], "ablate": 0, "af_timeouts": []}

    monkeypatch.setattr(ap, "_is_windows", lambda: False)
    monkeypatch.setattr(ap, "_run_git_bounded", lambda r, a, timeout=120.0: rec["git_cmds"].append(a) or ("b" * 40 + "\n").encode("utf-8"))
    monkeypatch.setattr(ap, "_clone_isolated", lambda rp, dst, td, fc, det, extra_args=(): rec["clones"].append(extra_args))
    monkeypatch.setattr(ap, "validate_external_dir", lambda p, forb, lbl="dir": Path(p).resolve())
    monkeypatch.setattr(ap, "ensure_safe_temp_dir", lambda td, forb, max_rel_len=146: (td_d, {}))
    monkeypatch.setattr(ap, "_preflight_lint_exec", lambda ns: {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": []})
    monkeypatch.setattr(ap, "run_declarative_ablations", lambda **kw: rec.__setitem__("ablate", rec["ablate"] + 1) or {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": []})
    monkeypatch.setattr(ap, "_env_matrix_exec", lambda ns: {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": [{"name": "docker_linux", "status": "PASS", "details": {"skipped_count": 0}}]})
    monkeypatch.setattr(ap, "_dso_pack_exec", lambda ns: {"exit_code": 0, "overall_status": "PASS", "elapsed_sec": 0.01, "checks": []})
    monkeypatch.setattr(ap, "validate_docker_image_ref", lambda ref: {"ref": "img@sha256:" + "1" * 64, "kind": "repo_digest"})
    monkeypatch.setattr(ap, "_run_docker_dso_verify", lambda **kw: {"rc": 0, "status": "VERIFIED", "canonical_sha256": "c", "content_canonical_sha256": "cc", "inputs": {"pack_sha256": "pk1"}, "survived": 0, "caught_timeout": 0, "survived_ids": [], "elapsed_sec": 0.01, "json_path": None})
    monkeypatch.setattr(ap, "_run_host_dso_verify", lambda **kw: {"rc": 0, "status": "VERIFIED", "canonical_sha256": "c", "content_canonical_sha256": "cc", "inputs": {"pack_sha256": "pk1"}, "survived": 0, "caught_timeout": 0, "survived_ids": [], "elapsed_sec": 0.01, "json_path": None})

    ns = argparse.Namespace(
        mode="full", repo=str(repo_d), base="HEAD", task_id="T-AF",
        out_zip=str(out_d / "d.zip"), out_dir=str(out_d), stage_dir=None, pb_out=None,
        patch=str(patch_p), plan=str(plan_p), temp_dir=str(td_d), ablate_spec="ab.json",
        definition=None, prompt=None, e24_discover=None, evidence_files=[],
        test_files=["scripts/tests/test_a.py"], fast_tests=None, tests=["scripts/tests/test_a.py"],
        deps_volume=None, prepare_deps_volume=False, max_mutants=400, qualnames=(), test_map=None,
        baseline_max_sec=120.0, baseline_probe_timeout=180.0, mutate_test_cmd=None, accept=None,
        zip_entry_time="fixed", dso_verify_timeout=100.0, require_delivery_ready=False,
        allow_linux_skips_reason=None, forbid_linux_skips=False, json_out=None,
        fast_timeout=77.0, docker_image="img@sha256:" + "1" * 64,
    )

    # FAIL aborts before ablate, with git apply on non-empty patch
    monkeypatch.setattr(ap.affected_tests, "run_affected_tests", lambda wc, cp, **kw: rec["af_timeouts"].append(kw["timeout"]) or {"status": "FAIL", "reason_code": "AFFECTED_TESTS_TIMEOUT"})
    rep_fail = ap._gate1_exec(ns)
    assert rep_fail["exit_code"] == 1 and rep_fail["overall_status"] == "AFFECTED_TESTS_TIMEOUT" and rec["ablate"] == 0
    assert rec["clones"][-1] == ("--no-hardlinks",) and rec["af_timeouts"][-1] == 77.0
    assert ["checkout", "-q", "--detach", "b" * 40] in rec["git_cmds"]
    assert ["apply", str(patch_p)] in rec["git_cmds"]

    # Direct timing & PASS overall_status test (kills IF_COND_FALSE on 'ok' and arithmetic/round mutants)
    orig_mono = ap.time.monotonic
    t_vals = iter([10.0, 10.12345])
    monkeypatch.setattr(ap.time, "monotonic", lambda: next(t_vals))
    monkeypatch.setattr(ap.affected_tests, "run_affected_tests", lambda wc, cp, **kw: {"status": "PASS", "reason_code": "OK"})
    direct_af = ap._run_gate1_affected_fast(repo_d, "b" * 40, patch_p, plan_p, td_d, timeout=5.0)
    assert direct_af["elapsed_sec"] == 0.123 and direct_af["overall_status"] == "PASS" and direct_af["exit_code"] == 0
    monkeypatch.setattr(ap.time, "monotonic", orig_mono)

    # Empty patch skips git apply; PASS and NOT_APPLICABLE_* continue into ablate
    patch_p.write_text("", encoding="utf-8", newline="\n")
    rec["git_cmds"].clear()
    for st_val in ("PASS", "NOT_APPLICABLE_NO_AFFECTED"):
        monkeypatch.setattr(ap.affected_tests, "run_affected_tests", lambda wc, cp, _s=st_val, **kw: {"status": _s, "reason_code": "OK" if _s == "PASS" else _s})
        rep_ok = ap._gate1_exec(ns)
        assert rep_ok["exit_code"] == 0 and any(c["name"] == "affected_fast" and c["status"] == "PASS" for c in rep_ok["checks"])
    assert not any(c[0] == "apply" for c in rec["git_cmds"]) and rec["ablate"] == 2

    # plan=None (with patch set) & patch=None both skip affected_fast cleanly
    orig_plan = ns.plan
    ns.plan = None
    assert not any(c["name"] == "affected_fast" for c in ap._gate1_exec(ns)["checks"])
    ns.plan = orig_plan
    ns.patch = None
    rep_no_patch = ap._gate1_exec(ns)
    assert rep_no_patch["exit_code"] == 0 and not any(c["name"] == "affected_fast" for c in rep_no_patch["checks"])


def test_a1_a2_probe_positive_presence_and_exec_log_tmp_exclusions(tmp_path: Path) -> None:
    """A1/A2: Synthetic probe matrices first (fast fail), then full REPO_ROOT governance scan."""
    bad_repo = _make_min_repo(tmp_path / "bad", {"test_s1_registry.py": "def test_x(): pass\n"})
    with pytest.raises(af.AffectedSelectError) as ei:
        af.find_real_repo_governance_readers(bad_repo)
    assert ei.value.code == "PROBE_KNOWN_TARGET_MISSING"
    with pytest.raises(af.AffectedSelectError):
        af.find_real_repo_governance_literal_asserts(bad_repo)
    with pytest.raises(af.AffectedSelectError):
        af.select_affected_tests(bad_repo, ["docs/governance/s1-registry.json"])
    assert af.find_real_repo_governance_readers(bad_repo, require_probes=False)["all_gov"] == []

    edge_files = _add_three_probes({
        "test_edges.py": (
            "from pathlib import Path\n"
            "CUSTOM_ROOT = Path(__file__).resolve().parents[2]\n"
            "BOGUS = 123\n"
            "def test_custom_mod_root():\n"
            "    p = CUSTOM_ROOT / 'docs' / 'governance' / 'rule-registry.json'\n"
            "    return p\n"
            "def test_bogus_root():\n"
            "    p = BOGUS / 'docs' / 'governance' / 'rule-registry.json'\n"
            "    return p\n"
            "def test_exec_log_skip():\n"
            "    p = CUSTOM_ROOT / 'docs' / 'governance' / 'EXEC-LOG.md' / 'x.json'\n"
            "    return p\n"
            "def test_other_dir_skip():\n"
            "    p = CUSTOM_ROOT / 'docs' / 'other' / 'rule-registry.json'\n"
            "    return p\n"
            "def test_non_json_skip():\n"
            "    p = CUSTOM_ROOT / 'docs' / 'governance' / 'notes.md'\n"
            "    return p\n"
        ),
    })
    edge_res = af.find_real_repo_governance_readers(_make_min_repo(tmp_path / "edges", edge_files))
    assert "scripts/tests/test_edges.py::test_custom_mod_root" in edge_res["all_gov"]
    for excluded in ("test_bogus_root", "test_exec_log_skip", "test_other_dir_skip", "test_non_json_skip"):
        assert f"scripts/tests/test_edges.py::{excluded}" not in edge_res["all_gov"]

    real_res = af.find_real_repo_governance_readers(REPO_ROOT)
    for req in af.REQUIRED_REAL_REPO_GOV_PROBES:
        assert req in real_res["s1_registry"]
    assert (
        "scripts/tests/test_check_consistency.py::test_b116_c20_historical_exact_sha_pinned_and_mutation_killing"
        not in real_res["all_gov"]
    )
    assert "scripts/tests/test_governance_preflight.py::test_cli_location_and_anchor_defenses" in real_res["all_gov"]


def test_a3_a4_ast_literal_count_guard_and_real_repo_clean(tmp_path: Path) -> None:
    """A3/A4: Synthetic literal AST violations first, then real REPO_ROOT cleanliness check."""
    files = _add_three_probes({
        "test_good_real.py": (
            "from pathlib import Path\n"
            "REPO_ROOT = Path(__file__).resolve().parents[2]\n"
            "def test_ok(tmp_path):\n"
            "    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
            "    data = {'schema': 2, 'total': 29, 'confirmed_false': 0}\n"
            "    assert data['schema'] == 2 and data['total'] >= 26 and data['total'] != 1 and data['total'] != True\n"
            "    assert by_status == {'fixed': True} and len([p]) == 1\n"
            "def test_tmp_reassigned(tmp_path):\n"
            "    r = REPO_ROOT\n"
            "    r = tmp_path / 'x'\n"
            "    p = r / 'docs' / 'governance' / 's1-registry.json'\n"
            "    assert p and total == 99\n"
            "def test_untracked_var():\n"
            "    u = OTHER\n"
            "    p = u / 'docs' / 'governance' / 's1-registry.json'\n"
            "    assert p and total == 99\n"
        ),
        "test_bad_eq.py": (
            "from pathlib import Path\n"
            "REPO_ROOT = Path(__file__).resolve().parents[2]\n"
            "def test_fail_eq():\n"
            "    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
            "    data = {'total': 29, 'by_status': {'fixed': 20}}\n"
            "    assert p and data['total'] == 2\n"
            "def test_fail_neq_rhs():\n"
            "    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
            "    assert 30 != data_total\n"
            "def test_fail_dict():\n"
            "    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
            "    assert by_status == {'fixed': 2}\n"
            "def test_fail_str():\n"
            "    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
            "    assert 'causes=29' in info and f'causes={29}' != ''\n"
        ),
    })
    files["test_bad_fstr.py"] = (
        "from pathlib import Path\n"
        "REPO_ROOT = Path(__file__).resolve().parents[2]\n"
        "def test_fstr():\n"
        "    p = REPO_ROOT / 'docs' / 'governance' / 's1-registry.json'\n"
        "    x = 1\n"
        "    s = f'causes=29 {x}'\n"
        "    return p, s\n"
    )
    syn = _make_min_repo(tmp_path / "syn", files)
    v = af.find_real_repo_governance_literal_asserts(syn)
    reasons = {item["reason"] for item in v}
    assert reasons == {"LITERAL_COUNT_EQ", "CAUSES_LITERAL"}
    assert len([x for x in v if x["reason"] == "CAUSES_LITERAL"]) == 2
    assert len([x for x in v if x["reason"] == "LITERAL_COUNT_EQ"]) == 3
    assert {item["func"] for item in v}.isdisjoint({"test_ok", "test_tmp_reassigned", "test_untracked_var"})

    assert af.find_real_repo_governance_literal_asserts(REPO_ROOT) == []


def test_a5_a6_a7_first_layer_exact_sets_global_bypass_and_syntax_fail(tmp_path: Path) -> None:
    """A5/A6/A7: Synthetic import/syntax checks first, then exact layer-1 sets on REPO_ROOT."""
    for gp in af.GLOBAL_AFFECTED_BYPASS_PATHS:
        g_res = af.select_affected_tests(REPO_ROOT, [gp, "scripts/draft_precheck.py"])
        assert g_res == {"schema_version": 1, "status": "NOT_APPLICABLE_GLOBAL", "reason": gp, "selected_files": []}

    bad = _make_min_repo(tmp_path / "bad_syn", {"test_broken.py": "def oops(:\n"})
    with pytest.raises(af.AffectedSelectError) as ei:
        af.select_affected_tests(bad, ["docs/TASKBOARD.md"])
    assert ei.value.code == "AFFECTED_SELECT_SYNTAX_ERROR" and str(ei.value) == "AFFECTED_SELECT_SYNTAX_ERROR: scripts/tests/test_broken.py:1"

    imp_repo = _make_min_repo(tmp_path / "imp", {
        "test_dotted.py": "import scripts.alpha_mod\n",
        "test_from_scripts.py": "from scripts import alpha_mod\n",
        "test_from_mod.py": "from scripts.alpha_mod import fn\n",
        "test_rel_import.py": "from . import helper\n",
        "test_unrelated_pkg.py": "from other_pkg import alpha_mod\n",
    })
    (imp_repo / "scripts" / "alpha_mod.py").write_text("def fn(): pass\n", encoding="utf-8", newline="\n")
    imp_sel = af.select_affected_tests(imp_repo, ["scripts/alpha_mod.py"])
    assert imp_sel["selected_files"] == [
        "scripts/tests/test_dotted.py",
        "scripts/tests/test_from_mod.py",
        "scripts/tests/test_from_scripts.py",
    ]

    s1 = af.select_affected_tests(REPO_ROOT, ["./docs/governance/s1-registry.json", "docs\\TASKBOARD.md", "   ", "scripts/tests/test_missing_xyz.py", "scripts/tests/helper.py"])
    assert s1["schema_version"] == 1 and s1["status"] == "APPLICABLE" and s1["selected_files"] == [
        "scripts/tests/test_cap_count.py",
        "scripts/tests/test_check_consistency.py",
        "scripts/tests/test_draft_precheck.py",
        "scripts/tests/test_s1_registry.py",
    ]
    vp_path = "scripts/" + "verification" + "_primitives.py"
    s2 = af.select_affected_tests(REPO_ROOT, [vp_path])
    assert s2["status"] == "APPLICABLE" and s2["selected_files"] == [
        "scripts/tests/test_batch_runner.py",
        "scripts/tests/test_batch_sim.py",
        "scripts/tests/test_verification_primitives.py",
    ]
    s3 = af.select_affected_tests(REPO_ROOT, ["scripts/draft_precheck.py", "scripts/aud_pipeline.py"])
    assert s3["status"] == "APPLICABLE" and s3["selected_files"] == [
        "scripts/tests/test_aud_pipeline.py",
        "scripts/tests/test_d5_td037_harden.py",
        "scripts/tests/test_docker_verify.py",
        "scripts/tests/test_draft_precheck.py",
        "scripts/tests/test_draft_precheck_fast.py",
        "scripts/tests/test_dso_verify.py",
        "scripts/tests/test_gate_runner.py",
        "scripts/tests/test_postmain_verify.py",
        "scripts/tests/test_prompt_builder.py",
        "scripts/tests/test_r5_b111_selfcheck_td176.py",
        "scripts/tests/test_td158_run_report.py",
        "scripts/tests/test_td161_rewrite_bare_returncode.py",
        "scripts/tests/test_td190_td191_affected_fast.py",
    ]
    s_other_gov = af.select_affected_tests(REPO_ROOT, ["docs/governance/rule-registry.json"])
    assert s_other_gov["status"] == "APPLICABLE"
    assert "scripts/tests/test_governance_preflight.py" in s_other_gov["selected_files"]

    na = af.select_affected_tests(REPO_ROOT, ["docs/HANDOVER.md"])
    assert na == {"schema_version": 1, "status": "NOT_APPLICABLE_NO_AFFECTED", "reason": "no_selected_tests", "selected_files": []}


def test_a10_a11_cmd_env_n4_importers_and_n3_timeout_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A10/A11: Fast N2 cmd/env & mock unit guards first, then N4 importers & N3 subprocess integration."""
    # N2 command & environment contract
    td = tmp_path / "iso_td"
    base_env = {"PATH": os.environ.get("PATH", ""), "FORCE_COLOR": "1", "PYTEST_ADDOPTS": "-k x", "PYTHONPATH": "bad", "KEEP": "yes"}
    cmd, clean_env = af.build_affected_pytest_cmd_and_env(sys.executable, ["b.py", "a.py"], temp_dir=td, base_env=base_env)
    assert cmd[:6] == [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q"]
    assert "-x" in cmd and cmd[-2:] == ["a.py", "b.py"]
    for opt in gate4_groups.output_form_args(["-p", "no:cacheprovider", "-q", "-x"]):
        assert opt in cmd
    for k in ("FORCE_COLOR", "PYTEST_ADDOPTS", "PYTHONPATH"):
        assert k not in clean_env
    assert clean_env["KEEP"] == "yes"
    assert clean_env["TEMP"] == str(td) and clean_env["TMP"] == str(td)
    assert clean_env["PYTHONPYCACHEPREFIX"] == str(td / "pyc") and clean_env["PYTHONDONTWRITEBYTECODE"] == "1"
    _, default_env = af.build_affected_pytest_cmd_and_env(sys.executable, ["a.py"], temp_dir=td)
    assert default_env["TEMP"] == str(td)

    syn = _make_min_repo(tmp_path / "runner", {
        "test_pass.py": "def test_ok():\n    assert True\n",
        "test_fail.py": "def test_bad():\n    assert False\n",
        "test_sleep.py": "import time\ndef test_slow():\n    time.sleep(5)\n",
    })
    clean_calls: list[Path] = []
    def _track_clean(p: Path) -> None:
        clean_calls.append(p)
        af._default_cleanup(p)

    af._default_cleanup(tmp_path / "already_gone_xyz")
    r_na = af.run_affected_tests(syn, ["docs/HANDOVER.md"])
    assert r_na == {"status": "NOT_APPLICABLE_NO_AFFECTED", "reason_code": "NOT_APPLICABLE_NO_AFFECTED", "rc": 0, "timed_out": False, "selected_files": []}

    # Fast monkeypatched run_bounded check for merge_stderr=True and nested/existing log_path
    seen_kw: dict = {}
    def _spy_rb(*a, **kw):
        seen_kw.update(kw)
        return types.SimpleNamespace(stdout=b"ok", timed_out=False, launch_error=None, returncode=0)
    with monkeypatch.context() as mp:
        mp.setattr(af.bounded_process, "run_bounded", _spy_rb)
        log_spy = tmp_path / "logs" / "sub" / "spy.log"
        af.run_affected_tests(syn, ["scripts/tests/test_pass.py"], log_path=log_spy)
        assert seen_kw["merge_stderr"] is True and log_spy.is_file()
        af.run_affected_tests(syn, ["scripts/tests/test_pass.py"], log_path=log_spy)

    # N4 real repo test-to-test importers
    n4_pb = af.select_affected_tests(REPO_ROOT, ["scripts/tests/test_prompt_builder.py"])
    assert n4_pb["selected_files"] == [
        "scripts/tests/test_candidate_check.py",
        "scripts/tests/test_delivery_pack.py",
        "scripts/tests/test_delivery_pack_r1.py",
        "scripts/tests/test_delivery_pack_r2.py",
        "scripts/tests/test_prompt_builder.py",
        "scripts/tests/test_reply_check.py",
        "scripts/tests/test_w2_focused_callsites.py",
    ]
    n4_rc = af.select_affected_tests(REPO_ROOT, ["scripts/tests/test_reply_check.py"])
    assert n4_rc["selected_files"] == [
        "scripts/tests/test_alpha_reply_lines.py",
        "scripts/tests/test_reply_check.py",
        "scripts/tests/test_td188_sync_guard.py",
    ]
    n4_c9 = af.select_affected_tests(REPO_ROOT, ["scripts/tests/test_c9_base_guard.py"])
    assert n4_c9["selected_files"] == [
        "scripts/tests/test_c9_base_guard.py",
        "scripts/tests/test_c9_local_history_guard.py",
        "scripts/tests/test_c9_s1_capture_guard.py",
    ]

    # Real subprocess runner: PASS, FAIL (nonzero), LAUNCH_ERROR, TIMEOUT (N3) + single-shot cleanup
    log_ok = tmp_path / "logs" / "sub" / "ok.log"
    r_ok = af.run_affected_tests(syn, ["scripts/tests/test_pass.py"], timeout=30.0, temp_parent=tmp_path, log_path=log_ok, cleanup_fn=_track_clean)
    assert r_ok == {"status": "PASS", "reason_code": "OK", "rc": 0, "timed_out": False, "selected_files": ["scripts/tests/test_pass.py"]}
    assert log_ok.is_file() and len(clean_calls) == 1 and clean_calls[0].parent == tmp_path and not clean_calls[0].exists()

    r_fail = af.run_affected_tests(syn, ["scripts/tests/test_fail.py"], timeout=30.0, temp_parent=tmp_path, cleanup_fn=_track_clean)
    assert r_fail["status"] == "FAIL" and r_fail["reason_code"] == "AFFECTED_TESTS_FAILED" and r_fail["rc"] == 1 and r_fail["timed_out"] is False
    assert len(clean_calls) == 2

    r_launch = af.run_affected_tests(syn, ["scripts/tests/test_pass.py"], py_exe="nonexistent_py_exe_td191_xyz", temp_parent=tmp_path, cleanup_fn=_track_clean)
    assert r_launch["status"] == "FAIL" and r_launch["reason_code"] == "AFFECTED_TESTS_LAUNCH_ERROR" and r_launch["rc"] == 127 and r_launch["timed_out"] is False
    assert len(clean_calls) == 3

    r_to = af.run_affected_tests(syn, ["scripts/tests/test_sleep.py"], timeout=0.6, temp_parent=tmp_path, cleanup_fn=_track_clean)
    assert r_to["status"] == "FAIL" and r_to["reason_code"] == "AFFECTED_TESTS_TIMEOUT" and r_to["rc"] == 124 and r_to["timed_out"] is True
    assert len(clean_calls) == 4 and not clean_calls[-1].exists()

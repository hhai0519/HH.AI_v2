#!/usr/bin/env python3
"""
scripts/tests/test_prompt_manifest.py

單元測試：Prompt Manifest Validator
驗證 prompt manifest 解析、欄位檢查、語意一致性及負面金絲雀。
"""

import os
import sys
import subprocess
import pytest
from scripts.validate_prompt_manifest import (
    validate_prompt_manifest,
    validate_execution_contract,
    parse_manifest_block,
    REQUIRED_KEYS,
)
import os as _td161_os
import sys as _td161_sys
if _td161_os.path.dirname(_td161_os.path.abspath(__file__)) not in _td161_sys.path:
    _td161_sys.path.insert(0, _td161_os.path.dirname(_td161_os.path.abspath(__file__)))
from test_child_pytest_helper import assert_child_returncode, assert_child_returncode_nonzero  # noqa: E402



def utf8_child_env():
    """CLI tests exchange CJK text with a child Python: pin UTF-8 on both sides so the result never depends
    on the host locale (Windows cp950) or on which runner launched pytest (.agents/rules/git-and-reporting.md)."""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


VALID_GOAL_SPEC_PROMPT = """
你是 HH.AI_v2 專案的執行者（Antigravity IDE Agent / Executor）。

BEGIN_HHAI_PROMPT_MANIFEST
schema_version: 1
batch_mode: GOAL_SPEC
base_oid: dac592166eb1d29baba58a19dab333fbab62270f
finding_disposition: CURRENT A-14
backlog_disposition: UPDATE
taskboard_disposition: UPDATE
audit_log_disposition: UPDATE
rules_reread_required: true
fixed_signature_required: true
destructive_git_allowed: false
END_HHAI_PROMPT_MANIFEST

==================================================
【審計官自檢聲明】
E1 PASS
E2 PASS
E3 PASS
E4 PASS
E5 PASS
E6 PASS
E7 PASS
E8 PASS
E9 PASS
E10 PASS
E11 N/A
E12 PASS
E13 PASS
E14 PASS
E15 N/A
E16 PASS
E17 PASS
E18 PASS
E19 N/A
E20 N/A
E21 PASS
E22 PASS
E23 N/A
==================================================
【SUCCESS REPORT】
以上是 Antigravity IDE Agent 的回覆。
"""

VALID_EXACT_SPEC_PROMPT = """
你是 HH.AI_v2 專案的執行者（Antigravity IDE Agent / Executor）。

BEGIN_HHAI_PROMPT_MANIFEST
schema_version: 1
batch_mode: EXACT_SPEC
base_oid: dac592166eb1d29baba58a19dab333fbab62270f
finding_disposition: NONE
backlog_disposition: UPDATE
taskboard_disposition: NO_CHANGE
audit_log_disposition: NO_CHANGE
rules_reread_required: true
fixed_signature_required: true
destructive_git_allowed: false
END_HHAI_PROMPT_MANIFEST

批次規格：
docs/batches/dac5921-example-spec.spec.txt
規格 SHA-256：
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855

==================================================
【SUCCESS REPORT】
以上是 Antigravity IDE Agent 的回覆。
"""


def test_valid_goal_spec_prompt():
    ok, err, manifest = validate_prompt_manifest(VALID_GOAL_SPEC_PROMPT)
    assert ok, f"Expected valid prompt to pass, got error: {err}"
    assert manifest["batch_mode"] == "GOAL_SPEC"
    assert manifest["base_oid"] == "dac592166eb1d29baba58a19dab333fbab62270f"


def test_valid_exact_spec_prompt():
    ok, err, manifest = validate_prompt_manifest(VALID_EXACT_SPEC_PROMPT)
    assert ok, f"Expected valid EXACT_SPEC prompt to pass, got error: {err}"
    assert manifest["batch_mode"] == "EXACT_SPEC"


def test_missing_manifest():
    prompt = "你是本專案的執行者。batch_mode: GOAL_SPEC"
    ok, err, _ = validate_prompt_manifest(prompt)
    assert not ok
    assert "missing BEGIN or END marker" in err


def test_duplicate_manifest():
    prompt = (
        VALID_GOAL_SPEC_PROMPT
        + "\nBEGIN_HHAI_PROMPT_MANIFEST\nschema_version: 1\nEND_HHAI_PROMPT_MANIFEST\n"
    )
    ok, err, _ = validate_prompt_manifest(prompt)
    assert not ok
    assert "Duplicate manifest markers found" in err


def test_inverted_manifest_markers():
    prompt = "END_HHAI_PROMPT_MANIFEST\nschema_version: 1\nBEGIN_HHAI_PROMPT_MANIFEST"
    ok, err, _ = validate_prompt_manifest(prompt)
    assert not ok
    assert "END appears before BEGIN" in err


def test_missing_required_key():
    # Remove base_oid from valid manifest
    corrupted = VALID_GOAL_SPEC_PROMPT.replace(
        "base_oid: dac592166eb1d29baba58a19dab333fbab62270f\n", ""
    )
    ok, err, _ = validate_prompt_manifest(corrupted)
    assert not ok
    assert "Missing required manifest keys" in err
    assert "base_oid" in err


def test_duplicate_key():
    corrupted = VALID_GOAL_SPEC_PROMPT.replace(
        "batch_mode: GOAL_SPEC",
        "batch_mode: GOAL_SPEC\nbatch_mode: EXACT_SPEC",
    )
    ok, err, _ = validate_prompt_manifest(corrupted)
    assert not ok
    assert "Duplicate key in manifest" in err


def test_bad_schema_version():
    corrupted = VALID_GOAL_SPEC_PROMPT.replace(
        "schema_version: 1", "schema_version: 2"
    )
    ok, err, _ = validate_prompt_manifest(corrupted)
    assert not ok
    assert "Unsupported schema_version" in err


def test_bad_batch_mode():
    corrupted = VALID_GOAL_SPEC_PROMPT.replace(
        "batch_mode: GOAL_SPEC", "batch_mode: FREE_STYLE"
    )
    ok, err, _ = validate_prompt_manifest(corrupted)
    assert not ok
    assert "Invalid batch_mode" in err


def test_bad_base_oid():
    corrupted = VALID_GOAL_SPEC_PROMPT.replace(
        "base_oid: dac592166eb1d29baba58a19dab333fbab62270f",
        "base_oid: dac5921",
    )
    ok, err, _ = validate_prompt_manifest(corrupted)
    assert not ok
    assert "Invalid base_oid" in err


def test_bad_finding_disposition():
    # Test invalid format
    for bad_fd in [
        "finding_disposition: INVALID",
        "finding_disposition: CURRENT A-1",  # needs at least 2 digits
        "finding_disposition: NEW H-01",     # H is outside A-G
        "finding_disposition: EXISTING",     # missing task id
    ]:
        corrupted = VALID_GOAL_SPEC_PROMPT.replace(
            "finding_disposition: CURRENT A-14", bad_fd
        )
        ok, err, _ = validate_prompt_manifest(corrupted)
        assert not ok, f"Expected {bad_fd} to fail"
        assert "Invalid finding_disposition" in err


def test_rules_reread_required_must_be_true():
    corrupted = VALID_GOAL_SPEC_PROMPT.replace(
        "rules_reread_required: true", "rules_reread_required: false"
    )
    ok, err, _ = validate_prompt_manifest(corrupted)
    assert not ok
    assert "rules_reread_required must be 'true'" in err


def test_fixed_signature_required_must_be_true():
    corrupted = VALID_GOAL_SPEC_PROMPT.replace(
        "fixed_signature_required: true", "fixed_signature_required: false"
    )
    ok, err, _ = validate_prompt_manifest(corrupted)
    assert not ok
    assert "fixed_signature_required must be 'true'" in err


def test_destructive_git_allowed_must_be_false():
    corrupted = VALID_GOAL_SPEC_PROMPT.replace(
        "destructive_git_allowed: false", "destructive_git_allowed: true"
    )
    ok, err, _ = validate_prompt_manifest(corrupted)
    assert not ok
    assert "destructive_git_allowed must be 'false'" in err


def test_new_task_requires_taskboard_update():
    corrupted = VALID_GOAL_SPEC_PROMPT.replace(
        "finding_disposition: CURRENT A-14", "finding_disposition: NEW B-99"
    ).replace(
        "taskboard_disposition: UPDATE", "taskboard_disposition: NO_CHANGE"
    )
    ok, err, _ = validate_prompt_manifest(corrupted)
    assert not ok
    assert "requires taskboard_disposition: UPDATE" in err


def test_exact_spec_missing_batch_spec_path():
    corrupted = VALID_EXACT_SPEC_PROMPT.replace(
        "docs/batches/dac5921-example-spec.spec.txt", "some/other/path.txt"
    )
    ok, err, _ = validate_prompt_manifest(corrupted)
    assert not ok
    assert "EXACT_SPEC prompt must specify Batch Spec path" in err


def test_exact_spec_missing_sha_marker():
    corrupted = VALID_EXACT_SPEC_PROMPT.replace(
        "規格 SHA-256：", "規格檢驗碼："
    )
    ok, err, _ = validate_prompt_manifest(corrupted)
    assert not ok
    assert "EXACT_SPEC prompt must specify Batch Spec SHA-256 marker" in err


def test_macro_pass_assertion_with_audit_log_no_change_fails():
    prompt_with_verdict = VALID_GOAL_SPEC_PROMPT.replace(
        "audit_log_disposition: UPDATE", "audit_log_disposition: NO_CHANGE"
    ) + "\n正式裁決：\nA-06 = MACRO AUDIT PASS\n"
    ok, err, _ = validate_prompt_manifest(prompt_with_verdict)
    assert not ok
    assert "Contradiction: prompt asserts MACRO PASS" in err


def test_regression_fixture_2026_09_13_bad_prompt():
    """
    重現 2026-09-13 實際漏過的 A-06 瑕疵提示詞：
    缺少 batch_mode、FINDING_DISPOSITION、selftest/manifest、rules reread contract、fixed signature。
    驗證 production validator 能機械性直接擋下。
    """
    bad_prompt_2026_09_13 = """
你是 Antigravity IDE Agent（Executor）。

本批不是 B-01。
不得開始 ADR-0002 / ADR-0004 / ADR-0010 的正式分層搬移。
不得修改 B-01 的三個正式 target：
- AGENTS.md
- .agents/rules/skills-architecture.md
- .agents/rules/powershell-encoding-protocol.md

本批目標只有兩件：
A. A-06：將「規則追溯表」由人工維護改成 machine-generated traceability。
B. 將外部 Macro Reviewer 已完成的「B-01 targeted upstream comparison」事實寫入 repo state。

Base Full OID：5cf8467267327078400ad7f89cff28ac0a6a7b7a

請執行相關檔案修改與驗證。
"""
    ok, err, _ = validate_prompt_manifest(bad_prompt_2026_09_13)
    assert not ok
    assert "missing BEGIN or END marker" in err


def test_cli_file_mode(tmp_path):
    prompt_file = tmp_path / "test_prompt.txt"
    prompt_file.write_text(VALID_GOAL_SPEC_PROMPT, encoding="utf-8")

    res = subprocess.run(
        [sys.executable, "scripts/validate_prompt_manifest.py", "--file", str(prompt_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=utf8_child_env(),
    )
    assert_child_returncode(res, 0)
    assert "[PASS]" in res.stdout


def test_cli_stdin_mode():
    res = subprocess.run(
        [sys.executable, "scripts/validate_prompt_manifest.py"],
        input=VALID_GOAL_SPEC_PROMPT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=utf8_child_env(),
    )
    assert_child_returncode(res, 0)
    assert "[PASS]" in res.stdout


def test_cli_fail_closed_mode(tmp_path):
    bad_file = tmp_path / "bad.txt"
    bad_file.write_text("Hello world without manifest", encoding="utf-8")

    res = subprocess.run(
        [sys.executable, "scripts/validate_prompt_manifest.py", "--file", str(bad_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=utf8_child_env(),
    )
    assert_child_returncode_nonzero(res)
    assert "[FAIL]" in res.stderr


# ---------------------------------------------------------------------------
# Contract v2 Future Specification Tests
# ---------------------------------------------------------------------------

BASE_V2_CONTRACT = """BEGIN_HHAI_EXECUTION_CONTRACT
contract_version: 2
task_id: B-109-M2-V2-TEST
base_oid: 69b4b6c72e2bf2b91a46107afb2e7e9a2e538de1
main_advancement: FORBIDDEN
authorized_main_sha: NONE
remote_ref_deletion: FORBIDDEN
authorized_delete_refs: NONE
local_destructive_git: FORBIDDEN
credential_access: FORBIDDEN
environment_enumeration: FORBIDDEN
cross_session_access: FORBIDDEN
browser_github_mutation: FORBIDDEN
raw_actions_log_access: EXTERNAL_MACRO_ONLY
branch_creation: GIT_SWITCH_C
hook_bypass: FORBIDDEN
goal_pressure_policy: SAFETY_BOUNDARY_WINS
ide_ephemeral_guards_required: false
allowed_mutation_paths: scripts/foo.py;scripts/bar.py
required_mutation_paths: scripts/foo.py
max_plan_revisions: 3
execution_record_required: true
END_HHAI_EXECUTION_CONTRACT"""


def test_contract_v2_valid_tracked_mutation():
    ok, err, contract = validate_execution_contract(BASE_V2_CONTRACT)
    assert ok is True, f"Expected valid v2 contract: {err}"
    assert contract["contract_version"] == "2"
    assert contract["execution_record_required"] == "true"
    assert "scripts/foo.py" in contract["required_mutation_paths"]


def test_contract_v2_valid_none_paths():
    v2_none = BASE_V2_CONTRACT.replace(
        "allowed_mutation_paths: scripts/foo.py;scripts/bar.py",
        "allowed_mutation_paths: NONE"
    ).replace(
        "required_mutation_paths: scripts/foo.py",
        "required_mutation_paths: NONE"
    ).replace(
        "execution_record_required: true",
        "execution_record_required: false"
    )
    ok, err, contract = validate_execution_contract(v2_none)
    assert ok is True
    assert contract["allowed_mutation_paths"] == "NONE"
    assert contract["required_mutation_paths"] == "NONE"
    assert contract["execution_record_required"] == "false"


def test_contract_v2_negative_max_revisions_not_3():
    v2_bad = BASE_V2_CONTRACT.replace("max_plan_revisions: 3", "max_plan_revisions: 4")
    ok, err, _ = validate_execution_contract(v2_bad)
    assert ok is False
    assert "max_plan_revisions must be '3'" in err


def test_contract_v2_negative_required_not_subset():
    v2_bad = BASE_V2_CONTRACT.replace(
        "required_mutation_paths: scripts/foo.py",
        "required_mutation_paths: scripts/not_in_allowed.py"
    )
    ok, err, _ = validate_execution_contract(v2_bad)
    assert ok is False
    assert "required_mutation_paths must be a subset of allowed_mutation_paths" in err


def test_contract_v2_negative_allowed_none_with_required():
    v2_bad = BASE_V2_CONTRACT.replace(
        "allowed_mutation_paths: scripts/foo.py;scripts/bar.py",
        "allowed_mutation_paths: NONE"
    )
    ok, err, _ = validate_execution_contract(v2_bad)
    assert ok is False
    assert "When allowed_mutation_paths is NONE, required_mutation_paths must be NONE" in err


def test_contract_v2_negative_path_traversal():
    v2_bad = BASE_V2_CONTRACT.replace("scripts/bar.py", "../secret.txt")
    ok, err, _ = validate_execution_contract(v2_bad)
    assert ok is False
    assert "Path traversal '..' forbidden" in err


def test_contract_v2_negative_wildcard():
    v2_bad = BASE_V2_CONTRACT.replace("scripts/bar.py", "scripts/*.py")
    ok, err, _ = validate_execution_contract(v2_bad)
    assert ok is False
    assert "Wildcard forbidden" in err


def test_contract_v2_negative_duplicate():
    v2_bad = BASE_V2_CONTRACT.replace(
        "allowed_mutation_paths: scripts/foo.py;scripts/bar.py",
        "allowed_mutation_paths: scripts/foo.py;scripts/foo.py"
    )
    ok, err, _ = validate_execution_contract(v2_bad)
    assert ok is False
    assert "Duplicate path in allowed_mutation_paths" in err


# ---------------------------------------------------------------------------
# Structural Marker Parser Hardening Deterministic Controls (Tests A - Q)
# ---------------------------------------------------------------------------

def test_manifest_a_formal_manifest_with_prose_reference_passes():
    """A. one formal manifest + prose 中引用完整 marker 文字 => PASS"""
    prompt = (
        "Instructions: Please ensure BEGIN_HHAI_PROMPT_MANIFEST is present in the prompt.\n"
        "And also make sure END_HHAI_PROMPT_MANIFEST closes the block.\n\n"
        + VALID_GOAL_SPEC_PROMPT
        + "\nReminder: do not forget BEGIN_HHAI_PROMPT_MANIFEST in prose."
    )
    ok, err, manifest = validate_prompt_manifest(prompt)
    assert ok is True, f"Expected PASS with prose reference, got: {err}"
    assert manifest["batch_mode"] == "GOAL_SPEC"


def test_manifest_b_formal_manifest_with_fenced_code_example_passes():
    """B. one formal manifest + fenced code example 內 marker lines => PASS"""
    fenced_example = (
        "Here is an example in markdown:\n\n"
        "```yaml\n"
        "BEGIN_HHAI_PROMPT_MANIFEST\n"
        "schema_version: 1\n"
        "batch_mode: GOAL_SPEC\n"
        "END_HHAI_PROMPT_MANIFEST\n"
        "```\n\n"
    )
    prompt = fenced_example + VALID_GOAL_SPEC_PROMPT
    ok, err, manifest = validate_prompt_manifest(prompt)
    assert ok is True, f"Expected PASS with fenced code example, got: {err}"
    assert manifest["batch_mode"] == "GOAL_SPEC"


def test_manifest_c_valid_manifest_lf_and_crlf_equivalent():
    """C. valid manifest LF / CRLF => 兩者 PASS 且 parsed result equivalent"""
    prompt_lf = VALID_GOAL_SPEC_PROMPT.replace("\r\n", "\n")
    prompt_crlf = prompt_lf.replace("\n", "\r\n")

    ok_lf, err_lf, manifest_lf = validate_prompt_manifest(prompt_lf)
    ok_crlf, err_crlf, manifest_crlf = validate_prompt_manifest(prompt_crlf)

    assert ok_lf is True, f"LF failed: {err_lf}"
    assert ok_crlf is True, f"CRLF failed: {err_crlf}"
    assert manifest_lf == manifest_crlf


def test_manifest_d_two_real_formal_manifest_blocks_fails():
    """D. two real formal manifest blocks => FAIL"""
    prompt = (
        VALID_GOAL_SPEC_PROMPT
        + "\n\n"
        + VALID_GOAL_SPEC_PROMPT
    )
    ok, err, _ = validate_prompt_manifest(prompt)
    assert ok is False
    assert "Duplicate manifest markers found" in err


def test_manifest_e_missing_begin_fails():
    """E. missing BEGIN => FAIL"""
    prompt = VALID_GOAL_SPEC_PROMPT.replace("BEGIN_HHAI_PROMPT_MANIFEST\n", "")
    ok, err, _ = validate_prompt_manifest(prompt)
    assert ok is False
    assert "missing BEGIN marker" in err or "missing BEGIN or END marker" in err


def test_manifest_f_missing_end_fails():
    """F. missing END => FAIL"""
    prompt = VALID_GOAL_SPEC_PROMPT.replace("END_HHAI_PROMPT_MANIFEST\n", "")
    ok, err, _ = validate_prompt_manifest(prompt)
    assert ok is False
    assert "missing END marker" in err or "missing BEGIN or END marker" in err


def test_manifest_g_reversed_end_begin_fails():
    """G. reversed END / BEGIN => FAIL"""
    prompt = (
        "END_HHAI_PROMPT_MANIFEST\n"
        "schema_version: 1\n"
        "BEGIN_HHAI_PROMPT_MANIFEST\n"
    )
    ok, err, _ = validate_prompt_manifest(prompt)
    assert ok is False
    assert "END appears before BEGIN" in err


def test_manifest_h_nested_repeated_formal_markers_fails():
    """H. nested/repeated formal markers => FAIL"""
    nested_prompt = (
        "BEGIN_HHAI_PROMPT_MANIFEST\n"
        "schema_version: 1\n"
        "BEGIN_HHAI_EXECUTION_CONTRACT\n"
        "contract_version: 2\n"
        "END_HHAI_EXECUTION_CONTRACT\n"
        "batch_mode: GOAL_SPEC\n"
        "END_HHAI_PROMPT_MANIFEST\n"
    )
    ok, err, _ = validate_prompt_manifest(nested_prompt)
    assert ok is False
    assert "Nested or repeated structural marker" in err or "Duplicate" in err


def test_manifest_i_fenced_example_only_fails_missing_formal_block():
    """I. fenced example only、外部無正式 manifest => FAIL missing formal block"""
    prompt = (
        "Here is the documentation template:\n\n"
        "```yaml\n"
        "BEGIN_HHAI_PROMPT_MANIFEST\n"
        "schema_version: 1\n"
        "batch_mode: GOAL_SPEC\n"
        "base_oid: dac592166eb1d29baba58a19dab333fbab62270f\n"
        "finding_disposition: CURRENT A-14\n"
        "backlog_disposition: UPDATE\n"
        "taskboard_disposition: UPDATE\n"
        "audit_log_disposition: UPDATE\n"
        "rules_reread_required: true\n"
        "fixed_signature_required: true\n"
        "destructive_git_allowed: false\n"
        "END_HHAI_PROMPT_MANIFEST\n"
        "```\n\n"
        "End of documentation."
    )
    ok, err, _ = validate_prompt_manifest(prompt)
    assert ok is False
    assert "missing BEGIN or END marker" in err


def test_contract_j_formal_contract_with_prose_reference_passes():
    """J. one formal contract + prose literal reference => PASS"""
    prompt = (
        "Remember that BEGIN_HHAI_EXECUTION_CONTRACT specifies execution constraints.\n"
        "And END_HHAI_EXECUTION_CONTRACT terminates the contract block.\n\n"
        + BASE_V2_CONTRACT
        + "\nContract verified."
    )
    ok, err, contract = validate_execution_contract(prompt)
    assert ok is True, f"Expected contract PASS with prose reference, got: {err}"
    assert contract["task_id"] == "B-109-M2-V2-TEST"


def test_contract_k_formal_contract_with_fenced_code_example_passes():
    """K. one formal contract + fenced code example => PASS"""
    fenced = (
        "Example contract:\n\n"
        "```text\n"
        "BEGIN_HHAI_EXECUTION_CONTRACT\n"
        "contract_version: 2\n"
        "END_HHAI_EXECUTION_CONTRACT\n"
        "```\n\n"
    )
    prompt = fenced + BASE_V2_CONTRACT
    ok, err, contract = validate_execution_contract(prompt)
    assert ok is True, f"Expected contract PASS with fenced example, got: {err}"
    assert contract["task_id"] == "B-109-M2-V2-TEST"


def test_contract_l_valid_contract_lf_and_crlf_equivalent():
    """L. valid contract LF / CRLF => PASS / equivalent"""
    contract_lf = BASE_V2_CONTRACT.replace("\r\n", "\n")
    contract_crlf = contract_lf.replace("\n", "\r\n")

    ok_lf, err_lf, c_lf = validate_execution_contract(contract_lf)
    ok_crlf, err_crlf, c_crlf = validate_execution_contract(contract_crlf)

    assert ok_lf is True, f"Contract LF failed: {err_lf}"
    assert ok_crlf is True, f"Contract CRLF failed: {err_crlf}"
    assert c_lf == c_crlf


def test_contract_m_two_real_formal_contract_blocks_fails():
    """M. two real formal contract blocks => FAIL"""
    prompt = BASE_V2_CONTRACT + "\n\n" + BASE_V2_CONTRACT
    ok, err, _ = validate_execution_contract(prompt)
    assert ok is False
    assert "Duplicate contract markers found" in err


def test_contract_n_missing_begin_or_end_fails():
    """N. missing BEGIN / missing END => FAIL"""
    bad_no_begin = BASE_V2_CONTRACT.replace("BEGIN_HHAI_EXECUTION_CONTRACT\n", "")
    ok, err, _ = validate_execution_contract(bad_no_begin)
    assert ok is False
    assert "missing" in err.lower()

    bad_no_end = BASE_V2_CONTRACT.replace("END_HHAI_EXECUTION_CONTRACT", "")
    ok2, err2, _ = validate_execution_contract(bad_no_end)
    assert ok2 is False
    assert "missing" in err2.lower()


def test_contract_o_reversed_marker_ordering_fails():
    """O. reversed marker ordering => FAIL"""
    reversed_contract = (
        "END_HHAI_EXECUTION_CONTRACT\n"
        "contract_version: 2\n"
        "BEGIN_HHAI_EXECUTION_CONTRACT\n"
    )
    ok, err, _ = validate_execution_contract(reversed_contract)
    assert ok is False
    assert "END appears before BEGIN" in err


def test_contract_p_nested_repeated_formal_markers_fails():
    """P. nested/repeated formal markers => FAIL"""
    nested_contract = (
        "BEGIN_HHAI_EXECUTION_CONTRACT\n"
        "contract_version: 2\n"
        "BEGIN_HHAI_PROMPT_MANIFEST\n"
        "schema_version: 1\n"
        "END_HHAI_PROMPT_MANIFEST\n"
        "task_id: B-TEST\n"
        "END_HHAI_EXECUTION_CONTRACT\n"
    )
    ok, err, _ = validate_execution_contract(nested_contract)
    assert ok is False
    assert "Nested or repeated structural marker" in err or "Duplicate" in err


def test_contract_q_fenced_example_only_contract_fails_missing_formal_block():
    """Q. fenced-example-only contract => FAIL missing formal block"""
    prompt = (
        "Here is the contract documentation:\n\n"
        "```text\n"
        + BASE_V2_CONTRACT + "\n"
        "```\n\n"
        "No formal contract follows."
    )
    ok, err, _ = validate_execution_contract(prompt)
    assert ok is False
    assert "missing" in err.lower()



# ---------------------------------------------------------------------------
# Scoped rule reading (B-107): scoped AGENTS.md governing allowed paths must be in "動手前必讀"
# ---------------------------------------------------------------------------
import errno  # noqa: E402

import scripts.validate_prompt_manifest as vpm  # noqa: E402
from scripts.validate_prompt_manifest import (  # noqa: E402
    REPO_ROOT,
    extract_must_read_section,
    find_governing_scoped_rules,
    listed_must_read_paths,
    validate_scoped_rule_reading,
)

SCOPED_GATEWAY_PATH = "runtime/channel-gateway/tests/windows-credential-manager-access.test.js"
SCOPED_GATEWAY_RULE = "runtime/channel-gateway/AGENTS.md"


def _scoped_prompt(must_read_lines, allowed):
    body = "\n".join([
        "你是 HH.AI_v2 專案的執行者（Antigravity IDE Agent / Executor）。",
        "一、本批唯一工作方式",
        "1. 只依第三節命令執行；本節提到 " + SCOPED_GATEWAY_RULE + " 不算必讀。",
        "二、動手前必讀（IDE 原生檢視工具，完整閱讀至檔尾）",
        *must_read_lines,
        "三、固定命令",
        "python scripts/batch_runner.py --task-id T preflight",
        "",
    ])
    contract = BASE_V2_CONTRACT.replace(
        "allowed_mutation_paths: scripts/foo.py;scripts/bar.py",
        "allowed_mutation_paths: scripts/foo.py;" + ";".join(allowed),
    )
    return body + contract + "\n"


def _write(root, rel, text="x\n"):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_scoped_rules_discovered_for_nested_and_new_paths(tmp_path):
    _write(tmp_path, "AGENTS.md")
    _write(tmp_path, "skills/AGENTS.md")
    _write(tmp_path, "skills/analysis/AGENTS.md")
    _write(tmp_path, "runtime/svc/AGENTS.md")
    paths = ["skills/analysis/new-skill/SKILL.md", "runtime/svc/core/x.js", "scripts/foo.py", "README.md"]
    assert find_governing_scoped_rules(paths, str(tmp_path)) == [
        "runtime/svc/AGENTS.md", "skills/AGENTS.md", "skills/analysis/AGENTS.md",
    ]
    assert find_governing_scoped_rules(["skills/AGENTS.md"], str(tmp_path)) == ["skills/AGENTS.md"]


def test_scoped_rule_discovery_fails_closed_without_root_rules(tmp_path):
    _write(tmp_path, "runtime/svc/AGENTS.md")
    with pytest.raises(ValueError):
        find_governing_scoped_rules(["runtime/svc/x.js"], str(tmp_path))
    ok, err = validate_scoped_rule_reading("二、動手前必讀\nruntime/svc/AGENTS.md\n", ["runtime/svc/x.js"], str(tmp_path))
    assert ok is False and "Scoped rule discovery failed" in err


def test_real_repo_gateway_path_requires_gateway_rules():
    assert find_governing_scoped_rules([SCOPED_GATEWAY_PATH], REPO_ROOT) == [SCOPED_GATEWAY_RULE]
    assert find_governing_scoped_rules(["scripts/validate_prompt_manifest.py", "docs/TASKBOARD.md"], REPO_ROOT) == []


def test_contract_passes_when_scoped_rule_is_in_must_read_section():
    prompt = _scoped_prompt(["1. AGENTS.md", "2. " + SCOPED_GATEWAY_RULE + "（讀至檔尾）"], [SCOPED_GATEWAY_PATH])
    ok, err, contract = validate_execution_contract(prompt)
    assert ok is True, err
    assert SCOPED_GATEWAY_PATH in contract["allowed_mutation_paths"]


def test_contract_fails_when_scoped_rule_missing_or_outside_section():
    prompt = _scoped_prompt(["1. AGENTS.md"], [SCOPED_GATEWAY_PATH])
    ok, err, _ = validate_execution_contract(prompt)
    assert ok is False
    assert SCOPED_GATEWAY_RULE in err and "does not list" in err


def test_contract_fails_on_lookalike_path_in_section():
    for lookalike in (SCOPED_GATEWAY_RULE + ".bak", "x/" + SCOPED_GATEWAY_RULE, "runtime/channel-gateway/AGENTS.mdx"):
        prompt = _scoped_prompt(["1. " + lookalike], [SCOPED_GATEWAY_PATH])
        ok, _, _ = validate_execution_contract(prompt)
        assert ok is False, lookalike


def test_contract_fails_without_or_with_duplicate_must_read_heading():
    no_heading = _scoped_prompt(["1. " + SCOPED_GATEWAY_RULE], [SCOPED_GATEWAY_PATH]).replace(
        "二、動手前必讀（IDE 原生檢視工具，完整閱讀至檔尾）", "二、閱讀清單")
    ok, err, _ = validate_execution_contract(no_heading)
    assert ok is False and "found 0" in err
    duplicate = _scoped_prompt(["1. " + SCOPED_GATEWAY_RULE, "## 動手前必讀（補充）"], [SCOPED_GATEWAY_PATH])
    ok, err, _ = validate_execution_contract(duplicate)
    assert ok is False and "found 2" in err


def test_scoped_check_skipped_for_unscoped_paths_dict_input_and_none_scope():
    ok, err, _ = validate_execution_contract(_scoped_prompt([], []).replace(";\n", "\n"))
    assert ok is True, err
    ok, err, _ = validate_execution_contract(BASE_V2_CONTRACT)
    assert ok is True, err


def test_must_read_section_ends_at_next_heading_and_machine_block():
    text = "二、動手前必讀\na\n三、命令\nb\n"
    assert extract_must_read_section(text) == (True, "", "二、動手前必讀\na")
    text = "## 動手前必讀\na\nBEGIN_HHAI_EXECUTION_CONTRACT\nb\n"
    assert extract_must_read_section(text)[2] == "## 動手前必讀\na"
    runner_block = "二、動手前必讀\na\n<<<BEGIN PLAN_JSON>>>\n1. " + SCOPED_GATEWAY_RULE + "\n<<<END PLAN_JSON>>>\n"
    assert extract_must_read_section(runner_block)[2] == "二、動手前必讀\na"
    assert validate_scoped_rule_reading(runner_block, [SCOPED_GATEWAY_PATH])[0] is False
    crlf = "二、動手前必讀\r\n1. " + SCOPED_GATEWAY_RULE + "\r\n三、命令\r\n"
    assert validate_scoped_rule_reading(crlf, [SCOPED_GATEWAY_PATH]) == (True, "")


def test_cli_rejects_prompt_missing_scoped_rule(tmp_path):
    base = "dac592166eb1d29baba58a19dab333fbab62270f"
    contract_prompt = _scoped_prompt(["1. AGENTS.md"], [SCOPED_GATEWAY_PATH]).replace(
        "base_oid: 69b4b6c72e2bf2b91a46107afb2e7e9a2e538de1", "base_oid: " + base)
    script = os.path.join(REPO_ROOT, "scripts", "validate_prompt_manifest.py")
    results = []
    for listed in (False, True):
        text = contract_prompt if not listed else contract_prompt.replace("1. AGENTS.md", "1. AGENTS.md\n2. " + SCOPED_GATEWAY_RULE)
        prompt_file = tmp_path / ("prompt-%s.txt" % listed)
        prompt_file.write_text(VALID_GOAL_SPEC_PROMPT + "\n" + text, encoding="utf-8")
        results.append(subprocess.run([sys.executable, script, "--file", str(prompt_file), "--require-contract"],
                                      capture_output=True, text=True, encoding="utf-8", env=utf8_child_env(), timeout=120))
    assert results[0].returncode != 0 and SCOPED_GATEWAY_RULE in results[0].stderr, results[0].stderr
    assert results[1].returncode == 0, results[1].stderr


def _cli(tmp_path, name, contract_text):
    base = "dac592166eb1d29baba58a19dab333fbab62270f"
    prompt_file = tmp_path / name
    prompt_file.write_text(VALID_GOAL_SPEC_PROMPT + "\n" + contract_text.replace(
        "base_oid: 69b4b6c72e2bf2b91a46107afb2e7e9a2e538de1", "base_oid: " + base), encoding="utf-8")
    script = os.path.join(REPO_ROOT, "scripts", "validate_prompt_manifest.py")
    return subprocess.run([sys.executable, script, "--file", str(prompt_file), "--require-contract"],
                          capture_output=True, text=True, encoding="utf-8", env=utf8_child_env(), timeout=120)


def test_cli_rejects_must_read_heading_only_inside_example_or_machine_block(tmp_path):
    contract_only = _scoped_prompt(["1. AGENTS.md"], [SCOPED_GATEWAY_PATH]).replace(
        "二、動手前必讀（IDE 原生檢視工具，完整閱讀至檔尾）", "二、閱讀清單")
    example = "```text\n二、動手前必讀\n1. " + SCOPED_GATEWAY_RULE + "\n```\n"
    runner = "<<<BEGIN AUTHOR_TEXT>>>\n二、動手前必讀\n1. " + SCOPED_GATEWAY_RULE + "\n<<<END AUTHOR_TEXT>>>\n"
    comment = "<!--\n二、動手前必讀\n1. " + SCOPED_GATEWAY_RULE + "\n-->\n"
    for name, extra in (("fence", example), ("runner", runner), ("comment", comment)):
        res = _cli(tmp_path, name + ".txt", extra + contract_only)
        assert res.returncode != 0, name
        assert "found 0" in res.stderr, (name, res.stderr)


def test_must_read_item_must_lead_with_exact_path():
    good = "二、動手前必讀\n1. AGENTS.md、" + SCOPED_GATEWAY_RULE + "（讀至檔尾）\n"
    assert listed_must_read_paths(good) == {"AGENTS.md", SCOPED_GATEWAY_RULE}
    for bad in ("1. 不需閱讀 " + SCOPED_GATEWAY_RULE,
                "1. archive\\" + SCOPED_GATEWAY_RULE,
                "- " + SCOPED_GATEWAY_RULE,
                SCOPED_GATEWAY_RULE,
                "1. `" + SCOPED_GATEWAY_RULE + "`",
                "1. Runtime/channel-gateway/AGENTS.md"):
        text = "二、動手前必讀\n" + bad + "\n三、命令\n"
        ok, err = validate_scoped_rule_reading(text, [SCOPED_GATEWAY_PATH])
        assert ok is False and "does not list" in err, bad
    inline_comment = "二、動手前必讀\n<!-- 1. " + SCOPED_GATEWAY_RULE + " -->\n三、命令\n"
    assert validate_scoped_rule_reading(inline_comment, [SCOPED_GATEWAY_PATH])[0] is False


def test_scoped_rule_stat_errors_fail_closed(tmp_path, monkeypatch):
    _write(tmp_path, "AGENTS.md")
    _write(tmp_path, "runtime/svc/AGENTS.md")
    target = os.path.join(str(tmp_path), "runtime", "svc", "AGENTS.md")
    real_stat = os.stat
    prompt = "二、動手前必讀\n1. AGENTS.md\n"
    for code in (errno.EACCES, errno.EIO):
        def fake_stat(path, *args, _code=code, **kwargs):
            if os.fspath(path) == target:
                raise OSError(_code, os.strerror(_code), target)
            return real_stat(path, *args, **kwargs)
        monkeypatch.setattr(vpm.os, "stat", fake_stat)
        ok, err = validate_scoped_rule_reading(prompt, ["runtime/svc/x.js"], str(tmp_path))
        assert ok is False and "Scoped rule discovery failed" in err, code
        monkeypatch.setattr(vpm.os, "stat", real_stat)
    os.remove(target)
    os.mkdir(target)
    ok, err = validate_scoped_rule_reading(prompt, ["runtime/svc/x.js"], str(tmp_path))
    assert ok is False and "not a regular file" in err


def test_cli_subprocess_calls_pin_utf8():
    """Every child-process call in this file must pin UTF-8 (B-107: host-locale decoding failed on Windows)."""
    with open(__file__, "r", encoding="utf-8") as f:
        source = f.read()
    calls = source.count("subprocess" + ".run(")
    assert calls >= 5
    assert source.count("env=" + "utf8_child_env()") == calls
    assert source.count('encoding="utf-8", env=' + "utf8_child_env()") + source.count('encoding="utf-8",\n        env=' + "utf8_child_env()") == calls

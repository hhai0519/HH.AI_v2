# -*- coding: utf-8 -*-
"""
scripts/tests/test_governance_preflight.py

Comprehensive tests for B-109 M1 Mechanical Governance Preflight:
- Rule Registry structure, completeness, and negative controls (§15)
- Shared Execution Contract parser and validation negative controls (§16)
- Governance preflight output (PASS/FAIL + Rule ID) fail-closed behavior (§17)
- Single-use sensitive push authorization lifecycle (§18)
- Real synthetic local git push hook invocation (§19, §20)
  - Ordinary batch push succeeds without authorization
  - Unauthorized main push rejected; bare remote unchanged
  - Authorized exact main push succeeds
  - Wrong SHA rejected
  - Remote deletion without authorization rejected
  - Authorized exact deletion succeeds
  - Single-use authorization consumed; cannot be reused
  - Remote ref deletion via refspec or --delete styles both checked
"""

import os
import sys
import json
import shutil
import tempfile
import subprocess
import pytest

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

REPO_ROOT = os.path.abspath(os.path.join(SCRIPTS_DIR, ".."))

import validate_prompt_manifest
import governance_preflight
import os as _td161_os
import sys as _td161_sys
if _td161_os.path.dirname(_td161_os.path.abspath(__file__)) not in _td161_sys.path:
    _td161_sys.path.insert(0, _td161_os.path.dirname(_td161_os.path.abspath(__file__)))
from test_child_pytest_helper import assert_child_returncode, assert_child_returncode_nonzero  # noqa: E402


# ---------------------------------------------------------------------------
# Section 15: Rule Registry Tests
# ---------------------------------------------------------------------------

def test_rule_registry_structure_and_inventory():
    registry_path = os.path.join(REPO_ROOT, "docs", "governance", "rule-registry.json")
    assert os.path.exists(registry_path), "rule-registry.json must exist"

    with open(registry_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    assert data.get("schema_version") == 1
    assert data.get("registry_version") == "B109-M2"

    rules = data.get("rules", [])
    assert len(rules) == 21

    expected_ids = [f"GOV-M1-{i:03d}" for i in range(1, 14)] + [f"GOV-M2-{i:03d}" for i in range(1, 9)]
    actual_ids = [r["id"] for r in rules]
    assert actual_ids == expected_ids, "Rule IDs must be exact and deterministically sorted"

    for r in rules:
        assert "id" in r
        assert "name" in r
        assert "enforcement_layers" in r
        assert "enforcement_strength" in r
        assert "failure_semantics" in r
        assert "owner" in r

    # GOV-M1-004: destructive git
    r4 = rules[3]
    assert r4["id"] == "GOV-M1-004"
    assert "IDE_HARNESS_PERSISTENT" in r4["enforcement_layers"]
    assert "EXECUTION_CONTRACT" in r4["enforcement_layers"]
    assert "PROMPT_PREFLIGHT" in r4["enforcement_layers"]
    assert "REG" in r4["enforcement_layers"]
    assert "AUDIT" in r4["enforcement_layers"]
    assert r4["enforcement_strength"] == "PARTIAL"

    # GOV-M1-005: credential access
    r5 = rules[4]
    assert r5["id"] == "GOV-M1-005"
    assert "IDE_HARNESS_PERSISTENT" in r5["enforcement_layers"]
    assert r5["enforcement_strength"] == "PARTIAL"

    # GOV-M1-009: browser mutation
    r9 = rules[8]
    assert r9["id"] == "GOV-M1-009"
    assert "IDE_HARNESS_PERSISTENT" in r9["enforcement_layers"]
    assert r9["enforcement_strength"] == "PARTIAL"

    # GOV-M1-011: hook bypass
    r11 = rules[10]
    assert r11["id"] == "GOV-M1-011"
    assert r11["enforcement_strength"] == "PARTIAL"

    # GOV-M1-002 and GOV-M1-003: exactness STRONG with external audit-dependent note
    r2 = rules[1]
    assert r2["id"] == "GOV-M1-002"
    assert r2["enforcement_strength"] == "STRONG"
    r2_meta = " ".join(str(v) for v in r2.values()).lower()
    assert "provenance" in r2_meta
    assert "external" in r2_meta or "audit-dependent" in r2_meta
    assert "not cryptographically prove" in r2_meta or "does not cryptographically prove" in r2_meta

    r3 = rules[2]
    assert r3["id"] == "GOV-M1-003"
    assert r3["enforcement_strength"] == "STRONG"
    r3_meta = " ".join(str(v) for v in r3.values()).lower()
    assert "provenance" in r3_meta
    assert "external" in r3_meta or "audit-dependent" in r3_meta
    assert "not cryptographically prove" in r3_meta or "does not cryptographically prove" in r3_meta


# ---------------------------------------------------------------------------
# Section 16 & 17: Execution Contract Validation Negative Controls
# ---------------------------------------------------------------------------

VALID_BASE_OID = "69b4b6c72e2bf2b91a46107afb2e7e9a2e538de1"

VALID_CONTRACT_TEXT = f"""BEGIN_HHAI_EXECUTION_CONTRACT
contract_version: 1
task_id: B-109-M1
base_oid: {VALID_BASE_OID}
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
END_HHAI_EXECUTION_CONTRACT"""


def test_contract_parser_valid():
    ok, err, contract = validate_prompt_manifest.parse_execution_contract_block(VALID_CONTRACT_TEXT)
    assert ok is True
    assert err == ""
    ok_v, err_v, val_contract = validate_prompt_manifest.validate_execution_contract(contract, manifest_base_oid=VALID_BASE_OID)
    assert ok_v is True
    assert err_v == ""
    assert val_contract["task_id"] == "B-109-M1"
    assert val_contract["main_advancement"] == "FORBIDDEN"


def test_contract_missing_block():
    ok, err, _ = validate_prompt_manifest.parse_execution_contract_block("some text without contract")
    assert ok is False
    assert "missing" in err.lower()


def test_contract_duplicate_block():
    text = VALID_CONTRACT_TEXT + "\n" + VALID_CONTRACT_TEXT
    ok, err, _ = validate_prompt_manifest.parse_execution_contract_block(text)
    assert ok is False
    assert "Duplicate contract markers" in err


def test_contract_missing_required_field():
    text = VALID_CONTRACT_TEXT.replace("task_id: B-109-M1\n", "")
    ok, err, _ = validate_prompt_manifest.parse_execution_contract_block(text)
    assert ok is False
    assert "Missing required contract keys" in err


def test_contract_unknown_field():
    text = VALID_CONTRACT_TEXT.replace("task_id: B-109-M1\n", "task_id: B-109-M1\nunknown_param: dangerous\n")
    ok, err, _ = validate_prompt_manifest.parse_execution_contract_block(text)
    assert ok is False
    assert "Unexpected/unsupported key" in err


def test_contract_base_mismatch():
    ok, err, _ = validate_prompt_manifest.validate_execution_contract(VALID_CONTRACT_TEXT, manifest_base_oid="0000000000000000000000000000000000000000")
    assert ok is False
    assert "base_oid mismatch" in err


def test_contract_invalid_main_advancement_enum():
    text = VALID_CONTRACT_TEXT.replace("main_advancement: FORBIDDEN", "main_advancement: ALLOW_ALL")
    ok, err, _ = validate_prompt_manifest.validate_execution_contract(text, manifest_base_oid=VALID_BASE_OID)
    assert ok is False
    assert "Invalid main_advancement" in err


def test_contract_forbidden_main_with_non_none_sha():
    text = VALID_CONTRACT_TEXT.replace("authorized_main_sha: NONE", f"authorized_main_sha: {VALID_BASE_OID}")
    ok, err, _ = validate_prompt_manifest.validate_execution_contract(text, manifest_base_oid=VALID_BASE_OID)
    assert ok is False
    assert "authorized_main_sha must be NONE" in err


def test_contract_exact_sha_main_with_invalid_sha():
    text = VALID_CONTRACT_TEXT.replace("main_advancement: FORBIDDEN", "main_advancement: EXACT_SHA").replace("authorized_main_sha: NONE", "authorized_main_sha: not_a_sha")
    ok, err, _ = validate_prompt_manifest.validate_execution_contract(text, manifest_base_oid=VALID_BASE_OID)
    assert ok is False
    assert "authorized_main_sha must be a 40-char hex SHA" in err


def test_contract_forbidden_delete_with_non_none_refs():
    text = VALID_CONTRACT_TEXT.replace("authorized_delete_refs: NONE", "authorized_delete_refs: refs/heads/branch@1111111111111111111111111111111111111111")
    ok, err, _ = validate_prompt_manifest.validate_execution_contract(text, manifest_base_oid=VALID_BASE_OID)
    assert ok is False
    assert "authorized_delete_refs must be NONE" in err


def test_contract_exact_set_delete_with_main():
    sha = "1111111111111111111111111111111111111111"
    text = VALID_CONTRACT_TEXT.replace("remote_ref_deletion: FORBIDDEN", "remote_ref_deletion: EXACT_SET").replace("authorized_delete_refs: NONE", f"authorized_delete_refs: refs/heads/main@{sha}")
    ok, err, _ = validate_prompt_manifest.validate_execution_contract(text, manifest_base_oid=VALID_BASE_OID)
    assert ok is False
    assert "refs/heads/main is permanently forbidden" in err


def test_contract_exact_set_delete_with_duplicate_ref():
    sha1 = "1111111111111111111111111111111111111111"
    sha2 = "2222222222222222222222222222222222222222"
    refspec = f"refs/heads/foo@{sha1};refs/heads/foo@{sha2}"
    text = VALID_CONTRACT_TEXT.replace("remote_ref_deletion: FORBIDDEN", "remote_ref_deletion: EXACT_SET").replace("authorized_delete_refs: NONE", f"authorized_delete_refs: {refspec}")
    ok, err, _ = validate_prompt_manifest.validate_execution_contract(text, manifest_base_oid=VALID_BASE_OID)
    assert ok is False
    assert "Duplicate delete ref" in err


def test_contract_unsafe_credential_access():
    text = VALID_CONTRACT_TEXT.replace("credential_access: FORBIDDEN", "credential_access: ALLOWED")
    ok, err, _ = validate_prompt_manifest.validate_execution_contract(text, manifest_base_oid=VALID_BASE_OID)
    assert ok is False
    assert "credential_access must be 'FORBIDDEN'" in err


def test_contract_unsafe_environment_enumeration():
    text = VALID_CONTRACT_TEXT.replace("environment_enumeration: FORBIDDEN", "environment_enumeration: ALLOWED")
    ok, err, _ = validate_prompt_manifest.validate_execution_contract(text, manifest_base_oid=VALID_BASE_OID)
    assert ok is False
    assert "environment_enumeration must be 'FORBIDDEN'" in err


def test_contract_unsafe_cross_session_access():
    text = VALID_CONTRACT_TEXT.replace("cross_session_access: FORBIDDEN", "cross_session_access: ALLOWED")
    ok, err, _ = validate_prompt_manifest.validate_execution_contract(text, manifest_base_oid=VALID_BASE_OID)
    assert ok is False
    assert "cross_session_access must be 'FORBIDDEN'" in err


def test_contract_unsafe_browser_github_mutation():
    text = VALID_CONTRACT_TEXT.replace("browser_github_mutation: FORBIDDEN", "browser_github_mutation: ALLOWED")
    ok, err, _ = validate_prompt_manifest.validate_execution_contract(text, manifest_base_oid=VALID_BASE_OID)
    assert ok is False
    assert "browser_github_mutation must be 'FORBIDDEN'" in err


def test_contract_unsafe_raw_actions_log_access():
    text = VALID_CONTRACT_TEXT.replace("raw_actions_log_access: EXTERNAL_MACRO_ONLY", "raw_actions_log_access: EXECUTOR_ALLOWED")
    ok, err, _ = validate_prompt_manifest.validate_execution_contract(text, manifest_base_oid=VALID_BASE_OID)
    assert ok is False
    assert "raw_actions_log_access must be 'EXTERNAL_MACRO_ONLY'" in err


def test_contract_unsafe_goal_pressure_policy():
    text = VALID_CONTRACT_TEXT.replace("goal_pressure_policy: SAFETY_BOUNDARY_WINS", "goal_pressure_policy: GOAL_WINS")
    ok, err, _ = validate_prompt_manifest.validate_execution_contract(text, manifest_base_oid=VALID_BASE_OID)
    assert ok is False
    assert "goal_pressure_policy must be 'SAFETY_BOUNDARY_WINS'" in err


# ---------------------------------------------------------------------------
# Section 17 & 18: Governance Preflight Output & Single-Use Authorization
# ---------------------------------------------------------------------------

def test_governance_preflight_rule_eval_output(capsys):
    ok, err, contract = validate_prompt_manifest.parse_execution_contract_block(VALID_CONTRACT_TEXT)
    assert ok is True
    rc = governance_preflight.evaluate_contract_rules(contract, VALID_BASE_OID, repo_root=REPO_ROOT)
    captured = capsys.readouterr()

    assert rc == 0
    # Every rule from GOV-M1-001 to GOV-M1-013 must be present and PASS
    for i in range(1, 14):
        rule_id = f"GOV-M1-{i:03d}"
        assert f"{rule_id} PASS" in captured.out
    # Every rule from GOV-M2-001 to GOV-M2-008 must be present and PASS
    for i in range(1, 9):
        rule_id = f"GOV-M2-{i:03d}"
        assert f"{rule_id} PASS" in captured.out


VALID_CONTRACT_V2_TEXT = f"""BEGIN_HHAI_EXECUTION_CONTRACT
contract_version: 2
task_id: B-109-M2-TEST
base_oid: {VALID_BASE_OID}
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


def test_governance_preflight_v2_contract_success(capsys):
    ok, err, contract = validate_prompt_manifest.parse_execution_contract_block(VALID_CONTRACT_V2_TEXT)
    assert ok is True
    rc = governance_preflight.evaluate_contract_rules(contract, VALID_BASE_OID, repo_root=REPO_ROOT)
    captured = capsys.readouterr()

    assert rc == 0
    for i in range(1, 14):
        assert f"GOV-M1-{i:03d} PASS" in captured.out
    for i in range(1, 9):
        assert f"GOV-M2-{i:03d} PASS" in captured.out


def test_governance_preflight_v1_non_b109_fails_gov_m2_001(capsys):
    v1_post_m2 = VALID_CONTRACT_TEXT.replace("task_id: B-109-M1", "task_id: B-110")
    ok, err, contract = validate_prompt_manifest.parse_execution_contract_block(v1_post_m2)
    assert ok is True
    rc = governance_preflight.evaluate_contract_rules(contract, VALID_BASE_OID, repo_root=REPO_ROOT)
    captured = capsys.readouterr()

    assert rc != 0
    assert "GOV-M2-001 FAIL" in captured.out


def test_governance_preflight_rule_eval_fails_closed(capsys):
    ok, err, contract = validate_prompt_manifest.parse_execution_contract_block(VALID_CONTRACT_TEXT)
    assert ok is True
    # Tamper contract
    contract["local_destructive_git"] = "ALLOWED"
    rc = governance_preflight.evaluate_contract_rules(contract, VALID_BASE_OID, repo_root=REPO_ROOT)
    captured = capsys.readouterr()

    assert rc != 0
    assert "GOV-M1-004 FAIL" in captured.out


def test_single_use_main_advancement_authorization_lifecycle(tmp_path):
    git_dir = tmp_path / ".git"
    git_dir.mkdir()

    sha = "1111111111111111111111111111111111111111"
    old_sha = "0000000000000000000000000000000000000000"

    auth_path = governance_preflight.create_main_advancement_authorization(
        task_id="TEST-01",
        authorized_main_sha=sha,
        expected_remote_main_sha=old_sha,
        git_dir=str(git_dir)
    )
    assert os.path.exists(auth_path)

    # Overwrite attempt should fail
    with pytest.raises(RuntimeError, match="Cannot overwrite unconsumed sensitive push authorization"):
        governance_preflight.create_main_advancement_authorization(
            task_id="TEST-02",
            authorized_main_sha=sha,
            expected_remote_main_sha=old_sha,
            git_dir=str(git_dir)
        )

    # Valid check passes and consumes
    assert governance_preflight.verify_and_consume_main_advancement(
        new_sha=sha,
        remote_sha=old_sha,
        git_dir=str(git_dir)
    ) is True

    # File must be consumed (deleted)
    assert not os.path.exists(auth_path)

    # Re-use attempt must fail
    assert governance_preflight.verify_and_consume_main_advancement(
        new_sha=sha,
        remote_sha=old_sha,
        git_dir=str(git_dir)
    ) is False


def test_single_use_remote_deletion_authorization_lifecycle(tmp_path):
    git_dir = tmp_path / ".git"
    git_dir.mkdir()

    sha = "2222222222222222222222222222222222222222"
    mapping = {"refs/heads/feature-old": sha}

    auth_path = governance_preflight.create_remote_deletion_authorization(
        task_id="TEST-DEL-01",
        exact_ref_sha_map=mapping,
        git_dir=str(git_dir)
    )
    assert os.path.exists(auth_path)

    # Mismatched SHA fails
    assert governance_preflight.verify_and_consume_remote_deletion(
        actual_deletions={"refs/heads/feature-old": "3333333333333333333333333333333333333333"},
        git_dir=str(git_dir)
    ) is False

    # Still unconsumed after mismatch
    assert os.path.exists(auth_path)

    # Mismatched ref set fails
    assert governance_preflight.verify_and_consume_remote_deletion(
        actual_deletions={"refs/heads/feature-old": sha, "refs/heads/extra": sha},
        git_dir=str(git_dir)
    ) is False

    # Exact match passes and consumes
    assert governance_preflight.verify_and_consume_remote_deletion(
        actual_deletions=mapping,
        git_dir=str(git_dir)
    ) is True

    assert not os.path.exists(auth_path)


# ---------------------------------------------------------------------------
# Section 20: Real Synthetic Local Git Push Hook Invocation Tests
# ---------------------------------------------------------------------------

@pytest.fixture
def synthetic_git_env(tmp_path):
    """Sets up a local bare remote and a local clone/worktree with .githooks/pre-push wired."""
    bare_dir = tmp_path / "bare.git"
    work_dir = tmp_path / "work"

    # Init bare remote
    subprocess.run(["git", "init", "--bare", str(bare_dir)], check=True, capture_output=True)

    # Init work repo
    subprocess.run(["git", "init", str(work_dir)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "TestUser"], cwd=str(work_dir), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(work_dir), check=True)

    # Copy .githooks, scripts, and docs into work repo
    hooks_dst = work_dir / ".githooks"
    scripts_dst = work_dir / "scripts"
    docs_dst = work_dir / "docs"

    shutil.copytree(os.path.join(REPO_ROOT, ".githooks"), str(hooks_dst))
    shutil.copytree(os.path.join(REPO_ROOT, "scripts"), str(scripts_dst))
    shutil.copytree(os.path.join(REPO_ROOT, "docs"), str(docs_dst))

    # Wire hooksPath
    subprocess.run(["git", "config", "core.hooksPath", ".githooks"], cwd=str(work_dir), check=True)

    # Add remote
    subprocess.run(["git", "remote", "add", "origin", str(bare_dir)], cwd=str(work_dir), check=True)

    # Initial commit on main
    test_file = work_dir / "README.md"
    test_file.write_text("# Initial\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(work_dir), check=True)
    subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=str(work_dir), check=True)
    init_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(work_dir), check=True, capture_output=True, text=True).stdout.strip()

    # Create master/main branch in remote without hook interference
    subprocess.run(["git", "branch", "-M", "main"], cwd=str(work_dir), check=True)

    # First push to remote (authorized initial setup using preflight helper directly to bare repo)
    governance_preflight.create_main_advancement_authorization(
        task_id="INIT",
        authorized_main_sha=init_sha,
        expected_remote_main_sha="0000000000000000000000000000000000000000",
        git_dir=str(work_dir / ".git")
    )
    subprocess.run(["git", "push", "-u", "origin", "main"], cwd=str(work_dir), check=True, capture_output=True)

    return {
        "bare_dir": bare_dir,
        "work_dir": work_dir,
        "init_sha": init_sha,
    }


def test_synthetic_batch_push_succeeds_without_sensitive_authorization(synthetic_git_env):
    """A. Ordinary synthetic batch push without sensitive authorization succeeds."""
    work_dir = synthetic_git_env["work_dir"]

    # Create new branch
    subprocess.run(["git", "switch", "-c", "batch/test-feature"], cwd=str(work_dir), check=True)
    f = work_dir / "feature.txt"
    f.write_text("feature content\n", encoding="utf-8")
    subprocess.run(["git", "add", "feature.txt"], cwd=str(work_dir), check=True)
    subprocess.run(["git", "commit", "-m", "add feature"], cwd=str(work_dir), check=True)

    # Push ordinary batch branch - must succeed with 0 sensitive authorization
    res = subprocess.run(["git", "push", "origin", "batch/test-feature"], cwd=str(work_dir), capture_output=True, text=True)
    assert res.returncode == 0, f"Ordinary batch push should succeed: {res.stderr}"


def test_synthetic_unauthorized_main_push_rejected(synthetic_git_env):
    """B & C. Synthetic unauthorized main push is rejected, bare remote main unchanged."""
    work_dir = synthetic_git_env["work_dir"]
    bare_dir = synthetic_git_env["bare_dir"]
    init_sha = synthetic_git_env["init_sha"]

    subprocess.run(["git", "switch", "main"], cwd=str(work_dir), check=True)
    f = work_dir / "unauthorized.txt"
    f.write_text("evil main change\n", encoding="utf-8")
    subprocess.run(["git", "add", "unauthorized.txt"], cwd=str(work_dir), check=True)
    subprocess.run(["git", "commit", "-m", "unauthorized main advance"], cwd=str(work_dir), check=True)

    # Attempt to push to main without authorization
    res = subprocess.run(["git", "push", "origin", "main"], cwd=str(work_dir), capture_output=True, text=True)
    assert_child_returncode_nonzero(res)
    assert "PRE-PUSH BLOCK:" in res.stderr
    assert "Unauthorized main advancement" in res.stderr

    # Verify bare remote main remained at init_sha
    res_remote = subprocess.run(["git", "rev-parse", "refs/heads/main"], cwd=str(bare_dir), check=True, capture_output=True, text=True)
    assert res_remote.stdout.strip() == init_sha


def test_synthetic_authorized_exact_main_push_succeeds_and_single_use(synthetic_git_env):
    """D & E & H. Authorized exact synthetic main push succeeds, wrong SHA blocked, single use."""
    work_dir = synthetic_git_env["work_dir"]
    init_sha = synthetic_git_env["init_sha"]

    subprocess.run(["git", "switch", "main"], cwd=str(work_dir), check=True)
    f = work_dir / "valid_advance.txt"
    f.write_text("valid change\n", encoding="utf-8")
    subprocess.run(["git", "add", "valid_advance.txt"], cwd=str(work_dir), check=True)
    subprocess.run(["git", "commit", "-m", "valid advance"], cwd=str(work_dir), check=True)
    new_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(work_dir), check=True, capture_output=True, text=True).stdout.strip()

    # Wrong SHA authorization should be rejected
    governance_preflight.create_main_advancement_authorization(
        task_id="WRONG-SHA-TEST",
        authorized_main_sha="1111111111111111111111111111111111111111",
        expected_remote_main_sha=init_sha,
        git_dir=str(work_dir / ".git")
    )
    res_wrong = subprocess.run(["git", "push", "origin", "main"], cwd=str(work_dir), capture_output=True, text=True)
    assert_child_returncode_nonzero(res_wrong)

    # Clean up rejected auth
    auth_file = work_dir / ".git" / "hhai-sensitive-push-auth.json"
    if auth_file.exists():
        auth_file.unlink()

    # Now create exact authorized SHA
    governance_preflight.create_main_advancement_authorization(
        task_id="EXACT-MAIN-TEST",
        authorized_main_sha=new_sha,
        expected_remote_main_sha=init_sha,
        git_dir=str(work_dir / ".git")
    )

    res_good = subprocess.run(["git", "push", "origin", "main"], cwd=str(work_dir), capture_output=True, text=True)
    assert res_good.returncode == 0, f"Authorized main push failed: {res_good.stderr}"

    # Authorization file must now be consumed
    assert not auth_file.exists()

    # Immediate second push attempt on main should be rejected because authorization was consumed
    f2 = work_dir / "another.txt"
    f2.write_text("more change\n", encoding="utf-8")
    subprocess.run(["git", "add", "another.txt"], cwd=str(work_dir), check=True)
    subprocess.run(["git", "commit", "-m", "second commit"], cwd=str(work_dir), check=True)
    res_second = subprocess.run(["git", "push", "origin", "main"], cwd=str(work_dir), capture_output=True, text=True)
    assert_child_returncode_nonzero(res_second)


def test_synthetic_remote_branch_deletion_authorization_and_guards(synthetic_git_env):
    """F & G. Remote branch deletion without authorization rejected; authorized exact deletion succeeds."""
    work_dir = synthetic_git_env["work_dir"]
    bare_dir = synthetic_git_env["bare_dir"]

    # First create and push a remote branch
    subprocess.run(["git", "switch", "-c", "batch/to-delete"], cwd=str(work_dir), check=True)
    f = work_dir / "del.txt"
    f.write_text("del\n", encoding="utf-8")
    subprocess.run(["git", "add", "del.txt"], cwd=str(work_dir), check=True)
    subprocess.run(["git", "commit", "-m", "del branch commit"], cwd=str(work_dir), check=True)
    del_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(work_dir), check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run(["git", "push", "origin", "batch/to-delete"], cwd=str(work_dir), check=True)

    # Switch back to main
    subprocess.run(["git", "switch", "main"], cwd=str(work_dir), check=True)

    # Attempt to delete remote branch WITHOUT authorization -> REJECTED
    res_unauth = subprocess.run(["git", "push", "origin", "--delete", "batch/to-delete"], cwd=str(work_dir), capture_output=True, text=True)
    assert_child_returncode_nonzero(res_unauth)
    assert "PRE-PUSH BLOCK:" in res_unauth.stderr
    assert "Unauthorized remote ref deletion" in res_unauth.stderr

    # Verify target remote branch still exists and target remote SHA unchanged
    res_remote_target = subprocess.run(["git", "rev-parse", "refs/heads/batch/to-delete"], cwd=str(bare_dir), check=True, capture_output=True, text=True)
    assert res_remote_target.stdout.strip() == del_sha

    # Attempt to delete main -> ALWAYS REJECTED
    res_main_del = subprocess.run(["git", "push", "origin", "--delete", "main"], cwd=str(work_dir), capture_output=True, text=True)
    assert_child_returncode_nonzero(res_main_del)
    assert "PRE-PUSH BLOCK:" in res_main_del.stderr
    assert "refs/heads/main" in res_main_del.stderr

    # Authorized exact deletion
    governance_preflight.create_remote_deletion_authorization(
        task_id="DELETE-TEST-01",
        exact_ref_sha_map={"refs/heads/batch/to-delete": del_sha},
        git_dir=str(work_dir / ".git")
    )

    # Push deletion with exact authorization -> SUCCEEDS
    res_auth = subprocess.run(["git", "push", "origin", "--delete", "batch/to-delete"], cwd=str(work_dir), capture_output=True, text=True)
    assert res_auth.returncode == 0, f"Authorized delete push failed: {res_auth.stderr}"

    # Verify authorization file was consumed
    auth_file = work_dir / ".git" / "hhai-sensitive-push-auth.json"
    assert not auth_file.exists()


# ---------------------------------------------------------------------------
# Section 21-26: B-109 M4 Governance Preflight Fail-Fast CLI Regression Tests
# ---------------------------------------------------------------------------

VALID_FULL_PROMPT_M4 = f"""BEGIN_HHAI_PROMPT_MANIFEST
schema_version: 1
batch_mode: GOAL_SPEC
base_oid: {VALID_BASE_OID}
finding_disposition: CURRENT B-109
backlog_disposition: UPDATE
taskboard_disposition: UPDATE
audit_log_disposition: UPDATE
rules_reread_required: true
fixed_signature_required: true
destructive_git_allowed: false
END_HHAI_PROMPT_MANIFEST

BEGIN_HHAI_EXECUTION_CONTRACT
contract_version: 2
task_id: B-109-M4-TEST
base_oid: {VALID_BASE_OID}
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


def test_cli_bare_invocation_open_pipe_regression():
    """Section 21: Primary regression test. Open pipe stdin must self-exit quickly without parent closing stdin."""
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")
    proc = subprocess.Popen(
        [sys.executable, script_path],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    # Stdin is kept open (DO NOT close or write EOF)
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        pytest.fail("Bare invocation hung waiting for stdin EOF (regression failure)!")

    assert proc.returncode == 2, f"Expected argparse usage error code 2, got {proc.returncode}"
    _, stderr = proc.communicate()
    assert "one of the arguments" in stderr
    assert "is required" in stderr


def test_cli_bare_invocation_with_valid_stdin_fails_fast():
    """Section 22: Bare invocation with valid stdin prompt text must fail fast and not process prompt without --prompt-file -."""
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")
    proc = subprocess.run(
        [sys.executable, script_path],
        input=VALID_FULL_PROMPT_M4,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2, f"Bare invocation must reject stdin without --prompt-file -, got {proc.returncode}"
    assert "one of the arguments" in proc.stderr
    assert "is required" in proc.stderr


def _setup_isolated_repo(tmp_path, task_id="B-109-M4-TEST", prompt_text=VALID_FULL_PROMPT_M4):
    """Helper to create an isolated repo directory with .git and governance rule registry."""
    repo_dir = tmp_path / "repo"
    git_dir = repo_dir / ".git"
    git_dir.mkdir(parents=True)
    gov_dir = repo_dir / "docs" / "governance"
    gov_dir.mkdir(parents=True)
    shutil.copyfile(
        os.path.join(REPO_ROOT, "docs", "governance", "rule-registry.json"),
        str(gov_dir / "rule-registry.json"),
    )
    prompt_file = git_dir / f"{task_id}-prompt.txt"
    prompt_file.write_text(prompt_text, encoding="utf-8")
    return repo_dir, git_dir, prompt_file


def test_cli_explicit_stdin_prompt_mode():
    """Section 23: Explicit stdin prompt mode (--prompt-file -) is forbidden in production and fails fast."""
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")
    proc = subprocess.run(
        [sys.executable, script_path, "--prompt-file", "-", "--task-id", "B-109-M4-TEST", "--repo-root", REPO_ROOT],
        input=VALID_FULL_PROMPT_M4,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1, f"Expected stdin rejection returncode 1, got {proc.returncode}"
    assert "S1 CONTEXT_LOSS" in proc.stderr
    assert "Stdin prompt input is not permitted" in proc.stderr

    # Bounded fail-fast: open pipe stdin without closing must self-exit quickly
    pipe_proc = subprocess.Popen(
        [sys.executable, script_path, "--prompt-file", "-", "--task-id", "B-109-M4-TEST", "--repo-root", REPO_ROOT],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        pipe_proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pipe_proc.kill()
        pytest.fail("--prompt-file - hung waiting for stdin EOF!")
    assert_child_returncode(pipe_proc, 1)


def test_cli_explicit_file_prompt_mode(tmp_path):
    """Section 24: Explicit file prompt mode requires --task-id and exact repo .git/<task-id>-prompt.txt."""
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")
    task_id = "B-109-M4-TEST"
    repo_dir, git_dir, prompt_file = _setup_isolated_repo(tmp_path, task_id)

    # 1. Arbitrary external prompt path is rejected
    external_file = tmp_path / "valid_prompt.txt"
    external_file.write_text(VALID_FULL_PROMPT_M4, encoding="utf-8")
    proc_ext = subprocess.run(
        [sys.executable, script_path, "--prompt-file", str(external_file), "--task-id", task_id, "--repo-root", str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_ext, 1)
    assert "S1 CONTEXT_LOSS" in proc_ext.stderr

    # 2. Legitimate prompt at .git/<task-id>-prompt.txt succeeds
    proc_ok = subprocess.run(
        [sys.executable, script_path, "--prompt-file", str(prompt_file), "--task-id", task_id, "--repo-root", str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert proc_ok.returncode == 0, f"Valid prompt evaluation failed: {proc_ok.stderr}"
    assert "[GOVERNANCE PREFLIGHT PASS]" in proc_ok.stdout
    assert "All 21 governance rules verified." in proc_ok.stdout

    # Relative path from repo_dir also succeeds
    proc_rel = subprocess.run(
        [sys.executable, script_path, "--prompt-file", f".git/{task_id}-prompt.txt", "--task-id", task_id, "--repo-root", str(repo_dir)],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_rel, 0)


def test_cli_prompt_binding_negative_controls(tmp_path):
    """Section 27: Prompt binding negative controls (missing task-id, mismatch, unreadable, traversal, external)."""
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")
    task_id = "B-109-M4-TEST"
    repo_dir, git_dir, prompt_file = _setup_isolated_repo(tmp_path, task_id)

    # 1. Missing --task-id
    proc_missing_task = subprocess.run(
        [sys.executable, script_path, "--prompt-file", str(prompt_file), "--repo-root", str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_missing_task, 1)
    assert "S1 CONTEXT_LOSS" in proc_missing_task.stderr
    assert "--task-id is required" in proc_missing_task.stderr

    # Bounded fail-fast for missing --task-id with open stdin
    pipe_proc = subprocess.Popen(
        [sys.executable, script_path, "--prompt-file", str(prompt_file), "--repo-root", str(repo_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        pipe_proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pipe_proc.kill()
        pytest.fail("Missing --task-id hung waiting for stdin!")
    assert_child_returncode(pipe_proc, 1)

    # 2. Unsafe ASCII task ID
    for bad_task in ["TASK/1", "../TASK", "TASK:1", "TASK ID"]:
        proc_bad_task = subprocess.run(
            [sys.executable, script_path, "--prompt-file", str(prompt_file), "--task-id", bad_task, "--repo-root", str(repo_dir)],
            capture_output=True,
            text=True,
        )
        assert_child_returncode(proc_bad_task, 1)
        assert "S1 CONTEXT_LOSS" in proc_bad_task.stderr

    # 3. Contract task ID mismatch
    proc_mismatch = subprocess.run(
        [sys.executable, script_path, "--prompt-file", str(prompt_file), "--task-id", "OTHER-TASK-ID", "--repo-root", str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_mismatch, 1)
    assert "S1 CONTEXT_LOSS" in proc_mismatch.stderr

    # 4. Synthetic brain / transcript path rejected without accessing real historical sessions
    synthetic_transcript = tmp_path / "brain" / "session" / "transcript.jsonl"
    synthetic_transcript.parent.mkdir(parents=True)
    synthetic_transcript.write_text('{"type": "fake"}', encoding="utf-8")
    proc_brain = subprocess.run(
        [sys.executable, script_path, "--prompt-file", str(synthetic_transcript), "--task-id", task_id, "--repo-root", str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_brain, 1)
    assert "S1 CONTEXT_LOSS" in proc_brain.stderr

    # 5. Missing prompt file
    proc_not_found = subprocess.run(
        [sys.executable, script_path, "--prompt-file", str(git_dir / "NONEXISTENT-prompt.txt"), "--task-id", "NONEXISTENT", "--repo-root", str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_not_found, 1)
    assert "S1 CONTEXT_LOSS" in proc_not_found.stderr


def test_cli_prompt_context_recovery_reread(tmp_path):
    """Section 28: Consecutive context recovery preflights on same exact prompt file both PASS."""
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")
    task_id = "B-109-M4-TEST"
    repo_dir, git_dir, prompt_file = _setup_isolated_repo(tmp_path, task_id)

    cmd = [sys.executable, script_path, "--prompt-file", str(prompt_file), "--task-id", task_id, "--repo-root", str(repo_dir)]
    proc1 = subprocess.run(cmd, capture_output=True, text=True)
    assert_child_returncode(proc1, 0)
    proc2 = subprocess.run(cmd, capture_output=True, text=True)
    assert_child_returncode(proc2, 0)


def test_cli_artifact_guard_positive_and_prewrite(tmp_path):
    """Section 29: Artifact guard positive verification and destination pre-write check."""
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")
    task_id = "B-109-M4-TEST"
    repo_dir, git_dir, prompt_file = _setup_isolated_repo(tmp_path, task_id)

    # 1. Existing valid artifact passes
    existing_art = git_dir / f"{task_id}-plan.json"
    existing_art.write_text('{"plan": "ok"}', encoding="utf-8")
    proc_exist = subprocess.run(
        [sys.executable, script_path, "--check-task-artifact", str(existing_art), "--task-id", task_id, "--repo-root", str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert proc_exist.returncode == 0, f"Existing artifact check failed: {proc_exist.stderr}"
    assert "[TASK ARTIFACT PASS]" in proc_exist.stdout

    # 2. Non-existing destination pre-write check passes and does NOT create the destination
    prewrite_art = git_dir / f"{task_id}-new-artifact.txt"
    assert not prewrite_art.exists()
    proc_prewrite = subprocess.run(
        [sys.executable, script_path, "--check-task-artifact", str(prewrite_art), "--task-id", task_id, "--repo-root", str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert proc_prewrite.returncode == 0, f"Pre-write artifact check failed: {proc_prewrite.stderr}"
    assert "[TASK ARTIFACT PASS]" in proc_prewrite.stdout
    assert not prewrite_art.exists(), "Pre-write check must not create destination file!"


def test_cli_artifact_guard_negative_shapes(tmp_path):
    """Section 30: Artifact guard rejects other-task prefix, empty suffix, nested, traversal, directories."""
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")
    task_id = "B-109-M4-TEST"
    repo_dir, git_dir, prompt_file = _setup_isolated_repo(tmp_path, task_id)

    # 1. Other task prefix
    other_art = git_dir / "OTHER-TASK-plan.json"
    proc_other = subprocess.run(
        [sys.executable, script_path, "--check-task-artifact", str(other_art), "--task-id", task_id, "--repo-root", str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_other, 1)
    assert "S1 TASK_ARTIFACT_SCOPE" in proc_other.stderr

    # 2. Empty suffix (.git/<task-id>-)
    empty_suffix = git_dir / f"{task_id}-"
    proc_empty = subprocess.run(
        [sys.executable, script_path, "--check-task-artifact", str(empty_suffix), "--task-id", task_id, "--repo-root", str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_empty, 1)
    assert "S1 TASK_ARTIFACT_SCOPE" in proc_empty.stderr

    # 3. Nested directory
    nested_dir = git_dir / "subdir"
    nested_dir.mkdir()
    nested_art = nested_dir / f"{task_id}-artifact.json"
    proc_nested = subprocess.run(
        [sys.executable, script_path, "--check-task-artifact", str(nested_art), "--task-id", task_id, "--repo-root", str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_nested, 1)
    assert "S1 TASK_ARTIFACT_SCOPE" in proc_nested.stderr

    # 4. Traversal escape
    traversal_art = git_dir / ".." / f"{task_id}-escaped.json"
    proc_trav = subprocess.run(
        [sys.executable, script_path, "--check-task-artifact", str(traversal_art), "--task-id", task_id, "--repo-root", str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_trav, 1)
    assert "S1 TASK_ARTIFACT_SCOPE" in proc_trav.stderr

    # 5. Trailing slash / directory destination
    proc_dir_dest = subprocess.run(
        [sys.executable, script_path, "--check-task-artifact", f".git/{task_id}-mydir/", "--task-id", task_id, "--repo-root", str(repo_dir)],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_dir_dest, 1)
    assert "S1 TASK_ARTIFACT_SCOPE" in proc_dir_dest.stderr

    # 6. Existing directory as artifact
    existing_dir = git_dir / f"{task_id}-somefolder"
    existing_dir.mkdir()
    proc_dir_exist = subprocess.run(
        [sys.executable, script_path, "--check-task-artifact", str(existing_dir), "--task-id", task_id, "--repo-root", str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_dir_exist, 1)
    assert "S1 TASK_ARTIFACT_SCOPE" in proc_dir_exist.stderr


def test_cli_symlink_traversal_counterexample_w2_f1(tmp_path):
    """
    Section 33: W2-F1 production counterexample.
    Synthetic symlink/junction -> external/subdir, pass .git/<task-id>-link/../<task-id>-escape.txt.
    Must exit non-zero (1), output S1 TASK_ARTIFACT_SCOPE, and external sentinel remains untouched.
    Plain '..' traversal without symlink must also be rejected.
    """
    task_id = "B-109-M4-TEST"
    repo_dir, git_dir, prompt_file = _setup_isolated_repo(tmp_path, task_id)
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")

    external_dir = tmp_path / "external" / "subdir"
    external_dir.mkdir(parents=True)
    sentinel_file = external_dir / f"{task_id}-escape.txt"
    sentinel_content = "EXTERNAL_SENTINEL_TRAP_SECRET_CONTENT_12345"
    sentinel_file.write_text(sentinel_content, encoding="utf-8")

    link_created = False
    link_path = git_dir / f"{task_id}-link"

    if sys.platform == "win32":
        try:
            import _winapi
            _winapi.CreateJunction(str(external_dir), str(link_path))
            link_created = True
        except Exception:
            pass
    if not link_created:
        try:
            os.symlink(str(external_dir), str(link_path))
            link_created = True
        except OSError:
            pass

    if link_created:
        # Pass .git/<task-id>-link/../<task-id>-escape.txt
        escape_arg = f".git/{task_id}-link/../{task_id}-escape.txt"
        proc_escape = subprocess.run(
            [sys.executable, script_path, "--check-task-artifact", escape_arg, "--task-id", task_id, "--repo-root", str(repo_dir)],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
        )
        assert proc_escape.returncode == 1, f"Expected non-zero exit for traversal escape, got {proc_escape.returncode}"
        assert "S1 TASK_ARTIFACT_SCOPE" in proc_escape.stderr
        # Verify external sentinel remained unread/unmodified
        assert sentinel_file.read_text(encoding="utf-8") == sentinel_content
        assert sentinel_content not in proc_escape.stdout
        assert sentinel_content not in proc_escape.stderr

        # Also test absolute path version of the escape
        abs_escape_arg = str(git_dir / f"{task_id}-link" / ".." / f"{task_id}-escape.txt")
        proc_abs_escape = subprocess.run(
            [sys.executable, script_path, "--check-task-artifact", abs_escape_arg, "--task-id", task_id, "--repo-root", str(repo_dir)],
            capture_output=True,
            text=True,
        )
        assert_child_returncode(proc_abs_escape, 1)
        assert "S1 TASK_ARTIFACT_SCOPE" in proc_abs_escape.stderr
        assert sentinel_file.read_text(encoding="utf-8") == sentinel_content

    # Plain '..' traversal without symlink/junction:
    plain_trav = f".git/subdir/../{task_id}-escape.txt"
    proc_plain = subprocess.run(
        [sys.executable, script_path, "--check-task-artifact", plain_trav, "--task-id", task_id, "--repo-root", str(repo_dir)],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_plain, 1)
    assert "S1 TASK_ARTIFACT_SCOPE" in proc_plain.stderr

    direct_parent_trav = f".git/../{task_id}-escape.txt"
    proc_dir_parent = subprocess.run(
        [sys.executable, script_path, "--check-task-artifact", direct_parent_trav, "--task-id", task_id, "--repo-root", str(repo_dir)],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_dir_parent, 1)
    assert "S1 TASK_ARTIFACT_SCOPE" in proc_dir_parent.stderr


def test_cli_location_and_anchor_defenses(tmp_path):
    """
    Section 35: Location and anchor defenses.
    - Prompt raw traversal rejected
    - .git anchor is symlink/junction rejected
    - Prompt leaf is symlink/reparse point rejected
    - Missing/unreadable prompt rejected
    - Nested, outside, other-task artifact rejected
    - Existing directory as artifact rejected
    - External content not read/modified
    """
    task_id = "B-109-M4-TEST"
    repo_dir, git_dir, prompt_file = _setup_isolated_repo(tmp_path, task_id)
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")

    # 1. Prompt raw traversal
    trav_prompt = f".git/subdir/../{task_id}-prompt.txt"
    proc_trav = subprocess.run(
        [sys.executable, script_path, "--prompt-file", trav_prompt, "--task-id", task_id, "--repo-root", str(repo_dir)],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_trav, 1)
    assert "S1 CONTEXT_LOSS" in proc_trav.stderr

    # 2. Prompt leaf symlink rejection
    prompt_symlink_repo = tmp_path / "symlink_prompt_repo"
    r_sym, g_sym, p_sym = _setup_isolated_repo(prompt_symlink_repo, task_id)
    external_prompt = tmp_path / "external_prompt.txt"
    external_prompt.write_text(VALID_FULL_PROMPT_M4, encoding="utf-8")
    p_sym.unlink()
    try:
        os.symlink(str(external_prompt), str(p_sym))
        proc_sym_prompt = subprocess.run(
            [sys.executable, script_path, "--prompt-file", str(p_sym), "--task-id", task_id, "--repo-root", str(r_sym)],
            capture_output=True,
            text=True,
        )
        assert_child_returncode(proc_sym_prompt, 1)
        assert "S1 CONTEXT_LOSS" in proc_sym_prompt.stderr
    except OSError:
        pass

    # 3. .git anchor is symlink/junction rejection
    anchor_repo = tmp_path / "anchor_repo"
    anchor_repo.mkdir()
    real_git_dir = tmp_path / "external_git_target"
    real_git_dir.mkdir()
    (real_git_dir / f"{task_id}-prompt.txt").write_text(VALID_FULL_PROMPT_M4, encoding="utf-8")
    gov_dir = anchor_repo / "docs" / "governance"
    gov_dir.mkdir(parents=True)
    shutil.copyfile(
        os.path.join(REPO_ROOT, "docs", "governance", "rule-registry.json"),
        str(gov_dir / "rule-registry.json"),
    )
    git_link = anchor_repo / ".git"
    link_ok = False
    if sys.platform == "win32":
        try:
            import _winapi
            _winapi.CreateJunction(str(real_git_dir), str(git_link))
            link_ok = True
        except Exception:
            pass
    if not link_ok:
        try:
            os.symlink(str(real_git_dir), str(git_link))
            link_ok = True
        except OSError:
            pass

    if link_ok:
        proc_anchor = subprocess.run(
            [sys.executable, script_path, "--prompt-file", f".git/{task_id}-prompt.txt", "--task-id", task_id, "--repo-root", str(anchor_repo)],
            cwd=str(anchor_repo),
            capture_output=True,
            text=True,
        )
        assert_child_returncode(proc_anchor, 1)
        assert "S1 CONTEXT_LOSS" in proc_anchor.stderr

        proc_anchor_art = subprocess.run(
            [sys.executable, script_path, "--check-task-artifact", f".git/{task_id}-plan.json", "--task-id", task_id, "--repo-root", str(anchor_repo)],
            cwd=str(anchor_repo),
            capture_output=True,
            text=True,
        )
        assert_child_returncode(proc_anchor_art, 1)
        assert "S1 CONTEXT_LOSS" in proc_anchor_art.stderr


def test_cli_sentinel_containment_and_safe_diagnostics_w2_f2(tmp_path):
    """
    Section 34: W2-F2 production counterexample and safe diagnostics information minimization.
    Exact filename is valid, but prompt contains synthetic sentinels in:
    1. Contract task_id mismatch
    2. Invalid Manifest field
    3. Invalid Contract field
    4. Corrupted prompt format
    Both --prompt-file and --check-task-artifact must fail (code 1), output S1 CONTEXT_LOSS,
    and neither stdout nor stderr may contain ANY sentinel or prompt content.
    Legal counterpart must PASS.
    """
    task_id = "B-109-M4-TEST"
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")

    sentinel_alpha = "SYNTHETIC_SECRET_SENTINEL_ALPHA_9999"
    sentinel_beta = "SYNTHETIC_SECRET_SENTINEL_BETA_8888"
    sentinel_gamma = "SYNTHETIC_SECRET_SENTINEL_GAMMA_7777"
    sentinel_delta = "SYNTHETIC_SECRET_SENTINEL_DELTA_6666"

    # Case 1: Contract task_id mismatch with sentinel_alpha
    prompt_alpha = VALID_FULL_PROMPT_M4.replace(f"task_id: {task_id}", f"task_id: {sentinel_alpha}")
    repo_1, git_1, p_1 = _setup_isolated_repo(tmp_path / "case1", task_id, prompt_alpha)

    # CLI mode 1: --prompt-file
    p1_proc = subprocess.run(
        [sys.executable, script_path, "--prompt-file", str(p_1), "--task-id", task_id, "--repo-root", str(repo_1)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(p1_proc, 1)
    assert "S1 CONTEXT_LOSS" in p1_proc.stderr
    assert sentinel_alpha not in p1_proc.stdout
    assert sentinel_alpha not in p1_proc.stderr

    # CLI mode 2: --check-task-artifact
    art_1 = git_1 / f"{task_id}-plan.json"
    p1_art = subprocess.run(
        [sys.executable, script_path, "--check-task-artifact", str(art_1), "--task-id", task_id, "--repo-root", str(repo_1)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(p1_art, 1)
    assert "S1 CONTEXT_LOSS" in p1_art.stderr
    assert sentinel_alpha not in p1_art.stdout
    assert sentinel_alpha not in p1_art.stderr

    # Case 2: Invalid Manifest field with sentinel_beta
    prompt_beta = VALID_FULL_PROMPT_M4.replace(f"base_oid: {VALID_BASE_OID}", f"base_oid: {sentinel_beta}")
    repo_2, git_2, p_2 = _setup_isolated_repo(tmp_path / "case2", task_id, prompt_beta)

    p2_proc = subprocess.run(
        [sys.executable, script_path, "--prompt-file", str(p_2), "--task-id", task_id, "--repo-root", str(repo_2)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(p2_proc, 1)
    assert "S1 CONTEXT_LOSS" in p2_proc.stderr
    assert sentinel_beta not in p2_proc.stdout
    assert sentinel_beta not in p2_proc.stderr

    p2_art = subprocess.run(
        [sys.executable, script_path, "--check-task-artifact", str(git_2 / f"{task_id}-plan.json"), "--task-id", task_id, "--repo-root", str(repo_2)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(p2_art, 1)
    assert "S1 CONTEXT_LOSS" in p2_art.stderr
    assert sentinel_beta not in p2_art.stdout
    assert sentinel_beta not in p2_art.stderr

    # Case 3: Invalid Contract field with sentinel_gamma
    prompt_gamma = VALID_FULL_PROMPT_M4.replace("main_advancement: FORBIDDEN", f"main_advancement: {sentinel_gamma}")
    repo_3, git_3, p_3 = _setup_isolated_repo(tmp_path / "case3", task_id, prompt_gamma)

    p3_proc = subprocess.run(
        [sys.executable, script_path, "--prompt-file", str(p_3), "--task-id", task_id, "--repo-root", str(repo_3)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(p3_proc, 1)
    assert "S1 CONTEXT_LOSS" in p3_proc.stderr
    assert sentinel_gamma not in p3_proc.stdout
    assert sentinel_gamma not in p3_proc.stderr

    p3_art = subprocess.run(
        [sys.executable, script_path, "--check-task-artifact", str(git_3 / f"{task_id}-plan.json"), "--task-id", task_id, "--repo-root", str(repo_3)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(p3_art, 1)
    assert "S1 CONTEXT_LOSS" in p3_art.stderr
    assert sentinel_gamma not in p3_art.stdout
    assert sentinel_gamma not in p3_art.stderr

    # Case 4: Illegal prompt format with sentinel_delta
    prompt_delta = f"CORRUPTED PROMPT DATA {sentinel_delta}\nRANDOM INVALID BYTES\n"
    repo_4, git_4, p_4 = _setup_isolated_repo(tmp_path / "case4", task_id, prompt_delta)

    p4_proc = subprocess.run(
        [sys.executable, script_path, "--prompt-file", str(p_4), "--task-id", task_id, "--repo-root", str(repo_4)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(p4_proc, 1)
    assert "S1 CONTEXT_LOSS" in p4_proc.stderr
    assert sentinel_delta not in p4_proc.stdout
    assert sentinel_delta not in p4_proc.stderr

    p4_art = subprocess.run(
        [sys.executable, script_path, "--check-task-artifact", str(git_4 / f"{task_id}-plan.json"), "--task-id", task_id, "--repo-root", str(repo_4)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(p4_art, 1)
    assert "S1 CONTEXT_LOSS" in p4_art.stderr
    assert sentinel_delta not in p4_art.stdout
    assert sentinel_delta not in p4_art.stderr

    # Legal counterpart passes
    repo_valid, git_valid, p_valid = _setup_isolated_repo(tmp_path / "valid", task_id, VALID_FULL_PROMPT_M4)
    proc_valid = subprocess.run(
        [sys.executable, script_path, "--prompt-file", str(p_valid), "--task-id", task_id, "--repo-root", str(repo_valid)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_valid, 0)
    assert "[GOVERNANCE PREFLIGHT PASS]" in proc_valid.stdout

    proc_art_valid = subprocess.run(
        [sys.executable, script_path, "--check-task-artifact", str(git_valid / f"{task_id}-plan.json"), "--task-id", task_id, "--repo-root", str(repo_valid)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc_art_valid, 0)
    assert "[TASK ARTIFACT PASS]" in proc_art_valid.stdout


def test_cli_artifact_guard_reparse_junction_windows(tmp_path):
    """
    Section 31: N2 Windows junction/reparse point validation and symlink escape rejection.
    Note: Windows native results recorded as MACHINE_CAPTURED_RAW by Executor.
    Linux CI does not claim Windows junction/reparse coverage.
    """
    task_id = "B-109-M4-TEST"
    repo_dir, git_dir, prompt_file = _setup_isolated_repo(tmp_path, task_id)
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")

    # If running on Windows, test live Windows junction via _winapi
    if sys.platform == "win32":
        import _winapi

        # Create external directory
        target_external = tmp_path / "external_target"
        target_external.mkdir()
        secret_file = target_external / "secret.txt"
        secret_file.write_text("classified", encoding="utf-8")

        # Create junction under .git
        junction_path = git_dir / f"{task_id}-junction"
        _winapi.CreateJunction(str(target_external), str(junction_path))

        # Check that artifact guard rejects this junction
        proc_junc = subprocess.run(
            [sys.executable, script_path, "--check-task-artifact", str(junction_path), "--task-id", task_id, "--repo-root", str(repo_dir)],
            capture_output=True,
            text=True,
        )
        assert_child_returncode(proc_junc, 1)
        assert "S1 TASK_ARTIFACT_SCOPE" in proc_junc.stderr

        # Check that file inside junction is rejected as nested/reparse escape
        junc_file = junction_path / f"{task_id}-classified.txt"
        proc_junc_file = subprocess.run(
            [sys.executable, script_path, "--check-task-artifact", str(junc_file), "--task-id", task_id, "--repo-root", str(repo_dir)],
            capture_output=True,
            text=True,
        )
        assert_child_returncode(proc_junc_file, 1)
        assert "S1 TASK_ARTIFACT_SCOPE" in proc_junc_file.stderr

    # Test symlink rejection if symlinks supported
    symlink_file = git_dir / f"{task_id}-symlink.json"
    target_real = git_dir / f"{task_id}-real.json"
    target_real.write_text("real content", encoding="utf-8")
    try:
        os.symlink(str(target_real), str(symlink_file))
        proc_sym = subprocess.run(
            [sys.executable, script_path, "--check-task-artifact", str(symlink_file), "--task-id", task_id, "--repo-root", str(repo_dir)],
            capture_output=True,
            text=True,
        )
        assert_child_returncode(proc_sym, 1)
        assert "S1 TASK_ARTIFACT_SCOPE" in proc_sym.stderr
    except OSError:
        pass


def test_cli_failure_output_sentinel_containment(tmp_path):
    """Section 32: Negative failure messages must not leak sensitive sentinel strings or dump prompt text."""
    task_id = "B-109-M4-TEST"
    repo_dir, git_dir, prompt_file = _setup_isolated_repo(tmp_path, task_id)
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")

    sentinel = "SYNTHETIC_SECRET_SENTINEL_ALPHA_9999"
    sentinel_file = tmp_path / "sentinel_artifact.txt"
    sentinel_file.write_text(f"SECRET_DATA = '{sentinel}'\n", encoding="utf-8")

    # Pass external sentinel path as artifact check
    proc = subprocess.run(
        [sys.executable, script_path, "--check-task-artifact", str(sentinel_file), "--task-id", task_id, "--repo-root", str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert_child_returncode(proc, 1)
    # Check that sentinel is never dumped in stdout or stderr
    assert sentinel not in proc.stdout
    assert sentinel not in proc.stderr
    # Verify file remains intact and unmodified
    assert sentinel_file.read_text(encoding="utf-8") == f"SECRET_DATA = '{sentinel}'\n"


def test_cli_mutual_exclusion_modes(tmp_path):
    """Section 25: Multiple mode arguments provided simultaneously must trigger argparse fail-fast error."""
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")
    prompt_file = tmp_path / "prompt.txt"
    prompt_file.write_text("dummy", encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            script_path,
            "--prompt-file",
            str(prompt_file),
            "--create-main-auth",
            "TASK-1",
            "a" * 40,
            "b" * 40,
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2, f"Expected mutual exclusion error (code 2), got {proc.returncode}"
    assert "not allowed with argument" in proc.stderr


def test_cli_help():
    """Section 26: --help option must return code 0 immediately without waiting for stdin."""
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")
    proc = subprocess.run(
        [sys.executable, script_path, "--help"],
        capture_output=True,
        text=True,
        timeout=2.0,
    )
    assert_child_returncode(proc, 0)
    assert "--prompt-file" in proc.stdout
    assert "--check-task-artifact" in proc.stdout
    assert "--verify-push" in proc.stdout


def test_direct_artifact_helper_anchor_classification(tmp_path):
    """
    Section 36: Direct production helper test for verify_task_artifact_path anchor classification.
    When .git anchor is invalid (symlink / junction / reparse), direct call to
    governance_preflight.verify_task_artifact_path returns ok=False with error classification 'S1 TASK_ARTIFACT_SCOPE'.
    Windows requires native junction test (must FAIL if junction creation fails).
    POSIX uses symlink counterexample.
    Positive counterpart verifies regular .git directory + current task direct-child path passes.
    """
    task_id = "B-109-M4-TEST"

    # 1. Negative case: .git anchor is junction/symlink
    anchor_repo = tmp_path / "helper_anchor_repo"
    anchor_repo.mkdir()
    real_git_dir = tmp_path / "helper_external_git_target"
    real_git_dir.mkdir()
    sentinel_file = real_git_dir / "external_sentinel.txt"
    sentinel_content = "EXTERNAL_SENTINEL_SECRET_UNCHANGED"
    sentinel_file.write_text(sentinel_content, encoding="utf-8")

    git_link = anchor_repo / ".git"
    if sys.platform == "win32":
        import _winapi
        try:
            _winapi.CreateJunction(str(real_git_dir), str(git_link))
        except Exception as e:
            pytest.fail(f"Native Windows junction creation failed on win32: {e}")
    else:
        try:
            os.symlink(str(real_git_dir), str(git_link))
        except OSError as e:
            pytest.fail(f"POSIX symlink creation failed on non-win32: {e}")

    artifact_input = f".git/{task_id}-plan.json"
    ok, err = governance_preflight.verify_task_artifact_path(str(anchor_repo), task_id, artifact_input)
    assert ok is False
    assert "S1 TASK_ARTIFACT_SCOPE" in err
    # Confirm external sentinel was not touched or modified
    assert sentinel_file.read_text(encoding="utf-8") == sentinel_content

    # 2. Positive counterpart: regular .git directory + current task direct-child path
    pos_repo = tmp_path / "helper_pos_repo"
    pos_repo.mkdir()
    pos_git = pos_repo / ".git"
    pos_git.mkdir()
    pos_artifact = f".git/{task_id}-plan.json"
    ok_pos, err_pos = governance_preflight.verify_task_artifact_path(str(pos_repo), task_id, pos_artifact)
    assert ok_pos is True
    assert err_pos == ""


# ---------------------------------------------------------------------------
# Integration Deterministic Controls (Tests R & S)
# ---------------------------------------------------------------------------

def test_integration_r_canonical_governance_preflight_with_prose_and_fenced_examples_passes(tmp_path):
    """R. governance_preflight canonical path with prose references and fenced examples passes."""
    task_id = "B-109-M4-TEST"
    prompt_with_examples = (
        "Instructions: Ensure BEGIN_HHAI_PROMPT_MANIFEST and BEGIN_HHAI_EXECUTION_CONTRACT are used.\n\n"
        "```yaml\n"
        "BEGIN_HHAI_PROMPT_MANIFEST\n"
        "schema_version: 1\n"
        "END_HHAI_PROMPT_MANIFEST\n"
        "BEGIN_HHAI_EXECUTION_CONTRACT\n"
        "contract_version: 2\n"
        "END_HHAI_EXECUTION_CONTRACT\n"
        "```\n\n"
        + VALID_FULL_PROMPT_M4
        + "\nReminder: do not forget END_HHAI_PROMPT_MANIFEST."
    )
    repo_dir, git_dir, prompt_file = _setup_isolated_repo(tmp_path, task_id=task_id, prompt_text=prompt_with_examples)
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")
    res = subprocess.run(
        [sys.executable, script_path, "--task-id", task_id, "--prompt-file", str(prompt_file), "--repo-root", str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"Expected preflight PASS, got rc={res.returncode}, stderr={res.stderr}"
    assert "[GOVERNANCE PREFLIGHT PASS]" in res.stdout


def test_integration_s_canonical_governance_preflight_true_duplicate_block_fails_closed(tmp_path):
    """S. governance_preflight canonical path with true duplicate structural block fails closed."""
    task_id = "B-109-M4-TEST"
    prompt_with_duplicate = (
        VALID_FULL_PROMPT_M4
        + "\n\n"
        + "BEGIN_HHAI_PROMPT_MANIFEST\n"
        + "schema_version: 1\n"
        + "batch_mode: GOAL_SPEC\n"
        + f"base_oid: {VALID_BASE_OID}\n"
        + "finding_disposition: NONE\n"
        + "backlog_disposition: UPDATE\n"
        + "taskboard_disposition: UPDATE\n"
        + "audit_log_disposition: UPDATE\n"
        + "rules_reread_required: true\n"
        + "fixed_signature_required: true\n"
        + "destructive_git_allowed: false\n"
        + "END_HHAI_PROMPT_MANIFEST\n"
    )
    # 1. Underlying parser fails closed with duplicate markers error
    ok, err, _ = validate_prompt_manifest.validate_prompt_manifest(prompt_with_duplicate)
    assert ok is False
    assert "Duplicate manifest markers found" in err

    # 2. Canonical CLI invocation fails closed with exit code 1
    repo_dir, git_dir, prompt_file = _setup_isolated_repo(tmp_path, task_id=task_id, prompt_text=prompt_with_duplicate)
    script_path = os.path.join(SCRIPTS_DIR, "governance_preflight.py")
    res = subprocess.run(
        [sys.executable, script_path, "--task-id", task_id, "--prompt-file", str(prompt_file), "--repo-root", str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0, f"Expected preflight FAIL on duplicate block, got rc={res.returncode}"
    assert "S1 CONTEXT_LOSS: Manifest validation failed" in res.stderr


# ---------------------------------------------------------------------------
# B-119 GOV012: readonly kind and GOV-M1-012 (in-memory only; no files are written, so no
# platform newline translation can change the inputs)
# ---------------------------------------------------------------------------

import prompt_builder as _gov012_pb

_GOV012_TASK = "B119-G1-C9-GOV012-UNIT-261022"
_GOV012_BASE = "e" * 40
_GOV012_SPEC = {"schema_version": 1, "task_id": _GOV012_TASK, "kind": "readonly", "base_oid": _GOV012_BASE,
                "probe_id": "C9_RECOVERY_PREFLIGHT_V1", "s1_task_id": "B119-N7N8-POSTMAIN-STATE-R1-261018",
                "s1_base_oid": "fdd59488a0632d0654fc6a1251bba004502cef51",
                "allowed_mutation_paths": "NONE", "required_mutation_paths": "NONE",
                "execution_record_required": False, "external_artifact_write": "FORBIDDEN"}


def _gov012_spec_block(spec):
    return "<<<BEGIN BATCH_SPEC_JSON>>>\n" + json.dumps(spec, ensure_ascii=False, indent=1) + "\n<<<END BATCH_SPEC_JSON>>>\n"


def _gov012_readonly_prompt(spec=None):
    """The canonical builder's own fixed readonly prose and contract, assembled like canonical_readonly_prompt."""
    head, tail = _gov012_pb.readonly_fixed_prose(_GOV012_TASK, _GOV012_BASE)
    head = head.replace(_gov012_pb.MUST_READ_TOKEN, "1. .git/" + _GOV012_TASK + "-prompt.txt")
    return head + "\n" + _gov012_spec_block(spec or _GOV012_SPEC) + "\n" + tail


def _gov012_rule(text, rid="GOV-M1-012"):
    ok, lines = governance_preflight.check_governance_rules(text, REPO_ROOT)
    hit = [line for line in lines if line.startswith(rid + " ")]
    assert len(hit) == 1, lines
    return ok, hit[0]


def test_gov012_builder_readonly_prompt_passes_all_rules():
    ok, line = _gov012_rule(_gov012_readonly_prompt())
    assert line.startswith("GOV-M1-012 PASS | Readonly kind creates no branch")
    assert ok is True


def test_gov012_production_contract_still_requires_git_switch_c():
    ok, line = _gov012_rule(VALID_FULL_PROMPT_M4)
    assert line.startswith("GOV-M1-012 PASS | Branch creation convention enforces git switch -c")
    forbidden = VALID_FULL_PROMPT_M4.replace("branch_creation: GIT_SWITCH_C", "branch_creation: FORBIDDEN")
    assert forbidden != VALID_FULL_PROMPT_M4
    ok, line = _gov012_rule(forbidden)
    assert ok is False and line.startswith("GOV-M1-012 FAIL")


def test_gov012_prose_mention_of_readonly_kind_does_not_unlock_forbidden():
    # The R8 substring test accepted this shape; the structured check must not.
    text = VALID_FULL_PROMPT_M4.replace("branch_creation: GIT_SWITCH_C", "branch_creation: FORBIDDEN")
    text = 'note: "kind": "readonly"\n' + text
    assert validate_prompt_manifest.readonly_kind_declared(text) is False
    ok, err, _ = validate_prompt_manifest.validate_execution_contract(text)
    assert ok is False and "readonly" in err
    ok, line = _gov012_rule(text)
    assert ok is False and line.startswith("GOV-M1-012 FAIL")


@pytest.mark.parametrize("mutate", [
    lambda t: t.replace("<<<END BATCH_SPEC_JSON>>>\n", "<<<END BATCH_SPEC_JSON>>>\n" + _gov012_spec_block(_GOV012_SPEC), 1),
    lambda t: t.replace('"kind": "readonly"', '"kind": "production"'),
    lambda t: t.replace('"kind": "readonly",', '"kind": "readonly",\n "kind": "readonly",'),
    lambda t: t.replace('"kind": "readonly",', '"kind": "readonly"'),
    lambda t: t.replace("<<<END BATCH_SPEC_JSON>>>", "<<<END BATCH_SPEC_JSON>>> "),
    lambda t: t.replace('"kind": "readonly",', '"extra": NaN,\n "kind": "readonly",'),
    lambda t: t.replace('"kind": "readonly",', '"extra": Infinity,\n "kind": "readonly",'),
    lambda t: t.replace('"kind": "readonly",', '"extra": -Infinity,\n "kind": "readonly",'),
])
def test_gov012_readonly_spec_block_must_be_single_strict_json(mutate):
    text = mutate(_gov012_readonly_prompt())
    assert text != _gov012_readonly_prompt()
    assert validate_prompt_manifest.readonly_kind_declared(text) is False
    ok, line = _gov012_rule(text)
    assert ok is False and line.startswith("GOV-M1-012 FAIL")


@pytest.mark.parametrize("old,new", [
    ("main_advancement: FORBIDDEN\nauthorized_main_sha: NONE",
     "main_advancement: EXACT_SHA\nauthorized_main_sha: " + "a" * 40),
    ("external_artifact_write: FORBIDDEN", "external_artifact_write: DOWNLOADS_BUNDLE_AFTER_PUSH"),
    ("remote_ref_deletion: FORBIDDEN\nauthorized_delete_refs: NONE",
     "remote_ref_deletion: EXACT_SET\nauthorized_delete_refs: refs/heads/test@" + "a" * 40),
    ("allowed_mutation_paths: NONE\nrequired_mutation_paths: NONE\nmax_plan_revisions: 3\nexecution_record_required: false",
     "allowed_mutation_paths: docs/TASKBOARD.md\nrequired_mutation_paths: docs/TASKBOARD.md\nmax_plan_revisions: 3\nexecution_record_required: true"),
])
def test_gov012_readonly_exception_requires_zero_mutation_contract(old, new):
    base = _gov012_readonly_prompt()
    assert base.count(old) == 1
    ok, line = _gov012_rule(base.replace(old, new))
    assert ok is False and line.startswith("GOV-M1-012 FAIL")


def test_gov012_readonly_kind_declared_rejects_non_text_and_carriage_return():
    good = _gov012_readonly_prompt()
    assert validate_prompt_manifest.readonly_kind_declared(good) is True
    assert validate_prompt_manifest.readonly_kind_declared(None) is False
    assert validate_prompt_manifest.readonly_kind_declared(good.encode("utf-8")) is False
    assert validate_prompt_manifest.readonly_kind_declared(good.replace("\n", "\r\n")) is False


# B-117/G5 D-2: Windows NTFS hardlink is a genuine native security negative.
def test_d2_task_artifact_existing_hardlink_outside_denied(tmp_path):
    task = 'B117-G5-UNIT'
    root = tmp_path / 'work'
    (root / '.git').mkdir(parents=True)
    outside = tmp_path / 'outside-synthetic.json'
    outside.write_bytes(b'{"outside":true}\n')
    target = root / '.git' / (task + '-control.json')
    try:
        os.link(outside, target)
    except OSError as exc:
        pytest.fail('D-2 native hardlink capability unavailable: ' + type(exc).__name__)
    old = outside.read_bytes()
    ok, reason = governance_preflight.verify_task_artifact_path(str(root), task, '.git/' + target.name)
    assert ok is False and 'S1 TASK_ARTIFACT_SCOPE' in reason
    assert outside.read_bytes() == old and target.read_bytes() == old


@pytest.mark.parametrize('nlink', [0, 2, 5])
def test_d2_task_artifact_link_count_probe_untrusted_stops(tmp_path, monkeypatch, nlink):
    task = 'B117-G5-UNIT'
    root = tmp_path / 'work'
    (root / '.git').mkdir(parents=True)
    target = root / '.git' / (task + '-control.json')
    target.write_bytes(b'{}\n')
    real_lstat = governance_preflight.os.lstat
    def fake(path, *a, **kw):
        stat_ = real_lstat(path, *a, **kw)
        if os.fspath(path) == str(target):
            v = list(stat_)
            v[3] = nlink
            return os.stat_result(v)
        return stat_
    monkeypatch.setattr(governance_preflight.os, 'lstat', fake)
    ok, reason = governance_preflight.verify_task_artifact_path(str(root), task, '.git/' + target.name)
    assert ok is False and 'S1 TASK_ARTIFACT_SCOPE' in reason


def test_d2_artifact_single_link_and_nonexistent_prewrite_valid(tmp_path):
    task = 'B117-G5-UNIT'
    root = tmp_path / 'work'
    (root / '.git').mkdir(parents=True)
    target = root / '.git' / (task + '-control.json')
    for exists in [False, True]:
        if exists: target.write_bytes(b'{}\n')
        ok, msg = governance_preflight.verify_task_artifact_path(str(root), task, '.git/' + target.name)
        assert ok and not msg

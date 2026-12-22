"""Tests for docs/governance/mcp-registry.json (SEC-04 INC-3 / M-261222-0857-SO-1 N3).

Pure validator + real-repo test + 10 negative counterexamples.
Not in VERIFIER_TOOLS; zero subprocess calls.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ALLOWED_STATES = ("ACTIVE", "SUSPENDED", "RETIRED")
ALLOWED_LAYERS = ("direct", "docker-gateway")
REQUIRED_STRING_FIELDS = (
    "id",
    "layer",
    "state",
    "purpose",
    "launch_command",
    "credential_ref",
    "readonly_health_check",
    "last_verified",
)
REQUIRED_LIST_FIELDS = (
    "launcher_aliases",
    "recovery_prerequisites",
    "recovery_steps",
)
SECRET_SHAPE_PATTERNS = (
    re.compile(r"ntn_[A-Za-z0-9_-]{10,}"),
    re.compile(r"secret_[A-Za-z0-9_-]{10,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9_]{10,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{10,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{35}"),
    re.compile(r"\d{5,}:[A-Za-z0-9_-]{20,}"),
)


def _extract_js_string_array(js_text: str, const_name: str) -> list[str]:
    m = re.search(
        rf"const\s+{re.escape(const_name)}\s*=\s*Object\.freeze\(\[([^\]]*)\]\)",
        js_text,
    )
    if not m:
        raise ValueError(f"Missing JS array constant: {const_name}")
    return re.findall(r"['\"]([^'\"]+)['\"]", m.group(1))


def validate_mcp_registry(registry_doc: dict, inventory_doc: dict, launcher_js_text: str) -> list[str]:
    errors: list[str] = []
    if not isinstance(registry_doc, dict) or registry_doc.get("schema_version") != 1:
        return ["schema_version must be 1"]
    for top_key in ("description", "last_updated", "new_mcp_governance_rule"):
        val = registry_doc.get(top_key)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"top-level {top_key} must be non-empty string")
    common_steps = registry_doc.get("recovery_common_steps")
    if not isinstance(common_steps, list) or len(common_steps) < 7 or any(
        not isinstance(s, str) or not s.strip() for s in common_steps
    ):
        errors.append("recovery_common_steps must be a non-empty list of >=7 steps")

    inv_ids = {
        e["id"]
        for e in (inventory_doc.get("entries") or [])
        if isinstance(e, dict) and isinstance(e.get("id"), str)
    }

    servers = registry_doc.get("servers")
    if not isinstance(servers, list) or not servers:
        errors.append("servers must be a non-empty list")
        return errors

    seen_ids: set[str] = set()
    active_aliases: set[str] = set()
    retired_aliases: set[str] = set()

    for idx, entry in enumerate(servers):
        label = f"servers[{idx}]"
        if not isinstance(entry, dict):
            errors.append(f"{label} must be an object")
            continue

        # Rule 1: required fields non-empty (and pinned_version XOR unpinned_reason)
        for field in REQUIRED_STRING_FIELDS:
            val = entry.get(field)
            if not isinstance(val, str) or not val.strip():
                errors.append(f"{label} missing/empty required string field: {field}")
        for field in REQUIRED_LIST_FIELDS:
            val = entry.get(field)
            if not isinstance(val, list) or any(not isinstance(x, str) or not x.strip() for x in val):
                errors.append(f"{label} invalid list field: {field}")
        tr = entry.get("tool_restrictions")
        if not ((isinstance(tr, str) and tr.strip()) or (isinstance(tr, dict) and bool(tr))):
            errors.append(f"{label} missing/empty tool_restrictions")
        pv = entry.get("pinned_version")
        ur = entry.get("unpinned_reason")
        has_pv = isinstance(pv, str) and bool(pv.strip())
        has_ur = isinstance(ur, str) and bool(ur.strip())
        if has_pv == has_ur:
            errors.append(f"{label} must set exactly one of pinned_version or unpinned_reason")

        # Rule 2: unique id
        sid = entry.get("id")
        if isinstance(sid, str) and sid.strip():
            if sid in seen_ids:
                errors.append(f"{label} duplicate id: {sid}")
            seen_ids.add(sid)

        # Rule 3: valid state and layer
        state = entry.get("state")
        layer = entry.get("layer")
        if state not in ALLOWED_STATES:
            errors.append(f"{label} invalid state: {state!r}")
        if layer not in ALLOWED_LAYERS:
            errors.append(f"{label} invalid layer: {layer!r}")

        # Rule 4: SUSPENDED must include recovery_steps and readonly_health_check
        if state == "SUSPENDED":
            steps = entry.get("recovery_steps")
            hc = entry.get("readonly_health_check")
            if not isinstance(steps, list) or len(steps) == 0:
                errors.append(f"{label} SUSPENDED server missing recovery_steps")
            if not isinstance(hc, str) or not hc.strip():
                errors.append(f"{label} SUSPENDED server missing readonly_health_check")

        # Rule 5: credential_ref exists in secret-inventory.json or is NONE
        cred_ref = entry.get("credential_ref")
        if isinstance(cred_ref, str) and cred_ref.strip() and cred_ref != "NONE" and cred_ref not in inv_ids:
            errors.append(f"{label} unknown credential_ref: {cred_ref}")

        aliases = entry.get("launcher_aliases") if isinstance(entry.get("launcher_aliases"), list) else []
        if state in ("ACTIVE", "SUSPENDED"):
            active_aliases.update(a for a in aliases if isinstance(a, str))
        elif state == "RETIRED":
            retired_aliases.update(a for a in aliases if isinstance(a, str))

    # Rule 6: launcher ALLOWED_MCP_SERVERS & RETIRED_MCP_SERVERS align with registry
    allowed_js = set(_extract_js_string_array(launcher_js_text, "ALLOWED_MCP_SERVERS"))
    retired_js = set(_extract_js_string_array(launcher_js_text, "RETIRED_MCP_SERVERS"))
    missing_allowed = sorted(allowed_js - active_aliases)
    if missing_allowed:
        errors.append(f"ALLOWED_MCP_SERVERS missing in registry active/suspended aliases: {missing_allowed}")
    missing_retired = sorted(retired_js - retired_aliases)
    if missing_retired:
        errors.append(f"RETIRED_MCP_SERVERS missing in registry retired aliases: {missing_retired}")

    # Rule 7: zero secret shapes anywhere in serialized registry
    raw_text = json.dumps(registry_doc, ensure_ascii=False)
    for rx in SECRET_SHAPE_PATTERNS:
        if rx.search(raw_text):
            errors.append(f"secret-shaped string detected in registry (pattern={rx.pattern})")
            break

    return errors


def load_repo_registry_inputs(repo_root: Path = REPO_ROOT) -> tuple[dict, dict, str]:
    reg = json.loads((repo_root / "docs" / "governance" / "mcp-registry.json").read_text(encoding="utf-8"))
    inv = json.loads((repo_root / "docs" / "governance" / "secret-inventory.json").read_text(encoding="utf-8"))
    launcher = (repo_root / "runtime" / "channel-gateway" / "core" / "mcp-launcher.js").read_text(encoding="utf-8")
    return reg, inv, launcher


def test_mcp_registry_real_repo_passes():
    reg, inv, launcher = load_repo_registry_inputs()
    errs = validate_mcp_registry(reg, inv, launcher)
    assert errs == [], f"Unexpected registry errors: {errs}"
    states = {s["id"]: s["state"] for s in reg["servers"]}
    assert states["chrome-devtools-mcp"] == "SUSPENDED"
    assert states["docker"] == "SUSPENDED"
    assert states["github-mcp-server"] == "SUSPENDED"
    assert states["notebooklm"] == "SUSPENDED"
    assert states["notion-mcp-server"] == "SUSPENDED"
    assert states["google-jules"] == "RETIRED"
    assert all(st != "ACTIVE" for st in states.values())
    step4 = reg["recovery_common_steps"][3].lower()
    step7 = reg["recovery_common_steps"][6].lower()
    assert "backup" in step4 and "edit" in step4 and step4.index("backup") < step4.index("edit")
    assert "restore" in step7 and "rollback" in step7


def test_mcp_registry_ce1_empty_required_field_rejected():
    reg, inv, launcher = load_repo_registry_inputs()
    bad = copy.deepcopy(reg)
    bad["servers"][0]["purpose"] = ""
    errs = validate_mcp_registry(bad, inv, launcher)
    assert any("purpose" in e for e in errs)


def test_mcp_registry_ce2_duplicate_id_rejected():
    reg, inv, launcher = load_repo_registry_inputs()
    bad = copy.deepcopy(reg)
    bad["servers"][1]["id"] = bad["servers"][0]["id"]
    errs = validate_mcp_registry(bad, inv, launcher)
    assert any("duplicate id" in e for e in errs)


def test_mcp_registry_ce3_invalid_state_or_layer_rejected():
    reg, inv, launcher = load_repo_registry_inputs()
    bad = copy.deepcopy(reg)
    bad["servers"][0]["state"] = "ENABLED"
    bad["servers"][0]["layer"] = "unknown-layer"
    errs = validate_mcp_registry(bad, inv, launcher)
    assert any("invalid state" in e for e in errs)
    assert any("invalid layer" in e for e in errs)


def test_mcp_registry_ce4_suspended_missing_recovery_or_health_check_rejected():
    reg, inv, launcher = load_repo_registry_inputs()
    bad = copy.deepcopy(reg)
    target = next(s for s in bad["servers"] if s["state"] == "SUSPENDED")
    target["recovery_steps"] = []
    target["readonly_health_check"] = ""
    errs = validate_mcp_registry(bad, inv, launcher)
    assert any("recovery_steps" in e for e in errs)
    assert any("readonly_health_check" in e for e in errs)


def test_mcp_registry_ce5_unknown_credential_ref_rejected():
    reg, inv, launcher = load_repo_registry_inputs()
    bad = copy.deepcopy(reg)
    bad["servers"][0]["credential_ref"] = "nonexistent-cred-id"
    errs = validate_mcp_registry(bad, inv, launcher)
    assert any("unknown credential_ref" in e for e in errs)


def test_mcp_registry_ce6_launcher_allowlist_or_retired_mismatch_rejected():
    reg, inv, launcher = load_repo_registry_inputs()
    bad = copy.deepcopy(reg)
    for s in bad["servers"]:
        if s["id"] == "notion-mcp-server":
            s["launcher_aliases"] = []
        if s["id"] == "google-jules":
            s["launcher_aliases"] = []
    errs = validate_mcp_registry(bad, inv, launcher)
    assert any("ALLOWED_MCP_SERVERS" in e for e in errs)
    assert any("RETIRED_MCP_SERVERS" in e for e in errs)


def test_mcp_registry_ce7_secret_shape_in_registry_rejected():
    reg, inv, launcher = load_repo_registry_inputs()
    bad = copy.deepcopy(reg)
    fake_tok = "ntn_" + "A" * 24
    bad["servers"][0]["purpose"] = f"leak {fake_tok}"
    errs = validate_mcp_registry(bad, inv, launcher)
    assert any("secret-shaped" in e for e in errs)
def test_mcp_registry_ce8_pinned_version_xor_unpinned_reason_rejected():
    reg, inv, launcher = load_repo_registry_inputs()
    bad_both = copy.deepcopy(reg)
    bad_both["servers"][0]["pinned_version"] = "1.2.3"
    bad_both["servers"][0]["unpinned_reason"] = "temporary override"
    errs_both = validate_mcp_registry(bad_both, inv, launcher)
    assert any("pinned_version or unpinned_reason" in e for e in errs_both)

    bad_none = copy.deepcopy(reg)
    bad_none["servers"][0]["pinned_version"] = None
    bad_none["servers"][0]["unpinned_reason"] = "   "
    errs_none = validate_mcp_registry(bad_none, inv, launcher)
    assert any("pinned_version or unpinned_reason" in e for e in errs_none)


def test_mcp_registry_ce9_recovery_common_steps_too_short_rejected():
    reg, inv, launcher = load_repo_registry_inputs()
    bad = copy.deepcopy(reg)
    bad["recovery_common_steps"] = bad["recovery_common_steps"][:6]
    errs = validate_mcp_registry(bad, inv, launcher)
    assert any("recovery_common_steps" in e for e in errs)


def test_mcp_registry_ce10_empty_tool_restrictions_rejected():
    reg, inv, launcher = load_repo_registry_inputs()
    bad_str = copy.deepcopy(reg)
    bad_str["servers"][0]["tool_restrictions"] = ""
    errs_str = validate_mcp_registry(bad_str, inv, launcher)
    assert any("tool_restrictions" in e for e in errs_str)

    bad_dict = copy.deepcopy(reg)
    bad_dict["servers"][0]["tool_restrictions"] = {}
    errs_dict = validate_mcp_registry(bad_dict, inv, launcher)
    assert any("tool_restrictions" in e for e in errs_dict)

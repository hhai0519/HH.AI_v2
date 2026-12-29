"""Parity guard between ADR-0027 Appendix A and secret-inventory.json (NB30)."""

import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ADR_REL = Path("docs/adr/0027-managed-secret-inventory-and-storage-policy.md")
INV_REL = Path("docs/governance/secret-inventory.json")
FIELDS = ("id", "kind", "storage_class", "target_name", "legacy_names", "target_status", "migration_owner")


def _strip_bt(text: str) -> str:
    s = text.strip()
    if len(s) >= 2 and s[0] == "`" and s[-1] == "`":
        return s[1:-1]
    return s


def parse_adr0027_appendix_a(adr_path: Path) -> list[dict]:
    lines = adr_path.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n")
    sec_starts = [i for i, ln in enumerate(lines) if ln.startswith("## 附錄 A：")]
    assert len(sec_starts) == 1, f"Expected exactly 1 Appendix A heading, got {len(sec_starts)}"
    rows: list[list[str]] = []
    for ln in lines[sec_starts[0] + 1:]:
        s = ln.strip()
        if s.startswith("## "):
            break
        if s.startswith("|"):
            rows.append([c.strip() for c in s.strip("|").split("|")])
    assert len(rows) >= 3, f"Appendix A table missing data rows: {len(rows)}"
    data_rows = rows[2:]
    entries: list[dict] = []
    for idx, cols in enumerate(data_rows, 1):
        assert len(cols) == 7, f"Appendix A row {idx} has {len(cols)} columns (expected 7): {cols}"
        entries.append({
            "id": _strip_bt(cols[0]),
            "kind": cols[1].strip(),
            "storage_class": cols[2].strip(),
            "target_name": None if cols[3].strip() == "—" else _strip_bt(cols[3]),
            "legacy_names": [] if cols[4].strip() == "—" else [_strip_bt(p) for p in cols[4].split("、") if p.strip()],
            "target_status": cols[5].strip(),
            "migration_owner": [] if cols[6].strip() == "—" else [p.strip() for p in cols[6].split("、") if p.strip()],
        })
    return entries


def load_inventory_entries(inv_path: Path) -> list[dict]:
    doc = json.loads(inv_path.read_text(encoding="utf-8"))
    assert isinstance(doc, dict) and isinstance(doc.get("entries"), list), "Invalid secret-inventory.json"
    out: list[dict] = []
    for e in doc["entries"]:
        assert isinstance(e, dict)
        out.append({k: e[k] for k in FIELDS})
    return out


def verify_parity(adr_path: Path, inv_path: Path) -> list[str]:
    adr_rows = parse_adr0027_appendix_a(adr_path)
    inv_rows = load_inventory_entries(inv_path)
    assert len(adr_rows) > 0 and len(inv_rows) > 0, "Inventory must not be empty"
    adr_ids = [r["id"] for r in adr_rows]
    inv_ids = [r["id"] for r in inv_rows]
    assert len(adr_ids) == len(set(adr_ids)), f"Duplicate IDs in Appendix A: {adr_ids}"
    assert len(inv_ids) == len(set(inv_ids)), f"Duplicate IDs in secret-inventory.json: {inv_ids}"
    assert len(adr_rows) == len(inv_rows), f"Row count mismatch: adr={len(adr_rows)} inv={len(inv_rows)}"
    assert adr_ids == inv_ids, f"ID set/order mismatch: adr={adr_ids} inv={inv_ids}"
    for i, (a, b) in enumerate(zip(adr_rows, inv_rows), 1):
        assert a == b, f"Entry mismatch at row {i} ({a['id']}): adr={a} inv={b}"
    return adr_ids


def _write_fixture(tmp_path: Path, adr_text: str, inv_obj: object) -> tuple[Path, Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    ap = tmp_path / "adr0027.md"
    ip = tmp_path / "secret-inventory.json"
    ap.write_text(adr_text, encoding="utf-8", newline="\n")
    ip.write_text(json.dumps(inv_obj, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    return ap, ip


def _sample_fixture():
    adr_text = (
        "# ADR-0027\n\n"
        "## 附錄 A：人類可讀對照（非機密）\n\n"
        "| ID | 類型 | 儲存類別 | TargetName | 舊名稱 | 目標狀態 | 遷移 owner |\n"
        "|---|---|---|---|---|---|---|\n"
        "| `alpha` | INDEPENDENT_SECRET | CREDMAN_GENERIC | `HH.AI_v2/a` | `OLD_A` | RETIRED | SEC-04 |\n"
        "| `beta` | REGISTERED_ONLY | EXTERNAL_TOOL_MANAGED | — | — | NOT_MANAGED_BY_HH_AI_V2 | — |\n\n"
        "## 2026-12-28 補充\n"
    )
    inv_obj = {
        "schema_version": 1,
        "entries": [
            {
                "id": "alpha",
                "kind": "INDEPENDENT_SECRET",
                "storage_class": "CREDMAN_GENERIC",
                "target_name": "HH.AI_v2/a",
                "legacy_names": ["OLD_A"],
                "target_status": "RETIRED",
                "migration_owner": ["SEC-04"],
            },
            {
                "id": "beta",
                "kind": "REGISTERED_ONLY",
                "storage_class": "EXTERNAL_TOOL_MANAGED",
                "target_name": None,
                "legacy_names": [],
                "target_status": "NOT_MANAGED_BY_HH_AI_V2",
                "migration_owner": [],
            },
        ],
    }
    return adr_text, inv_obj


def test_secret_inventory_parity_repo_live():
    ids = verify_parity(REPO_ROOT / ADR_REL, REPO_ROOT / INV_REL)
    assert len(ids) > 0 and len(ids) == len(set(ids))


def test_secret_inventory_parity_synthetic_pass_and_negatives(tmp_path: Path):
    adr_text, inv_obj = _sample_fixture()
    ap, ip = _write_fixture(tmp_path / "ok", adr_text, inv_obj)
    assert verify_parity(ap, ip) == ["alpha", "beta"]

    # 1. status drift
    inv_drift = json.loads(json.dumps(inv_obj))
    inv_drift["entries"][0]["target_status"] = "IMPLEMENTED_SUSPENDED"
    ap1, ip1 = _write_fixture(tmp_path / "drift", adr_text, inv_drift)
    with pytest.raises(AssertionError, match="Entry mismatch"):
        verify_parity(ap1, ip1)

    # 2. missing row
    inv_miss = {"schema_version": 1, "entries": [inv_obj["entries"][0]]}
    ap2, ip2 = _write_fixture(tmp_path / "miss", adr_text, inv_miss)
    with pytest.raises(AssertionError, match="Row count mismatch"):
        verify_parity(ap2, ip2)

    # 3. extra row
    inv_extra = json.loads(json.dumps(inv_obj))
    extra = dict(inv_extra["entries"][1], id="gamma")
    inv_extra["entries"].append(extra)
    ap3, ip3 = _write_fixture(tmp_path / "extra", adr_text, inv_extra)
    with pytest.raises(AssertionError, match="Row count mismatch"):
        verify_parity(ap3, ip3)

    # 4. duplicate id
    inv_dup = {"schema_version": 1, "entries": [inv_obj["entries"][0], dict(inv_obj["entries"][0])]}
    ap4, ip4 = _write_fixture(tmp_path / "dup", adr_text, inv_dup)
    with pytest.raises(AssertionError, match="Duplicate IDs"):
        verify_parity(ap4, ip4)

    # 5. swapped order
    inv_swap = {"schema_version": 1, "entries": [inv_obj["entries"][1], inv_obj["entries"][0]]}
    ap5, ip5 = _write_fixture(tmp_path / "swap", adr_text, inv_swap)
    with pytest.raises(AssertionError, match="ID set/order mismatch"):
        verify_parity(ap5, ip5)

    # 6. missing Appendix A heading
    ap6, ip6 = _write_fixture(tmp_path / "no_sec", "# ADR-0027\n\nno appendix\n", inv_obj)
    with pytest.raises(AssertionError, match="Appendix A heading"):
        verify_parity(ap6, ip6)

    # 7. wrong column count
    bad_cols = adr_text.replace("| `alpha` | INDEPENDENT_SECRET | CREDMAN_GENERIC | `HH.AI_v2/a` | `OLD_A` | RETIRED | SEC-04 |", "| `alpha` | ONLY_TWO |")
    ap7, ip7 = _write_fixture(tmp_path / "bad_cols", bad_cols, inv_obj)
    with pytest.raises(AssertionError, match="columns"):
        verify_parity(ap7, ip7)

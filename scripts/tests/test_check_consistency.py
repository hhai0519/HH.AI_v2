import os
import sys
import json
import shutil
import pytest
import re
import subprocess
import hashlib

# Ensure scripts dir is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from check_consistency import (
    check_3_markdown_links,
    check_8_taskboard_head,
    check_8_taskboard_metadata_purity,
    check_9_handover_head,
    check_10_section_refs,
    check_11_selftest_correspondence,
    check_12_audit_log_cadence,
    check_13_trailing_newline,
    check_14_simplified_chinese,
    check_15_context_conflict,
    check_16_exec_log_cadence,
    check_19_utf8_bom,
    check_20_markdown_table_continuity,
    check_21_secret_leak_guard,
    check_22_ci_supply_chain,
    check_24_active_state_projection_guard,
    check_25_mechanical_governance_v1_guard,
    check_26_plan_actual_evidence_integrity,
    check_30_taskboard_single_line_markers,
    check_31_s1_registry_guard,
    check_32_taskboard_row_length_guard,
    parse_macro_audit_verdict,
)


def _setup_check_9_env(tmp_path, checkpoint_hash, audit_rows, bl_extra=""):
    docs = tmp_path / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    bl = docs / "refactor-backlog.md"
    bl.write_text(
        f"### 5.1 上一批狀態\n\n上次核對通過的 HEAD：{checkpoint_hash}\n{bl_extra}\n### 5.2 待辦\n",
        encoding="utf-8",
    )

    al_lines = [
        "# 自我審查檢查點紀錄\n",
        "| 批次 commit | 日期 | 觸發條款 | 結論摘要 | 失效檢討 |",
        "|---|---|---|---|---|",
        "| BOOTSTRAP | 2026-09-02 | §4.1-1 | 初始紀錄 | — |",
    ]
    for c_hash, summary in audit_rows:
        al_lines.append(f"| {c_hash} | 2026-09-12 | §4.1-1 | {summary} | — |")
    al_lines.append("\n## CI 歷史事故歸檔專區\n")
    al = docs / "AUDIT-LOG.md"
    al.write_text("\n".join(al_lines), encoding="utf-8")


# ---------------------------------------------------------------------------
# CHECK 8 Tests: TASKBOARD Metadata Purity
# ---------------------------------------------------------------------------

def _make_taskboard_content(
    last_updated="**最後更新**：2026-09-22，活動看板狀態請參見 NEXT_WORK 與 NEXT_SLICE。",
    next_work="**NEXT_WORK**：G-90",
    active_macro_auditor="**ACTIVE_MACRO_AUDITOR**：GPT 代理審查官（使用者授權）",
    tasks=None,
):
    if tasks is None:
        tasks = [
            ("G-90", "待辦", "Synthetic active task"),
            ("G-91", "已完成", "Synthetic completed task"),
            ("G-92", "可封存", "Synthetic archivable task"),
        ]
    rows = ["# 看板", last_updated]
    if active_macro_auditor is not None:
        rows.append(active_macro_auditor)
    if next_work is not None:
        rows.append(next_work)
    rows.append("")
    rows.append("| ID | 狀態 | 項目 | 備註 |")
    rows.append("|---|---|---|---|")
    for tid, st, desc in tasks:
        rows.append(f"| {tid} | {st} | {desc} | — |")
    rows.append("")
    return "\n".join(rows)


def test_check_8_taskboard_metadata_purity_pass(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tb.write_text(_make_taskboard_content(), encoding="utf-8")
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) == 0
    assert any("NEXT_WORK = G-90" in i for i in infos)


def test_check_8_pass_active_status_in_progress(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tasks = [
        ("G-90", "進行中", "Synthetic active task in progress"),
        ("G-91", "已完成", "Synthetic completed task"),
    ]
    tb.write_text(_make_taskboard_content(tasks=tasks), encoding="utf-8")
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) == 0
    assert any("NEXT_WORK = G-90 (狀態: 進行中)" in i for i in infos)


def test_check_8_pass_active_status_pending_decision(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tasks = [
        ("G-90", "待裁決", "Synthetic active task pending decision"),
        ("G-91", "已完成", "Synthetic completed task"),
    ]
    tb.write_text(_make_taskboard_content(tasks=tasks), encoding="utf-8")
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) == 0
    assert any("NEXT_WORK = G-90 (狀態: 待裁決)" in i for i in infos)


def test_check_8_fail_illegal_task_namespace_even_with_matching_row(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tasks = [
        ("X-01", "待辦", "Synthetic task with non-A-G namespace"),
    ]
    tb.write_text(
        _make_taskboard_content(next_work="**NEXT_WORK**：X-01", tasks=tasks),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1
    assert any("只能為合法 task ID" in f for f in fails)


def test_check_8_fail_unknown_status(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tasks = [
        ("G-90", "未知狀態", "Synthetic task with invalid status"),
    ]
    tb.write_text(
        _make_taskboard_content(next_work="**NEXT_WORK**：G-90", tasks=tasks),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1
    assert any("目標任務狀態不合法" in f for f in fails)


def test_check_8_taskboard_metadata_purity_fail_sha_duplication(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tb.write_text(
        _make_taskboard_content(last_updated="**最後更新**：2026-09-12，HEAD `08e6bbc` 之後"),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1
    assert any("HEAD 關鍵字" in f or "commit hash" in f for f in fails)


def test_check_8_taskboard_metadata_purity_fail_commit_checkpoint_range(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tb.write_text(
        _make_taskboard_content(last_updated="**最後更新**：2026-09-12，checkpoint 34babd5..HEAD"),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1


def test_check_8_taskboard_metadata_purity_fail_missing_date(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tb.write_text(
        _make_taskboard_content(last_updated="**最後更新**：B-58 Recovery R1 進行中"),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1
    assert any("缺少有效日期" in f for f in fails)


def test_check_8_taskboard_metadata_purity_fail_missing_desc(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tb.write_text(
        _make_taskboard_content(last_updated="**最後更新**：2026-09-12"),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1
    assert any("缺少工作階段或當前狀態描述" in f for f in fails)


def test_check_8_fail_missing_next_work_marker(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tb.write_text(
        _make_taskboard_content(next_work=None),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1
    assert any("未找到『NEXT_WORK』標記" in f for f in fails)


def test_check_8_fail_duplicate_next_work_marker(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    content = _make_taskboard_content(next_work="**NEXT_WORK**：G-90\n**NEXT_WORK**：G-91")
    tb.write_text(content, encoding="utf-8")
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1
    assert any("找到多個『NEXT_WORK』標記" in f for f in fails)


def test_check_8_pass_narrative_text_mentioning_next_work(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    content = (
        "# 看板\n"
        "**最後更新**：2026-09-22，活動看板狀態請參見 NEXT_WORK 與 NEXT_SLICE。\n"
        "**ACTIVE_MACRO_AUDITOR**：GPT 代理審查官（使用者授權）\n"
        "**NEXT_WORK**：G-90\n\n"
        "> 請讀 `**NEXT_WORK**` pointer\n"
        "文件說明 **NEXT_WORK**：由 TASKBOARD 管理\n\n"
        "| ID | 狀態 | 項目 | 備註 |\n"
        "|---|---|---|---|\n"
        "| G-90 | 待辦 | Synthetic active task | 說明文字包含 **NEXT_WORK**：G-90 |\n"
    )
    tb.write_text(content, encoding="utf-8")
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) == 0
    assert any("NEXT_WORK = G-90" in i for i in infos)


def test_check_8_fail_nonexistent_task_id(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tb.write_text(
        _make_taskboard_content(next_work="**NEXT_WORK**：G-99"),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1
    assert any("指向不存在的任務 ID" in f for f in fails)


def test_check_8_fail_points_to_completed(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tb.write_text(
        _make_taskboard_content(next_work="**NEXT_WORK**：G-91"),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1
    assert any("目標任務狀態不合法" in f for f in fails)


def test_check_8_fail_points_to_archivable(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tb.write_text(
        _make_taskboard_content(next_work="**NEXT_WORK**：G-92"),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1
    assert any("目標任務狀態不合法" in f for f in fails)


def test_check_8_fail_none_with_active_work(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tb.write_text(
        _make_taskboard_content(next_work="**NEXT_WORK**：NONE"),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1
    assert any("NEXT_WORK 為 NONE 但任務看板仍存在 active work" in f for f in fails)


def test_check_8_none_without_active_work_pass(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tasks_all_done = [
        ("G-91", "已完成", "All done"),
        ("G-92", "可封存", "All archivable"),
    ]
    tb.write_text(
        _make_taskboard_content(next_work="**NEXT_WORK**：NONE", tasks=tasks_all_done),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) == 0
    assert any("NEXT_WORK = NONE" in i for i in infos)


def test_check_8_fail_pointer_contains_git_truth(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tb.write_text(
        _make_taskboard_content(next_work="**NEXT_WORK**：HEAD `1234567`"),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1
    assert any("HEAD" in f or "commit" in f for f in fails)


def test_check_8_active_macro_auditor_pass(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tb.write_text(
        _make_taskboard_content(active_macro_auditor="**ACTIVE_MACRO_AUDITOR**：GPT 代理審查官（使用者授權）"),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) == 0
    assert any("ACTIVE_MACRO_AUDITOR = GPT 代理審查官（使用者授權）" in i for i in infos)


def test_check_8_fail_missing_active_macro_auditor(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tb.write_text(
        _make_taskboard_content(active_macro_auditor=None),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1
    assert any("未找到『ACTIVE_MACRO_AUDITOR』標記" in f for f in fails)


def test_check_8_fail_duplicate_active_macro_auditor(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    dup = "**ACTIVE_MACRO_AUDITOR**：Reviewer A\n**ACTIVE_MACRO_AUDITOR**：Reviewer B"
    tb.write_text(
        _make_taskboard_content(active_macro_auditor=dup),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1
    assert any("找到多個『ACTIVE_MACRO_AUDITOR』標記" in f for f in fails)


def test_check_8_fail_empty_active_macro_auditor(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tb.write_text(
        _make_taskboard_content(active_macro_auditor="**ACTIVE_MACRO_AUDITOR**："),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1
    assert any("『ACTIVE_MACRO_AUDITOR』標記值不得為空" in f for f in fails)


@pytest.mark.parametrize("bad_value,expected_err", [
    ("**ACTIVE_MACRO_AUDITOR**：HEAD Reviewer", "不得包含 HEAD 關鍵字"),
    ("**ACTIVE_MACRO_AUDITOR**：checkpoint reviewer", "不得包含 checkpoint/commit 關鍵字"),
    ("**ACTIVE_MACRO_AUDITOR**：commit reviewer", "不得包含 checkpoint/commit 關鍵字"),
    ("**ACTIVE_MACRO_AUDITOR**：Reviewer range 1234..5678", "不得包含 commit range (..)"),
    ("**ACTIVE_MACRO_AUDITOR**：Reviewer Run #12345", "不得包含 CI run ID"),
    ("**ACTIVE_MACRO_AUDITOR**：Reviewer `e8fdb7479311b44c2c25022aab3fdf068a7b3d4f`", "不得保存 Git commit hash"),
])
def test_check_8_fail_active_macro_auditor_git_truth_contamination(tmp_path, bad_value, expected_err):
    docs = tmp_path / "docs"
    docs.mkdir()
    tb = docs / "TASKBOARD.md"
    tb.write_text(
        _make_taskboard_content(active_macro_auditor=bad_value),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert len(fails) >= 1
    assert any(expected_err in f for f in fails)


# ---------------------------------------------------------------------------
# CHECK 9 Tests: Semantic Authority & Pending Range Generalization
# ---------------------------------------------------------------------------

def test_check_9_shape_a_head_equals_checkpoint_pass(tmp_path):
    _setup_check_9_env(
        tmp_path,
        checkpoint_hash="a111111",
        audit_rows=[("a111111", "**核對通過**。Macro PASS")],
    )
    ancestry = ["a111111", "a000000"]
    fails, infos = check_9_handover_head(str(tmp_path), git_ancestry=ancestry)
    assert len(fails) == 0


def test_check_9_shape_b_one_pending_commit_pass(tmp_path):
    _setup_check_9_env(
        tmp_path,
        checkpoint_hash="a111111",
        audit_rows=[("a111111", "**核對通過**。Macro PASS")],
    )
    ancestry = ["b222222", "a111111", "a000000"]
    fails, infos = check_9_handover_head(str(tmp_path), git_ancestry=ancestry)
    assert len(fails) == 0
    assert any("pending commits in range: 1" in info for info in infos)


def test_check_9_shape_c_multi_pending_commits_pass(tmp_path):
    # Proves no fixed N threshold assumption (testing 6 pending commits)
    _setup_check_9_env(
        tmp_path,
        checkpoint_hash="a111111",
        audit_rows=[("a111111", "**核對通過**。Macro PASS")],
    )
    ancestry = [
        "p000006", "p000005", "p000004", "p000003", "p000002", "p000001",
        "a111111", "a000000"
    ]
    fails, infos = check_9_handover_head(str(tmp_path), git_ancestry=ancestry)
    assert len(fails) == 0
    assert any("pending commits in range: 6" in info for info in infos)


def test_check_9_shape_d_checkpoint_row_not_pass_fail(tmp_path):
    _setup_check_9_env(
        tmp_path,
        checkpoint_hash="d111111",
        audit_rows=[
            ("a111111", "**核對通過**。Macro PASS"),
            ("d111111", "**Machine PASS / 語意審計待微修（NEEDS MICRO-FIX）**"),
        ],
    )
    ancestry = ["d111111", "a111111", "a000000"]
    fails, infos = check_9_handover_head(str(tmp_path), git_ancestry=ancestry)
    assert len(fails) >= 1
    assert any("結論非 Macro PASS" in f for f in fails)


def test_check_9_shape_e_stale_checkpoint_when_newer_pass_exists_fail(tmp_path):
    _setup_check_9_env(
        tmp_path,
        checkpoint_hash="a111111",
        audit_rows=[
            ("a111111", "**核對通過**。Macro PASS"),
            ("e222222", "**核對通過**。Macro PASS"),
        ],
    )
    ancestry = ["p000001", "e222222", "a111111", "a000000"]
    fails, infos = check_9_handover_head(str(tmp_path), git_ancestry=ancestry)
    assert len(fails) >= 1
    assert any("已過期" in f and "e222222" in f for f in fails)


def test_check_9_shape_f_checkpoint_not_ancestor_fail(tmp_path):
    _setup_check_9_env(
        tmp_path,
        checkpoint_hash="f999999",
        audit_rows=[("f999999", "**核對通過**。Macro PASS")],
    )
    ancestry = ["p000002", "p000001", "a111111", "a000000"]
    fails, infos = check_9_handover_head(str(tmp_path), git_ancestry=ancestry)
    assert len(fails) >= 1
    assert any("不存在於當前 Git 歷史或非 HEAD 的祖先 commit" in f for f in fails)


def test_check_9_shape_g_candidate_self_without_pass_fail(tmp_path):
    _setup_check_9_env(
        tmp_path,
        checkpoint_hash="c777777",
        audit_rows=[("a111111", "**核對通過**。Macro PASS")],
    )
    ancestry = ["c777777", "a111111", "a000000"]
    fails, infos = check_9_handover_head(str(tmp_path), git_ancestry=ancestry)
    assert len(fails) >= 1
    assert any("未找到審查紀錄" in f or "未經 Macro PASS 裁決" in f for f in fails)


def test_check_9_as_if_committed_mode_pass(tmp_path):
    _setup_check_9_env(
        tmp_path,
        checkpoint_hash="a111111",
        audit_rows=[("a111111", "**核對通過**。Macro PASS")],
    )
    fails, infos = check_9_handover_head(
        str(tmp_path),
        git_head="candidate",
        git_prev="a111111",
        git_prev2="a000000",
        as_if_committed=True,
    )
    assert len(fails) == 0


def test_check_9_as_if_committed_candidate_self_fail(tmp_path):
    _setup_check_9_env(
        tmp_path,
        checkpoint_hash="candidate",
        audit_rows=[("a111111", "**核對通過**。Macro PASS")],
    )
    fails, infos = check_9_handover_head(
        str(tmp_path),
        git_head="candidate",
        git_prev="a111111",
        as_if_committed=True,
    )
    assert len(fails) >= 1
    assert any("不得為 candidate 自己" in f for f in fails)


def test_check_9_structured_verdict_parser_positive_and_negative_controls():
    """
    CHECK 9 Anchored Structured Verdict Parser controls (B-109 M2 §28 & §29):
    A. summary begins with 核對不通過 but contains candidate PASS -> rejects (is_pass False)
    B. summary begins with 核對不通過 but contains ALL 5 GATES PASSED -> rejects (is_pass False)
    C. canonical **核對通過... -> accepts (is_pass True)
    D. historical **核對通過** -> accepts (is_pass True)
    E. plain text with 'pass' without canonical prefix -> rejects (is_pass False)
    F. **Machine PASS / Macro HOLD -> rejects (is_pass False)
    """
    # Positive controls
    ok, v = parse_macro_audit_verdict("**核對通過。All gates passed")
    assert ok is True
    assert v == "PASS"

    ok, v = parse_macro_audit_verdict("**核對通過**")
    assert ok is True
    assert v == "PASS"

    ok, v = parse_macro_audit_verdict("**核對通過（MACRO AUDIT = PASS / B-104 FINAL CLOSURE ACCEPTED）**")
    assert ok is True
    assert v == "PASS"

    ok, v = parse_macro_audit_verdict("核對通過：selftest E15-E17")
    assert ok is True
    assert v == "PASS"

    ok, v = parse_macro_audit_verdict("核對批 F 通過")
    assert ok is True
    assert v == "PASS"

    # Negative controls
    # A: starts with 核對不通過 but contains candidate PASS
    ok, v = parse_macro_audit_verdict("**核對不通過**：candidate PASS verified locally")
    assert ok is False

    # B: starts with 核對不通過 but contains ALL 5 GATES PASSED
    ok, v = parse_macro_audit_verdict("**核對不通過**。ALL 5 GATES PASSED but material finding found")
    assert ok is False

    # E: plain text with 'pass' without canonical prefix
    ok, v = parse_macro_audit_verdict("This commit had technical pass on unit tests")
    assert ok is False

    # F: Machine PASS / Macro HOLD
    ok, v = parse_macro_audit_verdict("**Machine PASS / Macro HOLD（待微修 / HOLD — B-99 A1 repair）**")
    assert ok is False

    # Additional negative
    ok, v = parse_macro_audit_verdict("**HOLD: Needs review**")
    assert ok is False

    ok, v = parse_macro_audit_verdict("**NEEDS MICRO-FIX**")
    assert ok is False


def test_check_9_hold_row_with_trailing_pass_fails(tmp_path):
    """Integration: CHECK 9 rejects checkpoint row that has HOLD prefix with trailing PASS."""
    _setup_check_9_env(
        tmp_path,
        checkpoint_hash="d111111",
        audit_rows=[
            ("a111111", "**核對通過**。Macro PASS"),
            ("d111111", "**核對不通過**：candidate PASS on machine tests / ALL 5 GATES PASSED"),
        ],
    )
    ancestry = ["d111111", "a111111", "a000000"]
    fails, infos = check_9_handover_head(str(tmp_path), git_ancestry=ancestry)
    assert len(fails) >= 1
    assert any("結論非 Macro PASS" in f for f in fails)



def test_check_10_section_refs_pass(tmp_path):
    rules = tmp_path / ".agents" / "rules"
    rules.mkdir(parents=True)
    rule_file = rules / "test-rule.md"
    rule_file.write_text("# 1. 定義\n## 1.1 子項目\n見 §1.1。\n", encoding="utf-8")
    fails, infos = check_10_section_refs(str(tmp_path))
    assert len(fails) == 0


def test_check_10_section_refs_fail(tmp_path):
    rules = tmp_path / ".agents" / "rules"
    rules.mkdir(parents=True)
    rule_file = rules / "test-rule.md"
    rule_file.write_text("# 1. 定義\n## 1.1 子項目\n見 §9.9。\n", encoding="utf-8")
    fails, infos = check_10_section_refs(str(tmp_path))
    assert len(fails) == 1
    assert "找不到章節標題: §9.9" in fails[0]


def test_check_11_selftest_correspondence_pass(tmp_path):
    claude = tmp_path / ".claude" / "rules"
    claude.mkdir(parents=True)
    proto = claude / "auditor-protocol.md"
    selftest = claude / "auditor-selftest.md"
    proto.write_text(
        "### 6.1 每份提示詞的必備要素\n"
        "1. 宣告\n"
        "8. **有包含「更新交接區」、「更新 `docs/TASKBOARD.md`」與「更新 `docs/AUDIT-LOG.md`」三項？**\n"
        "### 6.2 其他\n",
        encoding="utf-8"
    )
    selftest.write_text(
        "## E. 交付\n"
        "- [ ] E1 宣告（§6.1-1）\n"
        "- [ ] E8 **包含更新交接區、docs/TASKBOARD.md與docs/AUDIT-LOG.md**（§6.1-8）\n"
        "## F. 結尾\n",
        encoding="utf-8"
    )
    fails, infos = check_11_selftest_correspondence(str(tmp_path))
    assert len(fails) == 0


def test_check_11_selftest_correspondence_fail_missing_item(tmp_path):
    claude = tmp_path / ".claude" / "rules"
    claude.mkdir(parents=True)
    proto = claude / "auditor-protocol.md"
    selftest = claude / "auditor-selftest.md"
    proto.write_text(
        "### 6.1 每份提示詞的必備要素\n"
        "1. 宣告\n"
        "2. 行數比對\n"
        "### 6.2 其他\n",
        encoding="utf-8"
    )
    selftest.write_text(
        "## E. 交付\n"
        "- [ ] E1 宣告（§6.1-1）\n"
        "## F. 結尾\n",
        encoding="utf-8"
    )
    fails, infos = check_11_selftest_correspondence(str(tmp_path))
    assert len(fails) == 1
    assert "§6.1 第 2 項在 auditor-selftest.md E 節中無對應項目" in fails[0]


def test_check_11_selftest_correspondence_fail_audit_log_missing(tmp_path):
    # Reproduces the 6th occurrence of the defect
    claude = tmp_path / ".claude" / "rules"
    claude.mkdir(parents=True)
    proto = claude / "auditor-protocol.md"
    selftest = claude / "auditor-selftest.md"
    proto.write_text(
        "### 6.1 每份提示詞的必備要素\n"
        "8. **有包含「更新交接區」、「更新 `docs/TASKBOARD.md`」與「更新 `docs/AUDIT-LOG.md`」三項？**\n"
        "### 6.2 其他\n",
        encoding="utf-8"
    )
    selftest.write_text(
        "## E. 交付\n"
        "- [ ] E8 **有包含「更新交接區」與「更新 `docs/TASKBOARD.md`」兩項？**（§6.1-8）\n"
        "## F. 結尾\n",
        encoding="utf-8"
    )
    fails, infos = check_11_selftest_correspondence(str(tmp_path))
    assert len(fails) == 1
    assert "E8 缺少 AUDIT-LOG 更新項目" in fails[0]


def test_check_12_audit_log_bootstrap_pass(tmp_path):
    # A. BOOTSTRAP only -> PASS
    docs = tmp_path / "docs"
    docs.mkdir()
    al = docs / "AUDIT-LOG.md"
    al.write_text("| BOOTSTRAP | 2026-08-25 | 初始 | 啟動 |\n", encoding="utf-8")
    fails, infos = check_12_audit_log_cadence(str(tmp_path), git_ancestry=["c1", "c0"])
    assert len(fails) == 0
    assert any("BOOTSTRAP" in i for i in infos)


def test_check_12_audit_log_distance_1_pass(tmp_path):
    # B. latest audit commit = HEAD ancestor, pending distance = 1 -> PASS
    docs = tmp_path / "docs"
    docs.mkdir()
    al = docs / "AUDIT-LOG.md"
    al.write_text("| 08e6bbc | 2026-09-02 | §4.1-1 | 通過 | 備註 |\n", encoding="utf-8")
    fails, infos = check_12_audit_log_cadence(str(tmp_path), git_ancestry=["head123", "08e6bbc", "root000"])
    assert len(fails) == 0
    assert any("AUDIT-LOG latest reviewed commit: 08e6bbc" in i for i in infos)
    assert any("pending commits since latest review: 1" in i for i in infos)


def test_check_12_audit_log_multi_pending_pass(tmp_path):
    # C. latest audit commit = HEAD ancestor, pending distance > 1 (e.g. 4 pending commits) -> PASS
    docs = tmp_path / "docs"
    docs.mkdir()
    al = docs / "AUDIT-LOG.md"
    al.write_text("| 08e6bbc | 2026-09-02 | §4.1-1 | 通過 | 備註 |\n", encoding="utf-8")
    # Synthetic ancestry representing 4 pending repair commits in M3 cycles
    ancestry = ["c4_repair", "c3_repair", "c2_repair", "c1_impl", "08e6bbc", "root000"]
    fails, infos = check_12_audit_log_cadence(str(tmp_path), git_ancestry=ancestry)
    assert len(fails) == 0
    assert any("pending commits since latest review: 4" in i for i in infos)


def test_check_12_audit_log_ghost_history_fail(tmp_path):
    # D. latest AUDIT-LOG hash not in HEAD ancestry -> FAIL
    docs = tmp_path / "docs"
    docs.mkdir()
    al = docs / "AUDIT-LOG.md"
    al.write_text("| 08e6bbc | 2026-09-02 | §4.1-1 | 通過 | 備註 |\n", encoding="utf-8")
    fails, infos = check_12_audit_log_cadence(str(tmp_path), git_ancestry=["c3_other", "c2_other", "c1_other"])
    assert len(fails) == 1
    assert "不存在於目前 Git HEAD 歷史" in fails[0]


def test_check_12_audit_log_missing_file_fail(tmp_path):
    # E. AUDIT-LOG 缺失 -> FAIL
    fails, infos = check_12_audit_log_cadence(str(tmp_path))
    assert len(fails) == 1
    assert "檔案不存在" in fails[0]


def test_check_12_audit_log_no_valid_row_fail(tmp_path):
    # F. AUDIT-LOG 無合法 row -> FAIL
    docs = tmp_path / "docs"
    docs.mkdir()
    al = docs / "AUDIT-LOG.md"
    al.write_text("# 僅有標題\n無任何表格列\n", encoding="utf-8")
    fails, infos = check_12_audit_log_cadence(str(tmp_path))
    assert len(fails) == 1
    assert "未找到自我審查檢查點紀錄列" in fails[0]


def test_check_13_trailing_newline_pass(tmp_path):
    f = tmp_path / "test.md"
    f.write_bytes(b"# Test\n")
    fails, infos = check_13_trailing_newline(str(tmp_path), strict=True)
    assert len(fails) == 0


def test_check_13_trailing_newline_fail_strict(tmp_path):
    f = tmp_path / "test.md"
    f.write_bytes(b"# Test")
    fails, infos = check_13_trailing_newline(str(tmp_path), strict=True)
    assert len(fails) == 1
    assert "檔尾缺少換行符" in fails[0]


def test_check_13_trailing_newline_info_loose(tmp_path):
    f = tmp_path / "test.md"
    f.write_bytes(b"# Test")
    fails, infos = check_13_trailing_newline(str(tmp_path), strict=False)
    assert len(fails) == 0
    assert len(infos) == 1


def test_check_14_simplified_chinese_pass(tmp_path):
    f = tmp_path / "test.md"
    f.write_text("這是繁體中文測試內容。\n", encoding="utf-8")
    fails, infos = check_14_simplified_chinese(str(tmp_path))
    assert len(fails) == 0


def test_check_14_simplified_chinese_fail(tmp_path):
    f = tmp_path / "test.md"
    f.write_text("这是簡體字測試。\n", encoding="utf-8")
    fails, infos = check_14_simplified_chinese(str(tmp_path))
    assert len(fails) == 1
    assert "包含簡體字" in fails[0]


def test_check_14_u987b_actual_reported_variants_fail(tmp_path):
    # Regression: G4 user-reported leak was a single simplified glyph U+987B.
    for i, sample in enumerate(("须", "请须检查", "简体：请须检查", "請须檢查。")):
        f = tmp_path / f"sample{i}.md"
        f.write_text(sample + "\n", encoding="utf-8")
        failures, _ = check_14_simplified_chinese(str(tmp_path))
        assert any("须" in item for item in failures), sample
        f.unlink()


def test_check_14_traditional_equivalent_remains_allowed(tmp_path):
    f = tmp_path / "sample.md"
    f.write_text("請須檢查。\n", encoding="utf-8")
    failures, _ = check_14_simplified_chinese(str(tmp_path))
    assert failures == []


def test_check_14_u987b_backlog_plain_text_fails(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "refactor-backlog.md").write_text("一般正文须辦理\n", encoding="utf-8")
    failures, _ = check_14_simplified_chinese(str(tmp_path))
    assert len(failures) == 1
    assert "须" in failures[0]


def test_check_14_simplified_chinese_allowed_exception(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    f = docs / "refactor-backlog.md"
    f.write_text("簡體字歷史說明：引用原字形「这个」測試。\n", encoding="utf-8")
    fails, infos = check_14_simplified_chinese(str(tmp_path))
    assert len(fails) == 0
    assert len(infos) == 1
    assert "歷史紀錄引用例外" in infos[0]


def test_check_14_simplified_chinese_in_backlog_plain_text_fail(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    f = docs / "refactor-backlog.md"
    f.write_text("一般正文出現这个未標註說明的文字。\n", encoding="utf-8")
    fails, infos = check_14_simplified_chinese(str(tmp_path))
    assert len(fails) == 1
    assert "包含簡體字" in fails[0]
    assert "个" in fails[0] and "这" in fails[0]


def test_check_15_context_conflict_pass(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    bl = docs / "refactor-backlog.md"
    bl.write_text(
        "### 5.1 上一批狀態\n\n"
        "- `0213568`（治理機械化：擴充至 15 項、63 個測試）\n"
        "  已於 2026-09-04 由審計官核對通過：7 檔異動、零夾帶。\n"
        "- `a1b2c3d`（下一批）已執行，\n"
        "  **尚待審計官核對**，見 §5.4。\n\n"
        "### 5.2 待辦\n",
        encoding="utf-8",
    )
    fails, infos = check_15_context_conflict(str(tmp_path))
    assert len(fails) == 0
    assert any("無交集" in i for i in infos)


def test_check_15_context_conflict_fail(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    bl = docs / "refactor-backlog.md"
    bl.write_text(
        "### 5.1 上一批狀態\n\n"
        "- `0213568`（治理機械化：擴充至 15 項、63 個測試）\n"
        "  已於 2026-09-04 由審計官核對通過：7 檔異動、零夾帶。\n"
        "- `0213568`（同一批）已執行，\n"
        "  **尚待審計官核對**，見 §5.4。\n\n"
        "### 5.2 待辦\n",
        encoding="utf-8",
    )
    fails, infos = check_15_context_conflict(str(tmp_path))
    assert len(fails) == 1
    assert "同時被描述為「已核對通過」與「尚待核對」" in fails[0]


def test_check_15_context_conflict_boundary_no_section(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    bl = docs / "refactor-backlog.md"
    bl.write_text("# 標題\n\n無交接區內容\n", encoding="utf-8")
    fails, infos = check_15_context_conflict(str(tmp_path))
    assert len(fails) == 0
    assert any("找不到交接區 §5.1 區段" in i for i in infos)
def test_check_16_exec_log_cadence_pass(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    el = docs / "EXEC-LOG.md"
    el.write_text("| 08e6bbc | 2026-09-02 | §3 | 通過 | 無 |\n", encoding="utf-8")
    fails, infos = check_16_exec_log_cadence(str(tmp_path), git_count=1)
    assert len(fails) == 0


def test_check_16_exec_log_cadence_ancestor_pass(tmp_path):
    """ancestor + permitted lag -> PASS"""
    docs = tmp_path / "docs"
    docs.mkdir()
    el = docs / "EXEC-LOG.md"
    el.write_text("| 13247f8cf2b01fa9bef0d15c67dde0d91211e752 | 2026-09-19 | §3 | 通過 | 無 |\n", encoding="utf-8")
    fails, infos = check_16_exec_log_cadence(str(tmp_path), git_count=1, git_is_ancestor=True)
    assert len(fails) == 0
    assert any("lag=1" in i for i in infos)


def test_check_16_exec_log_cadence_non_ancestor_fail(tmp_path):
    """non-ancestor -> FAIL closed with merge-base failure"""
    docs = tmp_path / "docs"
    docs.mkdir()
    el = docs / "EXEC-LOG.md"
    el.write_text("| 13247f8cf2b01fa9bef0d15c67dde0d91211e752 | 2026-09-19 | §3 | 通過 | 無 |\n", encoding="utf-8")
    fails, infos = check_16_exec_log_cadence(str(tmp_path), git_count=1, git_is_ancestor=False)
    assert len(fails) >= 1
    assert "git merge-base --is-ancestor 失敗" in fails[0]


def test_check_16_exec_log_cadence_fail(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    el = docs / "EXEC-LOG.md"
    el.write_text("| 08e6bbc | 2026-09-02 | §3 | 通過 | 無 |\n", encoding="utf-8")
    fails, infos = check_16_exec_log_cadence(str(tmp_path), git_count=2)
    assert len(fails) == 1
    assert "落後 HEAD 2 個 commit" in fails[0]


def test_check_16_exec_log_cadence_malformed_hash_fail_closed(tmp_path):
    """malformed/missing hash -> fail closed"""
    docs = tmp_path / "docs"
    docs.mkdir()
    el = docs / "EXEC-LOG.md"
    # Malformed non-hex string
    el.write_text("| NOT_A_VALID_HASH | 2026-09-19 | §3 | 通過 | 無 |\n", encoding="utf-8")
    fails, infos = check_16_exec_log_cadence(str(tmp_path), git_count=1, git_is_ancestor=True)
    assert len(fails) >= 1
    assert "格式不合法或缺失" in fails[0]

    # Too short hash
    el.write_text("| 12345 | 2026-09-19 | §3 | 通過 | 無 |\n", encoding="utf-8")
    fails, infos = check_16_exec_log_cadence(str(tmp_path), git_count=1, git_is_ancestor=True)
    assert len(fails) >= 1
    assert "格式不合法或缺失" in fails[0]


def test_check_16_exec_log_cadence_bootstrap(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    el = docs / "EXEC-LOG.md"
    el.write_text("| BOOTSTRAP | 2026-09-05 | 初始 | 啟動 | 無 |\n", encoding="utf-8")
    fails, infos = check_16_exec_log_cadence(str(tmp_path), git_count=10)
    assert len(fails) == 0
    assert any("BOOTSTRAP" in i for i in infos)


def test_check_16_exec_log_cadence_synthetic_base_plus_candidate_child(tmp_path):
    """synthetic: 13247f8 base + one candidate child -> ancestor true / lag 1"""
    import subprocess
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "tester@example.com"], cwd=repo_dir, check=True, capture_output=True)

    f1 = repo_dir / "init.txt"
    f1.write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "init.txt"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "base commit"], cwd=repo_dir, check=True, capture_output=True)
    base_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo_dir, capture_output=True, text=True, check=True).stdout.strip()

    (repo_dir / "docs").mkdir(parents=True)
    el = repo_dir / "docs" / "EXEC-LOG.md"
    el.write_text(f"| {base_sha} | 2026-09-19 | §3 | 通過 | Candidate pending |\n", encoding="utf-8")
    subprocess.run(["git", "add", "docs/EXEC-LOG.md"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "candidate child commit"], cwd=repo_dir, check=True, capture_output=True)

    fails, infos = check_16_exec_log_cadence(str(repo_dir))
    assert len(fails) == 0
    assert any("lag=1" in i for i in infos)


def test_check_16_exec_log_cadence_merge_commits_not_hidden(tmp_path):
    """merge commits are not hidden in rev-list cadence check (no --no-merges)"""
    import subprocess
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "tester@example.com"], cwd=repo_dir, check=True, capture_output=True)

    f1 = repo_dir / "init.txt"
    f1.write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "init.txt"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "base commit"], cwd=repo_dir, check=True, capture_output=True)
    base_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo_dir, capture_output=True, text=True, check=True).stdout.strip()

    default_branch = subprocess.run(["git", "branch", "--show-current"], cwd=repo_dir, capture_output=True, text=True).stdout.strip()
    subprocess.run(["git", "branch", "feat"], cwd=repo_dir, check=True, capture_output=True)

    f2 = repo_dir / "f2.txt"
    f2.write_text("f2\n", encoding="utf-8")
    subprocess.run(["git", "add", "f2.txt"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "main step 2"], cwd=repo_dir, check=True, capture_output=True)

    subprocess.run(["git", "switch", "feat"], cwd=repo_dir, check=True, capture_output=True)
    f3 = repo_dir / "f3.txt"
    f3.write_text("f3\n", encoding="utf-8")
    subprocess.run(["git", "add", "f3.txt"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "feat step"], cwd=repo_dir, check=True, capture_output=True)

    subprocess.run(["git", "switch", default_branch], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "merge", "--no-ff", "feat", "-m", "merge commit"], cwd=repo_dir, check=True, capture_output=True)

    # EXEC-LOG records base_sha
    (repo_dir / "docs").mkdir(parents=True)
    el = repo_dir / "docs" / "EXEC-LOG.md"
    el.write_text(f"| {base_sha} | 2026-09-19 | §3 | 通過 | Old anchor |\n", encoding="utf-8")

    # With merge commit counted, rev-list base_sha..HEAD has >= 3 commits, so lag > 1 -> fails
    fails, infos = check_16_exec_log_cadence(str(repo_dir))
    assert len(fails) >= 1
    assert any("落後 HEAD" in f for f in fails)


def test_preflight_authority_model_contract_validation():
    valid_prompt_metadata = {
        "base_oid": "38b7c49c1ef071eb7fd78fe30fdc2680b335a4c1",
        "batch_mode": "GOAL_SPEC",
        "spec_path": "docs/batches/38b7c49-mechanical-truth-migration.spec.txt",
        "spec_sha256": "abc1234567890",
        "allowed_scope": ["docs/TASKBOARD.md", "docs/AUDIT-LOG.md"],
        "gates": ["validate_skills.py", "check_consistency.py", "fingerprint.py --verify", "pytest"]
    }
    assert bool(valid_prompt_metadata.get("base_oid"))
    assert bool(valid_prompt_metadata.get("spec_sha256"))
    assert bool(valid_prompt_metadata.get("allowed_scope"))
    assert "expected_line_count" not in valid_prompt_metadata
    assert "expected_fence_count" not in valid_prompt_metadata

    invalid_prompt_metadata = valid_prompt_metadata.copy()
    invalid_prompt_metadata.pop("spec_sha256")
    assert not bool(invalid_prompt_metadata.get("spec_sha256"))


# ---------------------------------------------------------------------------
# CHECK 3 Tests: Markdown Links & Path Portability (B-58 R6)
# ---------------------------------------------------------------------------

def test_check_3_markdown_links_pass_relative(tmp_path):
    doc1 = tmp_path / "doc1.md"
    doc2 = tmp_path / "doc2.md"
    doc2.write_text("# Target\n", encoding="utf-8")
    doc1.write_text("[Link to doc2](doc2.md)\n", encoding="utf-8")

    fails, infos = check_3_markdown_links(str(tmp_path))
    assert len(fails) == 0


def test_check_3_markdown_links_fail_file_uri(tmp_path):
    doc = tmp_path / "test.md"
    doc.write_text("[Local](file:///C:/Users/tester/doc.md)\n", encoding="utf-8")

    fails, infos = check_3_markdown_links(str(tmp_path))
    assert len(fails) == 1
    assert "不得使用本機絕對路徑連結" in fails[0]
    assert "file:///" in fails[0]


def test_check_3_markdown_links_fail_windows_drive(tmp_path):
    doc = tmp_path / "test.md"
    doc.write_text("[Local](C:/Users/tester/Desktop/doc.md)\n", encoding="utf-8")

    fails, infos = check_3_markdown_links(str(tmp_path))
    assert len(fails) == 1
    assert "不得使用本機絕對路徑連結" in fails[0]


def test_check_3_markdown_links_fail_unix_user(tmp_path):
    doc = tmp_path / "test.md"
    doc.write_text("[Local](/Users/tester/Desktop/doc.md)\n", encoding="utf-8")

    fails, infos = check_3_markdown_links(str(tmp_path))
    assert len(fails) == 1
    assert "不得使用本機絕對路徑連結" in fails[0]


def test_check_3_markdown_links_pass_exemptions(tmp_path):
    doc = tmp_path / "test.md"
    doc.write_text(
        "[Web](https://github.com/example/repo)\n"
        "[Email](mailto:user@example.com)\n"
        "[Anchor](#section-1)\n"
        "[Template](<YOUR_PROJECT_PATH>/doc.md)\n",
        encoding="utf-8",
    )

    fails, infos = check_3_markdown_links(str(tmp_path))
    assert len(fails) == 0


def test_check_3_markdown_links_fail_missing_target(tmp_path):
    doc = tmp_path / "test.md"
    doc.write_text("[Missing](nonexistent_file.md)\n", encoding="utf-8")

    fails, infos = check_3_markdown_links(str(tmp_path))
    assert len(fails) == 1
    assert "目標不存在" in fails[0]


# ---------------------------------------------------------------------------
# CHECK 14 Extended Tests: Japanese Character False-Green (B-89)
# ---------------------------------------------------------------------------

def test_check_14_japanese_hiragana_fail(tmp_path):
    f = tmp_path / "test.md"
    f.write_text("這是包含平假名「の」的測試。\n", encoding="utf-8")
    fails, infos = check_14_simplified_chinese(str(tmp_path))
    assert len(fails) == 1
    assert "包含日文字元 [の]" in fails[0]


def test_check_14_japanese_katakana_fail(tmp_path):
    f = tmp_path / "test.md"
    f.write_text("這是包含片假名「カ」的測試。\n", encoding="utf-8")
    fails, infos = check_14_simplified_chinese(str(tmp_path))
    assert len(fails) == 1
    assert "包含日文字元 [カ]" in fails[0]


def test_check_14_japanese_halfwidth_katakana_fail(tmp_path):
    f = tmp_path / "test.md"
    f.write_text("這是包含半形片假名「ｶ」的測試。\n", encoding="utf-8")
    fails, infos = check_14_simplified_chinese(str(tmp_path))
    assert len(fails) == 1
    assert "包含日文字元 [ｶ]" in fails[0]


def test_check_14_japanese_shinjitai_fail(tmp_path):
    f = tmp_path / "test.md"
    f.write_text("這是日文新字體「証」的歷史回歸測試。\n", encoding="utf-8")
    fails, infos = check_14_simplified_chinese(str(tmp_path))
    assert len(fails) == 1
    assert "包含日文字元 [証]" in fails[0]


def test_check_14_traditional_chinese_char_pass(tmp_path):
    f = tmp_path / "test.md"
    f.write_text("這是繁體中文「證書」與「變革」與「步驟」，完全合法。\n", encoding="utf-8")
    fails, infos = check_14_simplified_chinese(str(tmp_path))
    assert len(fails) == 0


def test_check_14_japanese_in_backlog_allowed_exception(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    f = docs / "refactor-backlog.md"
    f.write_text("修正日文漢字\n「適用対象」與簡繁誤譯。\n", encoding="utf-8")
    fails, infos = check_14_simplified_chinese(str(tmp_path))
    assert len(fails) == 0
    assert len(infos) == 1
    assert "歷史紀錄引用例外" in infos[0]


# ---------------------------------------------------------------------------
# CHECK 19 Tests: UTF-8 BOM Detection (B-31 Tracked-Scope Authority)
# ---------------------------------------------------------------------------

def _init_test_git_repo(path):
    import subprocess
    subprocess.run(["git", "init"], cwd=str(path), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(path), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(path), capture_output=True, check=True)


def test_check_19_utf8_bom_tracked_clean_text_pass(tmp_path):
    """Canary A: tracked normal text clean -> PASS"""
    import subprocess
    _init_test_git_repo(tmp_path)
    clean_file = tmp_path / "clean.md"
    clean_file.write_text("# Clean UTF-8 without BOM\nHello World\n", encoding="utf-8")
    subprocess.run(["git", "add", "clean.md"], cwd=str(tmp_path), capture_output=True, check=True)

    fails, infos = check_19_utf8_bom(str(tmp_path))
    assert len(fails) == 0
    assert any("掃描 Git tracked 檔案" in inf for inf in infos)


def test_check_19_utf8_bom_tracked_markdown_bom_fail(tmp_path):
    """Canary B: tracked Markdown BOM prefix EF BB BF -> FAIL"""
    import subprocess
    _init_test_git_repo(tmp_path)
    clean_file = tmp_path / "clean.md"
    clean_file.write_text("# Clean\n", encoding="utf-8")
    subprocess.run(["git", "add", "clean.md"], cwd=str(tmp_path), capture_output=True, check=True)

    bom_file = tmp_path / "bom.md"
    bom_file.write_bytes(b"\xef\xbb\xbf# Header with BOM\n")
    subprocess.run(["git", "add", "bom.md"], cwd=str(tmp_path), capture_output=True, check=True)

    fails, infos = check_19_utf8_bom(str(tmp_path))
    assert len(fails) == 1
    assert "bom.md:1" in fails[0]
    assert "檔案開頭包含 UTF-8 BOM (EF BB BF) 污染" in fails[0]


def test_check_19_utf8_bom_tracked_gitattributes_bom_fail(tmp_path):
    """Canary C: tracked extensionless control file .gitattributes with BOM -> FAIL"""
    import subprocess
    _init_test_git_repo(tmp_path)
    ga = tmp_path / ".gitattributes"
    ga.write_bytes(b"\xef\xbb\xbf* text=auto eol=lf\n")
    subprocess.run(["git", "add", ".gitattributes"], cwd=str(tmp_path), capture_output=True, check=True)

    fails, infos = check_19_utf8_bom(str(tmp_path))
    assert len(fails) == 1
    assert ".gitattributes:1" in fails[0]
    assert "檔案開頭包含 UTF-8 BOM (EF BB BF) 污染" in fails[0]


def test_check_19_utf8_bom_tracked_gitattributes_clean_pass(tmp_path):
    """Canary D: tracked .gitattributes clean -> PASS"""
    import subprocess
    _init_test_git_repo(tmp_path)
    ga = tmp_path / ".gitattributes"
    ga.write_bytes(b"* text=auto eol=lf\n")
    subprocess.run(["git", "add", ".gitattributes"], cwd=str(tmp_path), capture_output=True, check=True)

    fails, infos = check_19_utf8_bom(str(tmp_path))
    assert len(fails) == 0


def test_check_19_utf8_bom_untracked_bom_ignored(tmp_path):
    """Canary E: untracked BOM file not git added -> does NOT fail CHECK 19"""
    import subprocess
    _init_test_git_repo(tmp_path)
    clean_file = tmp_path / "clean.md"
    clean_file.write_text("# Clean\n", encoding="utf-8")
    subprocess.run(["git", "add", "clean.md"], cwd=str(tmp_path), capture_output=True, check=True)

    untracked = tmp_path / "untracked.md"
    untracked.write_bytes(b"\xef\xbb\xbf# Untracked BOM\n")

    fails, infos = check_19_utf8_bom(str(tmp_path))
    assert len(fails) == 0


def test_check_19_utf8_bom_gitignored_bom_ignored(tmp_path):
    """Canary F: gitignored BOM file -> does NOT fail CHECK 19"""
    import subprocess
    _init_test_git_repo(tmp_path)
    gi = tmp_path / ".gitignore"
    gi.write_text("generated/\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore"], cwd=str(tmp_path), capture_output=True, check=True)

    gen_dir = tmp_path / "generated"
    gen_dir.mkdir()
    noise = gen_dir / "noise.md"
    noise.write_bytes(b"\xef\xbb\xbf# Noise with BOM\n")

    fails, infos = check_19_utf8_bom(str(tmp_path))
    assert len(fails) == 0


def test_check_19_utf8_bom_inventory_failure_fail_closed(tmp_path, monkeypatch):
    """Canary G: tracked read / inventory failure -> FAIL CLOSED"""
    import check_consistency
    # 1. Non-git directory
    fails, infos = check_19_utf8_bom(str(tmp_path))
    assert len(fails) == 1
    assert "不是 git repository" in fails[0]

    # 2. In git repo, but git ls-files command fails
    _init_test_git_repo(tmp_path)
    monkeypatch.setattr(check_consistency, "_git_bytes", lambda root, args: (1, b"", b"Simulated error"))
    fails, infos = check_19_utf8_bom(str(tmp_path))
    assert len(fails) == 1
    assert "無法取得 tracked files 清單" in fails[0]


def test_check_19_utf8_bom_tracked_read_failure_fail_closed(tmp_path):
    """Canary G2: tracked file reading failure -> FAIL CLOSED"""
    import subprocess
    _init_test_git_repo(tmp_path)
    tracked_file = tmp_path / "will_delete.md"
    tracked_file.write_bytes(b"some content\n")
    subprocess.run(["git", "add", "will_delete.md"], cwd=str(tmp_path), capture_output=True, check=True)
    tracked_file.unlink()

    fails, infos = check_19_utf8_bom(str(tmp_path))
    assert len(fails) == 1
    assert "檔案讀取失敗" in fails[0]


# ---------------------------------------------------------------------------
# CHECK 20 Tests: Markdown Table Continuity (B-88)
# ---------------------------------------------------------------------------

def test_check_20_markdown_table_continuity_pass(tmp_path):
    # Two independent tables, each with header + separator, separated by blank line
    doc = tmp_path / "test.md"
    doc.write_text(
        "| Header 1 | Col 2 |\n"
        "|---|---|\n"
        "| Row 1 | Val 1 |\n"
        "\n"
        "| Header 2 | Col B |\n"
        "|---|---|\n"
        "| Row 2 | Val B |\n",
        encoding="utf-8",
    )
    fails, infos = check_20_markdown_table_continuity(str(tmp_path))
    assert len(fails) == 0
    assert any("掃描 Markdown 檔案" in inf for inf in infos)


def test_check_20_markdown_table_continuity_fail_real_shape_accident(tmp_path):
    # Real accident fixture: same table broken by a blank line
    doc = tmp_path / "test.md"
    doc.write_text(
        "| header |\n"
        "|---|\n"
        "| row1 |\n"
        "\n"
        "| row2 |\n",
        encoding="utf-8",
    )
    fails, infos = check_20_markdown_table_continuity(str(tmp_path))
    assert len(fails) == 1
    assert "表格被空白行切斷" in fails[0]
    assert "row2" in fails[0]


def test_check_20_markdown_table_continuity_fenced_code_pass(tmp_path):
    doc = tmp_path / "test.md"
    doc.write_text(
        "```markdown\n"
        "| header |\n"
        "|---|\n"
        "| row1 |\n"
        "\n"
        "| row2 |\n"
        "```\n",
        encoding="utf-8",
    )
    fails, infos = check_20_markdown_table_continuity(str(tmp_path))
    assert len(fails) == 0


def test_check_20_markdown_table_continuity_paragraph_pipe_pass(tmp_path):
    doc = tmp_path / "test.md"
    doc.write_text(
        "This is an ordinary paragraph containing a | pipe character.\n"
        "\n"
        "| Valid Header |\n"
        "|---|\n"
        "| Row 1 |\n",
        encoding="utf-8",
    )
    fails, infos = check_20_markdown_table_continuity(str(tmp_path))
    assert len(fails) == 0


def test_check_20_markdown_table_continuity_archive_ignored(tmp_path):
    archive_dir = tmp_path / "docs" / "archive"
    archive_dir.mkdir(parents=True)
    doc = archive_dir / "legacy.md"
    doc.write_text(
        "| header |\n"
        "|---|\n"
        "| row1 |\n"
        "\n"
        "| row2 |\n",
        encoding="utf-8",
    )
    fails, infos = check_20_markdown_table_continuity(str(tmp_path))
    assert len(fails) == 0


# B-116: CHECK 20 column counts, exact pinned historical exception, CHECK 26 task IDs.

def test_b116_c20_extra_and_missing_columns_fail_closed(tmp_path):
    doc = tmp_path / "columns.md"
    doc.write_text("| A | B |\n|---|---|\n| one | two | extra |\n| alone |\n", encoding="utf-8")
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert len(fails) == 2
    assert all("欄數不符" in f for f in fails)


def test_b116_c20_escaped_pipe_inline_code_and_fences_pass(tmp_path):
    doc = tmp_path / "code.md"
    doc.write_text(
        "| A | B |\n|---|---|\n| a\\|b | `x\\|y` |\n"
        "```md\n| A | B |\n|---|---|\n| bad | too | extra |\n```\n"
        "~~~md\n| A | B |\n|---|---|\n| bad | too | extra |\n~~~\n",
        encoding="utf-8",
    )
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert fails == []
    # GFM recognizes only escaped pipes, even inside inline backtick code spans.
    doc.write_text("| A | B |\n|---|---|\n| a\\|b | `x|y` |\n", encoding="utf-8")
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert any("欄數不符" in x for x in fails)
    doc.write_text("| A | B |\n|---|---|\n| a\\|b | `x\\|y` |\n", encoding="utf-8")
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert fails == []
    # GitHub cmark-gfm: even two backslashes immediately before a pipe escape it.
    # Python literal below yields exactly two literal backslashes, then '|'.
    doc.write_text("| A | B |\n|---|---|\n| a\\\\|b | c |\n", encoding="utf-8")
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert fails == []
    # Three adjacent backslashes also protect that pipe in cmark-gfm.
    doc.write_text("| A | B |\n|---|---|\n| a\\\\\\|b | c |\n", encoding="utf-8")
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert fails == []


def test_b116_c20_archive_tables_scanned(tmp_path):
    archive = tmp_path / "docs" / "archive"
    archive.mkdir(parents=True)
    (archive / "legacy.md").write_text("| A | B |\n|---|---|\n| one | two | extra |\n", encoding="utf-8")
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert len(fails) == 1 and "docs/archive" in fails[0]


def test_b116_c20_decode_failure_is_not_skipped(tmp_path):
    (tmp_path / "broken.md").write_bytes(b"\xff\xfe\x00")
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert len(fails) >= 1 and any("解碼失敗" in f for f in fails)


def test_b116_c20_historical_exact_sha_pinned_and_mutation_killing(tmp_path):
    import check_consistency as cc
    from pathlib import Path
    base = Path(__file__).resolve().parents[2]
    source = (base / "docs" / "EXEC-LOG.md").read_text(encoding="utf-8").splitlines()[306]
    import hashlib
    assert hashlib.sha256(source.encode()).hexdigest() == cc.C20_HISTORICAL_EXCEPTION_SHA256
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "governance").mkdir()
    (docs / "governance" / "execution-record.json").write_text("{}", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("# test\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    logfile = docs / "EXEC-LOG.md"
    def write(row):
        logfile.write_text("| 批次 commit | 日期 | 檢查範圍 | 結果 | 攔截紀錄 |\n"
                           "|---|---|---|---|---|\n" + row + "\n", encoding="utf-8")
    write(source)
    subprocess.run(["git", "-C", str(tmp_path), "add", "--", "docs/EXEC-LOG.md"], check=True)
    fails, infos = cc.check_20_markdown_table_continuity(str(tmp_path))
    assert fails == [] and any("PINNED=1" in v for v in infos)
    write(source.replace("未預先宣稱", "已預先宣稱"))
    fails, _ = cc.check_20_markdown_table_continuity(str(tmp_path))
    assert any("例外必須恰好 1" in x for x in fails)
    write(source + "\n| another | 2026-10-16 | foo | pass | extra | bad |")
    fails, _ = cc.check_20_markdown_table_continuity(str(tmp_path))
    assert any("欄數不符" in x for x in fails)


def test_b116_c20_git_tracked_markdown_missing_fails_closed(tmp_path):
    """M6: removing the missing-file detection must make this test fail."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    doc = tmp_path / "tracked.md"
    doc.write_text("| A | B |\n|---|---|\n| one | two |\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "--", "tracked.md"], check=True)
    doc.unlink()
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert any("tracked.md" in x and "遺失" in x for x in fails)


def test_b116_c20_git_inventory_ignores_untracked_and_includes_index(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    tracked = tmp_path / "tracked.md"
    tracked.write_text("| A | B |\n|---|---|\n| ok | yes |\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "--", "tracked.md"], check=True)
    (tmp_path / "untracked.md").write_text("| A | B |\n|---|---|\n| bad | col | extra |\n", encoding="utf-8")
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert fails == []
    staged = tmp_path / "staged.md"
    staged.write_text("| A | B |\n|---|---|\n| bad | col | extra |\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "--", "staged.md"], check=True)
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert any("staged.md" in x for x in fails)


def test_b116_c26_uses_latest_schema_and_full_id(tmp_path):
    import check_consistency as cc
    d = tmp_path / "docs"
    d.mkdir()
    (d / "EXEC-LOG.md").write_text(
        "| 批次 commit | 日期 | 執行者 | 範圍 | 證據 | 結果 |\n"
        "|---|---|---|---|---|---|\n"
        "| old | 2026 | worker | legacy | yes | PASS |\n\n"
        "| 批次 commit | 日期 | 檢查範圍 | 結果 | 攔截紀錄 |\n"
        "|---|---|---|---|---|\n"
        "| 本批 | 2026 | B116-CHECK20-RECORD-ID-R1-261016：test | 通過 | no |\n",
        encoding="utf-8",
    )
    task, err = cc._c26_latest_exec_task_id(str(tmp_path))
    assert err is None and task == "B116-CHECK20-RECORD-ID-R1-261016"
    content = (d / "EXEC-LOG.md").read_text(encoding="utf-8")
    (d / "EXEC-LOG.md").write_text(content.replace("R1-261016：test", "R1-261016 test"), encoding="utf-8")
    task, err = cc._c26_latest_exec_task_id(str(tmp_path))
    assert task is None and "TASK_ID" in err


def test_b116_c26_record_mismatch_guards_against_r2_d3(tmp_path, monkeypatch):
    import check_consistency as cc
    from scripts import execution_record
    d = tmp_path / "docs"
    (d / "governance").mkdir(parents=True)
    (d / "EXEC-LOG.md").write_text(
        "| 批次 commit | 日期 | 檢查範圍 | 結果 | 攔截紀錄 |\n"
        "|---|---|---|---|---|\n"
        "| 本批 | 2026 | B118-F5-REF-PREFLIGHT-R1-261016：wrong old R1 | 通過 | no |\n",
        encoding="utf-8",
    )
    rec = d / "governance" / "execution-record.json"
    rec.write_text(json.dumps({"task_id": "B118-F5-REF-PREFLIGHT-R2-261016"}), encoding="utf-8")
    monkeypatch.setattr(execution_record, "verify_execution_record_file", lambda *args, **kwargs: (True, "OK"))
    fails, _ = cc.check_26_plan_actual_evidence_integrity(str(tmp_path))
    assert any("不等於 execution-record" in f for f in fails)
    rec.write_text(json.dumps({"task_id": "B118-F5-REF-PREFLIGHT-R1-261016"}), encoding="utf-8")
    fails, _ = cc.check_26_plan_actual_evidence_integrity(str(tmp_path))
    assert fails == []


def _c26_one_liner_fixture(tmp_path, monkeypatch, newest_desc, with_anchor=True):
    """最新列的 TASK_ID 與 execution-record.json 一致；錨點列與一個舊列在它之前。"""
    import check_consistency as cc
    from scripts import execution_record, taskboard_archive as ta
    d = tmp_path / "docs"
    (d / "governance").mkdir(parents=True)
    rows = ["| 5dc5105 | 2026-11-18 | B117-OLD-R1-261118：舊列沒有一句話。 | 通過 | no |"]
    if with_anchor:
        rows.append("| 5dc5105 | 2026-11-19 | %s：舊式說明（錨點列本身不查）。 | 通過 | no |" % ta.ONE_LINER_ANCHOR)
    rows.append("| 本批 | 2026-11-20 | B117-NEWEST-R1-261120：%s | 通過 | no |" % newest_desc)
    (d / "EXEC-LOG.md").write_text(
        "| 批次 commit | 日期 | 檢查範圍 | 結果 | 攔截紀錄 |\n|---|---|---|---|---|\n" + "\n".join(rows) + "\n",
        encoding="utf-8", newline="\n")
    (d / "governance" / "execution-record.json").write_text(json.dumps({"task_id": "B117-NEWEST-R1-261120"}), encoding="utf-8", newline="\n")
    monkeypatch.setattr(execution_record, "verify_execution_record_file", lambda *args, **kwargs: (True, "OK"))
    return cc


def test_g7b3b2_c26_newest_exec_log_row_needs_a_one_liner_after_the_anchor(tmp_path, monkeypatch):
    cc = _c26_one_liner_fixture(tmp_path, monkeypatch, "一句話：這一批把每批要解決什麼寫成一句白話。其餘說明。")
    fails, infos = cc.check_26_plan_actual_evidence_integrity(str(tmp_path))
    assert fails == [] and any("一句話" in i for i in infos), (fails, infos)


@pytest.mark.parametrize("desc,needle", [
    ("沒有一句話的說明。", "須以"),
    ("一句話：這一批把每批要解決什麼寫成一句白話但沒有句號", "結尾"),
    ("一句話：" + "字" * 61 + "。", "超過上限"),
    ("一句話：這一批改了 scripts/check_consistency.py 檔案。", "檔案路徑"),
])
def test_g7b3b2_c26_negative_newest_row_without_a_valid_one_liner(tmp_path, monkeypatch, desc, needle):
    cc = _c26_one_liner_fixture(tmp_path, monkeypatch, desc)
    fails, _ = cc.check_26_plan_actual_evidence_integrity(str(tmp_path))
    hits = [f for f in fails if "B117-NEWEST-R1-261120" in f]
    assert len(hits) == 1 and needle in hits[0] and "docs/EXEC-LOG.md:" in hits[0], fails


@pytest.mark.parametrize("cell_head", ["  ", "\t", ""])
def test_g7b3b2_c26_newest_row_with_irregular_cell_spacing_still_needs_a_one_liner(tmp_path, monkeypatch, cell_head):
    """第二意見 B1：第三欄前後空白不同，CHECK 26 的最新列判定接受該列，一句話檢查也必須照樣作用。"""
    cc = _c26_one_liner_fixture(tmp_path, monkeypatch, "沒有一句話的說明。")
    path = tmp_path / "docs" / "EXEC-LOG.md"
    text = path.read_text(encoding="utf-8")
    old = "| 本批 | 2026-11-20 | B117-NEWEST-R1-261120："
    assert old in text
    path.write_text(text.replace(old, "| 本批 | 2026-11-20 |" + cell_head + "B117-NEWEST-R1-261120："), encoding="utf-8", newline="\n")
    fails, _ = cc.check_26_plan_actual_evidence_integrity(str(tmp_path))
    hits = [f for f in fails if "B117-NEWEST-R1-261120" in f]
    assert len(hits) == 1 and "須以" in hits[0], fails


def test_g7b3b2_c26_rule_is_not_in_force_without_the_anchor_row(tmp_path, monkeypatch):
    cc = _c26_one_liner_fixture(tmp_path, monkeypatch, "沒有一句話的說明。", with_anchor=False)
    fails, _ = cc.check_26_plan_actual_evidence_integrity(str(tmp_path))
    assert fails == []


def test_g7b3b2_c26_unreadable_exec_log_is_a_fail_line(tmp_path, monkeypatch):
    cc = _c26_one_liner_fixture(tmp_path, monkeypatch, "一句話：這一批把每批要解決什麼寫成一句白話。")
    (tmp_path / "docs" / "EXEC-LOG.md").write_bytes(b"\xff\xfe not utf-8")
    monkeypatch.setattr(cc, "_c26_latest_exec_task_id", lambda root: ("B117-NEWEST-R1-261120", None))
    fails, _ = cc.check_26_plan_actual_evidence_integrity(str(tmp_path))
    assert any("一句話檢查無法讀取" in f for f in fails), fails


def test_integration_run_checks_includes_19_and_20():
    import check_consistency
    import inspect
    source = inspect.getsource(check_consistency.run_checks)
    assert "check_19_utf8_bom" in source
    assert "check_20_markdown_table_continuity" in source
    assert "CHECK 19 - UTF-8 BOM" in source
    assert "CHECK 20 - Markdown 表格連續性" in source


def verify_check_consistency_inventory(file_content: str) -> tuple[bool, str, dict]:
    """
    Validates complete, consistent, and duplicate-free inventory (1..32)
    across docstring and run_checks(). Supports both 'CHECK N -' and 'CHECK N:' punctuations.
    """
    # 1. Parse docstring inventory
    docstring_match = re.search(r'"""(.*?)"""', file_content, re.DOTALL)
    if not docstring_match:
        return False, "Could not find module docstring", {}
    docstring_text = docstring_match.group(1)

    docstring_ids = []
    seen_doc_ids = set()
    for m in re.finditer(r'CHECK\s+(\d+)\s*[-—:]', docstring_text):
        cid = int(m.group(1))
        if cid in seen_doc_ids:
            return False, f"Duplicate CHECK {cid} in docstring inventory", {}
        seen_doc_ids.add(cid)
        docstring_ids.append(cid)

    # 2. Parse run_checks() body
    run_checks_match = re.search(r'def run_checks\([^)]*\):(.*?)(?=\ndef [a-zA-Z0-9_]+|\Z)', file_content, re.DOTALL)
    if not run_checks_match:
        return False, "Could not find run_checks() function", {}
    run_checks_text = run_checks_match.group(1)

    # total_checks
    tc_match = re.search(r'total_checks\s*=\s*(\d+)', run_checks_text)
    if not tc_match:
        return False, "total_checks assignment not found in run_checks()", {}
    total_checks = int(tc_match.group(1))

    run_checks_ids = []
    seen_rc_ids = set()
    for m in re.finditer(r'print\(["\'](?:\\n)?CHECK\s+(\d+)\s*[-—:]', run_checks_text):
        cid = int(m.group(1))
        if cid in seen_rc_ids:
            return False, f"Duplicate CHECK {cid} in run_checks()", {}
        seen_rc_ids.add(cid)
        run_checks_ids.append(cid)

    expected_ids = list(range(1, 33))
    if total_checks != 32:
        return False, f"total_checks must be 32 (got {total_checks})", {}

    if docstring_ids != expected_ids:
        missing = set(expected_ids) - set(docstring_ids)
        extra = set(docstring_ids) - set(expected_ids)
        return False, f"Docstring inventory mismatch (missing={sorted(list(missing))}, extra={sorted(list(extra))})", {}

    if run_checks_ids != expected_ids:
        missing = set(expected_ids) - set(run_checks_ids)
        extra = set(run_checks_ids) - set(expected_ids)
        return False, f"run_checks() inventory mismatch (missing={sorted(list(missing))}, extra={sorted(list(extra))})", {}

    return True, "", {
        "total_checks": total_checks,
        "docstring_ids": docstring_ids,
        "run_checks_ids": run_checks_ids,
    }


def test_integration_run_checks_includes_32_and_total_checks_is_32():
    """Verify run_checks includes up to CHECK 32 and total_checks is 32."""
    import check_consistency
    import inspect
    source = inspect.getsource(check_consistency.run_checks)
    assert "total_checks = 32" in source
    assert "check_21_secret_leak_guard" in source
    assert "CHECK 21: 機密防護與輸出安全守衛" in source
    assert "check_22_ci_supply_chain" in source
    assert "CHECK 22: CI 供應鏈可重現性守衛" in source
    assert "check_23_transport_exclusivity_guard" in source
    assert "CHECK 23: 傳輸能力與合約一致性守衛" in source
    assert "check_24_active_state_projection_guard" in source
    assert "CHECK 24: 活動狀態投影漂移守衛" in source
    assert "check_25_mechanical_governance" in source
    assert "CHECK 25: 機械治理 v1 完整性守衛" in source
    assert "check_26_plan_actual_evidence_integrity" in source
    assert "CHECK 26: M2 計畫與執行重放暨證據完整性守衛" in source
    assert "check_27_secret_guidance_guard" in source
    assert "CHECK 27: 受管金鑰持久存放指引守衛" in source
    assert "check_28_history_anchor_guard" in source
    assert "CHECK 28: 受保護歷史與 §5.1 帳本錨定守衛" in source
    assert "check_29_taskboard_archive_guard" in source
    assert "CHECK 29: 任務看板封存守衛" in source
    assert "check_30_taskboard_single_line_markers" in source
    assert "CHECK 30: 任務看板指標單行守衛" in source
    assert "check_31_s1_registry_guard" in source
    assert "CHECK 31: S1 根因登記檔守衛" in source
    assert "check_32_taskboard_row_length_guard" in source
    assert "CHECK 32: 任務看板列長守衛" in source


def test_full_checker_inventory_consistency_1_to_32():
    """Full checker inventory consistency: docstring, run_checks, and active representation match 1..32."""
    cc_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "check_consistency.py"))
    with open(cc_path, "r", encoding="utf-8") as f:
        content = f.read()

    ok, err, metadata = verify_check_consistency_inventory(content)
    assert ok is True, f"Full checker inventory verification failed: {err}"
    assert metadata["total_checks"] == 32
    assert metadata["docstring_ids"] == list(range(1, 33))
    assert metadata["run_checks_ids"] == list(range(1, 33))


def test_full_checker_inventory_negative_controls():
    """
    B-107 / B-109 M2 §23 negative controls:
    A. Remove one active CHECK ID -> fails
    B. Duplicate an active CHECK ID -> fails
    C. Docstring inventory omits active ID -> fails
    D. run_checks omits ID -> fails
    E. Inventory supports current real 'CHECK N -' and 'CHECK N:' punctuations
    """
    cc_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "check_consistency.py"))
    with open(cc_path, "r", encoding="utf-8") as f:
        valid_content = f.read()

    # Base verification passes
    ok, err, _ = verify_check_consistency_inventory(valid_content)
    assert ok is True

    # A: Remove an active CHECK ID from run_checks
    tampered_a = valid_content.replace('print("\\nCHECK 20 - Markdown 表格連續性")', '# removed check 20')
    ok_a, err_a, _ = verify_check_consistency_inventory(tampered_a)
    assert ok_a is False
    assert "run_checks() inventory mismatch" in err_a

    # B: Duplicate an active CHECK ID in run_checks
    tampered_b = valid_content.replace(
        'print("\\nCHECK 20 - Markdown 表格連續性")',
        'print("\\nCHECK 20 - Markdown 表格連續性")\n    print("\\nCHECK 20 - Markdown 表格連續性")'
    )
    ok_b, err_b, _ = verify_check_consistency_inventory(tampered_b)
    assert ok_b is False
    assert "Duplicate CHECK 20" in err_b

    # C: Docstring inventory omits active ID (e.g. remove CHECK 20)
    tampered_c = valid_content.replace('CHECK 20 — Markdown 表格連續性與 GFM 欄數守衛', '')
    ok_c, err_c, _ = verify_check_consistency_inventory(tampered_c)
    assert ok_c is False
    assert "Docstring inventory mismatch" in err_c

    # D: run_checks omits ID (e.g. remove CHECK 26)
    tampered_d = valid_content.replace('print("\\nCHECK 26: M2 計畫與執行重放暨證據完整性守衛")', '')
    ok_d, err_d, _ = verify_check_consistency_inventory(tampered_d)
    assert ok_d is False
    assert "run_checks() inventory mismatch" in err_d

    # E: Supports both 'CHECK N -' and 'CHECK N:' punctuations
    tampered_e = valid_content.replace('print("\\nCHECK 4 - 三層 README 完整性")', 'print("\\nCHECK 4: 三層 README 完整性")')
    tampered_e = tampered_e.replace('print("\\nCHECK 26: M2 計畫與執行重放暨證據完整性守衛")', 'print("\\nCHECK 26 - M2 計畫與執行重放暨證據完整性守衛")')
    ok_e, err_e, _ = verify_check_consistency_inventory(tampered_e)
    assert ok_e is True, f"Expected punctuation tolerance but got: {err_e}"



def test_check_21_missing_rule_file_fail(tmp_path):
    fails, infos = check_21_secret_leak_guard(str(tmp_path))
    assert any("secret-output-safety.md" in f and "不存在" in f for f in fails)


def test_check_21_missing_anchor_fail(tmp_path):
    rules_dir = tmp_path / ".agents" / "rules"
    rules_dir.mkdir(parents=True)
    rule_file = rules_dir / "secret-output-safety.md"
    rule_file.write_text("# Title\nSECRET-1\nSECRET-2\n", encoding="utf-8")
    fails, infos = check_21_secret_leak_guard(str(tmp_path))
    assert any("缺少必要錨點" in f and "SECRET-3" in f for f in fails)


def test_check_21_missing_hook_fail(tmp_path):
    rules_dir = tmp_path / ".agents" / "rules"
    rules_dir.mkdir(parents=True)
    rule_file = rules_dir / "secret-output-safety.md"
    rule_file.write_text("\n".join([f"SECRET-{i}" for i in range(1, 9)]), encoding="utf-8")
    fails, infos = check_21_secret_leak_guard(str(tmp_path))
    assert any(".githooks/pre-commit" in f and "不存在" in f for f in fails)


def test_check_21_hook_missing_staged_scanner_fail(tmp_path):
    rules_dir = tmp_path / ".agents" / "rules"
    rules_dir.mkdir(parents=True)
    rule_file = rules_dir / "secret-output-safety.md"
    rule_file.write_text("\n".join([f"SECRET-{i}" for i in range(1, 9)]), encoding="utf-8")

    hook_dir = tmp_path / ".githooks"
    hook_dir.mkdir(parents=True)
    hook_file = hook_dir / "pre-commit"
    hook_file.write_text("#!/bin/sh\necho done\n", encoding="utf-8")

    fails, infos = check_21_secret_leak_guard(str(tmp_path))
    assert any("Hook 未呼叫 scripts/secret_scan.py --staged" in f for f in fails)


def test_check_21_hook_with_no_verify_fail(tmp_path):
    rules_dir = tmp_path / ".agents" / "rules"
    rules_dir.mkdir(parents=True)
    rule_file = rules_dir / "secret-output-safety.md"
    rule_file.write_text("\n".join([f"SECRET-{i}" for i in range(1, 9)]), encoding="utf-8")

    hook_dir = tmp_path / ".githooks"
    hook_dir.mkdir(parents=True)
    hook_file = hook_dir / "pre-commit"
    hook_file.write_text("#!/bin/sh\nscripts/secret_scan.py --staged --no-verify\n", encoding="utf-8")

    fails, infos = check_21_secret_leak_guard(str(tmp_path))
    assert any("--no-verify" in f for f in fails)


def test_check_21_clean_synthetic_repo_pass(tmp_path):
    import subprocess
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)

    rules_dir = tmp_path / ".agents" / "rules"
    rules_dir.mkdir(parents=True)
    rule_file = rules_dir / "secret-output-safety.md"
    rule_file.write_text("\n".join([f"SECRET-{i}" for i in range(1, 9)]), encoding="utf-8")

    hook_dir = tmp_path / ".githooks"
    hook_dir.mkdir(parents=True)
    hook_file = hook_dir / "pre-commit"
    hook_file.write_text("#!/bin/sh\npython scripts/secret_scan.py --staged\n", encoding="utf-8")

    clean_file = tmp_path / "hello.txt"
    clean_file.write_text("Hello world clean file\n", encoding="utf-8")

    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)

    fails, infos = check_21_secret_leak_guard(str(tmp_path))
    assert len(fails) == 0
    assert any("8 組錨點完整" in i for i in infos)
    assert any("pre-commit 存在且呼叫" in i for i in infos)
    assert any("零機敏特徵命中" in i for i in infos)


def test_check_21_tracked_secret_fail_and_no_secret_in_output(tmp_path):
    import subprocess
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)

    rules_dir = tmp_path / ".agents" / "rules"
    rules_dir.mkdir(parents=True)
    rule_file = rules_dir / "secret-output-safety.md"
    rule_file.write_text("\n".join([f"SECRET-{i}" for i in range(1, 9)]), encoding="utf-8")

    hook_dir = tmp_path / ".githooks"
    hook_dir.mkdir(parents=True)
    hook_file = hook_dir / "pre-commit"
    hook_file.write_text("#!/bin/sh\npython scripts/secret_scan.py --staged\n", encoding="utf-8")

    prefix = "".join(["g", "h", "p", "_"])
    raw_synthetic_secret = prefix + "9" * 36
    secret_file = tmp_path / "leak.txt"
    secret_file.write_text(f"leaked_token = {raw_synthetic_secret}\n", encoding="utf-8")

    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)

    fails, infos = check_21_secret_leak_guard(str(tmp_path))
    assert len(fails) >= 1
    assert any("SECRET_SCAN BLOCK" in f for f in fails)
    assert not any(raw_synthetic_secret in f for f in fails)


# ---------------------------------------------------------------------------
# CHECK 22 — CI 供應鏈可重現性守衛測試 (Canaries 1-9)
# ---------------------------------------------------------------------------

def _setup_check_22_env(tmp_path, workflow_content=None, req_content=None, pin="3.14", pyproject_py=None, lock_py=None):
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    wf_file = wf_dir / "verify.yml"

    if workflow_content is None:
        workflow_content = (
            "name: Verify\n\n"
            "on:\n"
            "  push:\n"
            "    branches: [ main ]\n\n"
            "permissions:\n"
            "  contents: read\n\n"
            "jobs:\n"
            "  verify:\n"
            "    runs-on: ubuntu-latest\n"
            "    timeout-minutes: 60\n"
            "    steps:\n"
            "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
            "      - uses: actions/setup-node@49933ea5288caeca8642d1e84afbd3f7d6820020\n"
            "      - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065\n"
            "        with:\n"
            "          python-version: \"3.14\"\n"
            "      - name: Run verification gates at .nvmrc\n"
            "        run: python3 scripts/verify_all.py\n"
            "      - name: Run verification gates at reviewed pinned LTS\n"
            "        run: python3 scripts/verify_all.py\n"
            "  gateway-windows:\n"
            "    runs-on: windows-latest\n"
            "    timeout-minutes: 30\n"
            "    steps:\n"
            "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
            "      - name: Set up Python\n"
            "        uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065\n"
            "        with:\n"
            "          python-version: \"3.14\"\n"
        )
    wf_file.write_text(workflow_content, encoding="utf-8", newline="\n")
    if pin is not None:
        (tmp_path / ".python-version").write_text(pin + "\n", encoding="utf-8", newline="\n")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\nrequires-python = "%s"\n' % (pyproject_py or ">=3.14"), encoding="utf-8", newline="\n")
    (tmp_path / "uv.lock").write_text(
        'version = 1\nrequires-python = "%s"\n' % (lock_py or ">=3.14"), encoding="utf-8", newline="\n")

    req_file = tmp_path / "requirements.txt"
    if req_content is None:
        req_content = (
            "# requirements\n"
            "pytest==9.1.1\n"
            "playwright==1.63.0\n"
            "colorama==0.4.6; sys_platform == 'win32'\n"
        )
    req_file.write_text(req_content, encoding="utf-8", newline="\n")


def _pipeline_fails(fails):
    """Pipeline-grammar controls use minimal workflows without setup-python; version parity has its own tests."""
    return [f for f in fails if "[PY-PARITY]" not in f]


def test_check_22_canary_1_exact_pass(tmp_path):
    _setup_check_22_env(tmp_path)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert len(fails) == 0
    assert any("頂層權限驗證通過" in i for i in infos)
    assert any("共驗證 3 項精確鎖定" in i for i in infos)


def test_check_22_canary_2_checkout_v4_fail(tmp_path):
    wf = (
        "name: Verify\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=wf)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert any("Action 'actions/checkout' 未固定至 40-hex commit SHA" in f for f in fails)


def test_check_22_canary_3_setup_node_v4_fail(tmp_path):
    wf = (
        "name: Verify\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/setup-node@v4\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=wf)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert any("Action 'actions/setup-node' 未固定至 40-hex commit SHA" in f for f in fails)


def test_check_22_canary_4_setup_python_v5_fail(tmp_path):
    wf = (
        "name: Verify\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/setup-python@v5\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=wf)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert any("Action 'actions/setup-python' 未固定至 40-hex commit SHA" in f for f in fails)


def test_check_22_canary_5_missing_permissions_fail(tmp_path):
    wf = (
        "name: Verify\n"
        "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=wf)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert any("缺少頂層 'permissions: contents: read'" in f for f in fails)


def test_check_22_canary_6_contents_write_fail(tmp_path):
    wf = (
        "name: Verify\n"
        "permissions:\n"
        "  contents: write\n"
        "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=wf)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert any("包含未授權之寫入權限: contents: write" in f for f in fails)


def test_check_22_canary_7_pytest_range_fail(tmp_path):
    req = "pytest>=9.0\nplaywright==1.63.0\n"
    _setup_check_22_env(tmp_path, req_content=req)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert any("pytest>=9.0" in f for f in fails)


def test_check_22_canary_8_playwright_range_fail(tmp_path):
    req = "pytest==9.1.1\nplaywright>=1.40\n"
    _setup_check_22_env(tmp_path, req_content=req)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert any("playwright>=1.40" in f for f in fails)


def test_check_22_canary_9_windows_marker_pass(tmp_path):
    req = "colorama==0.4.6; sys_platform == 'win32'\npytest==9.1.1\n"
    _setup_check_22_env(tmp_path, req_content=req)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert len(fails) == 0
    assert any("共驗證 2 項精確鎖定" in i for i in infos)


# ---------------------------------------------------------------------------
# CHECK 22 — D-CI-PY：Python 版本一致守衛（改任一處版本必須 FAIL）
# ---------------------------------------------------------------------------

def _parity_fails(fails):
    return [f for f in fails if "[PY-PARITY]" in f]


def _edit(tmp_path, rel, old, new, count=1):
    path = tmp_path / rel
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == count, (rel, old)
    path.write_text(text.replace(old, new), encoding="utf-8", newline="\n")


def test_check_22_py_parity_consistent_pass(tmp_path):
    _setup_check_22_env(tmp_path)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert fails == []
    assert any("Python 版本一致" in i and "3.14" in i for i in infos)


@pytest.mark.parametrize("mutant", [
    "verify_job_version", "gateway_job_version", "python_version_file", "pyproject_bound", "lock_bound",
])
def test_check_22_py_parity_each_single_version_change_fails(tmp_path, mutant):
    """Guard mutants: changing any ONE of the five version places makes the check FAIL."""
    _setup_check_22_env(tmp_path)
    wf = ".github/workflows/verify.yml"
    if mutant == "verify_job_version":
        text = (tmp_path / wf).read_text(encoding="utf-8")
        first = text.index('python-version: "3.14"')
        (tmp_path / wf).write_text(text[:first] + 'python-version: "3.11"' + text[first + len('python-version: "3.14"'):],
                                   encoding="utf-8", newline="\n")
    elif mutant == "gateway_job_version":
        text = (tmp_path / wf).read_text(encoding="utf-8")
        last = text.rindex('python-version: "3.14"')
        (tmp_path / wf).write_text(text[:last] + 'python-version: "3.13"' + text[last + len('python-version: "3.14"'):],
                                   encoding="utf-8", newline="\n")
    elif mutant == "python_version_file":
        (tmp_path / ".python-version").write_text("3.15\n", encoding="utf-8", newline="\n")
    elif mutant == "pyproject_bound":
        _edit(tmp_path, "pyproject.toml", ">=3.14", ">=3.11")
    else:
        _edit(tmp_path, "uv.lock", ">=3.14", ">=3.11")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert _parity_fails(fails), mutant


@pytest.mark.parametrize("rel,old,new", [
    ("pyproject.toml", ">=3.14", ">=3.14,<3.16"),
    ("pyproject.toml", ">=3.14", "~=3.14"),
    ("pyproject.toml", ">=3.14", ">=3.14.0"),
    ("uv.lock", ">=3.14", ">=3"),
    (".python-version", "3.14", "3.14.7"),
    (".github/workflows/verify.yml", '"3.14"', "${{ matrix.py }}"),
    (".github/workflows/verify.yml", '"3.14"', '""'),
    (".github/workflows/verify.yml", '"3.14"', '"3.140"'),
])
def test_check_22_py_parity_malformed_or_non_equal_values_fail(tmp_path, rel, old, new):
    _setup_check_22_env(tmp_path)
    path = tmp_path / rel
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace(old, new, 1), encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert _parity_fails(fails), (rel, old, new)


@pytest.mark.parametrize("rel", [".python-version", "pyproject.toml", "uv.lock", ".github/workflows/verify.yml"])
def test_check_22_py_parity_missing_file_is_not_skipped(tmp_path, rel):
    _setup_check_22_env(tmp_path)
    (tmp_path / rel).unlink()
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("[PY-PARITY]" in f for f in fails)


def test_check_22_py_parity_required_job_without_setup_python_fails(tmp_path):
    _setup_check_22_env(tmp_path)
    text = (tmp_path / ".github/workflows/verify.yml").read_text(encoding="utf-8")
    tail = text.rindex("      - name: Set up Python\n")
    (tmp_path / ".github/workflows/verify.yml").write_text(text[:tail], encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("[PY-PARITY]" in f and "gateway-windows" in f and "沒有 actions/setup-python" in f for f in fails)


def test_check_22_py_parity_extra_job_with_other_version_fails(tmp_path):
    _setup_check_22_env(tmp_path)
    path = tmp_path / ".github/workflows/verify.yml"
    path.write_text(path.read_text(encoding="utf-8") +
                    "  extra:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n"
                    "      - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065\n"
                    "        with:\n          python-version: '3.11'\n", encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("[PY-PARITY]" in f and "extra" in f for f in fails)


_OTHER_WORKFLOW = ("name: Other\non: [push]\npermissions:\n  contents: read\njobs:\n  lint:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n"
                   "      - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065\n"
                   "        with:\n          python-version: {version}\n")


@pytest.mark.parametrize("name", ["other.yml", "release.yaml"])
def test_check_22_py_parity_other_workflow_file_with_other_version_fails(tmp_path, name):
    """All workflow files in .github/workflows are scanned, not only verify.yml."""
    _setup_check_22_env(tmp_path)
    (tmp_path / ".github/workflows" / name).write_text(_OTHER_WORKFLOW.format(version="'3.11'"),
                                                       encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("[PY-PARITY]" in f and f.startswith(".github/workflows/" + name + ":") and "lint" in f
               for f in fails), fails


def test_check_22_py_parity_other_workflow_file_with_equal_version_passes(tmp_path):
    _setup_check_22_env(tmp_path)
    (tmp_path / ".github/workflows/other.yml").write_text(_OTHER_WORKFLOW.format(version='"3.14"'),
                                                         encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert fails == []


def test_check_22_py_parity_other_workflow_file_without_version_fails(tmp_path):
    _setup_check_22_env(tmp_path)
    text = _OTHER_WORKFLOW.format(version='"3.14"').replace("python-version", "python-version-file")
    (tmp_path / ".github/workflows/other.yml").write_text(text, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("[PY-PARITY]" in f and "other.yml" in f for f in fails), fails


def test_check_22_py_parity_unreadable_other_workflow_file_fails(tmp_path):
    _setup_check_22_env(tmp_path)
    (tmp_path / ".github/workflows/broken.yml").write_bytes(b"jobs:\n  x: \xff\xfe\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("[PY-PARITY]" in f and "broken.yml" in f and "無法讀取" in f for f in fails), fails


def test_check_22_py_parity_non_workflow_files_are_not_scanned(tmp_path):
    _setup_check_22_env(tmp_path)
    (tmp_path / ".github/workflows/notes.txt").write_text(_OTHER_WORKFLOW.format(version="'3.11'"),
                                                          encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert fails == []


_INDENT4_WORKFLOW = ("name: Other\non: [push]\npermissions:\n  contents: read\njobs:\n    lint:\n        runs-on: ubuntu-latest\n        timeout-minutes: 30\n        steps:\n"
                     "            - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065\n"
                     "              with:\n                  python-version: {version}\n")


@pytest.mark.parametrize("name,text", [
    ("other.yml", _OTHER_WORKFLOW.replace("uses: actions/setup-python@", 'uses: "actions/setup-python@')
     .replace("4022e16d87065\n", '4022e16d87065"\n').format(version="'3.11'")),
    ("other.yml", _OTHER_WORKFLOW.replace("uses: actions/setup-python@", "uses: 'actions/setup-python@")
     .replace("4022e16d87065\n", "4022e16d87065'\n").format(version="'3.11'")),
    ("other.yml", _OTHER_WORKFLOW.replace("actions/setup-python", "Actions/Setup-Python").format(version="'3.11'")),
    ("other.yml", _INDENT4_WORKFLOW.format(version="'3.11'")),
    ("other.yml", _INDENT4_WORKFLOW.format(version='"3.14"')),
    ("Other.YML", _OTHER_WORKFLOW.format(version="'3.11'")),
], ids=["double-quoted-uses", "single-quoted-uses", "case-variant-uses", "indent4-other-version",
        "indent4-equal-version", "upper-case-extension"])
def test_check_22_py_parity_valid_yaml_variants_are_not_skipped(tmp_path, name, text):
    """Quoted or case-variant uses, non-2-space job indentation and upper-case extensions never pass silently."""
    _setup_check_22_env(tmp_path)
    (tmp_path / ".github/workflows" / name).write_text(text, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("[PY-PARITY]" in f and f.startswith(".github/workflows/" + name + ":") for f in fails), fails


def test_check_22_py_parity_quoted_case_variant_uses_with_equal_version_and_comment_mention_pass(tmp_path):
    _setup_check_22_env(tmp_path)
    text = (_OTHER_WORKFLOW.replace("uses: actions/setup-python@", 'uses: "Actions/Setup-Python@')
            .replace("4022e16d87065\n", '4022e16d87065"\n').format(version='"3.14"'))
    text = text.replace("    steps:\n", "    steps:\n      # actions/setup-python@v5 is pinned below\n")
    (tmp_path / ".github/workflows/other.yml").write_text(text, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert fails == []


def test_check_22_py_parity_unquoted_and_commented_equal_values_pass(tmp_path):
    _setup_check_22_env(tmp_path)
    path = tmp_path / ".github/workflows/verify.yml"
    path.write_text(path.read_text(encoding="utf-8").replace('"3.14"', "3.14 # pinned"), encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert fails == []


def test_check_22_current_repo_python_parity_all_five_places_agree():
    repo = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    fails, infos = check_22_ci_supply_chain(repo)
    assert fails == []
    assert any("Python 版本一致" in i for i in infos)


# ---------------------------------------------------------------------------
# CHECK 22 Fail-Closed Negative Controls & Pipeline Grammar (Controls B-L)
# ---------------------------------------------------------------------------

def test_check_22_control_b_unsafe_tee_pipeline_fail(tmp_path):
    """Control B: python3 scripts/verify_all.py | tee output.log without pipefail -> FAIL"""
    wf = (
        "name: Verify\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
        "      - name: Run verification gates\n"
        "        run: python3 scripts/verify_all.py 2>&1 | tee /tmp/verify.log\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=wf)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert len(fails) >= 1
    assert any("pipeline" in f.lower() for f in fails)


def test_check_22_control_c_direct_verify_all_pass(tmp_path):
    """Control C: direct run: python3 scripts/verify_all.py -> PASS"""
    wf = (
        "name: Verify\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 60\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
        "      - name: Run verification gates at .nvmrc\n"
        "        run: python3 scripts/verify_all.py\n"
        "      - name: Run verification gates at reviewed pinned LTS\n"
        "        run: python3 scripts/verify_all.py\n"
        "  gateway-windows:\n"
        "    runs-on: windows-latest\n"
        "    timeout-minutes: 30\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=wf)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert _pipeline_fails(fails) == []


def test_check_22_control_d_required_gate_continue_on_error_fail(tmp_path):
    """Control D: required gate continue-on-error true -> FAIL"""
    wf = (
        "name: Verify\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
        "      - name: Run verification gates\n"
        "        continue-on-error: true\n"
        "        run: python3 scripts/verify_all.py\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=wf)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert len(fails) >= 1
    assert any("continue-on-error" in f for f in fails)


def test_check_22_control_e_required_verify_conditional_skip_fail(tmp_path):
    """Control E: required verify job/step conditional skip -> FAIL"""
    wf = (
        "name: Verify\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
        "      - name: Run verification gates\n"
        "        if: github.event_name == 'push'\n"
        "        run: python3 scripts/verify_all.py\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=wf)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert len(fails) >= 1
    assert any("條件式略過" in f or "if:" in f for f in fails)


def test_check_22_control_f_diagnostic_if_failure_pass(tmp_path):
    """Control F: separate diagnostic if: failure() -> PASS"""
    wf = (
        "name: Verify\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 60\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
        "      - name: Run verification gates at .nvmrc\n"
        "        run: python3 scripts/verify_all.py\n"
        "      - name: Run verification gates at reviewed pinned LTS\n"
        "        run: python3 scripts/verify_all.py\n"
        "      - name: Diagnostic output\n"
        "        if: failure()\n"
        "        run: echo 'diagnostics'\n"
        "  gateway-windows:\n"
        "    runs-on: windows-latest\n"
        "    timeout-minutes: 30\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=wf)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert _pipeline_fails(fails) == []


def test_check_22_control_g_run_pipe_block_marker_pass(tmp_path):
    """Control G: run: | with no pipeline -> PASS"""
    wf = (
        "name: Verify\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 60\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
        "      - name: Run verification gates at .nvmrc\n"
        "        run: python3 scripts/verify_all.py\n"
        "      - name: Run verification gates at reviewed pinned LTS\n"
        "        run: python3 scripts/verify_all.py\n"
        "      - name: Multiline non-gate step\n"
        "        run: |\n"
        "          echo 'one'\n"
        "          echo 'done'\n"
        "  gateway-windows:\n"
        "    runs-on: windows-latest\n"
        "    timeout-minutes: 30\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=wf)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert _pipeline_fails(fails) == []


def test_check_22_control_h_run_gt_block_marker_pass(tmp_path):
    """Control H (updated by TD-221/B1): run: > folded block scalar is now rejected -> FAIL"""
    wf = (
        "name: Verify\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 60\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
        "      - name: Run verification gates\n"
        "        run: >\n"
        "          python3 scripts/verify_all.py\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=wf)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert any("禁止之 YAML 標記" in f for f in fails), fails


def test_check_22_control_i_quoted_pipe_pass(tmp_path):
    """Control I: quoted 'a|b' -> PASS"""
    wf = (
        "name: Verify\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 60\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
        "      - name: Run verification gates at .nvmrc\n"
        "        run: python3 scripts/verify_all.py\n"
        "      - name: Run verification gates at reviewed pinned LTS\n"
        "        run: python3 scripts/verify_all.py\n"
        "      - name: Quoted pipe test\n"
        "        run: echo \"option_a|option_b\"\n"
        "  gateway-windows:\n"
        "    runs-on: windows-latest\n"
        "    timeout-minutes: 30\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=wf)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert _pipeline_fails(fails) == []


def test_check_22_control_j_expression_or_not_pipeline_pass(tmp_path):
    """Control J: ${{ x || y }} -> not treated as shell pipeline"""
    wf = (
        "name: Verify\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 60\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
        "      - name: Run verification gates at .nvmrc\n"
        "        run: python3 scripts/verify_all.py\n"
        "      - name: Run verification gates at reviewed pinned LTS\n"
        "        run: python3 scripts/verify_all.py\n"
        "      - name: Expression test\n"
        "        run: echo \"${{ github.ref == 'refs/heads/main' || github.event_name == 'push' }}\"\n"
        "  gateway-windows:\n"
        "    runs-on: windows-latest\n"
        "    timeout-minutes: 30\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=wf)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert _pipeline_fails(fails) == []


def test_check_22_control_k_pipeline_with_shell_bash_pass(tmp_path):
    """Control K: actual pipeline with explicit shell: bash -> PASS"""
    wf = (
        "name: Verify\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 60\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
        "      - name: Run verification gates at .nvmrc\n"
        "        run: python3 scripts/verify_all.py\n"
        "      - name: Run verification gates at reviewed pinned LTS\n"
        "        run: python3 scripts/verify_all.py\n"
        "  gateway-windows:\n"
        "    runs-on: windows-latest\n"
        "    timeout-minutes: 30\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
        "      - name: Pipeline with bash\n"
        "        shell: bash\n"
        "        run: echo 'hello' | tr a-z A-Z\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=wf)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert _pipeline_fails(fails) == []


def test_check_22_control_l_pipeline_with_set_pipefail_pass(tmp_path):
    """Control L: actual pipeline with set -o pipefail first -> PASS"""
    wf = (
        "name: Verify\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 60\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
        "      - name: Run verification gates at .nvmrc\n"
        "        run: python3 scripts/verify_all.py\n"
        "      - name: Run verification gates at reviewed pinned LTS\n"
        "        run: python3 scripts/verify_all.py\n"
        "      - name: Pipefail pipeline\n"
        "        run: |\n"
        "          set -o pipefail\n"
        "          echo 'hello' | tr a-z A-Z\n"
        "  gateway-windows:\n"
        "    runs-on: windows-latest\n"
        "    timeout-minutes: 30\n"
        "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=wf)
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert _pipeline_fails(fails) == []


def test_check_22_other_workflow_unpinned_sha_fails(tmp_path):
    _setup_check_22_env(tmp_path)
    wf = (
        "name: Other\npermissions:\n  contents: read\njobs:\n  run:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - uses: actions/checkout@v4\n"
    )
    (tmp_path / ".github/workflows/extra.yml").write_text(wf, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any(f.startswith(".github/workflows/extra.yml:") and "40-hex" in f for f in fails), fails


def test_check_22_other_workflow_third_party_unpinned_fails(tmp_path):
    _setup_check_22_env(tmp_path)
    wf = (
        "name: Other\npermissions:\n  contents: read\njobs:\n  run:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - uses: someorg/tool@v2\n"
        "      - uses: someorg/no-ref\n"
        "      - uses: ./.github/actions/local\n"
    )
    (tmp_path / ".github/workflows/extra.yaml").write_text(wf, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("someorg/tool" in f and "40-hex" in f for f in fails), fails
    assert any("someorg/no-ref" in f and "缺少版本/SHA" in f for f in fails), fails
    assert not any("actions/local" in f for f in fails), fails


@pytest.mark.parametrize("perm_block", [
    'permissions:\n  issues: "write"\n  contents: read\n',
    "permissions:\n  issues: 'write'\n  contents: read\n",
    'permissions: "write-all"\n',
    'permissions: { contents: "write" }\n',
])
def test_check_22_quoted_write_permission_fails(tmp_path, perm_block):
    _setup_check_22_env(tmp_path)
    wf = f"name: Other\n{perm_block}jobs:\n  run:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n"
    (tmp_path / ".github/workflows/extra.yml").write_text(wf, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("寫入權限" in f and "extra.yml" in f for f in fails), fails


def test_check_22_other_workflow_write_permission_and_comment_ok(tmp_path):
    _setup_check_22_env(tmp_path)
    bad = (
        "name: Bad\npermissions:\n  contents: read\njobs:\n  run:\n    runs-on: ubuntu-latest\n"
        "    permissions: write-all\n    steps:\n      - run: echo ok\n"
    )
    (tmp_path / ".github/workflows/bad.yml").write_text(bad, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("bad.yml" in f and "寫入權限" in f for f in fails), fails
    (tmp_path / ".github/workflows/bad.yml").unlink()
    good = (
        "name: Good\npermissions:\n  contents: read # not write\njobs:\n  run:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n"
        "    steps:\n      - run: echo ok\n"
    )
    (tmp_path / ".github/workflows/good.yml").write_text(good, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert fails == [], fails


@pytest.mark.parametrize("perm_block", [
    "permissions:\n  contents: none # read\n",
    "permissions: { contents: none } # read\n",
    "permissions:\n  pull-requests: read\n",
])
def test_check_22_comment_spoofed_contents_read_fails(tmp_path, perm_block):
    _setup_check_22_env(tmp_path)
    wf = f"name: Other\n{perm_block}jobs:\n  run:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n"
    (tmp_path / ".github/workflows/extra.yml").write_text(wf, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("缺少頂層 'permissions: contents: read'" in f and "extra.yml" in f for f in fails), fails


def test_check_22_missing_verify_yml_fails(tmp_path):
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / "requirements.txt").write_text("pytest==9.0.0\n", encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("verify.yml:0" in f and "不存在" in f for f in fails), fails


def test_check_22_blank_line_and_scope_in_permissions(tmp_path):
    _setup_check_22_env(tmp_path)
    wf = (
        "name: Blank\npermissions:\n\n  contents: read\n"
        "jobs:\n  run:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: echo ok\n"
    )
    (tmp_path / ".github/workflows/blank_ok.yml").write_text(wf, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("標準兩行" in f and "blank_ok.yml" in f for f in fails), fails
    (tmp_path / ".github/workflows/blank_ok.yml").unlink()

    wf_reset = (
        "name: Reset\npermissions:\non:\n  contents: read\n"
        "jobs:\n  run:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n"
    )
    (tmp_path / ".github/workflows/reset.yml").write_text(wf_reset, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("缺少頂層 'permissions: contents: read'" in f and "reset.yml" in f for f in fails), fails
    (tmp_path / ".github/workflows/reset.yml").unlink()

    wf_note = (
        "name: Note\npermissions:\n  note\n  contents: read\n"
        "jobs:\n  run:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: echo ok\n"
    )
    (tmp_path / ".github/workflows/note.yml").write_text(wf_note, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("非法 YAML 語法" in f and "note.yml" in f for f in fails), fails
    (tmp_path / ".github/workflows/note.yml").unlink()

    after_env = (
        "name: EnvAfter\npermissions:\n  contents: read\nenv:\n  MODE: write\n"
        "jobs:\n  run:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n"
    )
    (tmp_path / ".github/workflows/env_after.yml").write_text(after_env, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("env_after.yml:5" in f and "寫入權限" in f for f in fails), fails
    (tmp_path / ".github/workflows/env_after.yml").unlink()

    no_perm_env = (
        "name: NoPerm\nenv:\n  MODE: write\npermissions:\n  contents: read\n"
        "jobs:\n  run:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n"
    )
    (tmp_path / ".github/workflows/noperm.yml").write_text(no_perm_env, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("noperm.yml:3" in f and "寫入權限" in f for f in fails), fails
    (tmp_path / ".github/workflows/noperm.yml").unlink()

    indented_jobs = (
        "name: IndJobs\non:\n  workflow_dispatch:\n    inputs:\n      jobs:\n        description: x\n"
        "permissions:\n  contents: read\n"
        "jobs:\n  run:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: echo ok\n"
    )
    (tmp_path / ".github/workflows/indjobs.yml").write_text(indented_jobs, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert fails == [], fails


@pytest.mark.parametrize("variant", [
    '"permissions":\n  contents: write\n',
    'permissions :\n  contents: write\n',
    'permissions: {\n  contents: write\n}\n',
    'permissions: &p\n  contents: write\n',
    'permissions: !!map\n  contents: write\n',
])
def test_check_22_b2_yaml_write_variants_fail(tmp_path, variant):
    _setup_check_22_env(tmp_path)
    vp = tmp_path / ".github/workflows/verify.yml"
    orig = vp.read_text(encoding="utf-8")
    assert "permissions:\n  contents: read\n" in orig
    vp.write_text(orig.replace("permissions:\n  contents: read\n", variant, 1), encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("寫入權限" in f and "verify.yml" in f for f in fails), fails


@pytest.mark.parametrize("step_line", [
    '      - {uses: actions/checkout@v4}\n',
    '      - "uses": actions/checkout@v4\n',
    '      - uses : actions/checkout@v4\n',
    '      - { name: ck, "uses" : "actions/checkout@v4", with: { ref: main } }\n',
])
def test_check_22_b2_uses_variants_fail(tmp_path, step_line):
    _setup_check_22_env(tmp_path)
    vp = tmp_path / ".github/workflows/verify.yml"
    orig = vp.read_text(encoding="utf-8")
    updated, count = re.subn(r"(?m)^      - uses: actions/checkout@[0-9a-f]{40}\n", lambda _m: step_line, orig, count=1)
    assert count == 1, orig
    vp.write_text(updated, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("40-hex" in f and "verify.yml" in f for f in fails), fails


@pytest.mark.parametrize("wf", [
    "name: JobInline\njobs:\n  run:\n    permissions: { contents: read }\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n",
    "name: IndInline\non:\n  permissions: { contents: read }\njobs:\n  run:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n",
    "name: WrongKeyInline\npermissions: { issues: read }\njobs:\n  run:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n",
    "name: JobBlock\njobs:\n  run:\n    permissions:\n      contents: read\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n",
    "name: IndBlock\non:\n  permissions:\n    contents: read\njobs:\n  run:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n",
    "name: AfterJobsInline\njobs:\n  run:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\npermissions: { contents: read }\n",
    "name: AfterJobsBlock\njobs:\n  run:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\npermissions:\n  contents: read\n",
])
def test_check_22_non_top_level_contents_read_rejected(tmp_path, wf):
    _setup_check_22_env(tmp_path)
    (tmp_path / ".github/workflows/extra.yml").write_text(wf, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("缺少頂層 'permissions: contents: read'" in f and "extra.yml" in f for f in fails), fails


def test_check_22_required_job_if_fails(tmp_path):
    _setup_check_22_env(tmp_path)
    vp = tmp_path / ".github/workflows/verify.yml"
    vp.write_text(
        vp.read_text(encoding="utf-8").replace(
            "  verify:\n", "  verify:\n    if: always()\n", 1
        ),
        encoding="utf-8",
        newline="\n",
    )
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("必要驗證工作 'verify'" in f and "條件式跳過" in f for f in fails), fails


def test_check_22_other_workflow_inline_and_quoted_read_pass(tmp_path):
    """Updated by TD-221/B1: inline flow-mapping permissions is forbidden; only canonical 2-line passes."""
    _setup_check_22_env(tmp_path)
    wf = "name: Inline\npermissions: { contents: 'read' } # ok\njobs:\n  run:\n    if: always()\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - name: s1\n        if: always()\n        run: echo ok\n"
    (tmp_path / ".github/workflows/inline.yml").write_text(wf, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("標準兩行" in f and "inline.yml" in f for f in fails), fails


def test_check_22_other_workflow_continue_on_error_and_pipeline_fail(tmp_path):
    _setup_check_22_env(tmp_path)
    wf = (
        "name: Other\npermissions:\n  contents: read\njobs:\n  j1:\n    runs-on: ubuntu-latest\n"
        "    continue-on-error: true # masked\n    steps:\n"
        "      - name: s1\n        continue-on-error: 'true'\n        run: echo a | cat\n"
    )
    (tmp_path / ".github/workflows/extra.yml").write_text(wf, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert sum("continue-on-error" in f and "extra.yml" in f for f in fails) == 2, fails
    assert any("pipeline" in f.lower() and "extra.yml" in f for f in fails), fails


def test_check_22_real_windows_full_workflow_present_and_passes():
    repo_root_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    wf_path = os.path.join(repo_root_path, ".github", "workflows", "windows-full.yml")
    assert os.path.isfile(wf_path), "missing .github/workflows/windows-full.yml"
    content = open(wf_path, "r", encoding="utf-8").read()
    assert "name: Windows Full Tests" in content and "name: Verify\n" not in content
    fails, infos = check_22_ci_supply_chain(repo_root_path)
    assert fails == [], fails
    assert any("windows-full.yml 工作流程管道與必要閘門 fail-closed 驗證通過" in i for i in infos), infos


def test_check_22_current_repo_workflow_pass():
    """Prove current legal repository workflow shape is not falsely rejected"""
    repo_root_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    fails, infos = check_22_ci_supply_chain(repo_root_path)
    assert len(fails) == 0


# ---------------------------------------------------------------------------
# CHECK 25 Tests: Mechanical Governance v1 Integrity Guard
# ---------------------------------------------------------------------------

def test_check_25_current_repo_pass():
    """Verify current repo passes CHECK 25 with 0 failures."""
    repo_root_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    fails, infos = check_25_mechanical_governance_v1_guard(repo_root_path)
    assert fails == [], f"Current repo failed CHECK 25: {fails}"


def _setup_check_25_env(tmp_path):
    """Sets up a complete valid mock repo root for CHECK 25 negative testing."""
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    files_to_copy = [
        ("docs/governance/rule-registry.json", "docs/governance/rule-registry.json"),
        ("scripts/governance_preflight.py", "scripts/governance_preflight.py"),
        (".githooks/pre-push", ".githooks/pre-push"),
        ("scripts/install_git_hooks.py", "scripts/install_git_hooks.py"),
        (".agents/rules/prompt-preflight.md", ".agents/rules/prompt-preflight.md"),
        (".claude/rules/auditor-selftest.md", ".claude/rules/auditor-selftest.md"),
        (".agents/rules/git-and-reporting.md", ".agents/rules/git-and-reporting.md"),
        ("docs/ops/antigravity-environment-baseline.md", "docs/ops/antigravity-environment-baseline.md"),
        ("docs/TASKBOARD.md", "docs/TASKBOARD.md"),
    ]
    for src_rel, dst_rel in files_to_copy:
        src = os.path.join(repo_root, src_rel)
        dst = tmp_path / dst_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, str(dst))


def test_check_25_missing_rule_registry_fail(tmp_path):
    _setup_check_25_env(tmp_path)
    (tmp_path / "docs" / "governance" / "rule-registry.json").unlink()
    fails, infos = check_25_mechanical_governance_v1_guard(str(tmp_path))
    assert any("rule-registry.json" in f and "不存在" in f for f in fails)


def test_check_25_duplicate_rule_id_fail(tmp_path):
    _setup_check_25_env(tmp_path)
    reg_file = tmp_path / "docs" / "governance" / "rule-registry.json"
    data = json.loads(reg_file.read_text(encoding="utf-8"))
    data["rules"].append(data["rules"][0])
    reg_file.write_text(json.dumps(data), encoding="utf-8")
    fails, infos = check_25_mechanical_governance_v1_guard(str(tmp_path))
    assert any("重複" in f or "duplicate" in f.lower() for f in fails)


def test_check_25_missing_rule_id_fail(tmp_path):
    _setup_check_25_env(tmp_path)
    reg_file = tmp_path / "docs" / "governance" / "rule-registry.json"
    data = json.loads(reg_file.read_text(encoding="utf-8"))
    data["rules"] = [r for r in data["rules"] if r["id"] != "GOV-M1-004"]
    reg_file.write_text(json.dumps(data), encoding="utf-8")
    fails, infos = check_25_mechanical_governance_v1_guard(str(tmp_path))
    assert any("GOV-M1-004" in f for f in fails)


def test_check_25_missing_pre_push_hook_fail(tmp_path):
    _setup_check_25_env(tmp_path)
    (tmp_path / ".githooks" / "pre-push").unlink()
    fails, infos = check_25_mechanical_governance_v1_guard(str(tmp_path))
    assert any(".githooks/pre-push" in f and "不存在" in f for f in fails)


def test_check_25_wrong_pre_push_shebang_fail(tmp_path):
    _setup_check_25_env(tmp_path)
    hook = tmp_path / ".githooks" / "pre-push"
    content = hook.read_text(encoding="utf-8").replace("#!/bin/sh", "#!/bin/bash")
    hook.write_text(content, encoding="utf-8")
    fails, infos = check_25_mechanical_governance_v1_guard(str(tmp_path))
    assert any("第一行必須為 '#!/bin/sh'" in f for f in fails)


def test_check_25_pre_push_not_wired_fail(tmp_path):
    _setup_check_25_env(tmp_path)
    hook = tmp_path / ".githooks" / "pre-push"
    hook.write_text("#!/bin/sh\necho no preflight\n", encoding="utf-8")
    fails, infos = check_25_mechanical_governance_v1_guard(str(tmp_path))
    assert any("governance_preflight" in f for f in fails)


def test_check_25_missing_execution_contract_in_prompt_preflight_fail(tmp_path):
    _setup_check_25_env(tmp_path)
    f = tmp_path / ".agents" / "rules" / "prompt-preflight.md"
    f.write_text(f.read_text(encoding="utf-8").replace("BEGIN_HHAI_EXECUTION_CONTRACT", "OLD_BLOCK"), encoding="utf-8")
    fails, infos = check_25_mechanical_governance_v1_guard(str(tmp_path))
    assert any("Execution Contract" in f_msg for f_msg in fails)


def test_check_25_missing_e25_in_auditor_selftest_fail(tmp_path):
    _setup_check_25_env(tmp_path)
    f = tmp_path / ".claude" / "rules" / "auditor-selftest.md"
    f.write_text(f.read_text(encoding="utf-8").replace("E25", "E99"), encoding="utf-8")
    fails, infos = check_25_mechanical_governance_v1_guard(str(tmp_path))
    assert any("E25" in f_msg for f_msg in fails)


def test_check_25_taskboard_missing_recovery_trigger_fail(tmp_path):
    _setup_check_25_env(tmp_path)
    f = tmp_path / "docs" / "TASKBOARD.md"
    f.write_text(f.read_text(encoding="utf-8").replace("antigravity-environment-baseline.md", "other-doc.md"), encoding="utf-8")
    fails, infos = check_25_mechanical_governance_v1_guard(str(tmp_path))
    assert any("recovery trigger" in f_msg or "antigravity-environment-baseline.md" in f_msg for f_msg in fails)


# ---------------------------------------------------------------------------
# Section 33 Negative Controls: State Convergence Guards (A - F)
# ---------------------------------------------------------------------------

def test_check_24_section_5_4_active_b_task_queue_fail(tmp_path):
    """Negative control A: Section 5.4 containing active B-task queue must FAIL CHECK 24."""
    docs = tmp_path / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    tb = docs / "TASKBOARD.md"
    tb.write_text("# 看板\n**最後更新**：2026-09-22，活動看板狀態請參見 NEXT_WORK 與 NEXT_SLICE。\n", encoding="utf-8")
    rb = docs / "refactor-backlog.md"
    rb.write_text(
        "### 5.4 進行中／等待回報\n\n"
        "參見 [docs/TASKBOARD.md](TASKBOARD.md) 之 **NEXT_WORK** 與 **NEXT_SLICE**。\n"
        "- B-109：進行中（M3 READY）\n"
        "56. **Some historical item**\n",
        encoding="utf-8",
    )
    fails, infos = check_24_active_state_projection_guard(str(tmp_path))
    assert any("§5.4 為 POINTER_ONLY，不得重新形成 active task queue 條目" in f for f in fails)


def test_check_8_last_updated_b_task_or_m_stage_lifecycle_copy_fail(tmp_path):
    """Negative control B: last-updated containing B-task or M-stage lifecycle copy must FAIL CHECK 8."""
    docs = tmp_path / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    tb = docs / "TASKBOARD.md"
    # Case 1: B-task ID in last-updated
    tb.write_text(
        _make_taskboard_content(
            last_updated="**最後更新**：2026-09-22，NEXT_WORK = B-109，NEXT_SLICE = M3 READY"
        ),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert any("不得保存當前任務 ID" in f or "不得保存 M 階段生命週期副本" in f for f in fails)

    # Case 2: M-stage copy in last-updated
    tb.write_text(
        _make_taskboard_content(
            last_updated="**最後更新**：2026-09-22，NEXT_WORK 與 NEXT_SLICE，M3 CLOSED"
        ),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert any("不得保存 M 階段生命週期副本" in f or "不得保存審查或結案結論" in f for f in fails)


def test_check_8_last_updated_sha_checkpoint_fail(tmp_path):
    """Negative control C: last-updated containing SHA or checkpoint still fails CHECK 8."""
    docs = tmp_path / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    tb = docs / "TASKBOARD.md"
    tb.write_text(
        _make_taskboard_content(
            last_updated="**最後更新**：2026-09-22，NEXT_WORK 與 NEXT_SLICE，checkpoint 34babd5..HEAD"
        ),
        encoding="utf-8",
    )
    fails, infos = check_8_taskboard_head(str(tmp_path))
    assert any("checkpoint" in f or "HEAD" in f or "commit range" in f for f in fails)


def test_check_25_corrupt_state_authority_policy_remaining_work_fail(tmp_path):
    """Negative control D: Corrupting state_authority_policy.remaining_work_authority must FAIL CHECK 25."""
    _setup_check_25_env(tmp_path)
    reg_path = tmp_path / "docs" / "governance" / "rule-registry.json"
    with open(reg_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    data["state_authority_policy"]["remaining_work_authority"] = "docs/WRONG.md"
    with open(reg_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)

    fails, infos = check_25_mechanical_governance_v1_guard(str(tmp_path))
    assert any("state_authority_policy.remaining_work_authority 預期為" in f for f in fails)


def test_check_25_corrupt_runtime_surface_policy_kernel_path_fail(tmp_path):
    """Negative control E: Corrupting runtime_surface_policy.kernel_path or required fields must FAIL CHECK 25."""
    _setup_check_25_env(tmp_path)
    reg_path = tmp_path / "docs" / "governance" / "rule-registry.json"
    with open(reg_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    # Corrupt kernel_path
    data["runtime_surface_policy"]["kernel_path"] = "WRONG_AGENTS.md"
    with open(reg_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)

    fails, infos = check_25_mechanical_governance_v1_guard(str(tmp_path))
    assert any("runtime_surface_policy.kernel_path 預期為" in f for f in fails)

    # Corrupt required fields (e.g. empty kernel_required_anchors)
    data["runtime_surface_policy"]["kernel_path"] = "AGENTS.md"
    data["runtime_surface_policy"]["kernel_required_anchors"] = []
    with open(reg_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)

    fails, infos = check_25_mechanical_governance_v1_guard(str(tmp_path))
    assert any("runtime_surface_policy.kernel_required_anchors 不相符" in f for f in fails)


def test_check_consistency_k4a_state_compliant_pass(tmp_path):
    """Negative control F: Current compliant fixture must PASS CHECK 8, 24, and 25."""
    _setup_check_25_env(tmp_path)
    # Also provide compliant refactor-backlog.md with section 5.4
    rb = tmp_path / "docs" / "refactor-backlog.md"
    rb.write_text(
        "### 5.3 使用者裁決\n- 裁決記錄\n\n"
        "### 5.4 進行中／等待回報\n\n"
        "參見 [docs/TASKBOARD.md](TASKBOARD.md) 之 **NEXT_WORK** 與 **NEXT_SLICE**。\n"
        "剩餘工作權威：docs/TASKBOARD.md。\n\n"
        "56. **Some historical item**\n",
        encoding="utf-8",
    )
    # Run CHECK 8
    fails8, _ = check_8_taskboard_head(str(tmp_path))
    assert fails8 == [], f"CHECK 8 failed on compliant fixture: {fails8}"

    # Run CHECK 24
    fails24, _ = check_24_active_state_projection_guard(str(tmp_path))
    assert fails24 == [], f"CHECK 24 failed on compliant fixture: {fails24}"

    # Run CHECK 25
    fails25, _ = check_25_mechanical_governance_v1_guard(str(tmp_path))
    assert fails25 == [], f"CHECK 25 failed on compliant fixture: {fails25}"



# ---------------------------------------------------------------------------
# CHECK 26 Tests: M2 Plan-vs-Actual / Evidence Integrity Replay Guard
# ---------------------------------------------------------------------------

def test_check_26_missing_execution_record_fail(tmp_path):
    fails, infos = check_26_plan_actual_evidence_integrity(str(tmp_path))
    assert len(fails) >= 1
    assert any("execution-record.json" in f and "不存在" in f for f in fails)


def test_check_26_valid_execution_record_pass(tmp_path):
    import execution_record
    gov_dir = tmp_path / "docs" / "governance"
    gov_dir.mkdir(parents=True)
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir(parents=True)
    script_file = scripts_dir / "execution_record.py"
    script_file.write_text("# dummy script", encoding="utf-8")

    from test_execution_record import make_valid_record
    rec = make_valid_record(str(tmp_path))

    rec_file = gov_dir / "execution-record.json"
    rec_file.write_text(json.dumps(rec, indent=2), encoding="utf-8")

    # In tmp_path, we test without git checking
    ok, msg = execution_record.validate_execution_record(rec, repo_root=str(tmp_path), check_git=False)
    assert ok is True


def test_check_26_external_artifact_verified_counterexample_fails(tmp_path):
    """
    Integration counterexample entering genuinely through check_26_plan_actual_evidence_integrity:
    Temp Git baseline + structurally valid malicious record + valid task-local external file +
    correct hash + status=VERIFIED => CHECK 26 FAIL.
    Strictly forbids monkeypatching validator.
    """
    # 1. Initialize temp git repo
    subprocess.run(["git", "init"], cwd=str(tmp_path), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(tmp_path), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), capture_output=True, check=True)

    # 2. Setup repo files and initial commit
    gov_dir = tmp_path / "docs" / "governance"
    gov_dir.mkdir(parents=True)
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir(parents=True)
    script_file = scripts_dir / "execution_record.py"
    script_content = b"# dummy execution record script\n"
    script_file.write_bytes(script_content)

    subprocess.run(["git", "add", "."], cwd=str(tmp_path), capture_output=True, check=True)
    subprocess.run(["git", "commit", "-m", "initial base commit"], cwd=str(tmp_path), capture_output=True, check=True)

    base_oid = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(tmp_path), capture_output=True, text=True, check=True).stdout.strip().lower()

    # 3. Create valid task-local external artifact
    task_id = "TASK-B107-TEST"
    dot_git = tmp_path / ".git"
    art_path = dot_git / f"{task_id}-artifact.json"
    art_content = b'{"hello": "world"}'
    art_path.write_bytes(art_content)
    art_sha256 = hashlib.sha256(art_content).hexdigest()

    rec_rel = "docs/governance/execution-record.json"
    gen_sha = hashlib.sha256(script_content).hexdigest()

    # 4. Create structurally valid malicious record:
    # All fields, diffs, generators, and hashes match truth, EXCEPT status=VERIFIED on EXTERNAL_ARTIFACT
    malicious_record = {
        "schema_version": 1,
        "governance_version": "B109-M2",
        "task_id": task_id,
        "base_oid": base_oid,
        "plan": {
            "allowed_paths": [rec_rel],
            "required_paths": [rec_rel],
            "max_plan_revisions": 3,
            "revision_count": 0,
            "plan_origin": "EXTERNAL_MACRO_PROMPT",
        },
        "actual": {
            "changed_paths": [rec_rel],
        },
        "evidence": [
            {
                "id": "EV_DIFF",
                "origin": "MACHINE_DERIVED",
                "verification_status": "VERIFIED",
                "source_kind": "GIT_DIFF",
                "generator": {
                    "path": "scripts/execution_record.py",
                    "sha256": gen_sha,
                },
                "description": "Deterministic Git diff replay",
            },
            {
                "id": "EV_EXT_MALICIOUS",
                "origin": "USER_PROVIDED",
                "verification_status": "VERIFIED",  # Malicious assertion on EXTERNAL_ARTIFACT
                "source_kind": "EXTERNAL_ARTIFACT",
                "external_artifact": {
                    "task_id": task_id,
                    "path": f".git/{task_id}-artifact.json",
                    "sha256": art_sha256,
                },
                "description": "Valid external file and hash, but invalid status VERIFIED",
            },
        ],
        "report_claims": [
            {
                "claim_id": "CLAIM_1",
                "claim_text": "Claim referencing external artifact",
                "evidence_ids": ["EV_DIFF", "EV_EXT_MALICIOUS"],
            },
        ],
    }

    rec_file = tmp_path / rec_rel
    rec_file.write_text(json.dumps(malicious_record, indent=2), encoding="utf-8")

    # 5. Genuinely invoke check_26_plan_actual_evidence_integrity without monkeypatching
    fails, infos = check_26_plan_actual_evidence_integrity(root_dir=str(tmp_path), as_if_committed=True)
    assert len(fails) >= 1, "CHECK 26 must FAIL on malicious record claiming VERIFIED for EXTERNAL_ARTIFACT"
    assert any("EXTERNAL_ARTIFACT cannot have verification_status VERIFIED" in f for f in fails)



def test_check16_future_commit_matches_current_authoritative_logic(tmp_path):
    d = tmp_path / 'docs'
    d.mkdir()
    log = d / 'EXEC-LOG.md'
    log.write_bytes(b'| commit | status |\n|---|---|\n| a1b2c3d | ok |\n')
    old, _ = check_16_exec_log_cadence(str(tmp_path), git_count=1, git_is_ancestor=True)
    new, _ = check_16_exec_log_cadence(str(tmp_path), git_count=1, git_is_ancestor=True,
                                      future_commits=0)
    assert old == new == []
    future, _ = check_16_exec_log_cadence(str(tmp_path), git_count=1, git_is_ancestor=True,
                                         future_commits=1)
    assert len(future) == 1 and '落後 HEAD 2' in future[0]
    corrected, _ = check_16_exec_log_cadence(str(tmp_path), git_count=0, git_is_ancestor=True,
                                            future_commits=1)
    assert corrected == []
    invalid, _ = check_16_exec_log_cadence(str(tmp_path), git_count=0, git_is_ancestor=True,
                                          planned_log_text='| latest |\n| GARBAGE |\n', future_commits=1)
    assert invalid
    ghost, _ = check_16_exec_log_cadence(str(tmp_path), git_count=0, git_is_ancestor=False,
                                        future_commits=1)
    assert ghost
    skip, _ = check_16_exec_log_cadence(str(tmp_path), git_count=400, git_is_ancestor=True,
                                       planned_log_text='| commit | status |\n|---|---|\n| BOOTSTRAP | ok |\n',
                                       future_commits=1)
    assert skip == []  # Identical to CHECK16's existing BOOTSTRAP semantics.


# B-116 G4 F-C20-01: GFM rows may omit the trailing pipe; CHECK 20 must still count their cells
# and must not stop scanning the rest of the table at such a row.

def test_b116_c20_row_without_trailing_pipe_is_counted(tmp_path):
    doc = tmp_path / "trail.md"
    doc.write_text("| A | B | C |\n|---|---|---|\n| one | two | three\n| x | y | z |\n", encoding="utf-8", newline="\n")
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert fails == []
    # Real F-C20-01 shape: an extra unescaped pipe inside the last cell of a row without a trailing pipe.
    doc.write_text("| A | B | C |\n|---|---|---|\n| one | two | three。 | **extra**\n", encoding="utf-8", newline="\n")
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert len(fails) == 1 and "data=4, header=3" in fails[0]


def test_b116_c20_rows_after_trailing_pipe_less_row_are_still_scanned(tmp_path):
    doc = tmp_path / "after.md"
    doc.write_text("| A | B |\n|---|---|\n| one | two\n| bad | col | extra |\n", encoding="utf-8", newline="\n")
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert len(fails) == 1 and "after.md:4" in fails[0]


def test_b116_c20_trailing_pipe_less_header_and_separator(tmp_path):
    doc = tmp_path / "hdr.md"
    doc.write_text("| A | B\n|---|---\n| one | two |\n| x | y | z |\n", encoding="utf-8", newline="\n")
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert len(fails) == 1 and "hdr.md:4" in fails[0]


def test_b116_c20_escaped_trailing_pipe_is_cell_content(tmp_path):
    doc = tmp_path / "esc.md"
    # The final pipe is escaped, so it is content of cell B, not the frame: still two cells.
    doc.write_text("| A | B |\n|---|---|\n| one | two \\|\n", encoding="utf-8", newline="\n")
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert fails == []
    doc.write_text("| A | B |\n|---|---|\n| one | two \\| three |\n", encoding="utf-8", newline="\n")
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert fails == []


def test_b116_c20_continuity_counts_trailing_pipe_less_row_after_blank(tmp_path):
    doc = tmp_path / "cut.md"
    doc.write_text("| header |\n|---|\n| row1 |\n\n| row2\n", encoding="utf-8", newline="\n")
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert any("表格被空白行切斷" in f and "row2" in f for f in fails)


def test_b116_c20_single_pipe_line_is_not_a_row_for_check20_and_check26(tmp_path):
    # Second-opinion B01 (2026-10-30): a lone "|" after a table is a paragraph in cmark-gfm.
    import check_consistency as cc
    assert cc._c20_table_cells("|") is None and cc._is_table_row("|") is False
    assert cc._c20_table_cells("||") == [""] and cc._c20_table_cells("| |") == [""]
    d = tmp_path / "docs"
    d.mkdir()
    (d / "EXEC-LOG.md").write_text(
        "| 批次 commit | 日期 | 檢查範圍 | 結果 | 攔截紀錄 |\n"
        "|---|---|---|---|---|\n"
        "| abc | d | T1-261030：done | ok | none |\n"
        "|\n"
        "ordinary paragraph\n",
        encoding="utf-8", newline="\n")
    fails, _ = check_20_markdown_table_continuity(str(tmp_path))
    assert fails == []
    assert cc._c26_latest_exec_task_id(str(tmp_path)) == ("T1-261030", None)
    # Mutation guard: a trailing-pipe-less real row after the last row is still the latest record.
    (d / "EXEC-LOG.md").write_text(
        "| 批次 commit | 日期 | 檢查範圍 | 結果 | 攔截紀錄 |\n"
        "|---|---|---|---|---|\n"
        "| abc | d | T1-261030：done | ok | none |\n"
        "| def | d | T2-261030：next | ok | none\n",
        encoding="utf-8", newline="\n")
    assert cc._c26_latest_exec_task_id(str(tmp_path)) == ("T2-261030", None)


# ---------------------------------------------------------------------------
# CHECK 30 Tests: TASKBOARD single-line markers (B-117 G7-b2)
# ---------------------------------------------------------------------------

_C30_GOOD = [
    "# 看板",
    "**NEXT_WORK**：B-117",
    "**NEXT_SLICE**：G7-b2 某切片",
    "**最後更新**：2026-11-18；某批",
    "| ID | 狀態 | 項目 | 備註 |",
]


def _c30_run(tmp_path, lines):
    docs = tmp_path / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "TASKBOARD.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return check_30_taskboard_single_line_markers(str(tmp_path))


def test_check_30_pass_three_markers_exactly_once(tmp_path):
    fails, infos = _c30_run(tmp_path, _C30_GOOD)
    assert fails == []
    assert len(infos) == 3


@pytest.mark.parametrize("marker", ["NEXT_WORK", "NEXT_SLICE", "最後更新"])
def test_check_30_fail_when_marker_is_missing(tmp_path, marker):
    lines = [l for l in _C30_GOOD if "**" + marker + "**" not in l]
    fails, _ = _c30_run(tmp_path, lines)
    assert len(fails) == 1 and "缺少『" + marker + "』" in fails[0]


@pytest.mark.parametrize("marker", ["NEXT_WORK", "NEXT_SLICE", "最後更新"])
def test_check_30_fail_when_marker_is_duplicated(tmp_path, marker):
    dup = "**" + marker + "**：第二行"
    fails, _ = _c30_run(tmp_path, _C30_GOOD + ["", dup])
    assert len(fails) == 1 and "恰一行，找到 2 行" in fails[0] and marker in fails[0]


@pytest.mark.parametrize("prefix", ["- ", "* ", "> ", "  "])
def test_check_30_counts_prefixed_duplicates(tmp_path, prefix):
    fails, _ = _c30_run(tmp_path, _C30_GOOD + [prefix + "**NEXT_SLICE**：藏在清單裡的第二行"])
    assert len(fails) == 1 and "NEXT_SLICE" in fails[0]


def test_check_30_fail_when_payload_is_blank_or_on_next_line(tmp_path):
    lines = [l if "**NEXT_SLICE**" not in l else "**NEXT_SLICE**：" for l in _C30_GOOD]
    fails, _ = _c30_run(tmp_path, lines + ["G7-b2 內容換到下一行"])
    assert len(fails) == 1 and "不為空白" in fails[0]


def test_check_30_ignores_marker_text_inside_a_longer_line(tmp_path):
    quoted = "| B-1 | 待辦 | 說明文字含 **NEXT_SLICE**：與 **最後更新**： 字樣 | — |"
    fails, infos = _c30_run(tmp_path, _C30_GOOD + [quoted])
    assert fails == [] and len(infos) == 3


def test_check_30_accepts_half_width_colon_and_counts_it_as_a_duplicate(tmp_path):
    """第二意見 O1（B117-G7B2）：全形與半形冒號都算標記；半形冒號的第二行同樣被計為重複。"""
    half = [l.replace("：", ":", 1) if "**NEXT_SLICE**" in l else l for l in _C30_GOOD]
    fails, infos = _c30_run(tmp_path, half)
    assert fails == [] and len(infos) == 3
    fails, _ = _c30_run(tmp_path, _C30_GOOD + ["**NEXT_SLICE**:半形冒號的第二行"])
    assert len(fails) == 1 and "恰一行，找到 2 行" in fails[0]
    fails, _ = _c30_run(tmp_path, [l for l in _C30_GOOD if "**NEXT_SLICE**" not in l] + ["**NEXT_SLICE**:"])
    assert len(fails) == 1 and "不為空白" in fails[0]


def test_check_30_fail_closed_when_taskboard_is_missing_or_not_utf8(tmp_path):
    fails, _ = check_30_taskboard_single_line_markers(str(tmp_path))
    assert len(fails) == 1 and "讀取失敗" in fails[0]
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "TASKBOARD.md").write_bytes(b"\xff\xfe\x00bad")
    fails, _ = check_30_taskboard_single_line_markers(str(tmp_path))
    assert len(fails) == 1 and "讀取失敗" in fails[0]


def test_check_30_real_taskboard_passes():
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    fails, infos = check_30_taskboard_single_line_markers(root)
    assert fails == [], fails
    assert len(infos) == 3

# ---------------------------------------------------------------------------
# CHECK 31 Tests: S1 Root-Cause Registry Guard (B-117 D8 / TD-101)
# ---------------------------------------------------------------------------

def test_check_31_fail_closed_when_registry_missing(tmp_path):
    fails, _ = check_31_s1_registry_guard(str(tmp_path))
    assert len(fails) == 1 and "無法讀取" in fails[0]


def test_check_31_real_repo_passes():
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    if not os.path.isfile(os.path.join(root, "docs", "governance", "s1-registry.json")):
        pytest.skip("docs/governance/s1-registry.json not present in Base prior to apply")
    fails, infos = check_31_s1_registry_guard(root)
    assert fails == [], fails
    reg_path = os.path.join(root, "docs", "governance", "s1-registry.json")
    with open(reg_path, "rb") as fh:
        expected_causes = len(json.loads(fh.read().decode("utf-8"))["causes"])
    assert expected_causes >= 26
    assert any(re.search(rf"(?<!prior_)causes={expected_causes}\b", i) for i in infos), infos


# ---------------------------------------------------------------------------
# CHECK 32 Tests: TASKBOARD Row-Length Guard (B-117 G7-b3b3-2)
# ---------------------------------------------------------------------------

def test_check_32_fail_closed_when_missing(tmp_path):
    fails, _ = check_32_taskboard_row_length_guard(str(tmp_path))
    assert len(fails) == 1 and "無法讀取" in fails[0]


def test_check_32_oversized_row_and_real_repo_control(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "T"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "t@example.test"], check=True)
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "TASKBOARD.md").write_bytes(b"| B-01 | \xe5\xbe\x85\xe8\xbe\xa6 | ok | |\n")
    (docs / "refactor-backlog.md").write_bytes(b"")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "base"], check=True)
    oid = subprocess.check_output(["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True).strip()
    (docs / "refactor-backlog.md").write_bytes(f"\u4e0a\u6b21\u6838\u5c0d\u901a\u904e\u7684 HEAD\uff1a{oid}\n".encode("utf-8"))

    fails, infos = check_32_taskboard_row_length_guard(str(tmp_path))
    assert fails == [], fails
    assert any("2500" in i for i in infos)

    (docs / "TASKBOARD.md").write_bytes(f"| B-01 | \xe5\xbe\x85\xe8\xbe\xa6 | {'x' * 2500} | |\n".encode("utf-8"))
    fails_bad, _ = check_32_taskboard_row_length_guard(str(tmp_path))
    assert any("超過上限 2500" in f for f in fails_bad), fails_bad

    real_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    if not os.path.isfile(os.path.join(real_root, "docs", "archive", "TASKBOARD-ARCHIVE-0003.md")):
        pytest.skip("CHECK 32 archive control not yet applied prior to b3b3-2")
    real_fails, real_infos = check_32_taskboard_row_length_guard(real_root)
    assert real_fails == [], real_fails
    assert any("過渡例外 8 列" in i for i in real_infos), real_infos


@pytest.mark.parametrize("old,new,expect", [
    ("\njobs:\n", '\n"jobs":\n', "40-hex"),
    ("\njobs:\n", "\njobs :\n", "40-hex"),
    ("\njobs:\n", "\njobs:\n  # keep\n", "40-hex"),
])
def test_check_22_b2_unpinned_uses_any_jobs_key_fails(tmp_path, old, new, expect):
    _setup_check_22_env(tmp_path)
    vp = tmp_path / ".github/workflows/verify.yml"
    orig = vp.read_text(encoding="utf-8")
    assert old in orig
    text, count = re.subn(r"(?m)^      - uses: actions/checkout@[0-9a-f]{40}", "      - uses: actions/checkout@v4", orig.replace(old, new, 1), count=1)
    assert count == 1
    vp.write_text(text, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any(expect in f and "verify.yml" in f for f in fails), fails


@pytest.mark.parametrize("line,expect", [
    ("      - { name: Don't, uses: actions/checkout@v4 }\n", "非法 YAML 語法"),
    ("      - uses: actions/checkout@" + "a" * 40 + ",v4\n", "40-hex"),
    ("      - uses: actions/checkout\n", "缺少版本/SHA"),
    ("      - { name: Don't, with: { issues: write } }\n", "非法 YAML 語法"),
    ("      - { name: Don't, with: { it's: 'write-all' } }\n", "寫入權限"),
])
def test_check_22_b2_not_weaker_than_base(tmp_path, line, expect):
    _setup_check_22_env(tmp_path)
    vp = tmp_path / ".github/workflows/verify.yml"
    orig = vp.read_text(encoding="utf-8")
    text, count = re.subn(r"(?m)^      - uses: actions/checkout@[0-9a-f]{40}\n", lambda _m: line, orig, count=1)
    assert count == 1
    vp.write_text(text, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any(expect in f and "verify.yml" in f for f in fails), fails


def test_check_22_b2_pinned_forms_pass(tmp_path):
    _setup_check_22_env(tmp_path)
    vp = tmp_path / ".github/workflows/verify.yml"
    orig = vp.read_text(encoding="utf-8")
    sha = "a" * 40
    for line in (
        "      - uses: actions/checkout@" + sha + " # v7, pinned\n",
        "      - uses: ./.github/actions/x\n",
    ):
        text, count = re.subn(r"(?m)^      - uses: actions/checkout@[0-9a-f]{40}\n", lambda _m: line, orig, count=1)
        assert count == 1
        vp.write_text(text, encoding="utf-8", newline="\n")
        fails, _ = check_22_ci_supply_chain(str(tmp_path))
        assert fails == [], (line, fails)
    for bad_flow in (
        "      - { uses: actions/checkout@" + sha + ", with: { ref: main } }\n",
        "      - {uses: 'actions/checkout@" + sha + "'}\n",
    ):
        text, count = re.subn(r"(?m)^      - uses: actions/checkout@[0-9a-f]{40}\n", lambda _m: bad_flow, orig, count=1)
        assert count == 1
        vp.write_text(text, encoding="utf-8", newline="\n")
        fails, _ = check_22_ci_supply_chain(str(tmp_path))
        assert any("非法 YAML 語法" in f for f in fails), (bad_flow, fails)


# ---------------------------------------------------------------------------
# TD-221 / B1 / TD-034: Strict whole-file workflow YAML & timeout-minutes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad_wf", [
    # 1. newline value under contents:
    "name: X\npermissions:\n  contents:\n    write\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: echo ok\n",
    # 2. folded/literal scalar in permissions
    "name: X\npermissions:\n  contents: >\n    write\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: echo ok\n",
    "name: X\npermissions:\n  contents: |\n    write\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: echo ok\n",
    # 3. YAML tag !!str
    "name: X\npermissions:\n  contents: !!str write\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: echo ok\n",
    # 4. anchor & alias *
    "name: X\nenv:\n  A: &w read\npermissions:\n  contents: *w\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: echo ok\n",
    # 5. backslash escape in scalar value
    'name: X\npermissions:\n  contents: "re\\u0061d"\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: echo ok\n',
    # 6. SO B1: escaped quoted key in job layer (hides word permissions)
    'name: X\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    "perm\\u0069ssions": "wr\\u0069te-all"\n    steps:\n      - run: echo ok\n',
    # 7. SO B1: continue-on-error newline true (job & step)
    "name: X\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    continue-on-error:\n      true\n    steps:\n      - run: echo ok\n",
    "name: X\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - name: s\n        continue-on-error:\n          true\n        run: echo ok\n",
    # 8. complex key ?
    "name: X\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    ? permissions\n    : write-all\n    steps:\n      - run: echo ok\n",
    # 9. duplicate permissions / extra indented key under permissions / lowercase/uppercase Permissions / tab indent
    "name: X\npermissions:\n  contents: read\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: echo ok\n",
    "name: X\npermissions:\n  contents: read\n  issues: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: echo ok\n",
    "name: X\nPermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: echo ok\n",
    "name: X\npermissions:\n\tcontents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: echo ok\n",
    # 10. trailing permissions with EOF / indented comment inside permissions / after jobs
    "name: X\npermissions:\n",
    "name: X\npermissions:\n  # comment\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: echo ok\n",
    "name: X\npermissions:\n  contents: read\n  - contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: echo ok\n",
    "name: X\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: |\n\techo badtab\n      - uses: actions/checkout@v4\n",
    # 11. empty non-empty keys (uses/if/shell/runs-on/timeout-minutes) and flow mapping value
    "name: X\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - uses:\n        echo x\n",
    "name: X\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    env: { A: B }\n    steps:\n      - run: echo ok\n",
    "name: X\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - name: s\n        run: >\n          echo one\n",
])
def test_mut_fast_check_22_td221_b1_strict_yaml_rejections(tmp_path, bad_wf):
    _setup_check_22_env(tmp_path)
    p = tmp_path / ".github/workflows/b1_bad.yml"
    p.write_text(bad_wf, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("b1_bad.yml" in f for f in fails), (bad_wf, fails)


@pytest.mark.parametrize("tm_line,ok", [
    ("", False),
    ("    timeout-minutes: 0\n", False),
    ("    timeout-minutes: -1\n", False),
    ("    timeout-minutes: 121\n", False),
    ("    timeout-minutes: abc\n", False),
    ("    timeout-minutes: 1\n", True),
    ("    timeout-minutes: 60\n", True),
    ("    timeout-minutes: 120\n", True),
])
def test_mut_fast_check_22_td034_timeout_minutes(tmp_path, tm_line, ok):
    _setup_check_22_env(tmp_path)
    wf = (
        "name: Tm\npermissions:\n  contents: read\njobs:\n  run:\n    runs-on: ubuntu-latest\n"
        + tm_line
        + "    steps:\n      - run: echo ok\n"
    )
    (tmp_path / ".github/workflows/tm.yml").write_text(wf, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    tm_fails = [f for f in fails if "timeout-minutes" in f and "tm.yml" in f]
    if ok:
        assert tm_fails == [], tm_fails
    else:
        assert len(tm_fails) == 1, fails


def test_mut_fast_check_22_b1_run_block_allows_shell_backslash_and_bang_and_exits_cleanly(tmp_path):
    _setup_check_22_env(tmp_path)
    wf = (
        "name: RunBlock\npermissions:\n  contents: read\njobs:\n  run:\n    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 15\n    steps:\n      - name: s1\n        run: |\n          echo \"a\\b\"\n\n          ! false\n"
        "      - name: s2\n        run: echo \"c\\d\"\n"
    )
    (tmp_path / ".github/workflows/rb.yml").write_text(wf, encoding="utf-8", newline="\n")
    fails, infos = check_22_ci_supply_chain(str(tmp_path))
    assert fails == [], fails
    assert any("rb.yml 頂層權限驗證通過" in i for i in infos), infos
    # Ensure exact single-line non-empty key error + backslash rejection outside run
    wf_bad_esc = (
        "name: Esc\npermissions:\n  contents: read\njobs:\n  run:\n    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 15\n    env:\n      K: \"a\\b\"\n    steps:\n      - run: echo ok\n"
    )
    (tmp_path / ".github/workflows/rb.yml").write_text(wf_bad_esc, encoding="utf-8", newline="\n")
    fails2, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("跳脫字元" in f for f in fails2), fails2
    # Job-layer permission placed after jobs: and non-empty top-level permissions:
    for p_bad in (
        "name: P\npermissions: read-all\njobs:\n  run:\n    runs-on: ubuntu-latest\n    timeout-minutes: 15\n    steps:\n      - run: echo ok\n",
        "name: P\njobs:\n  run:\n    permissions:\n      contents: read\n    runs-on: ubuntu-latest\n    timeout-minutes: 15\n    steps:\n      - run: echo ok\n",
        "name: P\n  permissions:\n    contents: read\njobs:\n  run:\n    runs-on: ubuntu-latest\n    timeout-minutes: 15\n    steps:\n      - run: echo ok\n",
        "name: P\n- permissions:\n    contents: read\njobs:\n  run:\n    runs-on: ubuntu-latest\n    timeout-minutes: 15\n    steps:\n      - run: echo ok\n",
        "name: P\njobs:\n  run:\n    runs-on: ubuntu-latest\n    timeout-minutes: 15\n    steps:\n      - run: echo ok\npermissions:\n  contents: read\n",
        "name: P\npermissions:\n  contents: read\njobs:\n  run:\n    runs-on: ubuntu-latest\n    timeout-minutes: 15\n    steps:\n      - name: x\n        run: |\n          echo hi\n      - uses: actions/checkout@v4\n",
    ):
        (tmp_path / ".github/workflows/rb.yml").write_text(p_bad, encoding="utf-8", newline="\n")
        f_p, _ = check_22_ci_supply_chain(str(tmp_path))
        assert f_p, p_bad


def test_mut_fast_check_22_b1_top_level_permissions_contents_read_noncanonical_val_and_extra_uses(tmp_path):
    _setup_check_22_env(tmp_path)
    wf_bad_val = (
        "name: BadVal\npermissions:\n  contents: 'read'\njobs:\n  run:\n    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 15\n    steps:\n      - run: echo ok\n"
    )
    (tmp_path / ".github/workflows/bv.yml").write_text(wf_bad_val, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("標準兩行" in f for f in fails), fails
    # Also ensure uses: unpinned with exact 40-hex upper/lower + missing ref inside strict parser
    wf_ok_pin = (
        "name: Pin\npermissions:\n  contents: read\njobs:\n  run:\n    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 15\n    steps:\n      - uses: actions/checkout@" + "A" * 40 + "\n"
    )
    (tmp_path / ".github/workflows/bv.yml").write_text(wf_ok_pin, encoding="utf-8", newline="\n")
    assert check_22_ci_supply_chain(str(tmp_path))[0] == []
    # Also verify job timeout-minutes fails with comment-stripped invalid token and non-int
    wf_bad_tm = (
        "name: Tm2\npermissions:\n  contents: read\njobs:\n  run:\n    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 60s\n    steps:\n      - run: echo ok\n"
    )
    (tmp_path / ".github/workflows/bv.yml").write_text(wf_bad_tm, encoding="utf-8", newline="\n")
    fails_tm, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("timeout-minutes" in f for f in fails_tm), fails_tm
    # Verify dash-prefixed contents: read fails
    wf_dash_c = (
        "name: DC\npermissions:\n  - contents: read\njobs:\n  run:\n    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 15\n    steps:\n      - run: echo ok\n"
    )
    (tmp_path / ".github/workflows/bv.yml").write_text(wf_dash_c, encoding="utf-8", newline="\n")
    assert any("標準兩行" in f for f in check_22_ci_supply_chain(str(tmp_path))[0])
    # Kill remaining 31 CHECK 22 mutants precisely
    precise_cases = [
        # L3079 in_run_block starts False (indented bad line 2 NOT skipped)
        ("name: X\n  bad: !!str x\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - run: echo ok\n", "禁止之 YAML 標記", ":2"),
        # L3082 expect_perm_end_at starts False
        ("  indented: 1\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - run: echo ok\n", "缺少頂層", None),
        # L3091 tab inside indented run block (> run_block_indent)
        ("name: X\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - name: s\n        run: |\n          \techo tab\n", "Tab 縮排", None),
        # L3091 >= boundary & L3093 reset in_run_block at same indent (follow-up indented line MUST be parsed, not skipped)
        ("name: X\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - name: s\n        run: |\n          echo hi\n        uses: actions/checkout@v4\n        env:\n          BAD: !!str x\n", "禁止之 YAML 標記", None),
        ("name: X\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - name: s\n        run: |\n          echo hi\n        uses: actions/checkout@v4\n", "未固定至 40-hex", None),
        # L3096-3097 comment line right after permissions:
        ("name: X\npermissions:\n  # comment\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - run: echo ok\n", "標準兩行", None),
        # L3117-3118 tab indent outside run block
        ("name: X\npermissions:\n\tcontents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - run: echo ok\n", "Tab 縮排", None),
        # L3124-3125 non-kv right after permissions: MUST report line :3 (kills == False and !=)
        ("name: X\npermissions:\n  - baditem\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - run: echo ok\n", "標準兩行", ":3"),
        # L3135 non-run key with literal '|' MUST fail forbidden marker
        ("name: |\n  X\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - run: echo ok\n", "禁止之 YAML 標記", None),
        # L3143-3144 nonempty key empty value
        ("name: X\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - uses:\n", "不可換行或空值", None),
        # L3147 indent==2 and key=='contents'
        ("name: X\npermissions:\n    contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - run: echo ok\n", "標準兩行", None),
        ("name: X\npermissions:\n  issues: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - run: echo ok\n", "標準兩行", None),
        # L3156 indent==1 extra item under permissions
        ("name: X\npermissions:\n  contents: read\n issues: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - run: echo ok\n", "僅允許單一", None),
        # L3166 indent/dash/val checks on permissions
        ("name: X\n  permissions:\n    contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - run: echo ok\n", "頂層出現一次", None),
        ("name: X\n- permissions:\n    contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - run: echo ok\n", "頂層出現一次", None),
        ("name: X\npermissions: read-all\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - run: echo ok\n", "頂層出現一次", None),
    ]
    for bad_txt, want_msg, want_ln in precise_cases:
        (tmp_path / ".github/workflows/bv.yml").write_text(bad_txt, encoding="utf-8", newline="\n")
        fc, ic = check_22_ci_supply_chain(str(tmp_path))
        assert any(want_msg in f and (want_ln is None or want_ln in f) for f in fc), (want_msg, want_ln, fc)
        assert not any("bv.yml 頂層權限驗證通過" in i for i in ic), ic
        if "缺少頂層" in want_msg:
            assert not any("僅允許單一" in f for f in fc), fc
    # L3161 indent==0 and dash is None for key=='jobs' (nested/dashed jobs MUST NOT flip before_jobs)
    wf_nested_jobs = (
        "name: NJ\nenv:\n  jobs: 1\npermissions:\n  contents: read\njobs:\n  run:\n    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 15\n    steps:\n      - run: echo ok\n"
    )
    (tmp_path / ".github/workflows/bv.yml").write_text(wf_nested_jobs, encoding="utf-8", newline="\n")
    assert check_22_ci_supply_chain(str(tmp_path))[0] == []
    wf_dash_jobs = (
        "name: DJ\n- jobs: 1\npermissions:\n  contents: read\njobs:\n  run:\n    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 15\n    steps:\n      - run: echo ok\n"
    )
    (tmp_path / ".github/workflows/bv.yml").write_text(wf_dash_jobs, encoding="utf-8", newline="\n")
    fdj, _ = check_22_ci_supply_chain(str(tmp_path))
    assert not any("頂層出現一次" in f for f in fdj), fdj
    # Verify real repo verify.yml has timeout-minutes 60 and 30
    repo_root_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    v_txt = open(os.path.join(repo_root_path, ".github", "workflows", "verify.yml"), "r", encoding="utf-8").read()
    assert "timeout-minutes: 60" in v_txt and "timeout-minutes: 30" in v_txt


# ---------------------------------------------------------------------------
# TD-232 (M1-M3): verify.yml allowlists, ==2 verify_all, continue-on-error, linebreaks, dash run block
# ---------------------------------------------------------------------------

def _valid_verify_yml(extra_top: str = "", extra_verify_keys: str = "", extra_verify_step: str = "", gate_count: int = 2, include_gw: bool = True) -> str:
    gates = ""
    for idx in range(gate_count):
        lbl = ".nvmrc" if idx == 0 else f"reviewed pinned LTS {idx}"
        gates += (
            f"      - name: Run verification gates at {lbl}\n"
            "        run: python3 scripts/verify_all.py\n"
        )
    gw = ""
    if include_gw:
        gw = (
            "  gateway-windows:\n"
            "    runs-on: windows-latest\n"
            "    timeout-minutes: 30\n"
            "    steps:\n"
            "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
            "      - name: Set up Python\n"
            "        uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065\n"
            "        with:\n"
            "          python-version: \"3.14\"\n"
        )
    return (
        "name: Verify\n"
        "on:\n"
        "  push:\n"
        "    branches: [ main ]\n"
        "permissions:\n"
        "  contents: read\n"
        + extra_top
        + "jobs:\n"
        "  verify:\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 60\n"
        + extra_verify_keys
        + "    steps:\n"
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
        "      - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065\n"
        "        with:\n"
        "          python-version: \"3.14\"\n"
        + gates
        + extra_verify_step
        + gw
    )


@pytest.mark.parametrize("bad_count", [0, 1, 3])
def test_mut_fast_check_22_td232_m1_exact_two_gates_and_required_jobs(tmp_path, bad_count):
    _setup_check_22_env(tmp_path, workflow_content=_valid_verify_yml(gate_count=bad_count))
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("數量必須恰為 2" in f for f in fails), (bad_count, fails)

    _setup_check_22_env(tmp_path, workflow_content=_valid_verify_yml(include_gw=False))
    fails_gw, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("缺少必要工作 'gateway-windows'" in f for f in fails_gw), fails_gw


def test_mut_fast_check_22_td232_m2_allowlists_and_nested_spoof_rejection(tmp_path):
    # Top-level defaults forbidden
    _setup_check_22_env(tmp_path, workflow_content=_valid_verify_yml(extra_top="defaults:\n  run:\n    shell: bash\n"))
    assert any("頂層包含非允許鍵 'defaults'" in f for f in check_22_ci_supply_chain(str(tmp_path))[0])

    # verify job forbidden keys (defaults, env, strategy, container, working-directory)
    for bad_jk, label in (
        ("    defaults:\n      run:\n        shell: bash\n", "defaults"),
        ("    env:\n      run: python3 scripts/verify_all.py\n", "env"),
        ("    strategy:\n      matrix:\n        include:\n          - run: python3 scripts/verify_all.py\n", "strategy"),
        ("    container: alpine\n", "container"),
        ("    working-directory: sub\n", "working-directory"),
    ):
        _setup_check_22_env(tmp_path, workflow_content=_valid_verify_yml(extra_verify_keys=bad_jk))
        fails, _ = check_22_ci_supply_chain(str(tmp_path))
        assert any(f"非允許鍵 '{label}'" in f for f in fails), (label, fails)

    # Spoofed run: python3 scripts/verify_all.py inside with:/env: must NOT count toward == 2
    spoof_with = (
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
        "        with:\n"
        "          run: python3 scripts/verify_all.py\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=_valid_verify_yml(gate_count=1, extra_verify_step=spoof_with))
    fails_sw, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("數量必須恰為 2（實際 1）" in f for f in fails_sw), fails_sw

    spoof_env = (
        "      - name: Env spoof\n"
        "        env:\n"
        "          run: python3 scripts/verify_all.py\n"
        "        run: echo ok\n"
    )
    _setup_check_22_env(tmp_path, workflow_content=_valid_verify_yml(gate_count=1, extra_verify_step=spoof_env))
    fails_se, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("數量必須恰為 2（實際 1）" in f for f in fails_se), fails_se

    # verify job step shell forbidden & extra gate step keys / multiline run forbidden
    _setup_check_22_env(
        tmp_path,
        workflow_content=_valid_verify_yml(extra_verify_step="      - name: Bad shell\n        shell: bash\n        run: echo hi\n"),
    )
    assert any("禁止指定 'shell'" in f for f in check_22_ci_supply_chain(str(tmp_path))[0])

    bad_gate = _valid_verify_yml().replace(
        "      - name: Run verification gates at .nvmrc\n        run: python3 scripts/verify_all.py\n",
        "      - name: Run verification gates at .nvmrc\n        env:\n          A: 1\n        run: |\n          python3 scripts/verify_all.py\n          echo ok\n",
        1,
    )
    _setup_check_22_env(tmp_path, workflow_content=bad_gate)
    fails_bg, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("必須完全等於單行" in f for f in fails_bg), fails_bg
    assert any("非允許鍵 ['env']" in f for f in fails_bg), fails_bg

    # First-line - if: on step must be caught!
    bad_first_if = _valid_verify_yml(extra_verify_step="      - if: always()\n        run: echo hi\n")
    _setup_check_22_env(tmp_path, workflow_content=bad_first_if)
    assert any("條件式跳過 'if: always()'" in f for f in check_22_ci_supply_chain(str(tmp_path))[0])


@pytest.mark.parametrize("bad_coe", ["true", "'true'", '"true"', "${{ true }}", "${{ false }}", "True", "'false'", "yes", "1", "0"])
def test_mut_fast_check_22_td232_m3b_continue_on_error_strict_literal_false(tmp_path, bad_coe):
    _setup_check_22_env(tmp_path)
    wf = (
        "name: Coe\npermissions:\n  contents: read\njobs:\n  j:\n"
        f"    continue-on-error: {bad_coe}\n"
        "    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n"
        f"      - name: s\n        continue-on-error: {bad_coe}\n        run: echo ok\n"
    )
    (tmp_path / ".github/workflows/coe.yml").write_text(wf, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert sum("continue-on-error" in f and "coe.yml" in f for f in fails) == 2, (bad_coe, fails)


def test_mut_fast_check_22_td232_m3ab_dash_run_block_and_literal_false_pass(tmp_path):
    _setup_check_22_env(tmp_path)
    ok_wf = (
        "name: OkCoe\npermissions:\n  contents: read\njobs:\n  j:\n"
        "    continue-on-error: false\n"
        "    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n"
        "      - run: |\n          echo inside\n        continue-on-error: false\n"
    )
    (tmp_path / ".github/workflows/okcoe.yml").write_text(ok_wf, encoding="utf-8", newline="\n")
    assert check_22_ci_supply_chain(str(tmp_path))[0] == []

    # Same-indent sibling line right after `- run: |` MUST be parsed (not swallowed as run body!)
    bad_dash = (
        "name: BadDash\npermissions:\n  contents: read\njobs:\n  j:\n"
        "    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n"
        "      - run: |\n          echo inside\n        continue-on-error: ${{ true }}\n"
    )
    (tmp_path / ".github/workflows/okcoe.yml").write_text(bad_dash, encoding="utf-8", newline="\n")
    fails_d, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("continue-on-error" in f and "okcoe.yml" in f for f in fails_d), fails_d

    # Same-column line right after `- run: |` inside _validate_workflow_yaml_and_permissions (M3a)
    bad_dash_tag = (
        "name: BadDashTag\npermissions:\n  contents: read\njobs:\n  j:\n"
        "    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n"
        "      - run: |\n          echo inside\n        env: !!str x\n"
    )
    (tmp_path / ".github/workflows/okcoe.yml").write_text(bad_dash_tag, encoding="utf-8", newline="\n")
    fails_t, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("禁止之 YAML 標記" in f and "okcoe.yml" in f for f in fails_t), fails_t


@pytest.mark.parametrize("sep", ["\u000b", "\u000c", "\u001c", "\u001d", "\u001e", "\u0085", "\u2028", "\u2029"])
def test_mut_fast_check_22_td232_m3c_forbidden_linebreaks(tmp_path, sep):
    _setup_check_22_env(tmp_path)
    wf = (
        f"name: LB\n# comment {sep} trailing\npermissions:\n  contents: read\n"
        "jobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - run: echo ok\n"
    )
    (tmp_path / ".github/workflows/lb.yml").write_text(wf, encoding="utf-8", newline="\n")
    fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any(f"lb.yml:2" in f and f"U+{ord(sep):04X}" in f for f in fails), (repr(sep), fails)
    # Only linebreak fail (valid permissions) must not emit top-level permissions pass info
    _, infos = check_22_ci_supply_chain(str(tmp_path))
    assert not any("lb.yml 頂層權限驗證通過" in i for i in infos), infos


    # Linebreak at index 1 after leading LF kills norm.count(10, 0, m.start()) 0->1
    (tmp_path / ".github/workflows/lb.yml").write_text(f"\n# {sep}\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - run: echo ok\n", encoding="utf-8", newline="\n")
    fails_l0, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any(f"lb.yml:2" in f and f"U+{ord(sep):04X}" in f for f in fails_l0), (repr(sep), fails_l0)


def test_mut_fast_check_22_td232_parser_and_edge_cases(tmp_path):
    from scripts.check_consistency import _parse_workflow_structure, _record_step_kv, _validate_workflow_yaml_and_permissions

    # Direct _record_step_kv checks (kills name/uses/run_multiline/return tuple)
    step = {"keys": [], "name": None, "uses": None, "run": None, "run_multiline": False, "shell": None, "continue_on_error": False, "continue_on_error_raw": None, "if": None}
    assert _record_step_kv(step, "name", ' "My Step" ', 1, 8) == (False, 0)
    assert step["name"] == "My Step"
    assert _record_step_kv(step, "uses", "actions/checkout@abc", 2, 8) == (False, 0)
    assert step["uses"] == "actions/checkout@abc"
    assert _record_step_kv(step, "run", "|", 3, 8) == (True, 8)
    assert step["run_multiline"] is True
    assert _record_step_kv(step, "run", "echo ok", 4, 8) == (False, 0)
    assert step["run_multiline"] is False and step["run"] == "echo ok"

    # No jobs: section at all (kills in_jobs init False->True)
    _, no_jobs = _parse_workflow_structure("name: None\n  stray:\n    runs-on: ubuntu-latest\n")
    assert no_jobs == {}

    # Direct _parse_workflow_structure checks (kills EOF multiline flush, top-level dash, non-jobs,
    # non-step dash list, indented dash inside env, job-level non-kv, quoted job name, default False flags,
    # non-kv resetting in_jobs & in_steps, empty group(4), stray dash at indent 0/2/4/8, current_step is None guard)
    sample_wf = (
        "name: Sample\n"
        "outside:\n"
        "  ignored_job:\n"
        "    steps:\n"
        "      - run: echo ignored\n"
        "jobs:\n"
        "  - stray_job:\n"
        "  not_a_job\n"
        "  env_job: scalar\n"
        "  no_steps_job:\n"
        "      - stray_step_before_steps: 1\n"
        "    runs-on: ubuntu-latest\n"
        "    - stray_indent4: 1\n"
        "  real:\n"
        "    env:\n"
        "      - not_a_step: 1\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes:\n"
        "    steps:\n"
        "      name: stray_before_dash\n"
        "      - name:\n"
        "        uses: actions/checkout@abc\n"
        "        env:\n"
        "          run: spoof\n"
        "        - nested_dash_at_key_col: 1\n"
        "        not_step_kv\n"
        "      - run: |\n"
        "          line1\n"
        "        shell: bash\n"
        "    not_a_job_kv\n"
        "      - run: echo after_bad_job_kv\n"
        "        foo: bar\n"
        "- stray_top: 1\n"
        "  after_top_dash:\n"
        "    runs-on: ubuntu-latest\n"
        "not_a_kv\n"
        "  after_non_kv:\n"
        "    runs-on: ubuntu-latest\n"
        "jobs:\n"
        "  eof_job:\n"
        "    steps:\n"
        "      - run: |\n"
        "          eof_line"
    )
    top_keys, jobs = _parse_workflow_structure(sample_wf)
    assert [k for _, k in top_keys] == ["name", "outside", "jobs", "jobs"]
    assert list(jobs.keys()) == ["no_steps_job", "real", "eof_job"]
    assert jobs["no_steps_job"]["steps"] == []
    assert [k for _, k in jobs["no_steps_job"]["keys"]] == ["runs-on"]
    real = jobs["real"]
    assert real["continue_on_error"] is False
    assert len(real["steps"]) == 2
    s0, s1 = real["steps"]
    assert s0["continue_on_error"] is False and s0["run_multiline"] is False
    assert s0["uses"] == "actions/checkout@abc" and s0["run"] is None
    assert "nested_dash_at_key_col" not in [k for _, k in s0["keys"]]
    assert s1["run"] == "line1" and s1["shell"] == "bash" and s1["run_multiline"] is True
    assert jobs["eof_job"]["steps"][0]["run"] == "eof_line"

    # _validate_workflow_yaml_and_permissions dash run block exact indent+2+1=9 vs non-dash indent+1=9
    dash_lines = [
        "permissions:\n",
        "  contents: read\n",
        "jobs:\n",
        "  j:\n",
        "    steps:\n",
        "      - run: |\n",
        "         echo one_space_past_dash_run_key\n",
    ]
    assert _validate_workflow_yaml_and_permissions(dash_lines, "dash.yml")[0] == []
    nondash_lines = [
        "permissions:\n",
        "  contents: read\n",
        "jobs:\n",
        "  j:\n",
        "    steps:\n",
        "      - name: s\n",
        "        run: |\n",
        "         echo one_space_past_run\n",
    ]
    assert _validate_workflow_yaml_and_permissions(nondash_lines, "nd.yml")[0] == []

    # check_22_ci_supply_chain edge cases: no trailing newline, other workflow job named 'verify' allows shell,
    # non-verify job step with verify_all.py, primary gate named 'Run verification gates' with echo,
    # diagnostic step if: always() on gateway-windows, setup-python parity exact line number
    _setup_check_22_env(tmp_path)
    no_nl = (
        "name: NoNL\npermissions:\n  contents: read\njobs:\n  verify:\n"
        "    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n"
        "      - name: Run verification gates\n        shell: bash\n        run: echo other\n"
        "      - name: Run helper\n        run: echo verify_all.py"
    )
    (tmp_path / ".github/workflows/nonl.yml").write_text(no_nl, encoding="utf-8", newline="\n")
    fails_nn, _ = check_22_ci_supply_chain(str(tmp_path))
    assert not any("nonl.yml" in f for f in fails_nn), fails_nn

    # verify.yml: gateway-windows step with verify_all.py and diagnostic step with non-failure() if
    gw_extra = (
        "      - name: Run verification gates echo\n        run: echo hi\n"
        "      - name: Bad diag\n        if: always()\n        run: echo d\n"
        "      - name: Step without run\n        uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
    )
    wf_edge = _valid_verify_yml() + gw_extra
    _setup_check_22_env(tmp_path, workflow_content=wf_edge)
    fails_edge, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("條件式跳過 'if: always()'" in f for f in fails_edge), fails_edge
    assert not any("數量必須恰為 2" in f for f in fails_edge), fails_edge

    # verify.yml: Run verification gates step with non-exact run command (no verify_all.py) fails exact cmd
    bad_name_gate = _valid_verify_yml().replace(
        "      - name: Run verification gates at .nvmrc\n        run: python3 scripts/verify_all.py\n",
        "      - name: Run verification gates at .nvmrc\n        run: echo bypassed\n",
        1,
    )
    _setup_check_22_env(tmp_path, workflow_content=bad_name_gate)
    fails_bng, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("必須完全等於單行" in f for f in fails_bng), fails_bng

    # verify.yml: step with verify_all.py but different name also treated as primary gate (assert count == 1)
    alt_name_gate = _valid_verify_yml().replace(
        "      - name: Run verification gates at .nvmrc\n        run: python3 scripts/verify_all.py\n",
        "      - name: Alt\n        run: python3 scripts/verify_all.py --skip\n",
        1,
    )
    _setup_check_22_env(tmp_path, workflow_content=alt_name_gate)
    fails_alt, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("必須完全等於單行" in f for f in fails_alt)
    assert any("數量必須恰為 2（實際 1）" in f for f in fails_alt), fails_alt

    # verify.yml: primary gate with if: failure() MUST still fail
    if_gate = _valid_verify_yml().replace(
        "      - name: Run verification gates at .nvmrc\n        run: python3 scripts/verify_all.py\n",
        "      - name: Run verification gates at .nvmrc\n        if: failure()\n        run: python3 scripts/verify_all.py\n",
        1,
    )
    _setup_check_22_env(tmp_path, workflow_content=if_gate)
    assert any("條件式跳過 'if: failure()'" in f for f in check_22_ci_supply_chain(str(tmp_path))[0])

    # verify.yml: single-line verify_all.py inside run: | MUST fail exact_cmd
    ml_gate = _valid_verify_yml().replace(
        "      - name: Run verification gates at .nvmrc\n        run: python3 scripts/verify_all.py\n",
        "      - name: Run verification gates at .nvmrc\n        run: |\n          python3 scripts/verify_all.py\n",
        1,
    )
    _setup_check_22_env(tmp_path, workflow_content=ml_gate)
    fails_ml, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("必須完全等於單行" in f for f in fails_ml), fails_ml
    assert any("數量必須恰為 2（實際 1）" in f for f in fails_ml), fails_ml

    # verify.yml: primary gate without run: (s_run=None) MUST fail exact_cmd without crashing
    norun_gate = _valid_verify_yml().replace(
        "      - name: Run verification gates at .nvmrc\n        run: python3 scripts/verify_all.py\n",
        "      - name: Run verification gates at .nvmrc\n        uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n",
        1,
    )
    _setup_check_22_env(tmp_path, workflow_content=norun_gate)
    assert any("必須完全等於單行" in f for f in check_22_ci_supply_chain(str(tmp_path))[0])

    # verify.yml: exact run command + extra key env: MUST NOT count toward == 2
    env_gate = _valid_verify_yml().replace(
        "      - name: Run verification gates at .nvmrc\n        run: python3 scripts/verify_all.py\n",
        "      - name: Run verification gates at .nvmrc\n        env:\n          A: 1\n        run: python3 scripts/verify_all.py\n",
        1,
    )
    _setup_check_22_env(tmp_path, workflow_content=env_gate)
    fails_eg, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any("非允許鍵 ['env']" in f for f in fails_eg), fails_eg
    assert any("數量必須恰為 2（實際 1）" in f for f in fails_eg), fails_eg

    # setup-python exact line number parity check (kills enumerate start 1->0)
    bad_py_wf = _valid_verify_yml().replace('python-version: "3.14"', 'python-version: "3.13"', 1)
    _setup_check_22_env(tmp_path, workflow_content=bad_py_wf)
    py_fails, _ = check_22_ci_supply_chain(str(tmp_path))
    assert any(":15" in f or ":16" in f or "python-version" in f for f in py_fails), py_fails
    # Confirm exact 1-based line number of setup-python step line
    setup_ln = next(i for i, ln in enumerate(bad_py_wf.splitlines(), 1) if "actions/setup-python@" in ln)
    assert any(f"verify.yml:{setup_ln}" in f for f in py_fails), (setup_ln, py_fails)

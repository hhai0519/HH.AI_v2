#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TD-184 + R3(b): Fast cross-platform unit tests for delivery_pack workspace & reply guards (0 skips)."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import delivery_pack as dp  # noqa: E402
import prompt_builder as pb  # noqa: E402

CANON_WS = r"C:\Users\HH.AI_260806\Desktop\HH.AI_v2_W2"
W1_WS = r"C:\Users\HH.AI_260806\Desktop\HH.AI_v2"
DL_DIR = r"C:\Users\HH.AI_260806\Downloads"
BASE40 = "a" * 40


def _make_promo_prompt(tmp_path: Path, task_id: str = "PROMOTE-B117-TD180A-R1-261211") -> Path:
    spec = {
        "schema_version": 1,
        "kind": "promotion",
        "task_id": task_id,
        "base_oid": BASE40,
        "candidate_oid": "b" * 40,
        "candidate_branch": "batch/b117-td180a-r1-261211",
    }
    txt = "\n".join([
        f"{task_id} — minimal synthetic prompt for delivery_pack tests",
        f"TASK_ID={task_id}",
        f"Base={BASE40}",
        "<<<BEGIN BATCH_SPEC_JSON>>>",
        json.dumps(spec),
        "<<<END BATCH_SPEC_JSON>>>",
    ]) + "\n"
    p = tmp_path / f"{task_id}-prompt.txt"
    p.write_bytes(txt.encode("utf-8"))
    return p


def _meta(reply_text_ws: str = CANON_WS) -> dict:
    return {
        "schema_version": 1,
        "base_oid": BASE40,
        "header_line": f"本輪基準：origin/main HEAD=Base={BASE40[:8]}（測試基準）",
        "reasoning_level": "高",
        "layer1_bullets": ["摘要一", "摘要二"],
        "layer2_sections": [{"heading": "一、依據", "bullets": [f"對象工作區：{reply_text_ws}"]}],
        "exec_status": "已完成",
        "target_role": f"Executor（{reply_text_ws}）",
        "second_opinion": "SPEC 0/0",
        "manual_step": f"確認工作區為 {reply_text_ws} 後執行區塊三。",
        "est_executor": "10 至 15 分鐘（依據：同類批實測）",
        "est_auditor": "15 至 20 分鐘（依據：雙軌查證）",
    }


def _build_and_stage_meta(tmp_path: Path, *, ws: str = CANON_WS, expected_ws: str | None = None, require_exists: bool = False, probe_fn=None):
    prompt = _make_promo_prompt(tmp_path)
    pack = tmp_path / "pack"
    out = dp.build(
        str(prompt), "AUD-TEST", DL_DIR, ws, str(pack),
        allow_no_ledger=True, expected_workspace=expected_ws,
        require_workspace_exists=require_exists, workspace_probe_fn=probe_fn,
    )
    items = []
    for name in (out[1], prompt.name):
        raw = (pack / name).read_bytes()
        items.append({"name": name, "sha256": hashlib.sha256(raw).hexdigest().upper(), "bytes": len(raw)})
    staged = {"status": "FILES_READY", "items": items, "set_id": dp.set_id([x["sha256"] for x in items])}
    return prompt, pack, staged


def test_td184_canonical_workspace_and_root_trap(tmp_path: Path, capsys) -> None:
    """TD-184 + A_TD184_WS: Reject bare user-root trap and mismatched expected workspace; preserve synthetic paths."""
    for bad_root in (r"C:\Users\HH.AI_v2_W2", r"c:\users\hh.ai_v2", r"C:\Users\HH.AI_v2_W2" + "\\"):
        with pytest.raises(dp.PackError) as exc:
            dp.validate_workspace_policy(bad_root)
        assert str(exc.value) == "WORKSPACE_CANONICAL_MISMATCH"

    # Synthetic paths without Desktop\HH.AI_v2_W2 remain allowed when expected_workspace is None
    assert dp.validate_workspace_policy(r"C:\Users\U\Desktop\HH.AI_v2") == r"C:\Users\U\Desktop\HH.AI_v2"
    assert dp.validate_workspace_policy(CANON_WS, expected_workspace=CANON_WS) == CANON_WS

    # Trailing slash + case normalization works when expected_workspace matches
    assert dp.validate_workspace_policy(CANON_WS.lower() + "\\", expected_workspace=CANON_WS) == CANON_WS.lower()

    # Mismatch against expected_workspace fails closed
    with pytest.raises(dp.PackError) as exc2:
        dp.validate_workspace_policy(W1_WS, expected_workspace=CANON_WS)
    assert str(exc2.value) == "WORKSPACE_CANONICAL_MISMATCH"

    # Default allow_no_ledger=False and require_workspace_exists=False behavior
    prompt = _make_promo_prompt(tmp_path)
    with pytest.raises(dp.PackError) as exc_lg:
        dp.build(str(prompt), "AUD-TEST", DL_DIR, CANON_WS, str(tmp_path / "p_def_lg"))
    assert str(exc_lg.value) == "LEDGER_REQUIRED"
    res_no_ex = dp.build(str(prompt), "AUD-TEST", DL_DIR, r"C:\Users\NoSuch\Desktop\HH.AI_v2_W2", str(tmp_path / "p_def_ex"), allow_no_ledger=True)
    assert res_no_ex[0].is_file()

    # build() CLI rejects bare trap and mismatched --expected-workspace
    prompt = _make_promo_prompt(tmp_path)
    assert dp.main([
        "build", "--prompt", str(prompt), "--role-code", "AUD-TEST",
        "--download-dir", DL_DIR, "--workspace", r"C:\Users\HH.AI_v2_W2",
        "--out-dir", str(tmp_path / "p_bad1"), "--no-ledger",
    ]) == 1
    assert "DELIVERY_PACK FAIL WORKSPACE_CANONICAL_MISMATCH" in capsys.readouterr().out

    assert dp.main([
        "build", "--prompt", str(prompt), "--role-code", "AUD-TEST",
        "--download-dir", DL_DIR, "--workspace", W1_WS,
        "--out-dir", str(tmp_path / "p_bad2"), "--no-ledger",
        "--expected-workspace", CANON_WS,
    ]) == 1
    assert "DELIVERY_PACK FAIL WORKSPACE_CANONICAL_MISMATCH" in capsys.readouterr().out


def test_td184_workspace_existence_and_git_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """TD-184 + A_TD184_EXISTS: Verify _probe_workspace_dir on real fs + injectable negative existence states."""
    real_ws = tmp_path / "HH.AI_v2_W2"
    assert dp._probe_workspace_dir(str(real_ws)) == (False, False, False)
    real_ws.mkdir()
    assert dp._probe_workspace_dir(str(real_ws)) == (True, False, False)
    (real_ws / ".git").mkdir()
    assert dp._probe_workspace_dir(str(real_ws)) == (True, False, True)

    with pytest.raises(dp.PackError) as e_nf:
        dp.validate_workspace_policy(CANON_WS, require_exists=True, probe_fn=lambda _w: (False, False, False))
    assert str(e_nf.value) == "WORKSPACE_NOT_FOUND"

    with pytest.raises(dp.PackError) as e_rep:
        dp.validate_workspace_policy(CANON_WS, require_exists=True, probe_fn=lambda _w: (True, True, True))
    assert str(e_rep.value) == "WORKSPACE_REPARSE_FORBIDDEN"

    with pytest.raises(dp.PackError) as e_ng:
        dp.validate_workspace_policy(CANON_WS, require_exists=True, probe_fn=lambda _w: (True, False, False))
    assert str(e_ng.value) == "WORKSPACE_NOT_GIT_REPO"

    assert dp.validate_workspace_policy(CANON_WS, expected_workspace=CANON_WS, require_exists=True, probe_fn=lambda _w: (True, False, True)) == CANON_WS

    # CLI --require-workspace-exists on build & render-reply
    prompt, pack, _ = _build_and_stage_meta(tmp_path, expected_ws=CANON_WS, require_exists=True, probe_fn=lambda _w: (True, False, True))
    monkeypatch.setattr(dp, "_probe_workspace_dir", lambda _w: (False, False, False))
    assert dp.main([
        "build", "--prompt", str(prompt), "--role-code", "AUD-TEST",
        "--download-dir", DL_DIR, "--workspace", CANON_WS,
        "--out-dir", str(tmp_path / "p_nf"), "--no-ledger", "--require-workspace-exists",
    ]) == 1
    assert "DELIVERY_PACK FAIL WORKSPACE_NOT_FOUND" in capsys.readouterr().out

    meta_p = tmp_path / "meta.json"
    meta_p.write_bytes(json.dumps(_meta()).encode("utf-8"))
    assert dp.main([
        "render-reply", "--pack-dir", str(pack), "--meta-json", str(meta_p),
        "--out", str(tmp_path / "r.md"), "--not-run-reason", "DRY",
        "--require-workspace-exists",
    ]) == 1
    assert "DELIVERY_PACK FAIL WORKSPACE_NOT_FOUND" in capsys.readouterr().out


def test_td184_reply_contradiction_and_phantom_files(tmp_path: Path, capsys) -> None:
    """TD-184 + R3(b) + A_TD184_REPLY: Enforce reply-wide workspace equality (incl. W1 prohibition) and forbid phantom names."""
    _, pack, staged = _build_and_stage_meta(tmp_path, expected_ws=CANON_WS)
    good_reply = dp.compose_delivery_reply(str(pack), _meta(), staged_result=staged, expected_workspace=CANON_WS)
    assert dp.verify_reply(str(pack), good_reply, strict_structure=True, expected_workspace=CANON_WS) is True
    assert dp.verify_reply_workspace_and_files(f"ws={CANON_WS.lower()}", CANON_WS + "\\") is True

    # Self-contradiction: bare C:\Users\HH.AI_v2_W2 anywhere in reply prose fails
    bad_root_meta = _meta()
    bad_root_meta["manual_step"] = r"請先開啟 C:\Users\HH.AI_v2_W2 再執行區塊三。"
    with pytest.raises(dp.PackError) as e_con1:
        dp.compose_delivery_reply(str(pack), bad_root_meta, staged_result=staged, expected_workspace=CANON_WS)
    assert str(e_con1.value) == "REPLY_WORKSPACE_CONTRADICTION"

    # R3(b): Prohibitive mention of W1 path in reply prose also fails closed with REPLY_WORKSPACE_CONTRADICTION
    bad_w1_meta = _meta()
    bad_w1_meta["layer2_sections"][0]["bullets"].append(f"請勿開啟 W1 路徑：{W1_WS}")
    with pytest.raises(dp.PackError) as e_con2:
        dp.compose_delivery_reply(str(pack), bad_w1_meta, staged_result=staged, expected_workspace=CANON_WS)
    assert str(e_con2.value) == "REPLY_WORKSPACE_CONTRADICTION"

    # Phantom file PRESTART.txt / EXECUTOR-START.txt in non-fenced prose fails closed unless in deliverable_names
    for phantom in ("PRESTART.txt", "EXECUTOR-START.txt"):
        bad_ph = _meta()
        bad_ph["manual_step"] = f"請打開下載資料夾內的 {phantom} 核對。"
        with pytest.raises(dp.PackError) as e_ph:
            dp.compose_delivery_reply(str(pack), bad_ph, staged_result=staged, expected_workspace=CANON_WS)
        assert str(e_ph.value) == "REPLY_PHANTOM_DELIVERABLE"
        assert dp.verify_reply_workspace_and_files(f"說明 {phantom}", CANON_WS, deliverable_names=(phantom,)) is True

    # Default strict_structure=False and ledger_dir checking in verify_reply / compose_delivery_reply
    assert dp.verify_reply(str(pack), good_reply.replace("產出時間：", "時間：")) is True
    with pytest.raises(dp.PackError) as e_lg:
        dp.verify_reply(str(pack), good_reply, ledger_dir=str(tmp_path / "missing_lg"))
    assert str(e_lg.value) == "LEDGER_TASK_MISSING"
    ns_ws = r"C:\Users\NoSuch\Desktop\HH.AI_v2_W2"
    (tmp_path / "ns").mkdir()
    _, pack_ns, staged_ns = _build_and_stage_meta(tmp_path / "ns", ws=ns_ws)
    assert "PACK" not in "" and dp.compose_delivery_reply(str(pack_ns), _meta(ns_ws), staged_result=staged_ns)
    with pytest.raises(dp.PackError) as e_ew:
        dp.compose_delivery_reply(str(pack), _meta(), staged_result=staged, expected_workspace=W1_WS)
    assert str(e_ew.value) == "WORKSPACE_CANONICAL_MISMATCH"

    # CLI verify-reply rejects mismatched --expected-workspace and bad reply file
    rep_f = tmp_path / "good.md"
    rep_f.write_bytes(good_reply.encode("utf-8"))
    assert dp.main(["verify-reply", "--pack-dir", str(pack), "--reply", str(rep_f), "--strict-structure", "--expected-workspace", CANON_WS]) == 0
    assert "DELIVERY_REPLY PASS" in capsys.readouterr().out
    assert dp.main(["verify-reply", "--pack-dir", str(pack), "--reply", str(rep_f), "--strict-structure", "--expected-workspace", W1_WS]) == 1
    assert "DELIVERY_PACK FAIL WORKSPACE_CANONICAL_MISMATCH" in capsys.readouterr().out

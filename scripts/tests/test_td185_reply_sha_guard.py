# -*- coding: utf-8 -*-
"""TD-185: Regression and A1-A8, A10 (A9 dropped; _norm_rel landed in TD-195 a6bb1d70) ablation suite for reply hash drift & canonical file check."""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import os
from pathlib import Path
import sys
import tempfile
import types

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import aud_pipeline as ap  # noqa: E402
import batch_runner  # noqa: E402
import prompt_builder  # noqa: E402
import reply_check as rc  # noqa: E402

BASE_OID = "a6bb1d70a4ee4c2625ed0e645f7e64d806f699ad"
CAND_OID = "aa" * 20
OTHER_OID = "bb" * 20
TASK_ID = "B117-TD185-REPLY-SHA-GUARD-R1-261215"
PROMO_ID = f"PROMOTE-{TASK_ID}"
BRANCH = f"batch/{TASK_ID.lower()}"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _promo_spec() -> dict:
    return {
        "schema_version": 1,
        "task_id": PROMO_ID,
        "kind": "promotion",
        "base_oid": BASE_OID,
        "candidate_oid": CAND_OID,
        "candidate_branch": BRANCH,
        "candidate_prompt_sha256": "11" * 32,
        "reply_block_sha": "required",
    }


def _prod_spec() -> dict:
    return {
        "schema_version": 1,
        "task_id": TASK_ID,
        "kind": "production",
        "base_oid": BASE_OID,
        "branch": BRANCH,
        "e24": False,
        "native_preview": False,
        "bundle_output": False,
        "reply_block_sha": "required",
    }


def _promo_body_lines(
    *,
    main_sha: str = CAND_OID,
    ci_main_sha: str = CAND_OID,
    start: str = "2026-12-15T09:00:00+08:00",
    end: str = "2026-12-15T09:10:00+08:00",
    elapsed_sec: str = "600.0",
    elapsed_min: str = "10",
    halted: str = "None",
    done: str = "preflight,verify,promote,postmain",
    extra_after_state: tuple[str, ...] = (),
) -> list[str]:
    lines = [
        "STEP_PASS preflight",
        f"CI_RUN phase=candidate run_id=101 attempt=1 event=push branch={BRANCH} head_sha={CAND_OID} verify=success gateway-windows=success",
        "STEP_PASS verify",
        f"MAIN_PROMOTED {main_sha}",
        "STEP_PASS promote",
        f"CI_RUN phase=postmain run_id=102 attempt=1 event=push branch=main head_sha={ci_main_sha} verify=success gateway-windows=success",
        f"MAIN {main_sha} | POST-MAIN CI PASS | S1 NONE",
        "STEP_PASS postmain",
        f"TIMING start={start} end={end} elapsed_sec={elapsed_sec} elapsed_min={elapsed_min}",
        f"STATE done={done} halted={halted}",
        *extra_after_state,
    ]
    return lines


def _promo_reply(*, hash_override: str | None = None, prefix: tuple[str, ...] = (), **body_kw) -> tuple[str, str]:
    body = _promo_body_lines(**body_kw)
    actual = batch_runner.canonical_reply_block_sha256(body)
    h = actual if hash_override is None else hash_override
    lines = [*prefix, *body, f"REPLY_BLOCK_SHA256={h}"]
    return "\n".join(lines) + "\n", actual


def _prod_s1_before_step_reply(
    *,
    hash_override: str | None = None,
    code: str = "START_STATE_MISMATCH",
    elapsed_sec: str = "5.0",
) -> tuple[str, str]:
    body = [
        f"S1 {code} | step preflight",
        f"TIMING start=2026-12-15T09:00:00+08:00 end=2026-12-15T09:00:05+08:00 elapsed_sec={elapsed_sec} elapsed_min=0",
        "STATE done= halted=None",
    ]
    actual = batch_runner.canonical_reply_block_sha256(body)
    h = actual if hash_override is None else hash_override
    return "\n".join([*body, f"REPLY_BLOCK_SHA256={h}"]) + "\n", actual


def _prod_s1_primary_reply(
    *,
    hash_override: str | None = None,
    body_ok: bool = True,
    elapsed_sec: str = "60.0",
) -> tuple[str, str]:
    body = [
        "STEP_PASS preflight",
        "S1_PRIMARY FOCUSED_NONZERO | step setup",
        "S1 CONTROL_SAVE_FAILED | step setup",
        f"TIMING start=2026-12-15T09:00:00+08:00 end=2026-12-15T09:01:00+08:00 elapsed_sec={elapsed_sec} elapsed_min=1",
        "STATE done=preflight halted=None" if body_ok else "STATE done=wrong halted=None",
    ]
    actual = batch_runner.canonical_reply_block_sha256(body)
    h = actual if hash_override is None else hash_override
    return "\n".join([*body, f"REPLY_BLOCK_SHA256={h}"]) + "\n", actual


def _prod_s1_persisted_reply(
    *,
    hash_override: str | None = None,
    fail_list_ok: bool = True,
    elapsed_sec: str = "60.0",
) -> tuple[str, str]:
    body = [
        "STEP_PASS preflight",
        "S1 START_STATE_MISMATCH | step setup",
        "S1_EVIDENCE_STATUS=UNAVAILABLE",
        "S1_FULL_CAPTURE_STATUS=UNAVAILABLE",
        *(["S1_FAILED_LIST kind=FAILED_LIST_UNAVAILABLE reason=NOT_A_TEST_STEP"] if fail_list_ok else []),
        f"TIMING start=2026-12-15T09:00:00+08:00 end=2026-12-15T09:01:00+08:00 elapsed_sec={elapsed_sec} elapsed_min=1",
        "STATE done=preflight halted=setup:START_STATE_MISMATCH",
    ]
    actual = batch_runner.canonical_reply_block_sha256(body)
    h = actual if hash_override is None else hash_override
    return "\n".join([*body, f"REPLY_BLOCK_SHA256={h}"]) + "\n", actual


@contextlib.contextmanager
def _short_ascii_temp_dir(tmp_path: Path, max_parent_len: int = 35):
    """Create a short pure-ASCII temp root outside repo, safe on both Windows and Linux."""
    repo_cf = os.path.realpath(str(SCRIPTS_DIR.parent), strict=False).casefold()
    cands: list[str] = []
    if os.name == "nt":
        for anc in list(tmp_path.parents) + [Path(tmp_path.anchor or "C:\\")]:
            s = str(anc)
            if s.isascii() and len(s) <= max_parent_len and os.path.realpath(s, strict=False).casefold() != repo_cf:
                cands.append(s)
        for env_k in ("PUBLIC", "SystemRoot", "USERPROFILE"):
            v = os.environ.get(env_k)
            if env_k == "SystemRoot" and v:
                v = os.path.join(v, "Temp")
            if v and v.isascii() and len(v) <= max_parent_len:
                cands.append(v)
    else:
        cands.extend(["/tmp", str(tmp_path)])
    cands = sorted(
        (c for c in set(cands) if os.path.isdir(c) and len(c) <= max_parent_len and os.path.realpath(c, strict=False).casefold() != repo_cf),
        key=len,
    )
    for base in cands:
        try:
            with tempfile.TemporaryDirectory(prefix="t185_", dir=base) as td:
                yield td
                return
        except OSError:
            continue
    with tempfile.TemporaryDirectory(prefix="t185_", dir=str(tmp_path)) as td:
        yield td


def _write_promo_prompt(path: Path) -> Path:
    spec = _promo_spec()
    body = (
        f"<<<BEGIN BATCH_SPEC_JSON>>>\n{json.dumps(spec)}\n<<<END BATCH_SPEC_JSON>>>\n"
        f"<<<BEGIN MUST_READ_JSON>>>\n{json.dumps({'schema_version': 1, 'commit': CAND_OID, 'files': []})}\n<<<END MUST_READ_JSON>>>\n"
    )
    path.write_bytes(body.encode("utf-8"))
    return path


def _flip_hex(ch: str) -> str:
    return "0" if ch != "0" else "1"


def test_reply_check_63_hex_suffix_drop_reports_suffix_drift(tmp_path: Path, capsys) -> None:
    """A1: Dropping the last hex char (63 hex) fails closed with REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT."""
    _, actual = _promo_reply()
    bad_text, _ = _promo_reply(hash_override=actual[:-1])
    prompt_p = _write_promo_prompt(tmp_path / f"{PROMO_ID}-prompt.txt")
    reply_p = tmp_path / "chat63.txt"
    reply_p.write_bytes(bad_text.encode("utf-8"))

    code = rc.main(["--prompt", str(prompt_p), "--reply", str(reply_p)])
    assert code == 1
    assert capsys.readouterr().out.strip() == "REPLY_CHECK FAIL REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT"


def test_reply_check_65_hex_suffix_append_reports_suffix_drift(tmp_path: Path, capsys) -> None:
    """A2: Appending 1 trailing hex char (65 hex) fails closed with REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT."""
    _, actual = _promo_reply()
    for extra in ("0", "f"):
        bad_text, _ = _promo_reply(hash_override=actual + extra)
        prompt_p = _write_promo_prompt(tmp_path / f"{PROMO_ID}-prompt.txt")
        reply_p = tmp_path / f"chat65_{extra}.txt"
        reply_p.write_bytes(bad_text.encode("utf-8"))
        assert rc.main(["--prompt", str(prompt_p), "--reply", str(reply_p)]) == 1
        assert capsys.readouterr().out.strip() == "REPLY_CHECK FAIL REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT"


def test_reply_check_non_suffix_63_or_65_hex_stays_sha_invalid() -> None:
    """A3: Non-prefix 63/65 hex, 62/66 hex, uppercase, non-hex, empty, and non-BLOCK SHA fields stay REPLY_SHA_INVALID / MALFORMED."""
    _, actual = _promo_reply()
    spec = _promo_spec()
    steps = batch_runner.derive_steps(spec)

    # 63-hex with flipped middle char or dropped first char, and 65-hex with wrong char before tail
    non_prefix_63_mid = _flip_hex(actual[0]) + actual[1:-1]
    non_prefix_63_head = actual[1:]
    non_prefix_65 = _flip_hex(actual[0]) + actual[1:] + "a"
    for bad_h in (non_prefix_63_mid, non_prefix_63_head, non_prefix_65, actual[:-2], actual + "ab", actual.upper(), "g" + actual[1:]):
        txt, _ = _promo_reply(hash_override=bad_h)
        with pytest.raises(rc.CheckError) as ei:
            rc.check_spec(PROMO_ID, spec, txt)
        assert str(ei.value) == "REPLY_SHA_INVALID", f"bad_h={bad_h} got={ei.value}"

    # Empty hash value -> REPLY_LINE_MALFORMED
    empty_txt, _ = _promo_reply(hash_override="")
    with pytest.raises(rc.CheckError) as ei_empty:
        rc.check_spec(PROMO_ID, spec, empty_txt)
    assert str(ei_empty.value) == "REPLY_LINE_MALFORMED"

    # Exactly 64 hex with middle typo -> REPLY_TRANSCRIPTION_DRIFT
    typo64 = actual[:10] + _flip_hex(actual[10]) + actual[11:]
    typo_txt, _ = _promo_reply(hash_override=typo64)
    with pytest.raises(rc.CheckError) as ei64:
        rc.check_spec(PROMO_ID, spec, typo_txt)
    assert str(ei64.value) == "REPLY_TRANSCRIPTION_DRIFT"

    # Non-BLOCK_SHA256 SHA fields (e.g. HANDOFF_CARD_SHA256, S1_EVIDENCE_FILE) reject 63/65 hex immediately
    prod_lines = [
        "STEP_PASS preflight",
        f"CI_RUN phase=candidate run_id=1 attempt=1 event=push branch={BRANCH} head_sha={CAND_OID} verify=success gateway-windows=success",
        f"COMMIT {CAND_OID} | CI PASS | S1 NONE",
        "BUNDLE_FILE=x",
        f"HANDOFF_CARD_SHA256={actual[:-1]}",
        "TIMING start=2026-12-15T09:00:00+08:00 end=2026-12-15T09:01:00+08:00 elapsed_sec=60.0 elapsed_min=1",
        "STATE done=preflight,verify,push halted=None",
    ]
    with pytest.raises(rc.CheckError) as ei_other_sha:
        rc._scan_lines("\n".join(prod_lines) + "\n")
    assert str(ei_other_sha.value) == "REPLY_SHA_INVALID"

    # Direct verify_block_sha256 tests: structural guards + defer_suffix_drift=False + missing BLOCK_SHA256 + trailing space/tab
    found_none, ev_none, rl_none = rc._scan_lines("STATE done= halted=None\n")
    assert rc.verify_block_sha256(ev_none, rl_none, found_none) is None
    assert rc.cardinality(found_none, {"STATE": (1, 1)}) is None

    txt63, _ = _promo_reply(hash_override=actual[:-1])
    f63, e63, r63 = rc._scan_lines(txt63)
    with pytest.raises(rc.CheckError) as ei_def:
        rc.verify_block_sha256(e63, r63, f63)
    assert str(ei_def.value) == "REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT"
    with pytest.raises(rc.CheckError) as ei_imm:
        rc.verify_block_sha256(e63, r63, f63, defer_suffix_drift=False)
    assert str(ei_imm.value) == "REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT"

    with pytest.raises(rc.CheckError) as ei_card_def:
        rc.cardinality(f63, {k: (len(v), len(v)) for k, v in f63.items()}, (e63, r63))
    assert str(ei_card_def.value) == "REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT"
    with pytest.raises(rc.CheckError) as ei_card_imm:
        rc.cardinality(f63, {k: (len(v), len(v)) for k, v in f63.items()}, (e63, r63), defer_suffix_drift=False)
    assert str(ei_card_imm.value) == "REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT"

    # Direct verify_block_sha256 length checks for 62-hex and 66-hex prefixes (via lenient scan)
    for bad_len_h in (actual[:62], actual + "ab"):
        bad_len_txt, _ = _promo_reply(hash_override=bad_len_h)
        f_bl, e_bl, r_bl = rc._scan_lines(bad_len_txt, lenient_block_sha=True)
        with pytest.raises(rc.CheckError) as ei_bl:
            rc.verify_block_sha256(e_bl, r_bl, f_bl, defer_suffix_drift=True)
        assert str(ei_bl.value) == "REPLY_SHA_INVALID"

    # Trailing space/tab on hash line is allowed, leading whitespace triggers bad_struct
    txt_trail = txt63.rstrip("\n") + " \t\n"
    ft, et, rt = rc._scan_lines(txt_trail)
    assert rc.verify_block_sha256(et, rt, ft, defer_suffix_drift=True) == "REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT"

    txt_lead = "\n".join(txt63.splitlines()[:-1] + [" " + txt63.splitlines()[-1]]) + "\n"
    fl, el, rl = rc._scan_lines(txt_lead)
    with pytest.raises(rc.CheckError) as ei_lead:
        rc.verify_block_sha256(el, rl, fl)
    assert str(ei_lead.value) == "REPLY_SHA_INVALID"

    # Runner line after BLOCK_SHA256, gap before BLOCK_SHA256, non-STATE before BLOCK_SHA256
    bad_after, _ = _promo_reply(hash_override=actual, extra_after_state=("STEP_PASS extra",))
    with pytest.raises(rc.CheckError) as ei_after:
        rc.verify_block_sha256(*rc._scan_lines(bad_after)[1:], rc._scan_lines(bad_after)[0])
    assert str(ei_after.value) == "REPLY_TRANSCRIPTION_DRIFT"

    bad_gap_lines = [*txt63.splitlines()[:-1], "", txt63.splitlines()[-1]]
    fg, eg, rg = rc._scan_lines("\n".join(bad_gap_lines) + "\n")
    with pytest.raises(rc.CheckError) as ei_gap:
        rc.verify_block_sha256(eg, rg, fg)
    assert str(ei_gap.value) == "REPLY_SHA_INVALID"

    only_sha_f, only_sha_e, only_sha_r = rc._scan_lines(f"REPLY_BLOCK_SHA256={actual[:-1]}\n")
    with pytest.raises(rc.CheckError) as ei_only:
        rc.verify_block_sha256(only_sha_e, only_sha_r, only_sha_f)
    assert str(ei_only.value) == "REPLY_SHA_INVALID"

    # Direct OID.match guard in _scan_lines + verify_block_sha256 2-event / non-STATE / gap-with-matching-hash guards
    with pytest.raises(rc.CheckError) as ei_oid:
        rc._scan_lines("MAIN_PROMOTED not_40_hex\n")
    assert str(ei_oid.value) == "REPLY_SHA_INVALID"

    v2_body = ["STATE done= halted=None"]
    v2_h = batch_runner.canonical_reply_block_sha256(v2_body)
    v2_txt = v2_body[0] + "\nREPLY_BLOCK_SHA256=" + v2_h + "\n"
    f_v2, e_v2, r_v2 = rc._scan_lines(v2_txt)
    assert rc.verify_block_sha256(e_v2, r_v2, f_v2) is None

    ns_line = "TIMING start=2026-12-15T09:00:00+08:00 end=2026-12-15T09:00:05+08:00 elapsed_sec=5.0 elapsed_min=0"
    ns_h = batch_runner.canonical_reply_block_sha256([ns_line])
    non_state_txt = ns_line + "\nREPLY_BLOCK_SHA256=" + ns_h + "\n"
    f_ns, e_ns, r_ns = rc._scan_lines(non_state_txt)
    with pytest.raises(rc.CheckError) as ei_ns:
        rc.verify_block_sha256(e_ns, r_ns, f_ns)
    assert str(ei_ns.value) == "REPLY_TRANSCRIPTION_DRIFT"

    gap_body = [*_promo_body_lines(), ""]
    gap_h = batch_runner.canonical_reply_block_sha256(gap_body)
    gap_valid_h_txt = "\n".join([*gap_body, "REPLY_BLOCK_SHA256=" + gap_h]) + "\n"
    f_gv, e_gv, r_gv = rc._scan_lines(gap_valid_h_txt)
    with pytest.raises(rc.CheckError) as ei_gv:
        rc.verify_block_sha256(e_gv, r_gv, f_gv)
    assert str(ei_gv.value) == "REPLY_TRANSCRIPTION_DRIFT"
    assert steps  # sanity check spec fixture valid


def test_reply_check_invalid_body_with_63_hex_hash_reports_semantic_error() -> None:
    """A4: Semantic errors (success + all 3 S1 branches) always precede REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT."""
    spec = _promo_spec()
    # 1. check_success: tampered MAIN_PROMOTED != candidate_oid, yet hash is exact 63-hex prefix of invalid body
    _, invalid_actual = _promo_reply(main_sha=OTHER_OID)
    sem_bad_txt, _ = _promo_reply(main_sha=OTHER_OID, hash_override=invalid_actual[:-1])
    with pytest.raises(rc.CheckError) as ei_succ:
        rc.check_spec(PROMO_ID, spec, sem_bad_txt)
    assert str(ei_succ.value) == "REPLY_MAIN_MISMATCH"

    # 2. check_s1 halt-before-step: post-cardinality check_timing + 63-hex prefix -> REPLY_TIMING_INCONSISTENT before suffix drift
    prod_s = _prod_spec()
    _, b_actual = _prod_s1_before_step_reply(elapsed_sec="999.0")
    b_txt, _ = _prod_s1_before_step_reply(elapsed_sec="999.0", hash_override=b_actual[:-1])
    with pytest.raises(rc.CheckError) as ei_before:
        rc.check_spec(TASK_ID, prod_s, b_txt)
    assert str(ei_before.value) == "REPLY_TIMING_INCONSISTENT"

    # Valid halt-before-step body + 63-hex suffix drop -> reports REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT at end
    _, bv_actual = _prod_s1_before_step_reply(code="START_STATE_MISMATCH")
    bv_txt, _ = _prod_s1_before_step_reply(code="START_STATE_MISMATCH", hash_override=bv_actual[:-1])
    with pytest.raises(rc.CheckError) as ei_bv:
        rc.check_spec(TASK_ID, prod_s, bv_txt)
    assert str(ei_bv.value) == "REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT"

    # 3. check_s1 S1_PRIMARY: invalid timing + 63-hex prefix -> REPLY_TIMING_INCONSISTENT; valid + 63-hex -> suffix drift
    _, p_bad_actual = _prod_s1_primary_reply(elapsed_sec="999.0")
    p_bad_txt, _ = _prod_s1_primary_reply(elapsed_sec="999.0", hash_override=p_bad_actual[:-1])
    with pytest.raises(rc.CheckError) as ei_pbad:
        rc.check_spec(TASK_ID, prod_s, p_bad_txt)
    assert str(ei_pbad.value) == "REPLY_TIMING_INCONSISTENT"

    _, p_ok_actual = _prod_s1_primary_reply(body_ok=True)
    p_ok_txt, _ = _prod_s1_primary_reply(body_ok=True, hash_override=p_ok_actual[:-1])
    with pytest.raises(rc.CheckError) as ei_pok:
        rc.check_spec(TASK_ID, prod_s, p_ok_txt)
    assert str(ei_pok.value) == "REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT"

    # S1_PRIMARY without REPLY_BLOCK_SHA256 succeeds; direct check_s1(..., block_ctx=None) succeeds too
    p_nosh_txt = "\n".join(_prod_s1_primary_reply(body_ok=True)[0].splitlines()[:-1]) + "\n"
    assert rc.check_spec(TASK_ID, prod_s, p_nosh_txt)[1:] == ("production", "S1 setup:FOCUSED_NONZERO", "NOT_VERIFIED", "SECONDARY_CONTROL_SAVE_FAILURE")
    with pytest.raises(rc.CheckError) as ei_p_extra:
        rc.check_spec(TASK_ID, prod_s, "BUNDLE_FILE=x\n" + p_nosh_txt)
    assert str(ei_p_extra.value) == "REPLY_LINE_NOT_EXPECTED"
    f_nc, _, _ = rc._scan_lines(p_ok_txt)
    assert rc.check_s1(f_nc, TASK_ID, prod_s, batch_runner.derive_steps(prod_s), None, None, block_ctx=None)[1] == "NOT_VERIFIED"

    # 4. check_s1 persisted S1: invalid timing after cardinality + 63-hex prefix -> REPLY_TIMING_INCONSISTENT; valid + 63-hex -> suffix drift
    _, per_bad_actual = _prod_s1_persisted_reply(elapsed_sec="999.0")
    per_bad_txt, _ = _prod_s1_persisted_reply(elapsed_sec="999.0", hash_override=per_bad_actual[:-1])
    with pytest.raises(rc.CheckError) as ei_perbad:
        rc.check_spec(TASK_ID, prod_s, per_bad_txt)
    assert str(ei_perbad.value) == "REPLY_TIMING_INCONSISTENT"

    _, per_ok_actual = _prod_s1_persisted_reply(fail_list_ok=True)
    per_ok_txt, _ = _prod_s1_persisted_reply(fail_list_ok=True, hash_override=per_ok_actual[:-1])
    with pytest.raises(rc.CheckError) as ei_perok:
        rc.check_spec(TASK_ID, prod_s, per_ok_txt)
    assert str(ei_perok.value) == "REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT"


def test_extract_canonical_reply_body_sha256_lenient_and_structural_guards() -> None:
    """C1 helper extracts canonical body hash regardless of REPLY_BLOCK_SHA256 format, while enforcing placement."""
    clean_txt, actual = _promo_reply(prefix=("Prose intro", ""))
    assert rc.extract_canonical_reply_body_sha256("Prose only\nSTATE done= halted=None\n") is None
    assert rc.extract_canonical_reply_body_sha256(clean_txt) == (actual, actual)

    # Lenient values (empty, spaces/junk, uppercase 64-hex, mid typo) still extract the exact same actual hash
    for weird in ("", "XYZ bad trailing", actual.upper(), actual[:5] + _flip_hex(actual[5]) + actual[6:]):
        w_txt, _ = _promo_reply(hash_override=weird, prefix=("Header prose",))
        assert rc.extract_canonical_reply_body_sha256(w_txt) == (actual, weird)

    # Trailing space/tab after hash is allowed (matches canonical hash check)
    assert rc.extract_canonical_reply_body_sha256(clean_txt.rstrip("\n") + " \t\n") == (actual, actual)

    # Minimal 2-event reply (STATE + REPLY_BLOCK_SHA256) succeeds and pins exact boundary len(events) >= 2
    min2_body = ["STATE done= halted=None"]
    min2_h = batch_runner.canonical_reply_block_sha256(min2_body)
    assert rc.extract_canonical_reply_body_sha256(f"{min2_body[0]}\nREPLY_BLOCK_SHA256={min2_h}\n") == (min2_h, min2_h)

    # Leading space before REPLY_BLOCK_SHA256=, blank line before it, non-STATE event before it, extra runner line after, or repeated hash -> fail
    dup_txt = clean_txt + f"REPLY_BLOCK_SHA256={actual}\n"
    timing_before_sha = f"TIMING start=2026-12-15T09:00:00+08:00 end=2026-12-15T09:00:05+08:00 elapsed_sec=5.0 elapsed_min=0\nREPLY_BLOCK_SHA256={actual}\n"
    for bad_txt, want_code in (
        (dup_txt, "REPLY_BLOCK_SHA256_REPEATED"),
        (f"REPLY_BLOCK_SHA256={actual}\n", "REPLY_TRANSCRIPTION_DRIFT"),
        (timing_before_sha, "REPLY_TRANSCRIPTION_DRIFT"),
        ("\n".join(clean_txt.splitlines()[:-1] + [" " + clean_txt.splitlines()[-1]]) + "\n", "REPLY_TRANSCRIPTION_DRIFT"),
        ("\n".join(clean_txt.splitlines()[:-1] + ["", clean_txt.splitlines()[-1]]) + "\n", "REPLY_TRANSCRIPTION_DRIFT"),
        (clean_txt + "STEP_PASS extra\n", "REPLY_TRANSCRIPTION_DRIFT"),
        ("\r\n".join(clean_txt.splitlines()) + "\r\r\n", "REPLY_CR"),
    ):
        with pytest.raises(rc.CheckError) as ei:
            rc.extract_canonical_reply_body_sha256(bad_txt)
        assert str(ei.value) == want_code


def _patch_real_reply_check(monkeypatch: pytest.MonkeyPatch, *, timed_out_on: Path | None = None, forced_lines_for: dict[Path, tuple[int, str]] | None = None) -> None:
    def _fake_tool(cmd: list[str], cwd: Path, env: dict[str, str], timeout: float, timeout_code: str):
        rpath = Path(cmd[cmd.index("--reply") + 1])
        if timed_out_on is not None and rpath == timed_out_on:
            raise ap.PipelineError(ap.EXIT_INTERNAL, timeout_code, "timeout")
        if forced_lines_for and rpath in forced_lines_for:
            code_rc, txt = forced_lines_for[rpath]
            return types.SimpleNamespace(returncode=code_rc, stdout=txt.encode("utf-8"))
        ppath = Path(cmd[cmd.index("--prompt") + 1])
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            out_rc = rc.main(["--prompt", str(ppath), "--reply", str(rpath)])
        return types.SimpleNamespace(returncode=out_rc, stdout=buf.getvalue().encode("utf-8"))

    monkeypatch.setattr(ap, "_run_postmain_tool", _fake_tool)


def test_postmain_without_exec_file_reports_distinct_suffix_drift_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A5: Without --executor-reply-file, suffix drift raises POSTMAIN_REPLY_SHA_SUFFIX_DRIFT (other failures -> POSTMAIN_REPLY_FAILED)."""
    prompt_p = _write_promo_prompt(tmp_path / f"{PROMO_ID}-prompt.txt")
    _, actual = _promo_reply()
    chat_63 = tmp_path / "chat63.txt"
    chat_63.write_bytes(_promo_reply(hash_override=actual[:-1])[0].encode("utf-8"))
    _patch_real_reply_check(monkeypatch)

    with pytest.raises(ap.PipelineError) as ei_suf:
        ap._run_postmain_reply_check(tmp_path, prompt_p, chat_63, promote_task_id=PROMO_ID, promoted_sha=CAND_OID, env={}, cwd=tmp_path, timeout=10.0)
    assert ei_suf.value.exit_code == ap.EXIT_CHECK_FAIL and ei_suf.value.reason_code == "POSTMAIN_REPLY_SHA_SUFFIX_DRIFT"

    chat_mid = tmp_path / "chat_mid.txt"
    chat_mid.write_bytes(_promo_reply(hash_override=_flip_hex(actual[0]) + actual[1:])[0].encode("utf-8"))
    with pytest.raises(ap.PipelineError) as ei_fail:
        ap._run_postmain_reply_check(tmp_path, prompt_p, chat_mid, promote_task_id=PROMO_ID, promoted_sha=CAND_OID, env={}, cwd=tmp_path, timeout=10.0)
    assert ei_fail.value.reason_code == "POSTMAIN_REPLY_FAILED"

    # Extract helper direct None check + _invoke_reply_check 4 failure conditions + rc==2 + PASS lines[-4:] check
    assert ap._extract_reply_check_fail_code(["OTHER_LINE"]) is None

    want = f"REPLY_CHECK TASK={PROMO_ID} KIND=promotion OUTCOME=MAIN={CAND_OID}"
    for r_rc, r_out in (
        (1, f"{want}\nREPLY_CHECK FIELDS=PASS\nREPLY_CHECK RESULT=PASS\n"),
        (0, "REPLY_CHECK FIELDS=PASS\nREPLY_CHECK RESULT=PASS\n"),
        (0, f"{want}\nREPLY_CHECK RESULT=PASS\n"),
        (0, f"{want}\nREPLY_CHECK FIELDS=PASS\n"),
        (2, f"{want}\nREPLY_CHECK RESULT=NOT_VERIFIED\n"),
    ):
        _patch_real_reply_check(monkeypatch, forced_lines_for={chat_63: (r_rc, r_out)})
        with pytest.raises(ap.PipelineError) as ei_inv:
            ap._run_postmain_reply_check(tmp_path, prompt_p, chat_63, promote_task_id=PROMO_ID, promoted_sha=CAND_OID, env={}, cwd=tmp_path, timeout=10.0)
        assert ei_inv.value.reason_code == "POSTMAIN_REPLY_FAILED"

    _patch_real_reply_check(monkeypatch, forced_lines_for={chat_63: (2, "REPLY_CHECK RESULT=CI_PENDING\n")})
    with pytest.raises(ap.PipelineError) as ei_pend:
        ap._run_postmain_reply_check(tmp_path, prompt_p, chat_63, promote_task_id=PROMO_ID, promoted_sha=CAND_OID, env={}, cwd=tmp_path, timeout=10.0)
    assert ei_pend.value.reason_code == "POSTMAIN_REPLY_PENDING"

    _patch_real_reply_check(monkeypatch, forced_lines_for={chat_63: (0, f"L0\n{want}\nREPLY_CHECK FIELDS=PASS\nEV\nREPLY_CHECK RESULT=PASS\n")})
    ok_res = ap._run_postmain_reply_check(tmp_path, prompt_p, chat_63, promote_task_id=PROMO_ID, promoted_sha=CAND_OID, env={}, cwd=tmp_path, timeout=10.0)
    assert ok_res == {"rc": 0, "lines": [want, "REPLY_CHECK FIELDS=PASS", "EV", "REPLY_CHECK RESULT=PASS"]}


def test_postmain_rejects_mismatched_executor_reply_filename(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A6: --executor-reply-file must match exact <promote_task_id>-executor-reply.txt."""
    prompt_p = _write_promo_prompt(tmp_path / f"{PROMO_ID}-prompt.txt")
    ok_txt, _ = _promo_reply()
    chat_p = tmp_path / "chat.txt"
    chat_p.write_bytes(ok_txt.encode("utf-8"))
    _patch_real_reply_check(monkeypatch)

    for bad_name in ("wrong-reply.txt", f"{TASK_ID}-executor-reply.txt"):
        bad_exec = tmp_path / bad_name
        bad_exec.write_bytes(ok_txt.encode("utf-8"))
        with pytest.raises(ap.PipelineError) as ei:
            ap._run_postmain_reply_check(
                tmp_path, prompt_p, chat_p, promote_task_id=PROMO_ID, promoted_sha=CAND_OID,
                env={}, cwd=tmp_path, timeout=10.0, executor_reply_file=bad_exec,
            )
        assert ei.value.exit_code == ap.EXIT_CHECK_FAIL and ei.value.reason_code == "POSTMAIN_EXECUTOR_REPLY_FILE_NAME_MISMATCH"


def test_postmain_rejects_cross_check_body_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A7: Canonical executor file and chat reply must have identical canonical body hashes (even if both pass reply_check)."""
    prompt_p = _write_promo_prompt(tmp_path / f"{PROMO_ID}-prompt.txt")
    exec_p = tmp_path / f"{PROMO_ID}-executor-reply.txt"
    exec_p.write_bytes(_promo_reply(elapsed_sec="600.0")[0].encode("utf-8"))
    # Chat reply passes reply_check independently, but was generated with a different timing body
    chat_p = tmp_path / "chat_other_body.txt"
    chat_p.write_bytes(_promo_reply(end="2026-12-15T09:10:01+08:00", elapsed_sec="601.0")[0].encode("utf-8"))
    _patch_real_reply_check(monkeypatch)

    with pytest.raises(ap.PipelineError) as ei:
        ap._run_postmain_reply_check(
            tmp_path, prompt_p, chat_p, promote_task_id=PROMO_ID, promoted_sha=CAND_OID,
            env={}, cwd=tmp_path, timeout=10.0, executor_reply_file=exec_p,
        )
    assert ei.value.reason_code == "POSTMAIN_REPLY_CROSS_CHECK_MISMATCH"

    # Also fail closed if chat lacks BLOCK_SHA256 (even if reply_check forced PASS) or triggers CheckError
    chat_no_sha = tmp_path / "chat_no_sha.txt"
    chat_no_sha.write_bytes("\n".join(_promo_body_lines()).encode("utf-8") + b"\n")
    want = f"REPLY_CHECK TASK={PROMO_ID} KIND=promotion OUTCOME=MAIN={CAND_OID}"
    _patch_real_reply_check(monkeypatch, forced_lines_for={chat_no_sha: (0, f"{want}\nREPLY_CHECK FIELDS=PASS\nREPLY_CHECK RESULT=PASS\n")})
    with pytest.raises(ap.PipelineError) as ei_nosha:
        ap._run_postmain_reply_check(
            tmp_path, prompt_p, chat_no_sha, promote_task_id=PROMO_ID, promoted_sha=CAND_OID,
            env={}, cwd=tmp_path, timeout=10.0, executor_reply_file=exec_p,
        )
    assert ei_nosha.value.reason_code == "POSTMAIN_REPLY_CROSS_CHECK_MISMATCH"

    chat_dup = tmp_path / "chat_dup.txt"
    txt_exec, h_exec = _promo_reply()
    chat_dup.write_bytes((txt_exec + f"REPLY_BLOCK_SHA256={h_exec}\n").encode("utf-8"))
    _patch_real_reply_check(monkeypatch, forced_lines_for={chat_dup: (1, "REPLY_CHECK FAIL REPLY_SHA_INVALID\n")})
    with pytest.raises(ap.PipelineError) as ei_chk:
        ap._run_postmain_reply_check(
            tmp_path, prompt_p, chat_dup, promote_task_id=PROMO_ID, promoted_sha=CAND_OID,
            env={}, cwd=tmp_path, timeout=10.0, executor_reply_file=exec_p,
        )
    assert ei_chk.value.reason_code == "POSTMAIN_REPLY_CROSS_CHECK_MISMATCH"

    # Canonical file failures always fail closed
    bad_exec = tmp_path / f"{PROMO_ID}-executor-reply.txt"
    bad_exec.write_bytes(_promo_reply(hash_override=h_exec[:-1])[0].encode("utf-8"))
    _patch_real_reply_check(monkeypatch)
    with pytest.raises(ap.PipelineError) as ei_bad_exec:
        ap._run_postmain_reply_check(
            tmp_path, prompt_p, chat_p, promote_task_id=PROMO_ID, promoted_sha=CAND_OID,
            env={}, cwd=tmp_path, timeout=10.0, executor_reply_file=bad_exec,
        )
    assert ei_bad_exec.value.reason_code == "POSTMAIN_REPLY_FAILED"

    # Canonical file semantic failure (with matching canonical hash) and forced-PASS with wrong 64-hex hash both fail closed
    bad_exec.write_bytes(_promo_reply(main_sha=OTHER_OID)[0].encode("utf-8"))
    with pytest.raises(ap.PipelineError) as ei_exec_sem:
        ap._run_postmain_reply_check(
            tmp_path, prompt_p, chat_p, promote_task_id=PROMO_ID, promoted_sha=CAND_OID,
            env={}, cwd=tmp_path, timeout=10.0, executor_reply_file=bad_exec,
        )
    assert ei_exec_sem.value.reason_code == "POSTMAIN_REPLY_FAILED"

    bad_exec.write_bytes(_promo_reply(hash_override=_flip_hex(h_exec[0]) + h_exec[1:])[0].encode("utf-8"))
    _patch_real_reply_check(monkeypatch, forced_lines_for={bad_exec: (0, f"{want}\nREPLY_CHECK FIELDS=PASS\nREPLY_CHECK RESULT=PASS\n")})
    with pytest.raises(ap.PipelineError) as ei_exec_mismatch:
        ap._run_postmain_reply_check(
            tmp_path, prompt_p, chat_p, promote_task_id=PROMO_ID, promoted_sha=CAND_OID,
            env={}, cwd=tmp_path, timeout=10.0, executor_reply_file=bad_exec,
        )
    assert ei_exec_mismatch.value.reason_code == "POSTMAIN_REPLY_FAILED"

    # Canonical file forced PASS while its own extract returns None or CheckError -> POSTMAIN_REPLY_FAILED
    bad_exec.write_bytes("\n".join(_promo_body_lines()).encode("utf-8") + b"\n")
    _patch_real_reply_check(monkeypatch, forced_lines_for={bad_exec: (0, f"{want}\nREPLY_CHECK FIELDS=PASS\nREPLY_CHECK RESULT=PASS\n")})
    with pytest.raises(ap.PipelineError) as ei_exec_nosha:
        ap._run_postmain_reply_check(
            tmp_path, prompt_p, chat_p, promote_task_id=PROMO_ID, promoted_sha=CAND_OID,
            env={}, cwd=tmp_path, timeout=10.0, executor_reply_file=bad_exec,
        )
    assert ei_exec_nosha.value.reason_code == "POSTMAIN_REPLY_FAILED"

    bad_exec.write_bytes((txt_exec + f"REPLY_BLOCK_SHA256={h_exec}\n").encode("utf-8"))
    with pytest.raises(ap.PipelineError) as ei_exec_chk:
        ap._run_postmain_reply_check(
            tmp_path, prompt_p, chat_p, promote_task_id=PROMO_ID, promoted_sha=CAND_OID,
            env={}, cwd=tmp_path, timeout=10.0, executor_reply_file=bad_exec,
        )
    assert ei_exec_chk.value.reason_code == "POSTMAIN_REPLY_FAILED"


def test_postmain_refuses_recovery_when_chat_body_tampered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A8: If chat body differs by 1 char (even with a newly computed valid 64-hex hash or old hash), NEVER recover."""
    prompt_p = _write_promo_prompt(tmp_path / f"{PROMO_ID}-prompt.txt")
    exec_p = tmp_path / f"{PROMO_ID}-executor-reply.txt"
    exec_txt, exec_h = _promo_reply(elapsed_sec="600.0")
    exec_p.write_bytes(exec_txt.encode("utf-8"))
    _patch_real_reply_check(monkeypatch)

    # 1. Body altered by 1 char + newly computed valid 64-hex hash
    tampered_valid_txt, _ = _promo_reply(end="2026-12-15T09:10:01+08:00", elapsed_sec="601.0")
    p1 = tmp_path / "tampered_valid.txt"
    p1.write_bytes(tampered_valid_txt.encode("utf-8"))
    with pytest.raises(ap.PipelineError) as ei1:
        ap._run_postmain_reply_check(
            tmp_path, prompt_p, p1, promote_task_id=PROMO_ID, promoted_sha=CAND_OID,
            env={}, cwd=tmp_path, timeout=10.0, executor_reply_file=exec_p,
        )
    assert ei1.value.reason_code == "POSTMAIN_REPLY_CROSS_CHECK_MISMATCH"

    # 2. Body altered by 1 char + original canonical hash (reply_check -> REPLY_TRANSCRIPTION_DRIFT, yet body mismatch!)
    tampered_oldhash_txt, _ = _promo_reply(end="2026-12-15T09:10:01+08:00", elapsed_sec="601.0", hash_override=exec_h)
    p2 = tmp_path / "tampered_oldhash.txt"
    p2.write_bytes(tampered_oldhash_txt.encode("utf-8"))
    with pytest.raises(ap.PipelineError) as ei2:
        ap._run_postmain_reply_check(
            tmp_path, prompt_p, p2, promote_task_id=PROMO_ID, promoted_sha=CAND_OID,
            env={}, cwd=tmp_path, timeout=10.0, executor_reply_file=exec_p,
        )
    assert ei2.value.reason_code == "POSTMAIN_REPLY_CROSS_CHECK_MISMATCH"

    # 3. Missing REPLY_BLOCK_SHA256 line or semantic failure on chat must fail closed (POSTMAIN_REPLY_FAILED)
    p3 = tmp_path / "chat_missing_hash.txt"
    p3.write_bytes("\n".join(_promo_body_lines()).encode("utf-8") + b"\n")
    with pytest.raises(ap.PipelineError) as ei3:
        ap._run_postmain_reply_check(
            tmp_path, prompt_p, p3, promote_task_id=PROMO_ID, promoted_sha=CAND_OID,
            env={}, cwd=tmp_path, timeout=10.0, executor_reply_file=exec_p,
        )
    assert ei3.value.reason_code == "POSTMAIN_REPLY_FAILED"

    p4_sem = tmp_path / "chat_wrong_main_sem.txt"
    p4_sem.write_bytes(_promo_reply(main_sha=OTHER_OID)[0].encode("utf-8"))
    with pytest.raises(ap.PipelineError) as ei4_sem:
        ap._run_postmain_reply_check(
            tmp_path, prompt_p, p4_sem, promote_task_id=PROMO_ID, promoted_sha=CAND_OID,
            env={}, cwd=tmp_path, timeout=10.0, executor_reply_file=exec_p,
        )
    assert ei4_sem.value.reason_code == "POSTMAIN_REPLY_FAILED"

    p4 = tmp_path / "chat_wrong_main.txt"
    p4.write_bytes(_promo_reply(main_sha=OTHER_OID, hash_override=exec_h[:-1])[0].encode("utf-8"))
    with pytest.raises(ap.PipelineError) as ei4:
        ap._run_postmain_reply_check(
            tmp_path, prompt_p, p4, promote_task_id=PROMO_ID, promoted_sha=CAND_OID,
            env={}, cwd=tmp_path, timeout=10.0, executor_reply_file=exec_p,
        )
    assert ei4.value.reason_code == "POSTMAIN_REPLY_CROSS_CHECK_MISMATCH"


def test_postmain_recovers_mid_char_and_uppercase_hash_drift_with_exec_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A10 (C1) + full _postmain_verify_exec integration: recover ANY REPLY_BLOCK_SHA256 line drift when body matches canonical file identically."""
    prompt_p = _write_promo_prompt(tmp_path / f"{PROMO_ID}-prompt.txt")
    exec_p = tmp_path / f"{PROMO_ID}-executor-reply.txt"
    exec_txt, exec_h = _promo_reply()
    exec_p.write_bytes(exec_txt.encode("utf-8"))
    _patch_real_reply_check(monkeypatch)

    # Dual exact match (also verify lines[-4:] slicing when exec output has >4 lines)
    chat_exact = tmp_path / "chat_exact.txt"
    chat_exact.write_bytes(exec_txt.encode("utf-8"))
    want_dual = f"REPLY_CHECK TASK={PROMO_ID} KIND=promotion OUTCOME=MAIN={CAND_OID}"
    _patch_real_reply_check(
        monkeypatch,
        forced_lines_for={
            exec_p: (0, f"BANNER_IGNORED\n{want_dual}\nREPLY_CHECK FIELDS=PASS\nREPLY_CHECK EVIDENCE=N/A REASON=NO_S1\nREPLY_CHECK RESULT=PASS\n"),
            chat_exact: (0, f"{want_dual}\nREPLY_CHECK FIELDS=PASS\nREPLY_CHECK EVIDENCE=N/A REASON=NO_S1\nREPLY_CHECK RESULT=PASS\n"),
        },
    )
    res_dual = ap._run_postmain_reply_check(
        tmp_path, prompt_p, chat_exact, promote_task_id=PROMO_ID, promoted_sha=CAND_OID,
        env={}, cwd=tmp_path, timeout=10.0, executor_reply_file=exec_p,
    )
    assert res_dual["reply_source"] == "dual_exact_match" and res_dual["chat_drift"] is None and res_dual["canonical_body_sha256"] == exec_h
    assert len(res_dual["lines"]) == 4 and res_dual["lines"][0] == want_dual
    _patch_real_reply_check(monkeypatch)

    # All 4 C1 hash-line drift categories (same exact body) recover transparently with chat_drift recorded
    mid_typo = exec_h[:20] + _flip_hex(exec_h[20]) + exec_h[21:]
    cases = (
        ("suf63", exec_h[:-1], "REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT"),
        ("suf65", exec_h + "a", "REPLY_SHA_TRANSCRIPTION_SUFFIX_DRIFT"),
        ("mid64", mid_typo, "REPLY_TRANSCRIPTION_DRIFT"),
        ("upper", exec_h.upper(), "REPLY_SHA_INVALID"),
        ("malformed", exec_h + " bad_note", "REPLY_LINE_MALFORMED"),
        ("empty", "", "REPLY_LINE_MALFORMED"),
    )
    for tag, bad_h, expected_drift in cases:
        cp = tmp_path / f"chat_{tag}.txt"
        cp.write_bytes(_promo_reply(hash_override=bad_h)[0].encode("utf-8"))
        res = ap._run_postmain_reply_check(
            tmp_path, prompt_p, cp, promote_task_id=PROMO_ID, promoted_sha=CAND_OID,
            env={}, cwd=tmp_path, timeout=10.0, executor_reply_file=exec_p,
        )
        assert res["rc"] == 0
        assert res["reply_source"] == "executor_reply_file_canonical"
        assert res["chat_drift"] == expected_drift
        assert res["canonical_body_sha256"] == exec_h
        assert res["lines"][-1] == "REPLY_CHECK RESULT=PASS"

    # Full _postmain_verify_exec integration verifying inputs (9 keys), reply_verification summary & step reason_code
    with _short_ascii_temp_dir(tmp_path) as short_root:
        sr = Path(short_root)
        repo_d = sr / "repo"
        (repo_d / ".git").mkdir(parents=True)
        work = sr / "work"
        work.mkdir(parents=True)
        out_dir = sr / "out_dir"
        td_dir = sr / "td"
        td_dir.mkdir()
        json_out = sr / "rep.json"

        prod_prompt = work / f"{TASK_ID}-prompt.txt"
        allowed = ["docs/NOTE.md", "docs/fingerprints/exec-latest.json", "docs/governance/execution-record.json"]
        prod_spec_obj = {
            "schema_version": 1, "task_id": TASK_ID, "kind": "production",
            "base_oid": BASE_OID, "branch": BRANCH, "commit_message": f"{TASK_ID}: test",
            "e24": False, "runner_update": False, "focused": None, "start": {"mode": "clean"}, "ops": [],
            "authors": {"docs/NOTE.md": {"sha256": _sha256_bytes(b"hi\n"), "source": {"kind": "block", "name": "DOCS_NOTE_MD"}}},
        }
        prod_plan_obj = {"schema_version": 1, "task_id": TASK_ID, "base_oid": BASE_OID, "allowed_paths": allowed, "required_paths": allowed}
        prod_prompt.write_bytes(
            (
                f"<<<BEGIN BATCH_SPEC_JSON>>>\n{json.dumps(prod_spec_obj)}\n<<<END BATCH_SPEC_JSON>>>\n"
                f"<<<BEGIN PLAN_JSON>>>\n{json.dumps(prod_plan_obj)}\n<<<END PLAN_JSON>>>\n"
                f"<<<BEGIN MUST_READ_JSON>>>\n{json.dumps({'schema_version': 1, 'commit': BASE_OID, 'files': []})}\n<<<END MUST_READ_JSON>>>\n"
                "<<<BEGIN DOCS_NOTE_MD>>>\nhi\n<<<END DOCS_NOTE_MD>>>\n"
            ).encode("utf-8")
        )
        promo_prompt = _write_promo_prompt(work / f"{PROMO_ID}-prompt.txt")
        exec_file = work / f"{PROMO_ID}-executor-reply.txt"
        exec_file.write_bytes(exec_txt.encode("utf-8"))
        chat_file = work / "promote_reply.txt"
        chat_file.write_bytes(_promo_reply(hash_override=mid_typo)[0].encode("utf-8"))
        dummy_refs = work / "remote_refs.txt"
        dummy_refs.write_bytes(b"ref\n")
        rj = work / "run.json"
        rj.write_bytes(b"{}\n")
        jj = work / "jobs.json"
        jj.write_bytes(b"{}\n")
        vl = work / "v.log"
        vl.write_bytes(b"log\n")
        gl = work / "g.log"
        gl.write_bytes(b"log\n")

        def _git_stub(repo_p: Path, args: list[str], timeout: float = 120.0) -> bytes:
            cmd0 = args[0] if args else ""
            if cmd0 == "rev-parse" and "--is-shallow-repository" in args:
                return b"false\n"
            if cmd0 == "rev-parse":
                return (CAND_OID + "\n").encode("utf-8")
            if cmd0 == "status":
                return b""
            if cmd0 == "show":
                return b"24.21.0\n" if ".nvmrc" in args[1] else b"26.13.0\n"
            return b""

        monkeypatch.setattr(ap, "_run_git_bounded", _git_stub)
        monkeypatch.setattr(ap, "_verify_postmain_ci_bindings", lambda **kw: ({"ci": 1}, {"job_ids": {}}))
        monkeypatch.setattr(ap, "_run_postmain_audit_packet", lambda *a, **kw: {"packet": {"facts": []}, "k_focused": {"totals": {}}})
        monkeypatch.setattr(ap, "_run_postmain_cap_count", lambda *a, **kw: {"d6": {"match": True, "count": 2, "declared": 2}, "cap2": {}})

        cli_args = [
            "postmain-verify", "--repo", str(repo_d), "--temp-dir", str(td_dir),
            "--out-dir", str(out_dir), "--json-out", str(json_out),
            "--prod-prompt", str(prod_prompt), "--promote-prompt", str(promo_prompt),
            "--promote-reply", str(chat_file), "--remote-refs", str(dummy_refs),
            "--run-json", str(rj), "--jobs-json", str(jj),
            "--verify-log", str(vl), "--gateway-log", str(gl),
            "--executor-reply-file", str(exec_file),
        ]
        orig_mono = ap.time.monotonic
        monkeypatch.setattr(ap.time, "monotonic", lambda it=itertools.chain([10.0, 10.0, 10.0, 10.12349], itertools.repeat(20.0)): next(it))
        assert ap.main(cli_args) == 0
        monkeypatch.setattr(ap.time, "monotonic", orig_mono)
        rep = json.loads(json_out.read_text(encoding="utf-8"))
        assert rep["checks"][0]["reason_code"] == "OK" and rep["checks"][0]["elapsed_sec"] == 0.123
        rc_chk = next(c for c in rep["checks"] if c["name"] == "reply_check")
        assert rc_chk["status"] == "PASS" and rc_chk["reason_code"] == "OK_CANONICAL_REPLY_FILE_VERIFIED"

        # Non-recovery dual_exact_match inside _postmain_verify_exec keeps reply_check reason_code == "OK"
        chat_file.write_bytes(exec_txt.encode("utf-8"))
        assert ap.main(cli_args) == 0
        rep_dual = json.loads(json_out.read_text(encoding="utf-8"))
        assert next(c for c in rep_dual["checks"] if c["name"] == "reply_check")["reason_code"] == "OK"
        chat_file.write_bytes(_promo_reply(hash_override=mid_typo)[0].encode("utf-8"))
        assert ap.main(cli_args) == 0
        summary = json.loads((out_dir / "postmain_summary.json").read_text(encoding="utf-8"))
        assert len(summary["inputs"]) == 9 and "executor_reply_file" in summary["inputs"]
        assert summary["reply_verification"] == {
            "reply_source": "executor_reply_file_canonical",
            "chat_drift": "REPLY_TRANSCRIPTION_DRIFT",
            "canonical_body_sha256": exec_h,
        }
        assert summary["inputs"]["executor_reply_file"]["sha256"] == _sha256_bytes(exec_file.read_bytes())

        # Guard: --json-out colliding with --executor-reply-file fails with EXIT_INVALID_ARGS without overwriting
        orig_exec_bytes = exec_file.read_bytes()
        assert ap.main([*cli_args[:-4], "--json-out", str(exec_file), "--executor-reply-file", str(exec_file)]) == ap.EXIT_INVALID_ARGS
        assert exec_file.read_bytes() == orig_exec_bytes

        # Guard: --executor-reply-file on reparse/symlink path rejected by _require_safe_source_file
        orig_has_link = ap._has_reparse_or_symlink_ancestor
        monkeypatch.setattr(ap, "_has_reparse_or_symlink_ancestor", lambda p: True if Path(p) == exec_file else orig_has_link(p))
        assert ap.main(cli_args) == ap.EXIT_INVALID_ARGS
        monkeypatch.setattr(ap, "_has_reparse_or_symlink_ancestor", orig_has_link)

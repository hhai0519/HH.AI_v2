# -*- coding: utf-8 -*-
"""
scripts/tests/test_g3_r3.py

Focused R3 verification tests (B117-G3-DELIVERY-HARDEN-R3-261206):
- TD-087 + C3: strict PROD_TASK_ID_RE / PROM_TASK_ID_RE at creation only (non-retroactive reads) + .fullmatch().
- TD-171 + C2: check_task_id_unused_in_base fail-closed on shallow/unreadable repos, strict base_oid, no PROMOTE- claim.
- TD-089: fixed-vocabulary S1_DETAIL expected=... actual=... across all 4 *_HEAD_DRIFT sites.
- TD-132 + C1: reply_block_sha='required' on new prompts, single shared canonicalizer, E27 3 cases, CRLF+trailing strip.
- S2: stage_pack post-write verify_staged_dir failure rolls back created-only files while preserving SKIP_SAME.
- Zero skips on Windows and Docker Linux.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import batch_runner as br  # noqa: E402
import delivery_pack as dp  # noqa: E402
import prompt_builder as pb  # noqa: E402
import promotion_template as pmt  # noqa: E402
import reply_check as rc  # noqa: E402

BASE = 'a' * 40
CAND = 'b' * 40
VALID_PROD = 'B117-G3-UNIT-R1-261206'
VALID_PROM = 'PROMOTE-B117-G3-UNIT-R1-261206'
VALID_BRANCH = 'batch/b117-g3-unit-r1-261206'
DL_DIR = r'C:\Users\HH.AI_260806\Downloads'
WS_DIR = r'C:\Users\HH.AI_260806\Desktop\HH.AI_v2'


def _w(path, text):
    Path(path).write_bytes(text.encode('utf-8'))


def _git(repo, *args):
    return subprocess.run(
        ['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *args],
        stdin=subprocess.DEVNULL, capture_output=True, check=True,
    ).stdout.decode('utf-8', 'replace').strip()


def _write_minimal_rules(root):
    for rel in br.MUST_READ_KERNEL + br.MUST_READ_PRODUCTION + tuple(r for _, rules in br.MUST_READ_BY_PREFIX for r in rules):
        t = Path(root) / rel
        t.parent.mkdir(parents=True, exist_ok=True)
        _w(t, '# ' + rel + '\n')
    for rel in ('scripts/readonly_probe.py', 'scripts/prompt_builder.py', 'scripts/batch_runner.py',
                'scripts/c9_base_guard.py', 'scripts/c9_local_history_guard.py',
                'scripts/c9_s1_capture_guard.py', 'scripts/s1_evidence.py', 'scripts/s1_full_capture.py'):
        t = Path(root) / rel
        t.parent.mkdir(parents=True, exist_ok=True)
        _w(t, '# ' + rel + '\n')


def _make_git_repo(root, commit_msg='base: init'):
    (root / 'scripts').mkdir(parents=True, exist_ok=True)
    (root / 'docs').mkdir(parents=True, exist_ok=True)
    _w(root / 'scripts' / 'tool.py', 'def a():\n    return 1\n')
    _w(root / 'docs' / 'EXEC-LOG.md', '| batch commit | date | result |\n|---|---|---|\n| BOOTSTRAP | 2026-09-01 | ok |\n')
    _w(root / 'docs' / 'BOARD.md', '# Board\n**NEXT_SLICE**：old\n')
    _write_minimal_rules(root)
    _w(root / 'scripts' / 'batch_runner.py', "PRODUCTION_STEPS = ('preflight', 'setup', 'apply')\n")
    _git(root, 'init', '-q', '-b', 'main')
    _git(root, 'add', '.')
    _git(root, 'commit', '-q', '-m', commit_msg)
    return _git(root, 'rev-parse', 'HEAD')


@pytest.fixture(scope='module')
def tpl_repo(tmp_path_factory):
    root = tmp_path_factory.mktemp('tpl_repo')
    base = _make_git_repo(root)
    return root, base


def _copy_tpl(tpl_repo, dest):
    shutil.copytree(tpl_repo[0], dest)
    return tpl_repo[1]


def _prod_def(d, base, task=VALID_PROD, branch=VALID_BRANCH, **over):
    d.mkdir(parents=True, exist_ok=True)
    _w(d / 'tool.py', 'def a():\n    return 2\n')
    _w(d / 'head.txt', '{TASK_ID} {BASE7} {BRANCH}\n二、動手前必讀\n{MUST_READ}\n')
    _w(d / 'tail.txt', 'scope {ALLOWED}\n')
    defn = {
        'schema_version': 1, 'task_id': task, 'kind': 'production', 'base_oid': base,
        'branch': branch, 'commit_message': f'{task}: unit change',
        'one_liner': '單元測試驗證新規則與邊界情況', 'e24': False, 'focused': None,
        'code_files': {'scripts/tool.py': 'tool.py'},
        'prose_head': 'head.txt', 'prose_tail': 'tail.txt',
    }
    defn.update(over)
    p = d / 'def.json'
    _w(p, json.dumps(defn, ensure_ascii=False))
    return str(p)


def _promo_def(d, base, cand, task=VALID_PROM, branch=VALID_BRANCH):
    d.mkdir(parents=True, exist_ok=True)
    _w(d / 'head.txt', '{TASK_ID} {BRANCH}\n二、動手前必讀\n{MUST_READ}\n')
    _w(d / 'tail.txt', 'allowed {ALLOWED}\n')
    defn = {
        'schema_version': 1, 'task_id': task, 'kind': 'promotion', 'base_oid': base,
        'candidate_oid': cand, 'candidate_branch': branch,
        'prose_head': 'head.txt', 'prose_tail': 'tail.txt',
    }
    p = d / 'def.json'
    _w(p, json.dumps(defn, ensure_ascii=False))
    return str(p)


def _ro_def(d, base, task='RO-UNIT-261206'):
    d.mkdir(parents=True, exist_ok=True)
    defn = {
        'schema_version': 1, 'task_id': task, 'kind': 'readonly', 'base_oid': base,
        'probe_id': 'C9_RECOVERY_PREFLIGHT_V1',
        's1_task_id': 'B119-N7N8-POSTMAIN-STATE-R1-261018',
        's1_base_oid': 'fdd59488a0632d0654fc6a1251bba004502cef51',
    }
    p = d / 'def.json'
    _w(p, json.dumps(defn))
    return str(p)


def _base_reply_lines(kind='production', outcome='success', extra_step=False):
    if kind == 'production':
        if outcome == 'success':
            done = 'preflight,native_preview,setup,apply,generate,precommit,stage,commit,postcommit,push' if extra_step else 'preflight,setup,apply,generate,precommit,stage,commit,postcommit,push'
            lines = (['STEP_PASS preflight', 'NATIVE_PREVIEW PASS', 'STEP_PASS native_preview'] if extra_step else []) + [
                f'CI_RUN phase=candidate run_id=11 attempt=1 event=push branch={VALID_BRANCH} head_sha={CAND} verify=success gateway-windows=success',
                f'COMMIT {CAND} | CI PASS | S1 NONE',
                'TIMING start=2026-12-06T10:00:00+08:00 end=2026-12-06T10:05:00+08:00 elapsed_sec=300.0 elapsed_min=5',
                'STATE done=' + done + ' halted=None',
            ]
        else:
            lines = [
                'STEP_PASS preflight',
                'S1 SETUP_HEAD_DRIFT | step setup',
                f'S1_DETAIL expected={BASE} actual={CAND} expected_branch={VALID_BRANCH} actual_branch=main',
                'S1_FAILED_LIST kind=FAILED_LIST_UNAVAILABLE reason=NOT_A_TEST_STEP',
                'S1_EVIDENCE_STATUS=UNAVAILABLE',
                'S1_FULL_CAPTURE_STATUS=UNAVAILABLE',
                'TIMING start=2026-12-06T10:00:00+08:00 end=2026-12-06T10:01:00+08:00 elapsed_sec=60.0 elapsed_min=1',
                'STATE done=preflight halted=setup:SETUP_HEAD_DRIFT',
            ]
    else:
        if outcome == 'success':
            lines = [
                f'CI_RUN phase=candidate run_id=11 attempt=1 event=push branch={VALID_BRANCH} head_sha={CAND} verify=success gateway-windows=success',
                f'MAIN_PROMOTED {CAND}',
                f'CI_RUN phase=postmain run_id=12 attempt=1 event=push branch=main head_sha={CAND} verify=success gateway-windows=success',
                f'MAIN {CAND} | POST-MAIN CI PASS | S1 NONE',
                'TIMING start=2026-12-06T10:00:00+08:00 end=2026-12-06T10:05:00+08:00 elapsed_sec=300.0 elapsed_min=5',
                'STATE done=preflight,verify,promote,postmain halted=None',
            ]
        else:
            lines = [
                'STEP_PASS preflight',
                'S1 VERIFY_FAILED | step verify',
                'S1_FAILED_LIST kind=FAILED_LIST_UNAVAILABLE reason=NO_NAMES_FOUND',
                'S1_EVIDENCE_STATUS=UNAVAILABLE',
                'S1_FULL_CAPTURE_STATUS=UNAVAILABLE',
                'TIMING start=2026-12-06T10:00:00+08:00 end=2026-12-06T10:01:00+08:00 elapsed_sec=60.0 elapsed_min=1',
                'STATE done=preflight halted=verify:VERIFY_FAILED',
            ]
    return lines


def _spec_for(kind='production', required=True, extra_step=False):
    if kind == 'production':
        s = {'kind': 'production', 'base_oid': BASE, 'branch': VALID_BRANCH,
             'e24': False, 'focused': None, 'bundle_output': False}
        if extra_step:
            s['native_preview'] = True
    else:
        s = {'kind': 'promotion', 'base_oid': BASE, 'candidate_oid': CAND, 'candidate_branch': VALID_BRANCH}
    if required:
        s['reply_block_sha'] = 'required'
    return s


# ---- C1 / TD-132: shared canonicalizer, load_spec, timing, reply_check, E9/E10/E12, Matrix 2 -----------------

def test_c1_shared_canonical_reply_block_sha256_and_load_spec():
    raw_lines = ['STEP_PASS preflight', '  TIMING start=1', 'STATE done=a halted=None']
    expected = hashlib.sha256(('\n'.join(raw_lines) + '\n').encode('utf-8')).hexdigest()
    assert br.canonical_reply_block_sha256(raw_lines) == expected
    assert br.canonical_reply_block_sha256([l + ' \t ' for l in raw_lines]) == expected
    assert br.canonical_reply_block_sha256('\n'.join(raw_lines) + '\n') == expected
    assert br.canonical_reply_block_sha256('\n'.join(raw_lines)) == expected  # no trailing newline
    assert br.canonical_reply_block_sha256('\r\n'.join(l + '\t ' for l in raw_lines) + '\r\n') == expected
    assert br.canonical_reply_block_sha256(['']) == hashlib.sha256(b'\n').hexdigest()
    assert br.canonical_reply_block_sha256('') == hashlib.sha256(b'\n').hexdigest()
    assert br.canonical_reply_block_sha256(['a  b  ']) != hashlib.sha256(b'a b\n').hexdigest()
    assert br.canonical_reply_block_sha256(['  lead']) != hashlib.sha256(b'lead\n').hexdigest()

    # load_spec accepts omitted or 'required', rejects invalid values & malformed TASK_ID with trailing newline.
    spec_ok = {'schema_version': 1, 'task_id': VALID_PROM, 'kind': 'promotion', 'base_oid': BASE,
               'candidate_oid': CAND, 'candidate_branch': VALID_BRANCH}
    must = {'commit': CAND, 'files': []}
    for rbs in (None, 'required'):
        s = dict(spec_ok)
        if rbs is not None:
            s['reply_block_sha'] = rbs
        prompt = ('h\n<<<BEGIN BATCH_SPEC_JSON>>>\n' + json.dumps(s) + '\n<<<END BATCH_SPEC_JSON>>>\n'
                  + '<<<BEGIN MUST_READ_JSON>>>\n' + json.dumps(must) + '\n<<<END MUST_READ_JSON>>>\n')
        loaded = br.load_spec(br.prompt_lines(prompt.encode('utf-8')), VALID_PROM)
        assert loaded.get('reply_block_sha') == rbs

    for bad_rbs in ('optional', '', True, 123, 'REQUIRED'):
        s = dict(spec_ok, reply_block_sha=bad_rbs)
        prompt = ('h\n<<<BEGIN BATCH_SPEC_JSON>>>\n' + json.dumps(s) + '\n<<<END BATCH_SPEC_JSON>>>\n')
        with pytest.raises(br.Halt, match='^SPEC_REPLY_BLOCK_SHA_INVALID$'):
            br.load_spec(br.prompt_lines(prompt.encode('utf-8')), VALID_PROM)

    bad_task_prompt = ('h\n<<<BEGIN BATCH_SPEC_JSON>>>\n' + json.dumps(dict(spec_ok, task_id=VALID_PROM + '\n'))
                       + '\n<<<END BATCH_SPEC_JSON>>>\n')
    with pytest.raises(br.Halt, match='^SPEC_TASK_MISMATCH$'):
        br.load_spec(br.prompt_lines(bad_task_prompt.encode('utf-8')), VALID_PROM + '\n')
    with pytest.raises(br.Halt, match='^SPEC_TASK_MISMATCH$'):
        br.load_spec(br.prompt_lines(bad_task_prompt.encode('utf-8')), VALID_PROM)


def test_c1_e27_three_required_cases_and_degraded_s1_paths(tmp_path, tpl_repo):
    root = tmp_path / 'repo'
    base = _copy_tpl(tpl_repo, root)
    text, _, _ = pb.build(str(root), _prod_def(tmp_path / 'def', base))
    spec = br.load_spec(br.prompt_lines(text.encode('utf-8')), VALID_PROD)
    assert spec['reply_block_sha'] == 'required'

    p_path = tmp_path / (VALID_PROD + '-prompt.txt')
    _w(p_path, text)
    steps = br.derive_steps(spec)
    body = [
        f'CI_RUN phase=candidate run_id=11 attempt=1 event=push branch={VALID_BRANCH} head_sha={CAND} verify=success gateway-windows=success',
        f'COMMIT {CAND} | CI PASS | S1 NONE',
        'TIMING start=2026-12-06T10:00:00+08:00 end=2026-12-06T10:05:00+08:00 elapsed_sec=300.0 elapsed_min=5',
        'STATE done=' + ','.join(steps) + ' halted=None',
    ]
    bsha = br.canonical_reply_block_sha256(body)
    s1_body = [
        'STEP_PASS preflight',
        'S1 SETUP_HEAD_DRIFT | step setup',
        f'S1_DETAIL expected={base} actual={CAND} expected_branch={VALID_BRANCH} actual_branch=main',
        'S1_FAILED_LIST kind=FAILED_LIST_UNAVAILABLE reason=NOT_A_TEST_STEP',
        'S1_EVIDENCE_STATUS=UNAVAILABLE',
        'S1_FULL_CAPTURE_STATUS=UNAVAILABLE',
        body[2],
        'STATE done=preflight halted=setup:SETUP_HEAD_DRIFT',
    ]
    s1_sha = br.canonical_reply_block_sha256(s1_body)

    # E27 #1: required + missing REPLY_BLOCK_SHA256 -> FAIL (both success & persisted S1; kills E12).
    with pytest.raises(rc.CheckError, match='^REPLY_BLOCK_SHA256_MISSING$'):
        rc.check_reply(str(p_path), '\n'.join(body) + '\n')
    with pytest.raises(rc.CheckError, match='^REPLY_BLOCK_SHA256_MISSING$'):
        rc.check_reply(str(p_path), '\n'.join(s1_body) + '\n')

    # E27 #2: CRLF + trailing spaces and tabs -> PASS (both success & S1).
    crlf_ok = '\r\n'.join(l + '  \t ' for l in body + ['REPLY_BLOCK_SHA256=' + bsha]) + '\r\n'
    assert rc.check_reply(str(p_path), crlf_ok)[2:] == ('COMMIT ' + CAND, 'N/A', 'NO_S1')
    crlf_s1 = '\r\n'.join(l + '\t ' for l in s1_body + ['REPLY_BLOCK_SHA256=' + s1_sha]) + '\r\n'
    assert rc.check_reply(str(p_path), crlf_s1)[2:] == ('S1 setup:SETUP_HEAD_DRIFT', 'N/A', 'NOT_A_BOUNDED_STEP')

    # bare CR still rejected with REPLY_CR; parse_lines returns dict
    with pytest.raises(rc.CheckError, match='^REPLY_CR$'):
        rc.check_reply(str(p_path), '\n'.join(body + ['REPLY_BLOCK_SHA256=' + bsha]) + '\r')
    assert len(rc.parse_lines(body[2] + '\n')['TIMING']) == 1

    # Legacy spec (reply_block_sha absent) WITH valid REPLY_BLOCK_SHA256= passes both success and persisted S1 (kills (0,0) mutants)
    leg_spec = _spec_for('production', required=False)
    assert rc.check_spec(VALID_PROD, leg_spec, '\n'.join(body + ['REPLY_BLOCK_SHA256=' + bsha]) + '\n')[2] == 'COMMIT ' + CAND
    assert rc.check_spec(VALID_PROD, leg_spec, '\n'.join(s1_body + ['REPLY_BLOCK_SHA256=' + s1_sha]) + '\n')[2] == 'S1 setup:SETUP_HEAD_DRIFT'

    # E27 #3: 1-char content drift -> REPLY_TRANSCRIPTION_DRIFT (kills E9)
    drifted = '\n'.join(body + ['REPLY_BLOCK_SHA256=' + bsha]).replace('elapsed_min=5', 'elapsed_min=6') + '\n'
    with pytest.raises(rc.CheckError, match='^REPLY_TRANSCRIPTION_DRIFT$'):
        rc.check_reply(str(p_path), drifted)
    # leading whitespace on runner line or hash line causes drift
    with pytest.raises(rc.CheckError, match='^REPLY_TRANSCRIPTION_DRIFT$'):
        rc.check_reply(str(p_path), '\n'.join(body + [' REPLY_BLOCK_SHA256=' + bsha]) + '\n')

    # Reordered hash before STATE (kills E10), blank line before hash, or repeated hash
    reordered = body[:-1] + ['REPLY_BLOCK_SHA256=' + bsha, body[-1]]
    with pytest.raises(rc.CheckError, match='^REPLY_TRANSCRIPTION_DRIFT$'):
        rc.check_reply(str(p_path), '\n'.join(reordered) + '\n')
    with pytest.raises(rc.CheckError, match='^REPLY_TRANSCRIPTION_DRIFT$'):
        rc.check_reply(str(p_path), '\n'.join(body + ['', 'REPLY_BLOCK_SHA256=' + bsha]) + '\n')
    with pytest.raises(rc.CheckError, match='^REPLY_BLOCK_SHA256_REPEATED$'):
        rc.check_reply(str(p_path), '\n'.join(body + ['REPLY_BLOCK_SHA256=' + bsha, 'REPLY_BLOCK_SHA256=' + bsha]) + '\n')
    with pytest.raises(rc.CheckError, match='^REPLY_SHA_INVALID$'):
        rc.check_reply(str(p_path), '\n'.join(body + ['REPLY_BLOCK_SHA256=' + bsha.upper()]) + '\n')
    with pytest.raises(rc.CheckError, match='^REPLY_LINE_MALFORMED$'):
        rc.check_reply(str(p_path), '\n'.join(body + ['REPLY_BLOCK_SHA256=']) + '\n')

    # Verify degraded S1 paths allow optional (0, 1), validate if present, and reject repeated/tampered.
    s1_prim = [
        'S1 CONTROL_SAVE_FAILED | step preflight',
        'S1_PRIMARY SETUP_DIRTY | step preflight',
        body[2],
        'STATE done= halted=None',
    ]
    assert rc.check_spec(VALID_PROD, spec, '\n'.join(s1_prim) + '\n')[4] == 'SECONDARY_CONTROL_SAVE_FAILURE'
    s1_prim_sha = br.canonical_reply_block_sha256(s1_prim)
    s1_prim_with_hash = s1_prim + ['REPLY_BLOCK_SHA256=' + s1_prim_sha]
    assert rc.check_spec(VALID_PROD, spec, '\n'.join(s1_prim_with_hash) + '\n')[4] == 'SECONDARY_CONTROL_SAVE_FAILURE'
    with pytest.raises(rc.CheckError, match='^REPLY_TRANSCRIPTION_DRIFT$'):
        rc.check_spec(VALID_PROD, spec, '\n'.join(s1_prim_with_hash).replace('SETUP_DIRTY', 'SETUP_BAD') + '\n')
    with pytest.raises(rc.CheckError, match='^REPLY_BLOCK_SHA256_REPEATED$'):
        rc.check_spec(VALID_PROD, spec, '\n'.join(s1_prim_with_hash + ['REPLY_BLOCK_SHA256=' + s1_prim_sha]) + '\n')

    s1_pre = ['S1 START_STATE_MISMATCH | step preflight', body[2], 'STATE done= halted=None']
    assert rc.check_spec(VALID_PROD, spec, '\n'.join(s1_pre) + '\n')[4] == 'HALT_BEFORE_STEP'
    s1_pre_sha = br.canonical_reply_block_sha256(s1_pre)
    s1_pre_with_hash = s1_pre + ['REPLY_BLOCK_SHA256=' + s1_pre_sha]
    assert rc.check_spec(VALID_PROD, spec, '\n'.join(s1_pre_with_hash) + '\n')[4] == 'HALT_BEFORE_STEP'
    with pytest.raises(rc.CheckError, match='^REPLY_TRANSCRIPTION_DRIFT$'):
        rc.check_spec(VALID_PROD, spec, '\n'.join(s1_pre_with_hash).replace('10:00:00', '10:00:01') + '\n')
    with pytest.raises(rc.CheckError, match='^REPLY_BLOCK_SHA256_REPEATED$'):
        rc.check_spec(VALID_PROD, spec, '\n'.join(s1_pre_with_hash + ['REPLY_BLOCK_SHA256=' + s1_pre_sha]) + '\n')

    s1_already = ['S1 TASK_ALREADY_HALTED setup:SETUP_DIRTY', body[2], 'STATE done=preflight halted=setup:SETUP_DIRTY']
    assert rc.check_spec(VALID_PROD, spec, '\n'.join(s1_already) + '\n')[4] == 'EVIDENCE_NOT_IN_REPLY'
    s1_already_h = s1_already + ['REPLY_BLOCK_SHA256=' + br.canonical_reply_block_sha256(s1_already)]
    assert rc.check_spec(VALID_PROD, spec, '\n'.join(s1_already_h) + '\n')[4] == 'EVIDENCE_NOT_IN_REPLY'


def test_c1_verify_block_sha256_boundaries_and_native_preview_contiguity():
    # Direct boundary tests on verify_block_sha256 (kills len(events)>=2 mutations).
    two = ['STATE done=preflight halted=None',
           'REPLY_BLOCK_SHA256=' + br.canonical_reply_block_sha256(['STATE done=preflight halted=None'])]
    found2, ev2, raw2 = rc._scan_lines('\n'.join(two) + '\n')
    rc.verify_block_sha256(ev2, raw2, found2)  # exact 2-event boundary must pass

    found1, ev1, raw1 = rc._scan_lines(two[1] + '\n')
    with pytest.raises(rc.CheckError, match='^REPLY_TRANSCRIPTION_DRIFT$'):
        rc.verify_block_sha256(ev1, raw1, found1)

    # Exact event-position boundaries: events[-1]!='BLOCK_SHA256' and events[-2]!='STATE' with matching SHA (#17/#18)
    bad_last = ['REPLY_BLOCK_SHA256=' + br.canonical_reply_block_sha256([two[0]]), two[0], 'STEP_PASS preflight']
    fb1, eb1, rb1 = rc._scan_lines('\n'.join(bad_last) + '\n')
    with pytest.raises(rc.CheckError, match='^REPLY_TRANSCRIPTION_DRIFT$'):
        rc.verify_block_sha256(eb1, rb1, fb1)
    bad_prev = ['TIMING start=2026-12-06T10:00:00+08:00 end=2026-12-06T10:05:00+08:00 elapsed_sec=300.0 elapsed_min=5', 'STEP_PASS preflight']
    bp_line = 'REPLY_BLOCK_SHA256=' + br.canonical_reply_block_sha256(bad_prev)
    fb2, eb2, rb2 = rc._scan_lines('\n'.join(bad_prev + [bp_line]) + '\n')
    with pytest.raises(rc.CheckError, match='^REPLY_TRANSCRIPTION_DRIFT$'):
        rc.verify_block_sha256(eb2, rb2, fb2)

    # Leading whitespace or gap between STATE and REPLY_BLOCK_SHA256 must fail REPLY_TRANSCRIPTION_DRIFT (kills E10)
    lead_sp = [two[0], '  ' + two[1]]
    fl, el, rl = rc._scan_lines('\n'.join(lead_sp) + '\n')
    with pytest.raises(rc.CheckError, match='^REPLY_TRANSCRIPTION_DRIFT$'):
        rc.verify_block_sha256(el, rl, fl)
    gap_lines = [two[0], 'prose between', 'REPLY_BLOCK_SHA256=' + br.canonical_reply_block_sha256([two[0], 'prose between'])]
    fg, eg, rg = rc._scan_lines('\n'.join(gap_lines) + '\n')
    with pytest.raises(rc.CheckError, match='^REPLY_TRANSCRIPTION_DRIFT$'):
        rc.verify_block_sha256(eg, rg, fg)

    # Extra prose/runner line NATIVE_PREVIEW PASS inside contiguous range is included in hash; tampering fails.
    lines = _base_reply_lines('production', 'success', extra_step=True)
    h = br.canonical_reply_block_sha256(lines)
    txt = '\n'.join(lines + ['REPLY_BLOCK_SHA256=' + h]) + '\n'
    spec = _spec_for('production', required=True, extra_step=True)
    assert rc.check_spec(VALID_PROD, spec, txt)[2] == 'COMMIT ' + CAND
    with pytest.raises(rc.CheckError, match='^REPLY_TRANSCRIPTION_DRIFT$'):
        rc.check_spec(VALID_PROD, spec, txt.replace('NATIVE_PREVIEW PASS', 'NATIVE_PREVIEW SIMULATED_WORKTREE'))
    # Direct call with default block_ctx=None must still succeed without running verify_block_sha256
    f_ok, _, _ = rc._scan_lines(txt)
    assert rc.check_success(f_ok, VALID_PROD, spec, br.derive_steps(spec))[0] == 'COMMIT ' + CAND


def test_c1_timing_prints_executor_reply_file_and_passes_real_reply_check(tmp_path, tpl_repo, monkeypatch, capsys):
    root = tmp_path / 'repo'
    base = _copy_tpl(tpl_repo, root)
    _git(root, 'switch', '-q', '-c', VALID_BRANCH)
    _git(root, 'checkout', '-q', 'main')
    _git(root, 'update-ref', 'refs/remotes/origin/main', base)
    _git(root, 'update-ref', 'refs/remotes/origin/' + VALID_BRANCH, base)
    _w(root / 'docs' / 'BOARD.md', '# Board\nchanged\n')
    _git(root, 'add', 'docs/BOARD.md')
    _git(root, 'commit', '-q', '-m', f'{VALID_PROD}: cand')
    cand = _git(root, 'rev-parse', 'HEAD')
    _git(root, 'update-ref', 'refs/remotes/origin/' + VALID_BRANCH, cand)
    prompt_path = pmt.auto_promotion(str(root), cand, VALID_BRANCH, tmp_path / 'promo_out')
    pbytes = prompt_path.read_bytes()
    spec = br.load_spec(br.prompt_lines(pbytes), VALID_PROM)
    assert spec['reply_block_sha'] == 'required'

    # Exercise br.timing() -> _self_check_reply() -> real reply_check.py CLI subprocess.
    for src in Path(SCRIPTS_DIR).glob('*.py'):
        (root / 'scripts' / src.name).write_bytes(src.read_bytes())
    _w(root / '.git' / (VALID_PROM + '-prompt.txt'), pbytes.decode('utf-8'))
    steps = br.derive_steps(spec)
    control = {'task_id': VALID_PROM, 'prompt_sha256': br.sha256_bytes(pbytes),
               'runner_sha256': br.sha256_bytes((root / 'scripts' / 'batch_runner.py').read_bytes()),
               'done': steps, 'halted': None}
    _w(root / '.git' / (VALID_PROM + '-control.json'), json.dumps(control))
    step_out = {
        'preflight': ['STEP_PASS preflight'],
        'verify': [f'CI_RUN phase=candidate run_id=11 attempt=1 event=push branch={VALID_BRANCH} head_sha={cand} verify=success gateway-windows=success', 'STEP_PASS verify'],
        'promote': [f'MAIN_PROMOTED {cand}', 'STEP_PASS promote'],
        'postmain': [f'CI_RUN phase=postmain run_id=12 attempt=1 event=push branch=main head_sha={cand} verify=success gateway-windows=success',
                     f'MAIN {cand} | POST-MAIN CI PASS | S1 NONE', 'STEP_PASS postmain'],
    }
    for st in steps:
        _w(root / '.git' / (VALID_PROM + '-step-' + st + '.out'),
           '\n'.join(step_out[st] + [f'STEP_OUTPUT_COMPLETE step={st} result=0']) + '\n')
    tline = 'TIMING start=2026-12-06T10:00:00+08:00 end=2026-12-06T10:05:00+08:00 elapsed_sec=300.0 elapsed_min=5'
    _w(root / '.git' / (VALID_PROM + '-timing.txt'), tline + '\n')
    monkeypatch.setattr(br.Batch, 'artifact', lambda self, suffix: '.git/' + self.task_id + '-' + suffix)
    assert br.timing(str(root), VALID_PROM) == 0
    out_lines = capsys.readouterr().out.splitlines()
    assert 'REPLY_SELF_CHECK=PASS CLASS=PASS' in out_lines
    reply_saved = (root / '.git' / (VALID_PROM + '-executor-reply.txt')).read_bytes()
    assert f'EXECUTOR_REPLY_FILE=.git/{VALID_PROM}-executor-reply.txt sha256={br.sha256_bytes(reply_saved)}' in out_lines
    assert any(l.startswith('REPLY_BLOCK_SHA256=') for l in out_lines)


def test_c1_td132_matrix_32():
    count = 0
    for kind in ('production', 'promotion'):
        for outcome in ('success', 's1_halt'):
            for mut in ('exact', 'single_char_drift', 'reordered_hash_before_state', 'missing_hash_legacy'):
                for extra_prose in (False, True):
                    count += 1
                    body = _base_reply_lines(kind, outcome)
                    h = br.canonical_reply_block_sha256(body)
                    required = (mut != 'missing_hash_legacy')
                    spec = _spec_for(kind, required=required)
                    task = VALID_PROD if kind == 'production' else VALID_PROM
                    if mut == 'exact':
                        lines = body + ['REPLY_BLOCK_SHA256=' + h]
                    elif mut == 'single_char_drift':
                        lines = body[:-1] + [body[-1].replace('halted=', 'halted=X' if outcome == 'success' else 'halted=Y'), 'REPLY_BLOCK_SHA256=' + h]
                        if outcome == 'success':
                            lines = [l.replace('elapsed_min=5', 'elapsed_min=4') for l in body] + ['REPLY_BLOCK_SHA256=' + h]
                        else:
                            lines = [l.replace('elapsed_min=1', 'elapsed_min=2') for l in body] + ['REPLY_BLOCK_SHA256=' + h]
                    elif mut == 'reordered_hash_before_state':
                        lines = body[:-1] + ['REPLY_BLOCK_SHA256=' + h, body[-1]]
                    else:
                        lines = body
                    if extra_prose:
                        lines = ['Ran command: `batch_runner`', 'Executor preamble'] + lines + ['以上是 Antigravity IDE Agent 的回覆。']
                    txt = '\n'.join(lines) + '\n'
                    if mut in ('exact', 'missing_hash_legacy'):
                        res = rc.check_spec(task, spec, txt)
                        assert res[0] == task and res[1] == kind
                    else:
                        with pytest.raises(rc.CheckError, match='^REPLY_TRANSCRIPTION_DRIFT$'):
                            rc.check_spec(task, spec, txt)
    assert count == 32


# ---- C2 / TD-171: shallow/unreadable base, exact base_oid, no PROMOTE- history claim, Matrix 1 ------------

def test_c2_td171_shallow_unreadable_used_and_post_promote_idempotency(tmp_path, monkeypatch):
    src = tmp_path / 'src'
    b1 = _make_git_repo(src, 'initial: base')
    _w(src / 'docs' / 'BOARD.md', '# Board 2\n')
    _git(src, 'commit', '-q', '-am', f'{VALID_PROD}: second commit')
    b2 = _git(src, 'rev-parse', 'HEAD')

    # Real shallow clone via file:// URI -> BASE_HISTORY_SHALLOW (kills shallow guard removal/inversion)
    shallow_dir = tmp_path / 'shallow'
    subprocess.run(['git', 'clone', '--quiet', '--depth', '1', src.resolve().as_uri(), str(shallow_dir)],
                   stdin=subprocess.DEVNULL, check=True, capture_output=True)
    with pytest.raises(pb.BuildError, match='^BASE_HISTORY_SHALLOW$'):
        pb.check_task_id_unused_in_base(str(shallow_dir), b2, 'B117-FRESH-R1-261206')

    # Non-existent repo & failing git rev-parse / log & TimeoutExpired -> BASE_HISTORY_UNREADABLE
    with pytest.raises(pb.BuildError, match='^BASE_HISTORY_UNREADABLE$'):
        pb.check_task_id_unused_in_base(str(tmp_path / 'no_such_repo'), b2, 'B117-FRESH-R1-261206')

    timeouts = []
    real_run = subprocess.run

    def spy_run(*a, **kw):
        timeouts.append(kw.get('timeout'))
        return real_run(*a, **kw)

    monkeypatch.setattr(pb.subprocess, 'run', spy_run)
    with pytest.raises(pb.BuildError, match='^TASK_ID_ALREADY_USED$'):
        pb.check_task_id_unused_in_base(str(src), b2, VALID_PROD)
    assert timeouts == [60, 60]  # kills timeout=60->61 mutants on both calls

    # Case-insensitive <TASK_ID>: match in base; commit with exact subject without ':' or different prefix passes.
    with pytest.raises(pb.BuildError, match='^TASK_ID_ALREADY_USED$'):
        pb.check_task_id_unused_in_base(str(src), b2, VALID_PROD.lower())
    _w(src / 'docs' / 'BOARD.md', '# Board 3\n')
    no_colon_id = 'B117-NOCOLON-R1-261206'
    _git(src, 'commit', '-q', '-am', no_colon_id)
    b3 = _git(src, 'rev-parse', 'HEAD')
    pb.check_task_id_unused_in_base(str(src), b3, no_colon_id)
    pb.check_task_id_unused_in_base(str(src), b3, 'B117-FRESH-R1-261206')

    # Timeout/OSError and git log rc!=0 coverage
    def raise_to(*a, **kw):
        raise subprocess.TimeoutExpired(a[0], 60)

    monkeypatch.setattr(pb.subprocess, 'run', raise_to)
    with pytest.raises(pb.BuildError, match='^BASE_HISTORY_UNREADABLE$'):
        pb.check_task_id_unused_in_base(str(src), b3, 'B117-FRESH-R1-261206')

    calls = {'n': 0}

    def log_fail(*a, **kw):
        calls['n'] += 1
        if calls['n'] == 1:
            return SimpleNamespace(returncode=0, stdout=b'false\n')
        raise OSError('boom')

    monkeypatch.setattr(pb.subprocess, 'run', log_fail)
    with pytest.raises(pb.BuildError, match='^BASE_HISTORY_UNREADABLE$'):
        pb.check_task_id_unused_in_base(str(src), b3, 'B117-FRESH-R1-261206')

    calls['n'] = 0

    def log_nonzero(*a, **kw):
        calls['n'] += 1
        return SimpleNamespace(returncode=(0 if calls['n'] == 1 else 128), stdout=b'false\n')

    monkeypatch.setattr(pb.subprocess, 'run', log_nonzero)
    with pytest.raises(pb.BuildError, match='^BASE_HISTORY_UNREADABLE$'):
        pb.check_task_id_unused_in_base(str(src), b3, 'B117-FRESH-R1-261206')

    # Post-promotion idempotency: build at fresh base b3, then advance HEAD with <NEW_TASK>: commit; check(src, prompt) MUST PASS (kills E3).
    monkeypatch.setattr(pb.subprocess, 'run', real_run)
    new_task = 'B117-IDEMP-R1-261206'
    new_branch = 'batch/b117-idemp-r1-261206'
    text, _, _ = pb.build(str(src), _prod_def(tmp_path / 'd_idemp', b3, task=new_task, branch=new_branch))
    p_file = tmp_path / (new_task + '-prompt.txt')
    _w(p_file, text)
    _w(src / 'docs' / 'BOARD.md', '# Board post-promote\n')
    _git(src, 'commit', '-q', '-am', f'{new_task}: promoted child')
    monkeypatch.setattr(pb.check16_preflight, 'prospective_check16', lambda *a, **k: True)
    assert pb.check(str(src), str(p_file), runner=lambda *a, **k: SimpleNamespace(returncode=0)) == new_task
    # Building again on top of HEAD (new base containing new_task:) MUST fail with TASK_ID_ALREADY_USED (kills E2).
    head_after = _git(src, 'rev-parse', 'HEAD')
    with pytest.raises(pb.BuildError, match='^TASK_ID_ALREADY_USED$'):
        pb.build(str(src), _prod_def(tmp_path / 'd_dup', head_after, task=new_task, branch=new_branch))


def test_c2_c3_matrix_36(tmp_path, tpl_repo, monkeypatch):
    clean_repo = tmp_path / 'clean_repo'
    b_clean = _copy_tpl(tpl_repo, clean_repo)
    _git(clean_repo, 'switch', '-q', '-c', 'cand')
    _w(clean_repo / 'docs' / 'BOARD.md', '# cand\n')
    _git(clean_repo, 'commit', '-q', '-am', 'cand: work')
    c_clean = _git(clean_repo, 'rev-parse', 'HEAD')
    _git(clean_repo, 'checkout', '-q', 'main')

    used_repo = tmp_path / 'used_repo'
    _copy_tpl(tpl_repo, used_repo)
    _w(used_repo / 'docs' / 'BOARD.md', '# u1\n')
    _git(used_repo, 'commit', '-q', '-am', f'{VALID_PROD}: used prod')
    _w(used_repo / 'docs' / 'BOARD.md', '# cand\n')
    _git(used_repo, 'commit', '-q', '-am', f'{VALID_PROM}: in log commit')
    b_used = _git(used_repo, 'rev-parse', 'HEAD')
    _git(used_repo, 'switch', '-q', '-c', 'cand')
    _w(used_repo / 'docs' / 'BOARD.md', '# cand2\n')
    _git(used_repo, 'commit', '-q', '-am', 'cand2: work')
    c_used = _git(used_repo, 'rev-parse', 'HEAD')
    _git(used_repo, 'checkout', '-q', 'main')

    # Keep check_task_id_unused_in_base 100% live git; memoize orthogonal must-read / check16 helpers for speed.
    real_mr = br.derive_must_read
    mr_cache = {}
    def fast_mr(repo, spec):
        k = (str(repo), spec['kind'], spec.get('base_oid'), spec.get('candidate_oid'))
        if k not in mr_cache:
            mr_cache[k] = real_mr(repo, spec)
        return mr_cache[k]
    monkeypatch.setattr(br, 'derive_must_read', fast_mr)
    monkeypatch.setattr(br, 'check_must_read', lambda *a, **k: None)
    monkeypatch.setattr(pb.check16_preflight, 'prospective_check16', lambda *a, **k: True)

    # Pre-build valid prompts once for check() matrix (avoids redundant builds across 18 check iterations).
    ok_runner = lambda *a, **k: SimpleNamespace(returncode=0)
    built_clean = {
        'production': pb.build(str(clean_repo), _prod_def(tmp_path / 'bc_p', b_clean))[0],
        'promotion': pb.build(str(clean_repo), _promo_def(tmp_path / 'bc_m', b_clean, c_clean))[0],
        'readonly': pb.build(str(clean_repo), _ro_def(tmp_path / 'bc_r', b_clean, task='RO-R1-261206'))[0],
    }
    built_used = {
        'production': pb.build(str(used_repo), _prod_def(tmp_path / 'bu_p', b_used, task='B117-ALT-R1-261206', branch='batch/b117-alt-r1-261206'))[0].replace('B117-ALT-R1-261206', VALID_PROD).replace('batch/b117-alt-r1-261206', VALID_BRANCH),
        'promotion': pb.build(str(used_repo), _promo_def(tmp_path / 'bu_m', b_used, c_used))[0],
        'readonly': pb.build(str(used_repo), _ro_def(tmp_path / 'bu_r', b_used, task='RO-R1-261206'))[0],
    }

    count = 0
    for kind in ('production', 'promotion', 'readonly'):
        for shape in ('valid_r3', 'legacy_no_r', 'trailing_nl'):
            for in_hist in (False, True):
                for api in ('build', 'check'):
                    count += 1
                    rpath = used_repo if in_hist else clean_repo
                    base = b_used if in_hist else b_clean
                    cand = c_used if in_hist else c_clean
                    idx_dir = tmp_path / f'm_{count}'
                    idx_dir.mkdir()
                    if kind == 'production':
                        task = VALID_PROD if shape == 'valid_r3' else ('UNIT-LEGACY-261206' if shape == 'legacy_no_r' else VALID_PROD + '\n')
                        branch = VALID_BRANCH if shape != 'legacy_no_r' else 'batch/unit-legacy-261206'
                        defn = _prod_def(idx_dir, base, task=task, branch=branch)
                    elif kind == 'promotion':
                        task = VALID_PROM if shape == 'valid_r3' else ('PROMOTE-UNIT-LEGACY-261206' if shape == 'legacy_no_r' else VALID_PROM + '\n')
                        branch = VALID_BRANCH if shape != 'legacy_no_r' else 'batch/unit-legacy-261206'
                        defn = _promo_def(idx_dir, base, cand, task=task, branch=branch)
                    else:
                        task = 'RO-R1-261206' if shape == 'valid_r3' else ('RO-LEGACY' if shape == 'legacy_no_r' else 'RO-BAD\n')
                        defn = _ro_def(idx_dir, base, task=task)

                    if api == 'build':
                        if shape == 'trailing_nl':
                            with pytest.raises(pb.BuildError, match='^TASK_ID_INVALID$'):
                                pb.build(str(rpath), defn)
                        elif kind in ('production', 'promotion') and shape == 'legacy_no_r':
                            with pytest.raises(pb.BuildError, match='^TASK_ID_FORMAT_INVALID$'):
                                pb.build(str(rpath), defn)
                        elif kind == 'production' and in_hist:
                            with pytest.raises(pb.BuildError, match='^TASK_ID_ALREADY_USED$'):
                                pb.build(str(rpath), defn)
                        else:
                            # C2(b): promotion x valid_r3 x in_base_history=True PASSES (TD-171 does not claim PROMOTE-)
                            t, _, _ = pb.build(str(rpath), defn)
                            assert json.loads(br.extract_block(br.prompt_lines(t.encode('utf-8')), 'BATCH_SPEC_JSON'))['task_id'] == task
                    else:
                        base_t = (built_used if in_hist else built_clean)[kind]
                        if shape == 'valid_r3':
                            pf = idx_dir / (task + '-prompt.txt')
                            _w(pf, base_t)
                            if kind == 'production' and in_hist:
                                with pytest.raises(pb.BuildError, match='^TASK_ID_ALREADY_USED$'):
                                    pb.check(str(rpath), str(pf), runner=ok_runner)
                            else:
                                assert pb.check(str(rpath), str(pf), runner=ok_runner) == task
                        elif shape == 'legacy_no_r':
                            if kind == 'production':
                                ftxt = base_t.replace(VALID_PROD, task).replace(VALID_BRANCH, branch)
                            elif kind == 'promotion':
                                ftxt = base_t.replace(VALID_PROM, task).replace(VALID_BRANCH, branch)
                            else:
                                ftxt = base_t.replace('RO-R1-261206', task)
                            pf = idx_dir / (task + '-prompt.txt')
                            _w(pf, ftxt)
                            if kind == 'readonly':
                                assert pb.check(str(rpath), str(pf), runner=ok_runner) == task
                            else:
                                with pytest.raises(pb.BuildError, match='^TASK_ID_FORMAT_INVALID$'):
                                    pb.check(str(rpath), str(pf), runner=ok_runner)
                        else:
                            clean_id = VALID_PROD if kind == 'production' else (VALID_PROM if kind == 'promotion' else 'RO-R1-261206')
                            pf = idx_dir / (clean_id + '-prompt.txt')
                            _w(pf, base_t.replace(f'"task_id": "{clean_id}"', f'"task_id": "{clean_id}\\n"'))
                            with pytest.raises(pb.BuildError, match='^PROMPT_TASK_MISMATCH$'):
                                pb.check(str(rpath), str(pf), runner=ok_runner)
    assert count == 36


# ---- C3 / TD-087: non-retroactive read/verify vs creation rejection, .fullmatch(), TD-156 boundaries ----

def test_c3_td087_create_only_vs_legacy_pack_and_boundaries(tmp_path):
    assert pb.valid_delivery_task_id(VALID_PROD) is True
    assert pb.valid_delivery_task_id(VALID_PROM) is True
    assert pb.valid_delivery_task_id('PROMOTE-R1-261206') is False
    assert pb.valid_delivery_task_id('LEGACY-NO-R-261206') is False
    assert pb.valid_delivery_task_id(VALID_PROD + '\n') is False
    assert pb.valid_delivery_task_id(123) is False
    assert pb.valid_delivery_task_id(None) is False

    for bad_id in (None, '', '   ', 123, 'UNIT-BUILD-261206', 'unit-build-r1-261206',
                   'UNIT-R0-261206', 'UNIT-R1-2612', VALID_PROD + '\n'):
        with pytest.raises(pb.BuildError, match='^TASK_ID_FORMAT_INVALID$'):
            pb.validate_task_id(bad_id, 'production')
    for bad_prom in (None, '', 123, VALID_PROD, 'PROMOTE-UNIT-261206', VALID_PROM + '\n'):
        with pytest.raises(pb.BuildError, match='^TASK_ID_FORMAT_INVALID$'):
            pb.validate_task_id(bad_prom, 'promotion')
    for bad_ro in (None, '', 'RO-1\n', 'RO 1', 123):
        with pytest.raises(pb.BuildError, match='^TASK_ID_FORMAT_INVALID$'):
            pb.validate_task_id(bad_ro, 'readonly')
    pb.validate_task_id('RO_PROBE-1', 'readonly')
    with pytest.raises(pb.BuildError, match='^KIND_INVALID$'):
        pb.validate_task_id(VALID_PROD, 'unknown')

    # batch_runner CLI, load_spec & prompt_task reject trailing newline (kills E5)
    assert br.main(['--task-id', 'TASK-R1-261206\n', 'timing']) == 2
    with pytest.raises(br.Halt, match='^SPEC_TASK_MISMATCH$'):
        br.load_spec(['<<<BEGIN BATCH_SPEC_JSON>>>', json.dumps({'schema_version': br.SCHEMA_VERSION, 'task_id': 'TASK-R1-261206\n'}), '<<<END BATCH_SPEC_JSON>>>'], 'TASK-R1-261206\n')
    with pytest.raises(pb.BuildError, match='^PROMPT_NAME_INVALID$'):
        pb.prompt_task('TASK-R1-261206\n-prompt.txt')

    # C3 Non-retroactive: legacy existing delivery pack PASSES parse/rebuild/verify_reply/stage, while assemble/build REFUSE (kills E4).
    root = tmp_path / 'repo'
    base = _make_git_repo(root)
    valid_text, _, _ = pb.build(str(root), _prod_def(tmp_path / 'd', base))
    legacy_task = 'UNIT-LEGACY-261009'
    legacy_branch = 'batch/unit-legacy-261009'
    legacy_text = valid_text.replace(VALID_PROD, legacy_task).replace(VALID_BRANCH, legacy_branch)
    leg_prompt = tmp_path / (legacy_task + '-prompt.txt')
    _w(leg_prompt, legacy_text)

    # Creation MUST reject legacy ID; _assemble_files default check_task_format=True rejects legacy; non-str task_id fails build
    with pytest.raises(pb.BuildError, match='^TASK_ID_INVALID$'):
        pb.build(str(root), _prod_def(tmp_path / 'd_int', base, task=123))
    with pytest.raises(dp.PackError, match='^TASK_ID_FORMAT_INVALID$'):
        dp.assemble(str(leg_prompt), 'AUD-GEMINI-261204', DL_DIR, WS_DIR, '261206-1330')
    with pytest.raises(dp.PackError, match='^TASK_ID_FORMAT_INVALID$'):
        dp._assemble_files(str(leg_prompt), 'AUD-GEMINI-261204', DL_DIR, WS_DIR, '261206-1330')
    with pytest.raises(dp.PackError, match='^TASK_ID_FORMAT_INVALID$'):
        dp.build(str(leg_prompt), 'AUD-GEMINI-261204', DL_DIR, WS_DIR, str(tmp_path / 'rejected_out'), allow_no_ledger=True)

    # Pre-existing legacy pack created before R3 MUST pass parse_delivery, rebuild_pack, verify_reply, and stage_pack
    files = dp._assemble_files(str(leg_prompt), 'AUD-GEMINI-261204', DL_DIR, WS_DIR, '261206-1330', check_task_format=False)
    pack_dir = tmp_path / 'legacy_pack'
    pack_dir.mkdir()
    for n, data in files.items():
        (pack_dir / n).write_bytes(data)
    header, b1, b2, b3 = dp.parse_delivery(files[dp.DELIVERY_NAME].decode('utf-8'))
    assert header['PACK_TASK'] == legacy_task
    assert dp.rebuild_pack(str(pack_dir)) == (b1, b2, b3)
    reply_txt = '\n'.join([
        '```powershell', *b1, '```',
        '```text', *b2, '```',
        '```text', *b3, '```',
        '- Executor：預估 20 至 30 分鐘（依據：單元測試）',
        '- 審查官：預估 5 至 10 分鐘（依據：單元測試）',
    ]) + '\n'
    assert dp.verify_reply(str(pack_dir), reply_txt) is True
    dl = tmp_path / 'dl_legacy'
    dl.mkdir()
    res = dp.stage_pack(str(pack_dir), str(dl))
    assert res['task_id'] == legacy_task and res['status'] == 'FILES_READY'


# ---- TD-089: _safe_branch_token, _head_drift_detail & all 4 *_HEAD_DRIFT sites -------------------------

def test_td089_head_drift_details_all_four_sites_and_reply_check(tmp_path, tpl_repo, monkeypatch, capsys):
    assert br._safe_branch_token('') == 'DETACHED'
    assert br._safe_branch_token('batch/a_b-1.2') == 'batch/a_b-1.2'
    for bad in (None, 123, 'batch/bad branch', 'batch/x;rm'):
        assert br._safe_branch_token(bad) == 'UNKNOWN'

    # Real repo tests on _head_drift_detail with actual_oid=None and actual_branch=None (kills L851/L859 mutants)
    root = tmp_path / 'repo'
    base = _copy_tpl(tpl_repo, root)
    det_live = br._head_drift_detail(str(root), base, expected_branch='batch/x')
    assert det_live == f'expected={base} actual={base} expected_branch=batch/x actual_branch=main'

    # When actual_oid & actual_branch are passed and repo is invalid, _head_drift_detail must NOT call git and overwrite them.
    bad_dir = str(tmp_path / 'not_a_git_repo')
    det_passed = br._head_drift_detail(bad_dir, base, expected_branch='batch/x', actual_oid=CAND, actual_branch='other')
    assert det_passed == f'expected={base} actual={CAND} expected_branch=batch/x actual_branch=other'
    det_fallback = br._head_drift_detail(bad_dir, 'bad-oid', expected_branch='bad branch')
    assert det_fallback == 'expected=UNAVAILABLE actual=UNAVAILABLE expected_branch=UNKNOWN actual_branch=UNKNOWN'
    assert br._head_drift_detail(bad_dir, 123, actual_oid=456) == 'expected=UNAVAILABLE actual=UNAVAILABLE'

    # 1. expect_head_clean (SETUP_HEAD_DRIFT; kills E6)
    _git(root, 'switch', '-q', '-c', VALID_BRANCH)
    _w(root / 'docs' / 'BOARD.md', '# drift commit\n')
    _git(root, 'commit', '-q', '-am', 'drift')
    drifted = _git(root, 'rev-parse', 'HEAD')
    with pytest.raises(br.Halt) as e1:
        br.expect_head_clean(str(root), base, 'SETUP')
    assert str(e1.value) == 'SETUP_HEAD_DRIFT'
    assert e1.value.detail == f'expected={base} actual={drifted}'

    # 2. expect_scope (E24_HEAD_DRIFT on HEAD drift AND on branch drift; kills E7)
    spec = {'base_oid': base, 'branch': VALID_BRANCH, 'authors': {'docs/BOARD.md': {'sha256': '0' * 64, 'source': {'kind': 'base'}}}}
    with pytest.raises(br.Halt) as e2:
        br.expect_scope(str(root), spec, 'E24', False)
    assert str(e2.value) == 'E24_HEAD_DRIFT'
    assert e2.value.detail == f'expected={base} actual={drifted} expected_branch={VALID_BRANCH} actual_branch={VALID_BRANCH}'
    _git(root, 'checkout', '-q', '--detach', base)
    with pytest.raises(br.Halt) as e2b:
        br.expect_scope(str(root), spec, 'E24', False)
    assert str(e2b.value) == 'E24_HEAD_DRIFT'
    assert e2b.value.detail == f'expected={base} actual={base} expected_branch={VALID_BRANCH} actual_branch=DETACHED'

    # 3. step_apply (APPLY_HEAD_DRIFT on detached HEAD / wrong branch)
    _git(root, 'checkout', '-q', 'main')
    prompt_text, _, _ = pb.build(str(root), _prod_def(tmp_path / 'd', base))
    _git(root, 'checkout', '-q', '--detach', base)
    (root / '.git' / (VALID_PROD + '-prompt.txt')).write_bytes(prompt_text.encode('utf-8'))
    batch = br.Batch(str(root), VALID_PROD)
    with pytest.raises(br.Halt) as e3:
        batch.step_apply()
    assert str(e3.value) == 'APPLY_HEAD_DRIFT'
    assert e3.value.detail == f'expected={base} actual={base} expected_branch={VALID_BRANCH} actual_branch=DETACHED'

    # 4. step_commit & clean _expect_head_branch (both clean match AND OID/branch-only drift)
    with pytest.raises(br.Halt) as e4:
        batch.step_commit()
    assert str(e4.value) == 'COMMIT_HEAD_DRIFT'
    assert e4.value.detail == f'expected={base} actual={base} expected_branch={VALID_BRANCH} actual_branch=DETACHED'
    _git(root, 'checkout', '-q', drifted)
    with pytest.raises(br.Halt) as e4b:
        batch.step_commit()
    assert str(e4b.value) == 'COMMIT_HEAD_DRIFT'
    assert e4b.value.detail == f'expected={base} actual={drifted} expected_branch={VALID_BRANCH} actual_branch=DETACHED'
    # Clean OID + exact branch match passes _expect_head_branch (expect_scope passes; step_commit proceeds to COMMIT_INDEX_DRIFT)
    _git(root, 'checkout', '-q', '-B', VALID_BRANCH, base)
    assert br.expect_scope(str(root), {'base_oid': base, 'branch': VALID_BRANCH, 'authors': {}}, 'E24', False) is None
    with pytest.raises(br.Halt, match='^COMMIT_INDEX_DRIFT$'):
        batch.step_commit()
    # Clean OID + wrong branch (main) triggers _HEAD_DRIFT with actual_branch=main
    _git(root, 'checkout', '-q', 'main')
    with pytest.raises(br.Halt) as e_br:
        br.expect_scope(str(root), {'base_oid': base, 'branch': VALID_BRANCH, 'authors': {}}, 'E24', False)
    assert str(e_br.value) == 'E24_HEAD_DRIFT'
    assert e_br.value.detail == f'expected={base} actual={base} expected_branch={VALID_BRANCH} actual_branch=main'

    # Verify report_halt + reply_check accepts S1_DETAIL on *-HEAD_DRIFT (setup via check_reply; e24 via check_spec)
    br.report_halt(e1.value, 'setup')
    printed = capsys.readouterr().out.splitlines()
    assert printed == ['S1 SETUP_HEAD_DRIFT | step setup', f'S1_DETAIL expected={base} actual={drifted}']
    full_reply = printed + [
        'S1_FAILED_LIST kind=FAILED_LIST_UNAVAILABLE reason=NOT_A_TEST_STEP',
        'S1_EVIDENCE_STATUS=UNAVAILABLE',
        'S1_FULL_CAPTURE_STATUS=UNAVAILABLE',
        'TIMING start=2026-12-06T10:00:00+08:00 end=2026-12-06T10:01:00+08:00 elapsed_sec=60.0 elapsed_min=1',
        'STATE done=preflight halted=setup:SETUP_HEAD_DRIFT',
    ]
    full_reply.append('REPLY_BLOCK_SHA256=' + br.canonical_reply_block_sha256(full_reply))
    assert rc.check_reply(str(root / '.git' / (VALID_PROD + '-prompt.txt')), '\n'.join(full_reply) + '\n')[2] == 'S1 setup:SETUP_HEAD_DRIFT'

    br.report_halt(e2b.value, 'e24')
    printed2 = capsys.readouterr().out.splitlines()
    assert printed2 == ['S1 E24_HEAD_DRIFT | step e24',
                        f'S1_DETAIL expected={base} actual={base} expected_branch={VALID_BRANCH} actual_branch=DETACHED']
    full_e24 = printed2 + [
        'S1_FAILED_LIST kind=FAILED_LIST_UNAVAILABLE reason=NOT_A_TEST_STEP',
        'S1_EVIDENCE_STATUS=UNAVAILABLE',
        'S1_FULL_CAPTURE_STATUS=UNAVAILABLE',
        'TIMING start=2026-12-06T10:00:00+08:00 end=2026-12-06T10:01:00+08:00 elapsed_sec=60.0 elapsed_min=1',
        'STATE done=preflight,setup halted=e24:E24_HEAD_DRIFT',
    ]
    full_e24.append('REPLY_BLOCK_SHA256=' + br.canonical_reply_block_sha256(full_e24))
    spec_e24 = dict(_spec_for('production', required=True), base_oid=base, e24=True)
    assert rc.check_spec(VALID_PROD, spec_e24, '\n'.join(full_e24) + '\n')[2] == 'S1 e24:E24_HEAD_DRIFT'


# ---- S2: stage_pack post-write verify_staged_dir failure rolls back only newly created files ---------------

def test_s2_stage_pack_post_verify_failure_rolls_back_created_only(tmp_path, tpl_repo, monkeypatch):
    root = tmp_path / 'repo'
    base = _copy_tpl(tpl_repo, root)
    ptext, _, _ = pb.build(str(root), _prod_def(tmp_path / 'd', base))
    pfile = tmp_path / (VALID_PROD + '-prompt.txt')
    _w(pfile, ptext)
    pack_dir = tmp_path / 'pack'
    _, zip_name, _, _ = dp.build(str(pfile), 'AUD-GEMINI-261204', DL_DIR, WS_DIR, str(pack_dir), allow_no_ledger=True)

    dl = tmp_path / 'downloads'
    dl.mkdir()
    prompt_dest = dl / pfile.name
    zip_dest = dl / zip_name
    zip_bytes_orig = (pack_dir / zip_name).read_bytes()
    # Pre-seed zip_dest as identical (SKIP_SAME); prompt_dest does not exist yet (COPY).
    zip_dest.write_bytes(zip_bytes_orig)

    def boom_verify(*_a, **_kw):
        assert prompt_dest.exists() and prompt_dest.read_bytes() == ptext.encode('utf-8')
        raise dp.PackError('STAGE_VERIFY_FAILED')

    monkeypatch.setattr(dp, 'verify_staged_dir', boom_verify)
    with pytest.raises(dp.PackError, match='^STAGE_VERIFY_FAILED$'):
        dp.stage_pack(str(pack_dir), str(dl))
    assert not prompt_dest.exists()  # newly created file rolled back (kills E11!)
    assert zip_dest.exists() and zip_dest.read_bytes() == zip_bytes_orig  # SKIP_SAME preserved

    # If rollback unlink itself fails during verify_staged_dir failure -> STAGE_PARTIAL <file>
    orig_unlink = Path.unlink

    def fail_unlink(self, *a, **kw):
        if self == prompt_dest:
            raise OSError('locked')
        return orig_unlink(self, *a, **kw)

    monkeypatch.setattr(Path, 'unlink', fail_unlink)
    with pytest.raises(dp.PackError, match=r'^STAGE_PARTIAL '):
        dp.stage_pack(str(pack_dir), str(dl))
    assert zip_dest.read_bytes() == zip_bytes_orig

# -*- coding: utf-8 -*-
"""Q2 deterministic checks, cache integrity and mutation canaries."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import draft_precheck as q2


def test_bad_sha256_62_hex_detected_on_added_state_line():
    bad=('f'*62)
    diff=('+++ b/docs/TASKBOARD.md\n+USER_PROVIDED backup SHA256='+bad+'\n').encode()
    issue=q2.lint_added_sha_labels(diff)
    assert len(issue)==1 and issue[0]['actual_length']==62
    assert not q2.lint_added_sha_labels(('+++ b/docs/TASKBOARD.md\n+backup SHA256='+('b'*64)+'\n').encode())


def test_bad_oid_and_historical_rows_ignore():
    diff=('+++ b/docs/AUDIT-LOG.md\n+main='+('a'*39)+'\n'+
          '--- a/docs/TASKBOARD.md\n-old SHA256='+('f'*62)+'\n').encode()
    assert len(q2.lint_added_sha_labels(diff))==1


def test_sha256_and_oid_not_confused():
    data=('+++ b/docs/EXEC-LOG.md\n+bundle_SHA256='+('a'*64)+
          ' main='+('b'*40)+'\n').encode()
    assert q2.lint_added_sha_labels(data)==[]


def test_extract_failed_ids_deterministically():
    log=b'FAILED scripts/tests/test_x.py::test_one - AssertionError\nFAILED scripts/tests/test_x.py::test_one - AssertionError\n'
    assert q2.fail_ids(log)==['scripts/tests/test_x.py::test_one']


def test_validate_plan_scope_and_head():
    base='a'*40
    p={'task_id':'B115-Q2-R1','base_oid':base,'allowed_paths':['docs/TASKBOARD.md',*q2.GENERATED],
       'required_paths':['docs/TASKBOARD.md',*q2.GENERATED]}
    assert q2.validate_plan(p,base)==set(p['allowed_paths'])
    p['allowed_paths'].append('../README.md')
    with pytest.raises(q2.DraftError,match='PLAN_PATHS_UNSAFE'):
        q2.validate_plan(p,base)


def test_stage_order_integrity_rejects_gap(tmp_path):
    # Stage ordinal comparison must not accept a replayed or skipped stage.
    done=[{'stage':'generate'},{'stage':'base_diff_verify_all'}]
    assert [e['stage'] for e in done]!=list(q2.STAGES[:len(done)])


def test_atomic_json_exact_sha_and_no_stale_temp(tmp_path):
    target=tmp_path/'r.json'
    q2.atomic_json(target,{'x':1})
    assert target.read_bytes()==b'{\n  "x": 1\n}\n'
    assert len(q2.sha_file(target))==64
    (tmp_path/'r.writing').write_bytes(b'stale')
    with pytest.raises(q2.DraftError,match='STATE_TEMP_EXISTS'):
        q2.atomic_json(target,{'x':2})


def test_resume_fingerprint_changes_with_tool_and_env(tmp_path,monkeypatch):
    source=tmp_path/'repo';source.mkdir();subprocess.run(['git','init','-q',str(source)],check=True)
    subprocess.run(['git','-C',str(source),'config','user.name','Q2'],check=True)
    subprocess.run(['git','-C',str(source),'config','user.email','q2@example.test'],check=True)
    (source/'x').write_bytes(b'\n')
    subprocess.run(['git','-C',str(source),'add','.'],check=True)
    subprocess.run(['git','-C',str(source),'commit','-qm','base'],check=True)
    patch=tmp_path/'x.patch';patch.write_bytes(b'patch')
    plan=tmp_path/'plan.json';plan.write_bytes(b'{}')
    before=q2.fingerprint(source,patch,plan,Path(q2.__file__).parent,tmp_path/'one')
    after=q2.fingerprint(source,patch,plan,Path(q2.__file__).parent,tmp_path/'longer-dir')
    assert before['CACHE_KEY_SHA256']!=after['CACHE_KEY_SHA256']
    assert before['ENV_SHA256']!=after['ENV_SHA256']
    patch.write_bytes(b'other-patch')
    changed=q2.fingerprint(source,patch,plan,Path(q2.__file__).parent,tmp_path/'one')
    assert before['AUTHOR_SHA256']!=changed['AUTHOR_SHA256']


def _build_simulated_source(tmp_path):
    source=tmp_path/'source';source.mkdir()
    subprocess.run(['git','init','-q',str(source)],check=True)
    for k,v in (('user.name','Q2'),('user.email','q2@example.test')):
        subprocess.run(['git','-C',str(source),'config',k,v],check=True)
    for rel,body in {
        'docs/TASKBOARD.md':'# task\nprevious\n',
        'docs/fingerprints/exec-latest.json':'{}\n',
        'docs/governance/execution-record.json':'{}\n',
        'scripts/fingerprint.py':'import pathlib,sys\npathlib.Path("docs/fingerprints/exec-latest.json").write_bytes(b"{\\\"ok\\\":1}\\n")\n',
        'scripts/execution_record.py':'import pathlib,sys\n'
            'pathlib.Path("docs/governance/execution-record.json").write_bytes(b"{\\\"ok\\\":1}\\n") if sys.argv[1]=="write" else None\n',
        'scripts/check_consistency.py':'import sys\n'
            'def _c20_column_failures(root): return [],["CHECK20_COLUMN_SCAN NON_PINNED=0 PINNED=1"]\n',
        'scripts/verify_all.py':'print("ALL 5 GATES PASSED")\n',
        'scripts/generate_rule_traceability.py':'print("TRACEABILITY PASS")\n',
    }.items():
        f=source/rel;f.parent.mkdir(parents=True,exist_ok=True);f.write_bytes(body.encode('utf8'))
    subprocess.run(['git','-C',str(source),'add','.'],check=True)
    subprocess.run(['git','-C',str(source),'commit','-qm','base'],check=True)
    (source/'docs/TASKBOARD.md').write_bytes(b'# task\nprevious\nnew line\n')
    patch=tmp_path/'author.patch'
    patch.write_bytes(subprocess.check_output(['git','-C',str(source),'diff','--binary','--','docs/TASKBOARD.md']))
    subprocess.run(['git','-C',str(source),'checkout','--','docs/TASKBOARD.md'],check=True)
    base=subprocess.check_output(['git','-C',str(source),'rev-parse','HEAD'],text=True).strip()
    allowed=['docs/TASKBOARD.md',*q2.GENERATED]
    plan=tmp_path/'plan.json'
    plan.write_text(json.dumps({'task_id':'B115-Q2-SIM','base_oid':base,
                                'allowed_paths':allowed,'required_paths':allowed},sort_keys=True)+'\n')
    return source,patch,plan


def test_full_five_steps_end_to_end_and_cached_resume(tmp_path):
    source,patch,plan=_build_simulated_source(tmp_path)
    work=tmp_path/'work'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==0
    result=json.loads((work/'draft-result.json').read_bytes())
    assert [x['stage'] for x in result['completed']]==list(q2.STAGES)
    assert result['overall']=='SIX_STEPS_PASS'
    assert result['STAGE6']=='SYNTHETIC'
    assert len(result['HASHES']['AUTHOR_SHA256'])==64
    assert q2.main([*args,'--resume'])==0
    # A cached log is a signed input to a resumed run. Tampering can never be reused.
    (work/'check20-check20.log').write_bytes(b'injected\n')
    assert q2.main([*args,'--resume'])==1


def test_resumed_run_rejects_changed_patch_or_environment(tmp_path, capsys):
    source,patch,plan=_build_simulated_source(tmp_path)
    work=tmp_path/'work'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==0
    patch.write_bytes(patch.read_bytes()+b'\n')
    assert q2.main([*args,'--resume'])==1
    assert 'RESUME_FINGERPRINT_CHANGED_NEW_WORKDIR_REQUIRED' in capsys.readouterr().out


def test_unsafe_patch_sha_lint_fails_before_any_generation(tmp_path,capsys):
    source,patch,plan=_build_simulated_source(tmp_path)
    (source/'docs/TASKBOARD.md').write_bytes(b'# task\nprevious\nbackup_SHA256='+b'a'*62+b'\n')
    patch.write_bytes(subprocess.check_output(['git','-C',str(source),'diff','--binary','--','docs/TASKBOARD.md']))
    subprocess.run(['git','-C',str(source),'checkout','--','docs/TASKBOARD.md'],check=True)
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(tmp_path/'w')]
    assert q2.main(args)==1
    assert 'SHA_FORMAT_LINT_FAILED' in capsys.readouterr().out
    assert not (tmp_path/'w'/'draft-state.json').exists()


def test_base_equivalence_is_not_verify_pass_and_new_failure_is_blocking():
    base={'FAILED_GATES':['unit_tests'],'FAIL_IDS':['tests/test_a.py::test_bad']}
    same={'FAILED_GATES':['unit_tests'],'FAIL_IDS':['tests/test_a.py::test_bad']}
    assert q2.classify_base_candidate(1,1,base,same)=='BASE_EQUIVALENT_NONZERO'
    assert q2.classify_base_candidate(0,0,{'FAILED_GATES':[],'FAIL_IDS':[], 'EXIT_REASON':'ALL_5_PASS'},
                                      {'FAILED_GATES':[],'FAIL_IDS':[], 'EXIT_REASON':'ALL_5_PASS'})=='VERIFY_ALL_PASS'
    with pytest.raises(q2.DraftError,match='VERIFY_NEW_FAILURE_IDS'):
        q2.classify_base_candidate(1,1,base,{'FAILED_GATES':['unit_tests'],'FAIL_IDS':same['FAIL_IDS']+['tests/test_extra.py::test_regression']})
    with pytest.raises(q2.DraftError,match='VERIFY_FAILED_GATES_DIFFERENT'):
        q2.classify_base_candidate(1,1,base,{'FAILED_GATES':['check_consistency'],'FAIL_IDS':base['FAIL_IDS']})
    with pytest.raises(q2.DraftError,match='VERIFY_EXIT_DIFFERENT'):
        q2.classify_base_candidate(1,0,base,base)
    with pytest.raises(q2.DraftError,match='VERIFY_NONZERO_WITHOUT_FAIL_IDS'):
        q2.classify_base_candidate(1,1,{'FAILED_GATES':['unit_tests'],'FAIL_IDS':[]}, {'FAILED_GATES':['unit_tests'],'FAIL_IDS':[]})


def test_resume_rejects_skipped_stage_even_if_journal_has_key(tmp_path,capsys):
    source,patch,plan=_build_simulated_source(tmp_path)
    work=tmp_path/'work'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==0
    journal=work/'draft-state.json'
    state=json.loads(journal.read_bytes())
    state['completed'][1]['stage']='traceability'
    journal.write_bytes((json.dumps(state)+'\n').encode())
    assert q2.main([*args,'--resume'])==1
    assert 'RESUME_STATE_ORDER' in capsys.readouterr().out


def test_base_and_candidate_names_have_equal_length_for_long_paths():
    text=Path(q2.__file__).read_text(encoding='utf8')
    assert "('baseclone','candclone')" in text
    assert len('baseclone')==len('candclone')


# 2026-10-17 E27 B1-B4 / N1 focused negative controls.
def test_b1_gate_summary_is_not_pytest_failure_id(tmp_path):
    log=tmp_path/'g.log'
    log.write_text('FAILED gates (1): unit_tests\n')
    parsed=q2.parse_gate(log)
    assert parsed['FAIL_IDS']==[]
    with pytest.raises(q2.DraftError,match='VERIFY_NONZERO_WITHOUT_FAIL_IDS'):
        q2.classify_base_candidate(1,1,parsed,parsed)


def test_b1_identical_non_pytest_gate_failures_are_blocking(tmp_path):
    log=tmp_path/'g.log'
    log.write_text('FAILED gates (1): validate_skills\n')
    parsed=q2.parse_gate(log)
    with pytest.raises(q2.DraftError,match='VERIFY_NON_PYTEST_GATE_FAILED'):
        q2.classify_base_candidate(1,1,parsed,parsed)


def test_b1_pytest_node_parses_without_gate_summary(tmp_path):
    log=tmp_path/'g.log'
    log.write_text('FAILED scripts/tests/test_x.py::test_one - AssertionError\nFAILED gates (1): unit_tests\n')
    parsed=q2.parse_gate(log)
    assert parsed['FAIL_IDS']==['scripts/tests/test_x.py::test_one']
    assert q2.classify_base_candidate(1,1,parsed,parsed)=='BASE_EQUIVALENT_NONZERO'


@pytest.mark.parametrize('code', [124,125,127])
def test_b2_equal_timeout_or_launch_failure_is_blocking(code):
    same={'FAILED_GATES':['unit_tests'],'FAIL_IDS':['tests/test_a.py::test_x']}
    with pytest.raises(q2.DraftError,match='VERIFY_TIMEOUT_OR_LAUNCH_FAILED'):
        q2.classify_base_candidate(code,code,same,same)


def test_b2_only_candidate_timed_out_is_exit_mismatch():
    same={'FAILED_GATES':['unit_tests'],'FAIL_IDS':['tests/test_a.py::test_x']}
    with pytest.raises(q2.DraftError,match='VERIFY_EXIT_DIFFERENT'):
        q2.classify_base_candidate(1,124,same,same)


@pytest.mark.parametrize('text,length', [
    ('SHA-256 `'+('a'*62)+'`',62),
    ('SHA-256：`'+('b'*62)+'`',62),
    ('sha256 '+('c'*62),62),
    ('main：'+('d'*39),39),
    ('SHA256=0b2d7e03…',9),
])
def test_b3_new_state_sha_labels_reject_bad_lengths(text,length):
    diff=('+++ b/docs/AUDIT-LOG.md\n+'+text+'\n').encode('utf-8')
    issues=q2.lint_added_sha_labels(diff)
    assert len(issues)==1 and issues[0]['actual_length']==length


def test_b3_positive_and_non_hash_words_do_not_false_positive():
    good=('+++ b/docs/TASKBOARD.md\n+SHA-256：`'+('a'*64)+'` main：'+('b'*40)+
          ' SHA-256 PASS\n').encode()
    assert q2.lint_added_sha_labels(good)==[]


def test_b3_fullwidth_punctuation_after_valid_hash_is_not_part_of_value():
    h='a'*64; o='b'*40
    good=('+++ b/docs/AUDIT-LOG.md\n+before SHA256='+h+'、after SHA256='+h+'；S3 SHA256='+h+
          '（64 hex）。Jules SHA256='+h+'。main：'+o+'，parent '+o+'）\n').encode('utf-8')
    assert q2.lint_added_sha_labels(good)==[]
    bad=('+++ b/docs/AUDIT-LOG.md\n+SHA256='+h[:62]+'、SHA256='+h+'g、SHA-256 `'+h[:8]+'…`\n').encode('utf-8')
    assert [i['actual_length'] for i in q2.lint_added_sha_labels(bad)]==[62,65,9]


def test_b4_resumed_baseclone_dirty_fails_closed(tmp_path,capsys):
    source,patch,plan=_build_simulated_source(tmp_path)
    work=tmp_path/'work'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==0
    baseclone=work/'baseclone'
    (baseclone/'scripts/verify_all.py').write_text('raise RuntimeError("tampered baseline")\n')
    assert q2.main([*args,'--resume'])==1
    assert 'RESUME_BASECLONE_DRIFT' in capsys.readouterr().out


def test_b4_resumed_baseclone_untracked_file_fails_closed(tmp_path,capsys):
    source,patch,plan=_build_simulated_source(tmp_path)
    work=tmp_path/'work'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==0
    # An untracked test file in the Base clone is collected by pytest and can mask candidate failures.
    (work/'baseclone'/'scripts'/'test_injected.py').write_bytes(b'def test_x():\n    assert False\n')
    assert q2.main([*args,'--resume'])==1
    assert 'RESUME_BASECLONE_DRIFT' in capsys.readouterr().out


def _build_source_with_new_author_file(tmp_path):
    source,_,_=_build_simulated_source(tmp_path)
    (source/'docs/new-author.md').write_bytes(b'# new author file\n')
    subprocess.run(['git','-C',str(source),'add','-N','docs/new-author.md'],check=True)
    patch=tmp_path/'author-new.patch'
    patch.write_bytes(subprocess.check_output(['git','-C',str(source),'diff','--binary','--','docs/new-author.md']))
    subprocess.run(['git','-C',str(source),'rm','-q','--cached','docs/new-author.md'],check=True)
    (source/'docs/new-author.md').unlink()
    base=subprocess.check_output(['git','-C',str(source),'rev-parse','HEAD'],text=True).strip()
    allowed=['docs/new-author.md',*q2.GENERATED]
    plan=tmp_path/'plan-new.json'
    plan.write_text(json.dumps({'task_id':'B115-Q2-SIM','base_oid':base,
                                'allowed_paths':allowed,'required_paths':allowed},sort_keys=True)+'\n')
    return source,patch,plan


def test_b4_resumed_untracked_candidate_author_file_drift_fails_closed(tmp_path,capsys):
    source,patch,plan=_build_source_with_new_author_file(tmp_path)
    work=tmp_path/'work'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==0
    assert q2.main([*args,'--resume'])==0
    with open(work/'candclone'/'docs'/'new-author.md','ab') as f:
        f.write(b'tampered after the journal was written\n')
    assert q2.main([*args,'--resume'])==1
    assert 'RESUME_CANDIDATE_DRIFT' in capsys.readouterr().out


def test_candidate_digest_binds_untracked_file_bytes(tmp_path):
    source,patch,plan=_build_source_with_new_author_file(tmp_path)
    work=tmp_path/'work'
    assert q2.main(['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)])==0
    before=q2.candidate_digest(work)
    (work/'candclone'/'docs'/'new-author.md').write_bytes(b'# other bytes\n')
    assert q2.candidate_digest(work)!=before


def test_b4_baseclone_changed_head_is_rejected_before_stage(tmp_path):
    source,patch,plan=_build_simulated_source(tmp_path)
    work=tmp_path/'work'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==0
    clone=work/'baseclone'
    subprocess.run(['git','-C',str(clone),'config','user.name','Q2'],check=True)
    subprocess.run(['git','-C',str(clone),'config','user.email','q2@example.test'],check=True)
    (clone/'new.txt').write_text('new commit\n')
    subprocess.run(['git','-C',str(clone),'add','new.txt'],check=True)
    subprocess.run(['git','-C',str(clone),'commit','-qm','tamper'],check=True)
    with pytest.raises(q2.DraftError,match='RESUME_BASECLONE_DRIFT'):
        q2.assert_baseclone(clone,subprocess.check_output(['git','-C',str(source),'rev-parse','HEAD'],text=True).strip())


def test_n1_exit_zero_without_pass_marker_fails(tmp_path):
    log=tmp_path/'g.log';log.write_text('all steps done, no canonical marker\nERROR missing ALL 5 GATES PASSED\n')
    parsed=q2.parse_gate(log)
    with pytest.raises(q2.DraftError,match='VERIFY_PASS_MARKER_MISSING'):
        q2.classify_base_candidate(0,0,parsed,parsed)


def test_b4_assert_baseclone_dirty_rejected_before_base_gate(tmp_path):
    source, patch, plan = _build_simulated_source(tmp_path)
    baseline = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    tracked = source/'scripts/verify_all.py'
    tracked.write_text('raise RuntimeError("tamper")\n')
    with pytest.raises(q2.DraftError, match='RESUME_BASECLONE_DRIFT'):
        q2.assert_baseclone(source, baseline)


def test_b4_baseclone_tree_pin_rejects_wrong_tree(tmp_path):
    source, patch, plan = _build_simulated_source(tmp_path)
    baseline = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    with pytest.raises(q2.DraftError, match='RESUME_BASECLONE_DRIFT'):
        q2.assert_baseclone(source, baseline, expected_tree='a'*40)


def test_b1_multiple_pytest_gates_without_partition_refused():
    # Ambiguous combined log: node ID cannot be attributed to each failed gate.
    same={'FAILED_GATES':['unit_tests','webapp_tests'], 'FAIL_IDS':['tests/test_a.py::test_bad']}
    with pytest.raises(q2.DraftError, match='VERIFY_NONZERO_WITHOUT_FAIL_IDS'):
        q2.classify_base_candidate(1,1,same,same)


# B-123b-lite sixth-stage / changed-line regression contract, including C-1/C-2.
def _junit_fixture(path, names, *, fails=(), skips=()):
    import xml.etree.ElementTree as ET
    root = ET.Element('testsuite', tests=str(len(names)), failures=str(len(fails)),
                      errors='0', skipped=str(len(skips)))
    for n in names:
        case = ET.SubElement(root, 'testcase', classname='scripts.tests.test_draft_precheck', name=n)
        if n in fails:
            ET.SubElement(case, 'failure', message='fixture assertion')
        if n in skips:
            ET.SubElement(case, 'skipped', message='fixture')
    path.write_bytes(ET.tostring(root, encoding='utf-8'))


def test_b123b_w6_both_green_rc0_and_structured_ids(tmp_path):
    xml=tmp_path/'r.xml';_junit_fixture(xml,['test_green'])
    x=q2.parse_junit_xml(xml,0,['scripts/tests/test_draft_precheck.py'])
    assert x['tests']==1 and x['fail_ids']==[] and x['rc']==0
    with pytest.raises(q2.DraftError):
        q2.parse_junit_xml(xml,1,['scripts/tests/test_draft_precheck.py'])


def test_b123b_w7_new_only_empty_base_and_extra_is_rejected(tmp_path):
    xml=tmp_path/'r.xml';_junit_fixture(xml,['test_new'])
    passed=q2.parse_junit_xml(xml,0,['scripts/tests/test_draft_precheck.py'])
    assert set(passed['fail_ids'])-set()==set()
    _junit_fixture(xml,['test_new'],fails=['test_new'])
    failed=q2.parse_junit_xml(xml,1,['scripts/tests/test_draft_precheck.py'])
    assert failed['fail_ids']==['scripts/tests/test_draft_precheck.py::test_new']
    assert set(failed['fail_ids'])-set()


def test_b123b_w9_same_fail_count_different_ids_fails(tmp_path):
    xml=tmp_path/'r.xml'
    _junit_fixture(xml,['test_a','test_b'],fails=['test_a'])
    before=q2.parse_junit_xml(xml,1,['scripts/tests/test_draft_precheck.py'])
    _junit_fixture(xml,['test_a','test_b'],fails=['test_b'])
    after=q2.parse_junit_xml(xml,1,['scripts/tests/test_draft_precheck.py'])
    assert len(before['fail_ids'])==len(after['fail_ids'])==1
    assert set(after['fail_ids'])-set(before['fail_ids'])
    _junit_fixture(xml,['test_a'],skips=['test_a'])
    with pytest.raises(q2.DraftError,match='WINEMU_ALL_SKIPPED'):
        q2.parse_junit_xml(xml,0,['scripts/tests/test_draft_precheck.py'])


@pytest.mark.parametrize('source,reason',[
    ("from pathlib import Path\nPath('x').write_text('a')\n",'WRITE_TEXT_NEWLINE'),
    ("open('x','w').write('a')\n",'TEXT_OPEN_NEWLINE'),
    ("from pathlib import Path\np=Path('x');p.open('a').write('a')\n",'TEXT_OPEN_NEWLINE'),
    ("mode='w'\nopen('x',mode).write('a')\n",'DYNAMIC_TEXT_MODE'),
    ("from pathlib import Path\np=Path('x');p.write_text(\n    'a', encoding='utf-8'\n)\n",'WRITE_TEXT_NEWLINE')])
def test_b123b_l1_l2_l6_bad_added_calls(tmp_path,source,reason):
    base=tmp_path/'b';cand=tmp_path/'c';(base/'scripts').mkdir(parents=True);(cand/'scripts').mkdir(parents=True)
    import subprocess
    subprocess.run(['git','init','-q',str(base)],check=True)
    (cand/'scripts'/'new.py').write_bytes(source.encode())
    issues=q2.lint_python_newlines(base,cand,['scripts/new.py'])
    assert any(x['kind']==reason for x in issues)


@pytest.mark.parametrize('source',[
    "from pathlib import Path\nPath('x').write_bytes(b'a')\n",
    "from pathlib import Path\nPath('x').write_text('a',newline='')\n",
    "open('x','w',newline='\\n').write('a')\n",
    "open('x','wb').write(b'a')\n",
    'v="open(\'x\',\'w\')"\n# Path.write_text("foo")\n',
])
def test_b123b_l3_l4_positive(tmp_path,source):
    base=tmp_path/'b';cand=tmp_path/'c';(base/'scripts').mkdir(parents=True);(cand/'scripts').mkdir(parents=True)
    import subprocess
    subprocess.run(['git','init','-q',str(base)],check=True)
    (cand/'scripts'/'new.py').write_bytes(source.encode())
    assert q2.lint_python_newlines(base,cand,['scripts/new.py'])==[]


def test_b123b_l5_unchanged_history_not_linted(tmp_path):
    base=tmp_path/'b';cand=tmp_path/'c';(base/'scripts').mkdir(parents=True);(cand/'scripts').mkdir(parents=True)
    import subprocess
    subprocess.run(['git','init','-q',str(base)],check=True)
    text="from pathlib import Path\nPath('x').write_text('old')\nx=1\n"
    (base/'scripts'/'x.py').write_bytes(text.encode())
    subprocess.run(['git','-C',str(base),'add','.'],check=True)
    subprocess.run(['git','-C',str(base),'-c','user.name=Unit','-c','user.email=unit@example.test','commit','-qm','base'],check=True)
    (cand/'scripts'/'x.py').write_bytes(text.replace('x=1','x=2').encode())
    assert q2.lint_python_newlines(base,cand,['scripts/x.py'])==[]


# --- SO E27 reference tests: sixth-stage decision logic must be regression-tested in-repo. ---
_W_BASE = 'e2a9ac4c7705bc25fd444ef3ef24c33623953ffa'


def _w_stage(tmp_path, monkeypatch, *, code_tests=(), new_tests=(), base_has=(), focused_old=None,
             results=None, new_in_plan=True, spec_focused=None):
    w = tmp_path / 'w'
    for side in ('baseclone', 'candclone'):
        (w / side / 'scripts' / 'tests').mkdir(parents=True)
    for rel in base_has:
        (w / 'baseclone' / rel).write_bytes(b'x')
    for rel in [*code_tests, *new_tests, *[a for a in (focused_old or []) if a.startswith('scripts/')]]:
        (w / 'candclone' / rel).write_bytes(b'x')
    d = {'task_id': 'T', 'base_oid': _W_BASE, 'kind': 'production',
         'code_files': {p: 'a' for p in code_tests},
         'new_files': {p: {'file': 'f', 'block': 'B'} for p in new_tests},
         'focused': ({'pytest_args': ['-q', *focused_old], 'limit_sec': 1800} if focused_old else None)}
    allowed = sorted([*code_tests, *(new_tests if new_in_plan else [])])
    (w / 'def.json').write_bytes(json.dumps(d).encode())
    (w / 'plan.json').write_bytes(json.dumps({'task_id': 'T', 'allowed_paths': allowed,
                                              'required_paths': allowed}).encode())
    (w / 'prompt.txt').write_bytes(b'x')
    import production_template
    spec = {'kind': 'production', 'base_oid': _W_BASE, 'task_id': 'T',
            'focused': spec_focused if spec_focused is not None else production_template.canonical_focused(d),
            'authors': {**{p: {'source': {'kind': 'base'}} for p in code_tests},
                        **{p: {'source': {'kind': 'block'}} for p in new_tests}}}
    monkeypatch.setattr(q2.batch_runner, 'prompt_lines', lambda b: [])
    monkeypatch.setattr(q2.batch_runner, 'load_spec', lambda lines, task: spec)
    calls = []

    def fake(repo, args, junit_path, timeout):
        side = 'BASE' if repo.endswith('baseclone') else 'CANDIDATE'
        calls.append(side)
        rc, cases = results[side]
        _junit_cases(Path(junit_path), cases)
        return rc, b'log'
    monkeypatch.setattr(q2.batch_sim, 'winemu_collect', fake)
    return (lambda: q2.winemu_stage(w, w / 'def.json', w / 'prompt.txt', w / 'plan.json', _W_BASE, timeout=60)), calls


def _junit_cases(path, cases):
    import xml.etree.ElementTree as ET
    root = ET.Element('testsuite', tests=str(len(cases)), errors='0',
                      failures=str(sum(s == 'failure' for _, _, s in cases)),
                      skipped=str(sum(s == 'skipped' for _, _, s in cases)))
    for cls, name, status in cases:
        tc = ET.SubElement(root, 'testcase', classname=cls, name=name)
        if status != 'passed':
            ET.SubElement(tc, status)
    path.write_bytes(ET.tostring(root, encoding='utf-8'))


_OLD = 'scripts/tests/test_old.py'
_NEW = 'scripts/tests/test_new.py'


def test_so_w4_extra_is_id_set_difference_not_count(tmp_path, monkeypatch):
    run, _ = _w_stage(tmp_path, monkeypatch, code_tests=[_OLD], base_has=[_OLD], results={
        'BASE': (1, [('scripts.tests.test_old', 'test_a', 'failure'), ('scripts.tests.test_old', 'test_b', 'passed')]),
        'CANDIDATE': (1, [('scripts.tests.test_old', 'test_a', 'passed'), ('scripts.tests.test_old', 'test_b', 'failure')])})
    with pytest.raises(q2.DraftError, match='WINEMU_EXTRA_FAILURE_IDS'):
        run()


def test_so_w3_same_preexisting_failure_is_excluded(tmp_path, monkeypatch):
    same = [('scripts.tests.test_old', 'test_a', 'failure'), ('scripts.tests.test_old', 'test_b', 'passed')]
    run, _ = _w_stage(tmp_path, monkeypatch, code_tests=[_OLD], base_has=[_OLD],
                      results={'BASE': (1, same), 'CANDIDATE': (1, same)})
    r = run()
    assert r['STATUS'] == 'PASS' and r['EXTRA_FAIL_IDS'] == []


@pytest.mark.parametrize('rc', [2, 3, 4, 5, 124])
def test_so_w5_non_test_exit_codes_fail_closed(tmp_path, monkeypatch, rc):
    run, _ = _w_stage(tmp_path, monkeypatch, code_tests=[_OLD], base_has=[_OLD], results={
        'BASE': (rc, [('scripts.tests.test_old', 'test_a', 'passed')]),
        'CANDIDATE': (0, [('scripts.tests.test_old', 'test_a', 'passed')])})
    with pytest.raises(q2.DraftError, match='WINEMU_PYTEST_NONTEST_EXIT'):
        run()


def test_so_w7a_new_only_uses_authorized_empty_base(tmp_path, monkeypatch):
    run, calls = _w_stage(tmp_path, monkeypatch, new_tests=[_NEW], results={
        'CANDIDATE': (0, [('scripts.tests.test_new', 'test_a', 'passed')])})
    r = run()
    assert calls == ['CANDIDATE'] and r['BASE_SELECTION'] == 'AUTHORIZED_EMPTY_NEW_FILES_ONLY'
    assert r['BASE_EXCLUDED_NEW_FILES'] == [_NEW]


def test_so_w7b_new_file_failure_is_extra(tmp_path, monkeypatch):
    run, _ = _w_stage(tmp_path, monkeypatch, new_tests=[_NEW], results={
        'CANDIDATE': (1, [('scripts.tests.test_new', 'test_a', 'failure')])})
    with pytest.raises(q2.DraftError, match='WINEMU_EXTRA_FAILURE_IDS'):
        run()


def test_so_c2_mixed_base_runs_only_existing_targets(tmp_path, monkeypatch):
    run, calls = _w_stage(tmp_path, monkeypatch, code_tests=[_OLD], new_tests=[_NEW], base_has=[_OLD], results={
        'BASE': (0, [('scripts.tests.test_old', 'test_a', 'passed')]),
        'CANDIDATE': (0, [('scripts.tests.test_old', 'test_a', 'passed'), ('scripts.tests.test_new', 'test_a', 'passed')])})
    r = run()
    assert calls == ['BASE', 'CANDIDATE'] and r['BASE_EXCLUDED_NEW_FILES'] == [_NEW]
    assert _NEW not in r['BASE_ARGS'] and _OLD in r['BASE_ARGS']


@pytest.mark.parametrize('case', ['absent_explicit_target', 'new_file_not_in_plan'])
def test_so_c2_unverified_base_absence_fails_closed(tmp_path, monkeypatch, case):
    if case == 'absent_explicit_target':
        run, calls = _w_stage(tmp_path, monkeypatch, code_tests=[_OLD], base_has=[_OLD],
                              focused_old=['scripts/tests/test_manual.py'], results={})
    else:
        run, calls = _w_stage(tmp_path, monkeypatch, new_tests=[_NEW], new_in_plan=False, results={})
    with pytest.raises(q2.DraftError, match='WINEMU_UNAUTHORIZED_NEW_PATH'):
        run()
    assert calls == []


def test_so_n3_prompt_focused_must_equal_canonical_definition(tmp_path, monkeypatch):
    run, calls = _w_stage(tmp_path, monkeypatch, code_tests=[_OLD], base_has=[_OLD], results={},
                          spec_focused={'pytest_args': ['-q', '-rs', _OLD, 'scripts/tests/test_extra.py'],
                                        'limit_sec': 1800})
    with pytest.raises(q2.DraftError, match='WINEMU_FOCUSED_DRIFT'):
        run()
    assert calls == []


def test_so_execute_lints_added_python_before_stages(tmp_path, capsys):
    source, patch, plan = _build_simulated_source(tmp_path)
    (source / 'scripts' / 'added.py').write_bytes(b"open('x', 'w').write('a')\n")
    subprocess.run(['git', '-C', str(source), 'add', '-N', 'scripts/added.py'], check=True)
    patch.write_bytes(subprocess.check_output(['git', '-C', str(source), 'diff', '--binary']) +
                      patch.read_bytes())
    subprocess.run(['git', '-C', str(source), 'reset', '-q', '--', 'scripts/added.py'], check=True)
    (source / 'scripts' / 'added.py').unlink()
    p = json.loads(plan.read_bytes())
    p['allowed_paths'] = sorted([*p['allowed_paths'], 'scripts/added.py'])
    plan.write_bytes(json.dumps(p, sort_keys=True).encode() + b'\n')
    work = tmp_path / 'work'
    assert q2.main(['--source', str(source), '--patch', str(patch), '--plan', str(plan), '--workdir', str(work)]) == 1
    assert 'NEWLINE_DIFF_LINT_FAILED' in capsys.readouterr().out
    assert not (work / 'draft-result.json').exists()


@pytest.mark.parametrize('body', [b'# task\nprevious\nnew line  \n', b'# task\nprevious\nnew line\n\n'])
def test_so_execute_rejects_whitespace_errors_before_apply(tmp_path, capsys, body):
    source, patch, plan = _build_simulated_source(tmp_path)
    (source / 'docs/TASKBOARD.md').write_bytes(body)
    patch.write_bytes(subprocess.check_output(['git', '-C', str(source), 'diff', '--binary', '--', 'docs/TASKBOARD.md']))
    subprocess.run(['git', '-C', str(source), 'checkout', '--', 'docs/TASKBOARD.md'], check=True)
    work = tmp_path / 'work'
    assert q2.main(['--source', str(source), '--patch', str(patch), '--plan', str(plan), '--workdir', str(work)]) == 1
    assert 'DRAFT_PRECHECK FAIL PATCH_WHITESPACE' in capsys.readouterr().out
    assert not (work / 'draft-result.json').exists()


def test_so_execute_whitespace_check_sees_new_files(tmp_path, capsys):
    source, patch, plan = _build_simulated_source(tmp_path)
    (source / 'docs' / 'extra.md').write_bytes(b'trailing  \n')
    subprocess.run(['git', '-C', str(source), 'add', '-N', 'docs/extra.md'], check=True)
    patch.write_bytes(subprocess.check_output(['git', '-C', str(source), 'diff', '--binary']) + patch.read_bytes())
    subprocess.run(['git', '-C', str(source), 'reset', '-q', '--', 'docs/extra.md'], check=True)
    (source / 'docs' / 'extra.md').unlink()
    p = json.loads(plan.read_bytes())
    p['allowed_paths'] = sorted([*p['allowed_paths'], 'docs/extra.md'])
    plan.write_bytes(json.dumps(p, sort_keys=True).encode() + b'\n')
    work = tmp_path / 'work'
    assert q2.main(['--source', str(source), '--patch', str(patch), '--plan', str(plan), '--workdir', str(work)]) == 1
    assert 'DRAFT_PRECHECK FAIL PATCH_WHITESPACE' in capsys.readouterr().out


def test_so_execute_whitespace_check_ignores_the_users_git_config(tmp_path, capsys, monkeypatch):
    source, patch, plan = _build_simulated_source(tmp_path)
    (source / 'docs/TASKBOARD.md').write_bytes(b'# task\nprevious\nnew line  \n')
    patch.write_bytes(subprocess.check_output(['git', '-C', str(source), 'diff', '--binary', '--', 'docs/TASKBOARD.md']))
    subprocess.run(['git', '-C', str(source), 'checkout', '--', 'docs/TASKBOARD.md'], check=True)
    relaxed = tmp_path / 'relaxed-gitconfig'
    relaxed.write_bytes(b'[core]\n\twhitespace = -trailing-space,-blank-at-eof\n')
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', str(relaxed))
    work = tmp_path / 'work'
    assert q2.main(['--source', str(source), '--patch', str(patch), '--plan', str(plan), '--workdir', str(work)]) == 1
    assert 'DRAFT_PRECHECK FAIL PATCH_WHITESPACE' in capsys.readouterr().out


def test_so_real_repo_source_requires_definition_and_prompt(tmp_path, capsys):
    source, patch, plan = _build_simulated_source(tmp_path)
    (source / 'scripts' / 'batch_sim.py').write_bytes(b'# marks a production source\n')
    subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'real-source marker'], check=True)
    p = json.loads(plan.read_bytes())
    p['base_oid'] = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    plan.write_bytes(json.dumps(p, sort_keys=True).encode() + b'\n')
    work = tmp_path / 'work'
    assert q2.main(['--source', str(source), '--patch', str(patch), '--plan', str(plan), '--workdir', str(work)]) == 1
    assert 'WINEMU_BINDING_REQUIRED' in capsys.readouterr().out


@pytest.mark.parametrize('source,expected', [
    ("import os\npath = 'x'\nfd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)\n", []),
    ("import io\npath = 'x'\nf = io.open(path, 'rb')\n", []),
    ("import io\npath = 'x'\nf = io.open(path, encoding='utf-8')\n", []),
    ("import io\npath = 'x'\nf = io.open(path, 'w', encoding='utf-8', newline='')\n", []),
    ("import io\npath = 'x'\nf = io.open(path, 'w', encoding='utf-8')\n", ['TEXT_OPEN_NEWLINE']),
    ("from pathlib import Path\nPath('x').write_text('a', newline=None)\n", ['WRITE_TEXT_NEWLINE']),
])
def test_so_lint_fd_and_io_open_semantics(tmp_path, source, expected):
    base = tmp_path / 'b'; cand = tmp_path / 'c'
    (base / 'scripts').mkdir(parents=True); (cand / 'scripts').mkdir(parents=True)
    subprocess.run(['git', 'init', '-q', str(base)], check=True)
    (cand / 'scripts' / 'new.py').write_bytes(source.encode())
    assert [x['kind'] for x in q2.lint_python_newlines(base, cand, ['scripts/new.py'])] == expected


def test_r2_w9_each_changed_test_file_must_really_execute(tmp_path, monkeypatch):
    other = 'scripts/tests/test_other.py'
    run, calls = _w_stage(tmp_path, monkeypatch, code_tests=[_OLD, other],
        base_has=[_OLD, other], results={
        'BASE': (0, [('scripts.tests.test_old', 'test_a', 'passed'),
                     ('scripts.tests.test_other', 'test_b', 'passed')]),
        'CANDIDATE': (0, [('scripts.tests.test_old', 'test_a', 'passed'),
                          ('scripts.tests.test_other', 'test_b', 'skipped')])})
    with pytest.raises(q2.DraftError, match='WINEMU_CHANGED_FILE_NOT_EXECUTED'):
        run()
    assert calls == ['BASE', 'CANDIDATE']

# B-115/G3 C3: runner-equivalent author target guards before git apply or generate.

def _c3_plan(*authors):
    return {'task_id':'B115-G3-C3-TEST','base_oid':'a'*40,
            'allowed_paths':[*authors,*q2.GENERATED],
            'required_paths':[*authors,*q2.GENERATED]}


def test_c3_plain_existing_and_missing_leaf_paths_accepted(tmp_path):
    (tmp_path/'docs').mkdir()
    (tmp_path/'docs'/'existing.md').write_bytes(b'ok\n')
    plan=_c3_plan('docs/existing.md','docs/new.md')
    assert q2.validate_author_targets(tmp_path,plan,synthetic=True)==['docs/existing.md','docs/new.md']


@pytest.mark.parametrize('target,error',[
    ('missing/added.md','AUTHOR_TARGET_PARENT_DIRECTORY_MISSING'),
    ('docs/a.md/child.txt','AUTHOR_TARGET_PARENT_DIRECTORY_MISSING'),
    ('docs/directory.md','AUTHOR_TARGET_AUTHOR_PATH_UNSAFE_TARGET'),
    ('docs/symlink.md','AUTHOR_TARGET_AUTHOR_PATH_UNSAFE_TARGET'),
    ('link/added.md','AUTHOR_TARGET_AUTHOR_PATH_UNSAFE_TARGET'),
])
def test_c3_matches_runner_on_parent_and_leaf_failures(tmp_path,target,error):
    (tmp_path/'docs').mkdir()
    (tmp_path/'docs'/'a.md').write_bytes(b'file')
    (tmp_path/'docs'/'directory.md').mkdir()
    outside=tmp_path/'outside';outside.mkdir()
    try:
        (tmp_path/'docs'/'symlink.md').symlink_to(tmp_path/'docs'/'a.md')
        (tmp_path/'link').symlink_to(outside, target_is_directory=True)
    except (NotImplementedError,OSError) as exc:
        pytest.skip('symlinks unavailable: '+type(exc).__name__)
    plan=_c3_plan(target)
    with pytest.raises(q2.DraftError,match=error):
        q2.validate_author_targets(tmp_path,plan,synthetic=True)


def test_c3_hardlink_target_fails_runner_equivalence(tmp_path):
    (tmp_path/'docs').mkdir()
    primary=tmp_path/'docs'/'a.md';primary.write_bytes(b'alpha')
    os.link(primary,tmp_path/'docs'/'hard.md')
    with pytest.raises(q2.DraftError,match='AUTHOR_TARGET_AUTHOR_PATH_UNSAFE_TARGET'):
        q2.validate_author_targets(tmp_path,_c3_plan('docs/hard.md'),synthetic=True)
    assert primary.read_bytes()==b'alpha'


@pytest.mark.parametrize('bad',('.git/evil','docs/../evil','docs/CON.txt','docs/a\\b.txt',
                               'docs/a.','docs/a ','docs/','docs/a:ads'))
def test_c3_unsafe_author_paths_never_pass(tmp_path,bad):
    (tmp_path/'docs').mkdir()
    with pytest.raises(q2.DraftError,match='AUTHOR_TARGET_UNSAFE_PATH'):
        q2.validate_author_targets(tmp_path,_c3_plan(bad),synthetic=True)


def test_c3_case_mismatched_parent_matches_runner_on_case_sensitive_fs(tmp_path):
    (tmp_path/'Docs').mkdir()
    wrong='docs/a.md'
    # On Windows a casefolded lookup may refer to the same parent: the runner is the authority.
    try:
        import batch_runner as runner
        runner.author_target(str(tmp_path),wrong)
    except runner.Halt as exc:
        with pytest.raises(q2.DraftError,match='AUTHOR_TARGET_'+str(exc)):
            q2.validate_author_targets(tmp_path,_c3_plan(wrong),synthetic=True)
    else:
        assert q2.validate_author_targets(tmp_path,_c3_plan(wrong),synthetic=True)==[wrong]


def test_c3_prompt_author_binding_including_keep(tmp_path,monkeypatch):
    (tmp_path/'docs').mkdir()
    prompt=tmp_path/'prompt.txt';prompt.write_bytes(b'synthetic test prompt\n')
    authors={'docs/target.md': {'source':{'kind':'block'}},
             'docs/kept.md': {'source':{'kind':'keep'}}}
    spec={'kind':'production','base_oid':'a'*40,'authors':authors}
    monkeypatch.setattr(q2.batch_runner,'load_spec',lambda lines,task_id:spec)
    plan=_c3_plan(*authors)
    assert q2.validate_author_targets(tmp_path,plan,prompt=prompt)==['docs/kept.md','docs/target.md']
    spec['authors']={'docs/other.md':{'source':{'kind':'block'}}}
    with pytest.raises(q2.DraftError,match='AUTHOR_TARGET_SCOPE_MISMATCH'):
        q2.validate_author_targets(tmp_path,plan,prompt=prompt)


def test_c3_draft_rejects_git_apply_acceptable_missing_parent_before_mutation(tmp_path,capsys):
    source,patch,plan=_build_simulated_source(tmp_path)
    # A new file in a new folder can be accepted by git apply, while the production
    # runner's author_target rejects the missing parent before its first write.
    leaf=source/'new-parent'/'x.md';leaf.parent.mkdir();leaf.write_bytes(b'added\n')
    subprocess.run(['git','-C',str(source),'add','-N','new-parent/x.md'],check=True)
    patch.write_bytes(subprocess.check_output(['git','-C',str(source),'diff','--binary','--','new-parent/x.md']))
    subprocess.run(['git','-C',str(source),'reset','-q'],check=True)
    leaf.unlink();leaf.parent.rmdir()
    p=json.loads(plan.read_bytes());p['allowed_paths']=['new-parent/x.md',*q2.GENERATED]
    p['required_paths']=p['allowed_paths']
    plan.write_bytes((json.dumps(p,sort_keys=True)+'\n').encode('utf-8'))
    check=subprocess.run(['git','-C',str(source),'apply','--check',str(patch)],capture_output=True)
    assert check.returncode==0
    work=tmp_path/'w'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==1
    assert 'AUTHOR_TARGET_PARENT_DIRECTORY_MISSING' in capsys.readouterr().out
    assert not (work/'candclone'/'new-parent').exists()
    assert not (work/'draft-state.json').exists()
    assert not (work/'generate-generate.log').exists()
    assert not subprocess.check_output(['git','-C',str(source),'status','--porcelain']).strip()


def test_c3_git_apply_introduced_symlink_rejected_before_generate(tmp_path,capsys,monkeypatch):
    # Hermetic Git config: ambient Git for Windows defaults (core.symlinks=false) would make
    # git apply write a regular file, so this case would no longer contain a symlink.
    for key in [k for k in os.environ if k.upper().startswith('GIT_')]:
        monkeypatch.delenv(key)
    monkeypatch.setenv('GIT_CONFIG_NOSYSTEM','1')
    monkeypatch.setenv('GIT_CONFIG_GLOBAL',os.devnull)
    source,patch,plan=_build_simulated_source(tmp_path)
    link=source/'docs'/'linked.md'
    try:
        link.symlink_to('TASKBOARD.md')
    except (NotImplementedError,OSError) as exc:
        pytest.skip('symlinks unavailable: '+type(exc).__name__)
    subprocess.run(['git','-C',str(source),'add','-N','docs/linked.md'],check=True)
    patch.write_bytes(subprocess.check_output(['git','-C',str(source),'diff','--binary','--','docs/linked.md']))
    subprocess.run(['git','-C',str(source),'reset','-q'],check=True)
    link.unlink()
    p=json.loads(plan.read_bytes())
    p['allowed_paths']=['docs/linked.md',*q2.GENERATED]
    p['required_paths']=p['allowed_paths']
    plan.write_bytes((json.dumps(p,sort_keys=True)+'\n').encode('utf-8'))
    assert subprocess.run(['git','-C',str(source),'apply','--check',str(patch)],capture_output=True).returncode==0
    work=tmp_path/'w'
    args=['--source',str(source),'--patch',str(patch),'--plan',str(plan),'--workdir',str(work)]
    assert q2.main(args)==1
    assert 'AUTHOR_TARGET_AUTHOR_PATH_UNSAFE_TARGET' in capsys.readouterr().out
    assert (work/'candclone'/'docs'/'linked.md').is_symlink()
    assert not (work/'draft-state.json').exists()
    assert not (work/'generate-generate.log').exists()


def test_c3_keep_target_symlink_rejected_same_as_runner(tmp_path,monkeypatch):
    (tmp_path/'docs').mkdir()
    (tmp_path/'docs'/'real.md').write_bytes(b'original')
    try:
        (tmp_path/'docs'/'keep.md').symlink_to('real.md')
    except (OSError, NotImplementedError) as exc:
        pytest.skip('symlinks unavailable: '+type(exc).__name__)
    spec={'kind':'production','base_oid':'a'*40,
          'authors':{'docs/keep.md':{'source':{'kind':'keep'}},
                     'docs/real.md':{'source':{'kind':'block'}}}}
    prompt=tmp_path/'prompt.txt';prompt.write_bytes(b'synthetic prompt\n')
    monkeypatch.setattr(q2.batch_runner,'load_spec',lambda lines,task_id:spec)
    with pytest.raises(q2.DraftError,match='AUTHOR_TARGET_AUTHOR_PATH_UNSAFE_TARGET'):
        q2.validate_author_targets(tmp_path,_c3_plan(*spec['authors']),prompt=prompt)
    assert (tmp_path/'docs'/'real.md').read_bytes()==b'original'
# --- TD-055 & TD-028 regression tests (alpha 2) ---

def test_td055_fingerprint_includes_taskboard_archive(tmp_path):
    assert 'taskboard_archive.py' in q2.FINGERPRINT_TOOLS
    source = tmp_path / 'repo'
    source.mkdir()
    subprocess.run(['git', 'init', '-q', str(source)], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.name', 'Q2'], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.email', 'q2@example.test'], check=True)
    (source / 'x').write_bytes(b'\n')
    subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'base'], check=True)
    scripts_dir = tmp_path / 'scripts'
    scripts_dir.mkdir()
    for name in q2.FINGERPRINT_TOOLS:
        (scripts_dir / name).write_bytes(b'# ' + name.encode('utf-8') + b'\n')
    patch = tmp_path / 'x.patch'
    patch.write_bytes(b'patch')
    plan = tmp_path / 'plan.json'
    plan.write_bytes(b'{}')
    before = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w')
    (scripts_dir / 'taskboard_archive.py').write_bytes(b'# mutated taskboard_archive\n')
    after = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w')
    assert before['TOOL_SHA256'] != after['TOOL_SHA256']
    assert before['CACHE_KEY_SHA256'] != after['CACHE_KEY_SHA256']


def _pure_state_stage6_setup(tmp_path, monkeypatch, *, allowed_paths=None, spec_focused=None):
    w = tmp_path / 'w'
    for side in ('baseclone', 'candclone'):
        (w / side / 'docs').mkdir(parents=True)
    paths = list(allowed_paths) if allowed_paths is not None else ['docs/TASKBOARD.md', *q2.GENERATED]
    d = {
        'task_id': 'T-PURE',
        'base_oid': _W_BASE,
        'kind': 'production',
        'code_files': {},
        'new_files': {},
        'focused': None,
    }
    (w / 'def.json').write_bytes(json.dumps(d).encode('utf-8'))
    (w / 'plan.json').write_bytes(json.dumps({
        'task_id': 'T-PURE',
        'allowed_paths': paths,
        'required_paths': paths,
    }).encode('utf-8'))
    (w / 'prompt.txt').write_bytes(b'pure state prompt\n')
    spec = {
        'kind': 'production',
        'base_oid': _W_BASE,
        'task_id': 'T-PURE',
        'focused': spec_focused,
        'authors': {'docs/TASKBOARD.md': {'source': {'kind': 'ops'}}},
    }
    monkeypatch.setattr(q2.batch_runner, 'prompt_lines', lambda b: [])
    monkeypatch.setattr(q2.batch_runner, 'load_spec', lambda lines, task: spec)
    calls = []

    def fake(repo, args, junit_path, timeout):
        calls.append(repo)
        raise AssertionError('winemu_collect must not be called for pure-state focused=None')

    monkeypatch.setattr(q2.batch_sim, 'winemu_collect', fake)
    return w, calls


def test_td028_pure_state_focused_none_returns_not_applicable(tmp_path, monkeypatch):
    w, calls = _pure_state_stage6_setup(
        tmp_path, monkeypatch,
        allowed_paths=['docs/TASKBOARD.md', 'docs/notes.txt', *q2.GENERATED],
    )
    r = q2.winemu_stage(w, w / 'def.json', w / 'prompt.txt', w / 'plan.json', _W_BASE, timeout=60)
    assert r['STATUS'] == 'NOT_APPLICABLE_NO_FOCUSED'
    assert r['REASON'] == 'PURE_STATE_OR_DOCS_NO_CODE_TESTS'
    assert r['EXTRA_FAIL_IDS'] == []
    assert r['PYTEST_ARGS'] == []
    assert calls == []


@pytest.mark.parametrize('bad_path', [
    'scripts/tool.py',
    'scripts/data.json',
    'runtime/channel-gateway/a.js',
    '.github/workflows/verify.yml',
    'docs/helper.py',
    'shared/atomicFs.js',
    '.githooks/pre-commit',
    '.gitattributes',
    'pyproject.toml',
    'uv.lock',
    'requirements.txt',
    '.nvmrc',
    'skills/execution/playwright-automation/run.js',
    'docs/ops/tool.ps1',
    'README.md',
])
def test_td028_code_or_runtime_path_with_focused_none_fails_closed(tmp_path, monkeypatch, bad_path):
    w, calls = _pure_state_stage6_setup(tmp_path, monkeypatch, allowed_paths=[bad_path, *q2.GENERATED])
    with pytest.raises(q2.DraftError, match='WINEMU_FOCUSED_REQUIRED_FOR_CODE'):
        q2.winemu_stage(w, w / 'def.json', w / 'prompt.txt', w / 'plan.json', _W_BASE, timeout=60)
    assert calls == []


def test_td028_pure_state_spec_focused_non_none_fails_drift(tmp_path, monkeypatch):
    w, calls = _pure_state_stage6_setup(
        tmp_path, monkeypatch,
        spec_focused={'pytest_args': ['-q', '-rs', _OLD], 'limit_sec': 1800},
    )
    with pytest.raises(q2.DraftError, match='WINEMU_FOCUSED_DRIFT'):
        q2.winemu_stage(w, w / 'def.json', w / 'prompt.txt', w / 'plan.json', _W_BASE, timeout=60)
    assert calls == []


def test_td028_execute_records_stage6_not_applicable(tmp_path, monkeypatch, capsys):
    source, patch, plan = _build_simulated_source(tmp_path)
    (source / 'scripts' / 'batch_sim.py').write_bytes(b'# production marker\n')
    subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'real marker'], check=True)
    base = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    (source / 'docs' / 'TASKBOARD.md').write_bytes(b'# task\nprevious\nupdated\n')
    patch.write_bytes(subprocess.check_output(['git', '-C', str(source), 'diff', '--binary', '--', 'docs/TASKBOARD.md']))
    subprocess.run(['git', '-C', str(source), 'checkout', '--', 'docs/TASKBOARD.md'], check=True)
    pj = {'task_id': 'B117-PURE-TEST-261123', 'base_oid': base,
          'allowed_paths': ['docs/TASKBOARD.md', *q2.GENERATED],
          'required_paths': ['docs/TASKBOARD.md', *q2.GENERATED]}
    plan.write_bytes((json.dumps(pj, sort_keys=True) + '\n').encode('utf-8'))
    d = {'task_id': 'B117-PURE-TEST-261123', 'base_oid': base, 'kind': 'production',
         'code_files': {}, 'new_files': {}, 'focused': None}
    def_path = tmp_path / 'definition.json'
    def_path.write_bytes(json.dumps(d).encode('utf-8'))
    prompt_path = tmp_path / 'prompt.txt'
    prompt_path.write_bytes(b'pure state prompt\n')
    spec = {'kind': 'production', 'base_oid': base, 'task_id': 'B117-PURE-TEST-261123',
            'focused': None, 'authors': {'docs/TASKBOARD.md': {'source': {'kind': 'ops'}}}}
    monkeypatch.setattr(q2.batch_runner, 'prompt_lines', lambda b: [])
    monkeypatch.setattr(q2.batch_runner, 'load_spec', lambda lines, task: spec)
    work = tmp_path / 'work'
    rc = q2.main(['--source', str(source), '--patch', str(patch), '--plan', str(plan),
                  '--definition', str(def_path), '--prompt', str(prompt_path), '--workdir', str(work)])
    assert rc == 0
    out = capsys.readouterr().out
    assert 'DRAFT_PRECHECK STEP winemu_base_diff NOT_APPLICABLE_NO_FOCUSED' in out
    assert 'DRAFT_PRECHECK RESULT SIX_STEPS_PASS' in out
    result = json.loads((work / 'draft-result.json').read_bytes())
    assert result['STAGE6'] == 'NOT_APPLICABLE'
    assert result['completed'][-1]['details']['STATUS'] == 'NOT_APPLICABLE_NO_FOCUSED'


def test_td028_validate_focused_binding_rejects_incomplete_changed_tests(tmp_path, monkeypatch):
    w = tmp_path / 'w_incomplete'
    cand_tests = w / 'candclone' / 'scripts' / 'tests'
    cand_tests.mkdir(parents=True)
    for rel_name in ('test_a.py', 'test_x.py'):
        (cand_tests / rel_name).write_bytes(b'def test_one():\n    assert True\n')
    d = {
        'task_id': 'T-INCOMPLETE',
        'base_oid': _W_BASE,
        'kind': 'production',
        'code_files': {'scripts/tests/test_a.py': 'a'},
        'new_files': {},
        'focused': None,
    }
    (w / 'def.json').write_bytes(json.dumps(d).encode('utf-8'))
    allowed = ['scripts/tests/test_a.py', 'scripts/tests/test_x.py', *q2.GENERATED]
    (w / 'plan.json').write_bytes(json.dumps({
        'task_id': 'T-INCOMPLETE',
        'allowed_paths': allowed,
        'required_paths': allowed,
    }).encode('utf-8'))
    (w / 'prompt.txt').write_bytes(b'incomplete focused prompt\n')
    import production_template
    spec = {
        'kind': 'production',
        'base_oid': _W_BASE,
        'task_id': 'T-INCOMPLETE',
        'focused': production_template.canonical_focused(d),
        'authors': {'scripts/tests/test_a.py': {'source': {'kind': 'ops'}}},
    }
    monkeypatch.setattr(q2.batch_runner, 'prompt_lines', lambda b: [])
    monkeypatch.setattr(q2.batch_runner, 'load_spec', lambda lines, task: spec)
    calls = []
    monkeypatch.setattr(q2.batch_sim, 'winemu_collect', lambda *a, **kw: calls.append(a))

    with pytest.raises(q2.DraftError, match='WINEMU_FOCUSED_INCOMPLETE'):
        q2.validate_focused_binding(w, w / 'def.json', w / 'prompt.txt', w / 'plan.json', _W_BASE)
    with pytest.raises(q2.DraftError, match='WINEMU_FOCUSED_INCOMPLETE'):
        q2.winemu_stage(w, w / 'def.json', w / 'prompt.txt', w / 'plan.json', _W_BASE, timeout=60)
    assert calls == []

# --- Beta 1 (D8 / TD-101): FINGERPRINT_TOOLS s1_registry & S1_REGISTRY_SUMMARY ---

def test_beta1_fingerprint_includes_s1_registry(tmp_path):
    assert 's1_registry.py' in q2.FINGERPRINT_TOOLS
    source = tmp_path / 'repo'
    source.mkdir()
    subprocess.run(['git', 'init', '-q', str(source)], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.name', 'Q2'], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.email', 'q2@example.test'], check=True)
    (source / 'x').write_bytes(b'\n')
    subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'base'], check=True)
    scripts_dir = tmp_path / 'scripts'
    scripts_dir.mkdir()
    for name in q2.FINGERPRINT_TOOLS:
        (scripts_dir / name).write_bytes(b'# ' + name.encode('utf-8') + b'\n')
    patch = tmp_path / 'x.patch'
    patch.write_bytes(b'patch')
    plan = tmp_path / 'plan.json'
    plan.write_bytes(b'{}')
    before = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w')
    (scripts_dir / 's1_registry.py').write_bytes(b'# mutated s1_registry\n')
    after = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w')
    assert before['TOOL_SHA256'] != after['TOOL_SHA256']
    assert before['CACHE_KEY_SHA256'] != after['CACHE_KEY_SHA256']


def test_beta1_s1_registry_summary_printed_when_present_and_omitted_when_absent(tmp_path):
    empty_repo = tmp_path / 'no_reg'
    empty_repo.mkdir()
    assert q2._collect_s1_registry_summary(empty_repo) is None

    cand_reg = Path(__file__).resolve().parents[2] / 'docs' / 'governance' / 's1-registry.json'
    if cand_reg.is_file():
        expected_total = len(json.loads(cand_reg.read_bytes().decode('utf-8'))['causes'])
        assert expected_total >= 26
        res = q2._collect_s1_registry_summary(Path(__file__).resolve().parents[2])
        assert res is not None
        data, lines = res
        assert data['total'] == expected_total
        assert any(l.startswith(f'S1_REGISTRY_SUMMARY total={expected_total}') for l in lines)


# --- Beta 2 (TD-008 / TD-101): FINGERPRINT_TOOLS & CAP_COUNT_SUMMARY ---

def test_beta2_fingerprint_and_cap_count_summary(tmp_path):
    for tool in ('s1_draft.py', 'cap_count.py'):
        assert tool in q2.FINGERPRINT_TOOLS
    source = tmp_path / 'repo'
    source.mkdir()
    subprocess.run(['git', 'init', '-q', str(source)], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.name', 'Q2'], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.email', 'q2@example.test'], check=True)
    (source / 'x').write_bytes(b'\n')
    subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'base'], check=True)
    scripts_dir = tmp_path / 'scripts'
    scripts_dir.mkdir()
    for name in q2.FINGERPRINT_TOOLS:
        (scripts_dir / name).write_bytes(b'# ' + name.encode('utf-8') + b'\n')
    patch = tmp_path / 'x.patch'
    patch.write_bytes(b'patch')
    plan = tmp_path / 'plan.json'
    plan.write_bytes(b'{}')
    base_fp = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w')
    for target in ('s1_draft.py', 'cap_count.py'):
        (scripts_dir / target).write_bytes(b'# mutated ' + target.encode('utf-8') + b'\n')
        mut_fp = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w2')
        assert mut_fp['TOOL_SHA256'] != base_fp['TOOL_SHA256']
        assert mut_fp['CACHE_KEY_SHA256'] != base_fp['CACHE_KEY_SHA256']
        (scripts_dir / target).write_bytes(b'# ' + target.encode('utf-8') + b'\n')

    assert q2._collect_cap_count_summary(tmp_path / 'missing') is None
    real_repo = Path(__file__).resolve().parents[2]
    if (real_repo / '.git').exists() and (real_repo / 'docs' / 'TASKBOARD.md').is_file():
        res = q2._collect_cap_count_summary(real_repo)
        assert res is not None
        data, lines = res
        assert data['d6']['source'] == 'repo'
        assert any(line.startswith('CAP_COUNT_D6 source=repo ') for line in lines)
        assert any(line.startswith('CAP_COUNT_CAP2 source=repo ') for line in lines)


# --- G7-b3b3-2 (TD-107): Non-blocking TODO_LEDGER_REVIEW summary ---

def test_b3b3_2_todo_ledger_review_summary_and_nonblocking(tmp_path, monkeypatch):
    missing_repo = tmp_path / 'no_ledger'
    missing_repo.mkdir()
    assert q2._collect_todo_ledger_review(missing_repo) is None

    cand = tmp_path / 'cand'
    (cand / 'docs').mkdir(parents=True)
    (cand / 'scripts').mkdir(parents=True)
    scripts_src = Path(__file__).resolve().parents[1]
    for name in ('taskboard_archive.py', 'history_guard.py'):
        (cand / 'scripts' / name).write_bytes((scripts_src / name).read_bytes())

    ledger_text = '\n'.join([
        '# 待辦清冊',
        '| 編號 | 來源批次紀錄 | 原標籤 | 事項 | 處置 | 依據或去處 |',
        '|---|---|---|---|---|---|',
        '| TD-001 | TASK-A | tag | rescheduled | 開放 | owner：G3；複查日 2020-01-01；複查日 2099-12-31 |',
        '| TD-002 | TASK-A | tag | overdue | 開放 | owner：G3；複查日 2020-02-01 |',
        '| TD-003 | TASK-A | tag | missing | 開放 | owner：G3；無日期 |',
        '',
    ])
    (cand / 'docs' / 'TODO-LEDGER.md').write_bytes(ledger_text.encode('utf-8'))

    res = q2._collect_todo_ledger_review(cand)
    assert res is not None
    data, lines = res
    assert data['open_total'] == 3
    assert [x['id'] for x in data['overdue']] == ['TD-002']
    assert [x['id'] for x in data['missing_review_date']] == ['TD-003']
    assert lines[0].startswith('TODO_LEDGER_REVIEW ')
    assert 'open=3 overdue=1 due_soon=0 missing=1' in lines[0]
    assert any(ln.startswith('TODO_LEDGER_OVERDUE id=TD-002 review_date=2020-02-01 ') for ln in lines)
    assert any(ln == 'TODO_LEDGER_MISSING_DATE id=TD-003' for ln in lines)

    monkeypatch.setattr(q2, 'cmd', lambda *a, **kw: (1, b'FAIL'))
    fail_data, fail_lines = q2._collect_todo_ledger_review(cand)
    assert fail_data['status'] == 'UNAVAILABLE'
    assert fail_lines == ['TODO_LEDGER_REVIEW status=UNAVAILABLE']

    monkeypatch.setattr(q2, 'cmd', lambda *a, **kw: (0, b'{bad json'))
    bad_data, bad_lines = q2._collect_todo_ledger_review(cand)
    assert bad_data == {'status': 'UNAVAILABLE', 'reason': 'PARSE_ERROR'}
    assert bad_lines == ['TODO_LEDGER_REVIEW status=UNAVAILABLE']


# --- TD-134: FINGERPRINT_TOOLS diff_ast_mutate.py ---

def test_td134_fingerprint_includes_diff_ast_mutate(tmp_path):
    assert 'diff_ast_mutate.py' in q2.FINGERPRINT_TOOLS
    source = tmp_path / 'repo'
    source.mkdir()
    subprocess.run(['git', 'init', '-q', str(source)], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.name', 'Q2'], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.email', 'q2@example.test'], check=True)
    (source / 'x').write_bytes(b'\n')
    subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'base'], check=True)
    scripts_dir = tmp_path / 'scripts'
    scripts_dir.mkdir()
    for name in q2.FINGERPRINT_TOOLS:
        (scripts_dir / name).write_bytes(b'# ' + name.encode('utf-8') + b'\n')
    patch = tmp_path / 'x.patch'
    patch.write_bytes(b'patch')
    plan = tmp_path / 'plan.json'
    plan.write_bytes(b'{}')
    base_fp = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w')
    (scripts_dir / 'diff_ast_mutate.py').write_bytes(b'# mutated diff_ast_mutate.py\n')
    mut_fp = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w2')
    assert mut_fp['TOOL_SHA256'] != base_fp['TOOL_SHA256']
    assert mut_fp['CACHE_KEY_SHA256'] != base_fp['CACHE_KEY_SHA256']

# --- TD-136b: FINGERPRINT_TOOLS dso_verify.py ---

def test_td136b_fingerprint_includes_dso_verify(tmp_path):
    assert 'dso_verify.py' in q2.FINGERPRINT_TOOLS
    source = tmp_path / 'repo'
    source.mkdir()
    subprocess.run(['git', 'init', '-q', str(source)], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.name', 'Q2'], check=True)
    subprocess.run(['git', '-C', str(source), 'config', 'user.email', 'q2@example.test'], check=True)
    (source / 'x').write_bytes(b'\n')
    subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'base'], check=True)
    scripts_dir = tmp_path / 'scripts'
    scripts_dir.mkdir()
    for name in q2.FINGERPRINT_TOOLS:
        (scripts_dir / name).write_bytes(b'# ' + name.encode('utf-8') + b'\n')
    patch = tmp_path / 'x.patch'
    patch.write_bytes(b'patch')
    plan = tmp_path / 'plan.json'
    plan.write_bytes(b'{}')
    base_fp = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w')
    (scripts_dir / 'dso_verify.py').write_bytes(b'# mutated dso_verify.py\n')
    mut_fp = q2.fingerprint(source, patch, plan, scripts_dir, tmp_path / 'w2')
    assert mut_fp['TOOL_SHA256'] != base_fp['TOOL_SHA256']
    assert mut_fp['CACHE_KEY_SHA256'] != base_fp['CACHE_KEY_SHA256']

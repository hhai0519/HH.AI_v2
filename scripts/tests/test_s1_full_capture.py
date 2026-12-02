# -*- coding: utf-8 -*-
"""G1 complete S1 evidence: real Git bundle and exact gate sidecar capture."""
import hashlib
import json
import os
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from s1_evidence import create_metadata  # noqa: E402
from s1_full_capture import create_full_capture, FullCaptureError  # noqa: E402
import gate_runner  # noqa: E402

TASK='UNIT-S1-FULL-CAPTURE-261019'


def git(root,*args):
    r=subprocess.run(['git',*args],cwd=root,capture_output=True,text=True,timeout=30)
    assert r.returncode==0,(args,r.stderr)
    return r.stdout.strip()


def fixture(root, committed=True):
    root.mkdir()
    git(root,'init','-q','-b','main');git(root,'config','user.name','Isolated Tester');git(root,'config','user.email','tests@example.invalid')
    (root/'file.txt').write_bytes(b'BASE\n')
    git(root,'add','file.txt');git(root,'commit','-qm','Base')
    base=git(root,'rev-parse','HEAD')
    git(root,'switch','-qc','batch/unit-s1-capture')
    if committed:
        (root/'file.txt').write_bytes(b'CANDIDATE\n');git(root,'add','file.txt');git(root,'commit','-qm','candidate')
    d=root/'.git'
    (d/(TASK+'-prompt.txt')).write_bytes(b'private prompt do not print\n')
    (d/(TASK+'-control.json')).write_text(json.dumps({'task_id':TASK,'halted':'postcommit:POSTCOMMIT_NONZERO','done':['preflight']}))
    (d/(TASK+'-bounded-postcommit.txt')).write_bytes(b'raw sensitive POSTCOMMIT output\n')
    gate_log = d/(TASK+'-local-gates.txt')
    code=gate_runner.run_stage(str(root),'POSTCOMMIT',[[sys.executable,'-c',"print('synthetic test gate'); raise SystemExit(5)"]],str(gate_log),timeout=30)
    assert code==5
    lines=create_metadata(root,TASK,'postcommit','POSTCOMMIT_NONZERO',validate_artifact=lambda rel:None)
    assert lines[0].startswith('S1_EVIDENCE_FILE=')
    return base


def capture(root,base):
    return create_full_capture(root,TASK,base,'batch/unit-s1-capture','postcommit','POSTCOMMIT_NONZERO',validate_artifact=lambda rel:None)


# ---- Fast unit tests (MUST precede integration tests per TD-153 (1)) ----
def _prompt_with_spec(authors_dict, task_id=TASK):
    spec = {'schema_version': 1, 'task_id': task_id, 'authors': {k: {'sha256': '0' * 64} for k in authors_dict}}
    return ('header\n<<<BEGIN BATCH_SPEC_JSON>>>\n' + json.dumps(spec) + '\n<<<END BATCH_SPEC_JSON>>>\n').encode('utf-8')


def test_fast_unit_extract_allowed_paths_and_normalize():
    import s1_full_capture as mod
    extracted = mod._extract_allowed_paths_from_prompt(_prompt_with_spec(['docs/note.md']), TASK)
    assert 'docs/note.md' in extracted
    for gen in mod.GENERATED_ALLOWED_PATHS:
        assert gen in extracted
    assert mod._extract_allowed_paths_from_prompt(b'\xff\xfe', TASK) == ()
    assert mod._extract_allowed_paths_from_prompt(b'plain text', TASK) == ()
    assert mod._extract_allowed_paths_from_prompt(b'<<<BEGIN BATCH_SPEC_JSON>>>', TASK) == ()
    assert mod._extract_allowed_paths_from_prompt(b'<<<END BATCH_SPEC_JSON>>>', TASK) == ()
    assert mod._extract_allowed_paths_from_prompt(
        b'<<<BEGIN BATCH_SPEC_JSON>>>\n<<<BEGIN BATCH_SPEC_JSON>>>\n{"task_id": "UNIT-S1-FULL-CAPTURE-261019", "authors": {}}\n<<<END BATCH_SPEC_JSON>>>',
        TASK,
    ) == ()
    assert mod._extract_allowed_paths_from_prompt(
        b'<<<BEGIN BATCH_SPEC_JSON>>>\n{"task_id": "UNIT-S1-FULL-CAPTURE-261019", "authors": {}}\n<<<END BATCH_SPEC_JSON>>>\n<<<END BATCH_SPEC_JSON>>>',
        TASK,
    ) == ()
    assert mod._extract_allowed_paths_from_prompt(b'<<<BEGIN BATCH_SPEC_JSON>>>\n{bad}\n<<<END BATCH_SPEC_JSON>>>', TASK) == ()
    assert mod._extract_allowed_paths_from_prompt(
        b'<<<END BATCH_SPEC_JSON>>>\n{"task_id": "UNIT-S1-FULL-CAPTURE-261019", "authors": {}}\n<<<BEGIN BATCH_SPEC_JSON>>>',
        TASK,
    ) == ()
    assert mod._extract_allowed_paths_from_prompt(b'<<<BEGIN BATCH_SPEC_JSON>>>\n[1, 2]\n<<<END BATCH_SPEC_JSON>>>', TASK) == ()
    assert mod._extract_allowed_paths_from_prompt(_prompt_with_spec(['a.py'], task_id='OTHER-TASK'), TASK) == ()
    dup = b'<<<BEGIN BATCH_SPEC_JSON>>>\n{"task_id": "UNIT-S1-FULL-CAPTURE-261019", "task_id": "UNIT-S1-FULL-CAPTURE-261019"}\n<<<END BATCH_SPEC_JSON>>>'
    assert mod._extract_allowed_paths_from_prompt(dup, TASK) == ()
    assert mod._extract_allowed_paths_from_prompt(
        ('<<<BEGIN BATCH_SPEC_JSON>>>\n' + json.dumps({'task_id': TASK, 'authors': ['bad']}) + '\n<<<END BATCH_SPEC_JSON>>>').encode(), TASK
    ) == ()

    norm = mod._normalize_allowlist(['docs/note.md', 'docs/dir/', 'a\x00b', '', '/', '/abs', 'C:drive', 'a\\b', '.git/x', '.GIT/y', './x', 'docs/../evil', 'docs//x', 123])
    assert norm == ('docs/dir/', 'docs/note.md')
    assert mod._normalize_allowlist(None) == ()
    assert mod._normalize_allowlist(()) == ()
    assert mod._path_in_allowlist('docs/note.md', norm)
    assert mod._path_in_allowlist('docs/dir/sub.md', norm)
    assert not mod._path_in_allowlist('docs/dir2/sub.md', norm)
    assert not mod._path_in_allowlist('docs/other.md', norm)


def test_fast_unit_forbidden_path_each_rule_isolated():
    import s1_full_capture as mod
    assert mod._is_forbidden_untracked_path('.git/config')
    assert mod._is_forbidden_untracked_path('docs/.git/hooks/pre-commit')
    assert mod._is_forbidden_untracked_path('docs/.env.example')
    assert mod._is_forbidden_untracked_path('docs/sub.pem')
    assert mod._is_forbidden_untracked_path('docs/priv.key')
    assert mod._is_forbidden_untracked_path('docs/credentials.txt')
    assert mod._is_forbidden_untracked_path('docs/my_secret_note.txt')
    assert mod._is_forbidden_untracked_path('docs/sub/secret_note.txt')
    assert mod._is_forbidden_untracked_path('docs/id_rsa')
    assert mod._is_forbidden_untracked_path('docs/my_cookies.txt')
    assert not mod._is_forbidden_untracked_path('docs/clean_note.md')


def test_fast_unit_read_safe_untracked_file_boundaries(tmp_path, monkeypatch):
    import s1_full_capture as mod
    root = tmp_path / 'repo'
    (root / 'docs').mkdir(parents=True)
    f = root / 'docs' / 'ok.txt'
    f.write_bytes(b'abc')
    (root / 'docs' / 'other.txt').write_bytes(b'xyz')
    # Fail-fast validation must reject without invoking lstat
    lstat_calls = [0]
    orig_lstat = Path.lstat
    def counting_lstat(self, *a, **kw):
        lstat_calls[0] += 1
        raise AssertionError('lstat should not be called: ' + str(self))
    monkeypatch.setattr(Path, 'lstat', counting_lstat)
    for bad_rel in ('bad\x00name', 'docs\\ok.txt', '/etc/passwd', 'docs/../ok.txt', 'docs/./ok.txt', ''):
        assert mod._read_safe_untracked_file(root, bad_rel, 100) is None
    assert lstat_calls[0] == 0
    monkeypatch.undo()
    if os.name != 'nt':
        (root / 'a\\b').write_bytes(b'x')
        assert mod._read_safe_untracked_file(root, 'a\\b', 100) is None
    assert mod._read_safe_untracked_file(root, 'docs/missing.txt', 100) is None
    assert mod._read_safe_untracked_file(root, 'docs', 100) is None
    opened_oversize = [0]
    orig_os_open = os.open
    def no_open_oversize(*a, **kw):
        opened_oversize[0] += 1
        return orig_os_open(*a, **kw)
    monkeypatch.setattr(os, 'open', no_open_oversize)
    assert mod._read_safe_untracked_file(root, 'docs/ok.txt', 2) is None
    assert opened_oversize[0] == 0
    monkeypatch.undo()
    assert mod._read_safe_untracked_file(root, 'docs/ok.txt', 3) == b'abc'
    (root / 'notadir').write_bytes(b'x')
    assert mod._read_safe_untracked_file(root, 'notadir/child.txt', 100) is None

    # Mock lstat checks: nlink=2, S_IFLNK on dir/file, WIN_REPARSE_ATTR on dir/file
    class ReparseStat:
        def __init__(self, st, attr):
            self.st_mode = st.st_mode
            self.st_nlink = st.st_nlink
            self.st_size = st.st_size
            self.st_dev = st.st_dev
            self.st_ino = st.st_ino
            self.st_file_attributes = attr
    for target_name, kind in (('ok.txt', 'nlink2'), ('docs', 'symlink'), ('ok.txt', 'symlink'), ('docs', 'reparse'), ('ok.txt', 'reparse')):
        def fake_lstat(self, _orig=orig_lstat, _t=target_name, _k=kind):
            st = _orig(self)
            if self.name == _t:
                if _k == 'nlink2':
                    return os.stat_result((st.st_mode, st.st_ino, st.st_dev, 2, st.st_uid, st.st_gid, st.st_size, st.st_atime, st.st_mtime, st.st_ctime))
                if _k == 'symlink':
                    return os.stat_result((stat.S_IFLNK | 0o777, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, st.st_size, st.st_atime, st.st_mtime, st.st_ctime))
                if _k == 'reparse':
                    return ReparseStat(st, getattr(st, 'st_file_attributes', 0) | mod.WIN_REPARSE_ATTR)
            return st
        monkeypatch.setattr(Path, 'lstat', fake_lstat)
        assert mod._read_safe_untracked_file(root, 'docs/ok.txt', 100) is None
        monkeypatch.undo()
    for good_attr in (None, 0x20):
        monkeypatch.setattr(Path, 'lstat', lambda self, _orig=orig_lstat, _a=good_attr: ReparseStat(_orig(self), _a) if self.name == 'ok.txt' else _orig(self))
        assert mod._read_safe_untracked_file(root, 'docs/ok.txt', 100) == b'abc'
        monkeypatch.undo()

    # realpath outside root and inside root at wrong relative path
    orig_realpath = os.path.realpath
    monkeypatch.setattr(os.path, 'realpath', lambda p: str(tmp_path / 'escaped') if str(p).endswith('ok.txt') else orig_realpath(p))
    assert mod._read_safe_untracked_file(root, 'docs/ok.txt', 100) is None
    monkeypatch.undo()
    monkeypatch.setattr(os.path, 'realpath', lambda p: orig_realpath(str(root / 'docs' / 'other.txt')) if str(p).endswith('ok.txt') else orig_realpath(p))
    assert mod._read_safe_untracked_file(root, 'docs/ok.txt', 100) is None
    monkeypatch.undo()

    # fstat swap/drift guards: non-regular, nlink=2, ino mismatch, 2nd fstat size drift, and short-read len(data)!=st_size
    real_fstat = os.fstat
    for fkind in ('not_reg', 'nlink2', 'ino_swap', 'size_drift'):
        fcalls = [0]
        def bad_fstat(fd, _fk=fkind, _calls=fcalls):
            st = real_fstat(fd)
            _calls[0] += 1
            if _calls[0] == 1:
                if _fk == 'not_reg':
                    return os.stat_result((stat.S_IFDIR | 0o755, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, st.st_size, st.st_atime, st.st_mtime, st.st_ctime))
                if _fk == 'nlink2':
                    return os.stat_result((st.st_mode, st.st_ino, st.st_dev, 2, st.st_uid, st.st_gid, st.st_size, st.st_atime, st.st_mtime, st.st_ctime))
                if _fk == 'ino_swap':
                    return os.stat_result((st.st_mode, st.st_ino + 1, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, st.st_size, st.st_atime, st.st_mtime, st.st_ctime))
            if _calls[0] == 2 and _fk == 'size_drift':
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, st.st_size + 1, st.st_atime, st.st_mtime, st.st_ctime))
            return st
        monkeypatch.setattr(os, 'fstat', bad_fstat)
        assert mod._read_safe_untracked_file(root, 'docs/ok.txt', 100) is None
        monkeypatch.undo()

    # Short read: lstat & both fstat report st_size=5 on 3-byte file
    monkeypatch.setattr(Path, 'lstat', lambda self, _o=orig_lstat: (lambda st: os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, 5 if self.name == 'ok.txt' else st.st_size, st.st_atime, st.st_mtime, st.st_ctime)))(_o(self)))
    monkeypatch.setattr(os, 'fstat', lambda fd: (lambda st: os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, 5, st.st_atime, st.st_mtime, st.st_ctime)))(real_fstat(fd)))
    assert mod._read_safe_untracked_file(root, 'docs/ok.txt', 100) is None
    monkeypatch.undo()


def test_fast_unit_collect_untracked_files_caps_and_zip(tmp_path, monkeypatch):
    import io
    import s1_full_capture as mod
    root = tmp_path / 'repo'
    (root / 'docs').mkdir(parents=True)
    assert mod._collect_untracked_files(root, TASK, b'', ('docs/',)) == ({}, None, None)
    assert mod._collect_untracked_files(root, TASK, b'\x00', ('docs/',)) == ({}, None, None)
    assert mod._collect_untracked_files(root, TASK, b'\xff\xfe\x00', ('docs/',))[0]['untracked_reason'] == 'INVALID_PATH'

    monkeypatch.setattr(mod, 'MAX_UNTRACKED_FILES', 2)
    (root / 'docs' / 'a.txt').write_bytes(b'12345')
    (root / 'docs' / 'b.txt').write_bytes(b'67890')
    (root / 'docs' / 'c.txt').write_bytes(b'z')
    assert mod._collect_untracked_files(root, TASK, b'docs/a.txt\x00docs/b.txt\x00docs/c.txt\x00', ('docs/',))[0]['untracked_reason'] == 'FILE_COUNT_EXCEEDED'
    # Exact file count cap + exact total byte cap succeeds and creates deterministic ZIP + SHA256SUMS.txt
    monkeypatch.setattr(mod, 'MAX_UNTRACKED_TOTAL_BYTES', 10)
    u_meta, u_name, u_bytes = mod._collect_untracked_files(root, TASK, b'docs/b.txt\x00docs/a.txt\x00', ('docs/',))
    assert u_meta['untracked_state'] == 'COLLECTED'
    assert u_meta['untracked_count'] == 2 and u_meta['untracked_total_bytes'] == 10
    assert u_name == TASK + '-s1-untracked.zip'
    with zipfile.ZipFile(io.BytesIO(u_bytes)) as zf:
        assert zf.namelist() == ['SHA256SUMS.txt', 'docs/a.txt', 'docs/b.txt']
        assert zf.read('docs/a.txt') == b'12345' and zf.read('docs/b.txt') == b'67890'
        expected_manifest = (
            hashlib.sha256(b'12345').hexdigest() + '  docs/a.txt\n'
            + hashlib.sha256(b'67890').hexdigest() + '  docs/b.txt\n'
        ).encode('utf-8')
        assert zf.read('SHA256SUMS.txt') == expected_manifest
    monkeypatch.setattr(mod, 'MAX_UNTRACKED_FILES', 3)
    assert mod._collect_untracked_files(root, TASK, b'docs/a.txt\x00docs/b.txt\x00docs/c.txt\x00', ('docs/',))[0]['untracked_reason'] == 'TOTAL_SIZE_EXCEEDED'

    # Forbidden, outside allowlist, unsafe/missing, and secret content branches
    assert mod._collect_untracked_files(root, TASK, b'docs/.env\x00', ('docs/',))[0]['untracked_reason'] == 'FORBIDDEN_PATH'
    assert mod._collect_untracked_files(root, TASK, b'docs/a.txt\x00', ('other/',))[0]['untracked_reason'] == 'OUTSIDE_ALLOWLIST'
    assert mod._collect_untracked_files(root, TASK, b'docs/missing.txt\x00', ('docs/',))[0]['untracked_reason'] == 'UNSAFE_OR_OVERSIZED'
    monkeypatch.setattr(mod, 'MAX_UNTRACKED_TOTAL_BYTES', 4096)
    tok = 'ghp_' + ('Ab12Cd34' * 4) + 'Xy90'
    (root / 'docs' / 'sec_content.txt').write_bytes(f'token={tok}\n'.encode('utf-8'))
    with pytest.raises(FullCaptureError, match='S1_CAPTURE_UNTRACKED_SECRET_BLOCKED'):
        mod._collect_untracked_files(root, TASK, b'docs/sec_content.txt\x00', ('docs/',))


def test_fast_unit_snapshot_and_prompt_allowlist_wiring(tmp_path, monkeypatch):
    import s1_full_capture as mod
    root = tmp_path / 'repo'
    (root / 'docs').mkdir(parents=True)
    (root / 'docs' / 'ok.txt').write_bytes(b'hello')
    base = '1' * 40
    head = '2' * 40
    untracked_val = [b'']
    def fake_git(_repo, *args, binary=False):
        if args[:2] == ('rev-parse', '--verify'):
            return base if args[2] == 'HEAD^' else head
        if args[:2] == ('symbolic-ref', '--quiet'):
            return 'batch/unit-s1-capture'
        if args[:1] == ('ls-files',) and '--others' in args:
            return untracked_val[0]
        return b''
    monkeypatch.setattr(mod, '_git', fake_git)
    meta_empty, bin_empty = mod._snapshot(root, TASK, base, 'batch/unit-s1-capture', allowed_paths=('docs/ok.txt',))
    assert 'untracked_state' not in meta_empty and (TASK + '-s1-untracked.zip') not in bin_empty
    untracked_val[0] = b'docs/ok.txt\x00'
    meta_full, bin_full = mod._snapshot(root, TASK, base, 'batch/unit-s1-capture', allowed_paths=('docs/ok.txt',))
    assert meta_full['untracked_state'] == 'COLLECTED' and meta_full['untracked_count'] == 1
    assert (TASK + '-s1-untracked.zip') in bin_full
    snap_json = json.loads(bin_full['git-snapshot.json'].decode('ascii'))
    assert snap_json['untracked_state'] == 'COLLECTED' and snap_json['untracked_count'] == 1


def test_valid_full_bundle_and_archive_roundtrip(tmp_path):
    root=tmp_path/'repo';base=fixture(root)
    result=capture(root,base)
    assert len(result)==3 and result[0].startswith('S1_FULL_CAPTURE_FILE=')
    assert 'raw sensitive' not in str(result) and 'private prompt' not in str(result)
    card=json.loads(result[2].split('=',1)[1]);assert card['complete_capture'] is True
    assert card['base_oid']==base and card['head_oid']==git(root,'rev-parse','HEAD')
    archive=root/'.git'/card['archive_file']
    assert hashlib.sha256(archive.read_bytes()).hexdigest()==card['archive_sha256']
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
        assert z.read(TASK+'-bounded-postcommit.txt')==b'raw sensitive POSTCOMMIT output\n'
        assert z.read(TASK+'-prompt.txt').startswith(b'private prompt')
        manifest=z.read('SHA256SUMS.txt').decode('ascii')
        for line in manifest.splitlines():
            h,name=line.split('  ')
            assert hashlib.sha256(z.read(name)).hexdigest()==h
        bundle=root/'.git'/card['bundle_file']
        assert z.read(card['bundle_file'])==bundle.read_bytes()
        assert git(root,'bundle','list-heads',str(bundle)).startswith(card['head_oid'])


def test_bundle_imported_in_fresh_bare_repository(tmp_path):
    root=tmp_path/'repo';base=fixture(root)
    card=json.loads(capture(root,base)[2].split('=',1)[1])
    bundle=root/'.git'/card['bundle_file']
    bare=tmp_path/'fresh.git';subprocess.run(['git','init','-q','--bare',str(bare)],check=True)
    p=subprocess.run(['git','-C',str(bare),'fetch',str(bundle),'HEAD:refs/heads/captured'],capture_output=True,text=True)
    assert p.returncode==0,p.stderr
    assert subprocess.check_output(['git','-C',str(bare),'rev-parse','refs/heads/captured'],text=True).strip()==card['head_oid']


def test_final_zip_byte_mutation_cancels_full_ready(tmp_path,monkeypatch):
    root=tmp_path/'repo';base=fixture(root)
    import s1_full_capture as mod
    original=mod._create_once
    def drift(git_dir,name,data):
        result=original(git_dir,name,data)
        target=git_dir/(TASK+'-s1-full-capture.zip')
        with target.open('ab') as f:f.write(b'UNEXPECTED')
        return result
    monkeypatch.setattr(mod,'_create_once',drift)
    with pytest.raises(FullCaptureError,match='FINAL_BYTES_DRIFT'):
        capture(root,base)
    assert (root/'.git'/(TASK+'-control.json')).exists()


@pytest.mark.parametrize('target', ['json','manifest'])
def test_stale_metadata_never_promotes_to_full_ready(tmp_path,target):
    root=tmp_path/'repo';base=fixture(root);d=root/'.git'
    if target=='manifest':
        path=d/(TASK+'-s1-SHA256SUMS.txt');raw=path.read_bytes()
        path.write_bytes((b'0' if raw[:1]!=b'0' else b'1')+raw[1:])
    else:
        path=d/(TASK+'-s1-evidence.json')
        obj=json.loads(path.read_text());obj['files'][0]['sha256']='0'*64
        path.write_text(json.dumps(obj)+'\n')
    with pytest.raises(FullCaptureError,match='METADATA_'):
        capture(root,base)
    assert not (d/(TASK+'-s1-full-capture.zip')).exists()


def test_no_unpublished_commit_must_not_claim_complete(tmp_path):
    root=tmp_path/'repo';base=fixture(root,committed=False)
    assert capture(root,base)==['S1_FULL_CAPTURE_STATUS=INCOMPLETE_NO_UNPUBLISHED_COMMIT']
    assert not (root/'.git'/(TASK+'-s1-full-capture.zip')).exists()


def test_missing_gate_log_never_full_ready(tmp_path):
    root=tmp_path/'repo';base=fixture(root);d=root/'.git'
    (d/(TASK+'-local-gates.txt')).unlink()
    assert capture(root,base)==['S1_FULL_CAPTURE_STATUS=INCOMPLETE_GATE_LOG']
    assert not (d/(TASK+'-s1-full-capture.zip')).exists()


def test_gate_log_raw_sidecar_is_included_exactly(tmp_path):
    root=tmp_path/'repo';base=fixture(root);d=root/'.git'
    side=TASK+'-local-gates.txt.postcommit-run1-gate1.raw'
    assert (d/side).is_file()
    expected=(d/side).read_bytes()
    r=capture(root,base);card=json.loads(r[2].split('=',1)[1]);assert r[0].startswith('S1_FULL_CAPTURE_FILE=')
    with zipfile.ZipFile(d/card['archive_file']) as z:assert z.read(side)==expected


def test_missing_gate_sidecar_fails_closed_with_no_full_ready(tmp_path):
    root=tmp_path/'repo';base=fixture(root);d=root/'.git'
    original=(d/(TASK+'-local-gates.txt')).read_text()
    (d/(TASK+'-local-gates.txt')).write_text(original.replace('RAW_EVIDENCE_FILE: ', 'RAW_EVIDENCE_FILE: WRONG-',1))
    with pytest.raises(FullCaptureError,match='SIDECAR_INVALID'):capture(root,base)
    assert not (d/(TASK+'-s1-full-capture.zip')).exists()


def test_invalid_raw_sidecar_name_rejected_before_reads(tmp_path):
    root=tmp_path/'repo';base=fixture(root);d=root/'.git'
    (d/(TASK+'-local-gates.txt')).write_text('RAW_EVIDENCE_FILE: ../../outside.txt\n')
    with pytest.raises(FullCaptureError,match='SIDECAR_INVALID'):capture(root,base)
    assert not (d/(TASK+'-s1-full-capture.zip')).exists()


def test_branch_mismatch_never_claims_full_ready(tmp_path):
    root=tmp_path/'repo';base=fixture(root)
    with pytest.raises(FullCaptureError,match='IDENTITY_UNSAFE'):
        create_full_capture(root,TASK,base,'batch/foreign','postcommit','POSTCOMMIT_NONZERO',validate_artifact=lambda _:None)


def test_untracked_files_never_claim_full_snapshot(tmp_path):
    root=tmp_path/'repo';base=fixture(root)
    (root/'untracked-secret.txt').write_text('private')
    assert capture(root,base)==['S1_FULL_CAPTURE_STATUS=INCOMPLETE_UNTRACKED_FILES']


def test_rerun_does_not_overwrite_bundle_or_original(tmp_path):
    root=tmp_path/'repo';base=fixture(root);first=capture(root,base)
    archive=first[0];d=root/'.git';raw=(d/(TASK+'-s1-full-capture.zip')).read_bytes()
    with pytest.raises(FullCaptureError,match='BUNDLE_EXISTS'):capture(root,base)
    assert (d/(TASK+'-s1-full-capture.zip')).read_bytes()==raw
    assert (d/(TASK+'-control.json')).is_file()


def test_wrapper_does_not_hide_original_halt(tmp_path,capsys):
    import batch_runner
    class B:
        def __init__(self,root,base):self.root=str(root);self.task_id=TASK;self.spec={'base_oid':base,'branch':'batch/unit-s1-capture'}
        def artifact(self,suffix):return '.git/'+self.task_id+'-'+suffix
    root=tmp_path/'repo';base=fixture(root,committed=False)
    batch_runner.report_halt(batch_runner.Halt('POSTCOMMIT_NONZERO'),'postcommit')
    batch_runner.report_s1_full_capture(B(root,base),'postcommit',batch_runner.Halt('POSTCOMMIT_NONZERO'))
    ls=capsys.readouterr().out.splitlines()
    assert ls[-2:]==['S1 POSTCOMMIT_NONZERO | step postcommit','S1_FULL_CAPTURE_STATUS=INCOMPLETE_NO_UNPUBLISHED_COMMIT']


def test_empty_native_gate_log_must_not_claim_full(tmp_path):
    root=tmp_path/'repo';base=fixture(root);d=root/'.git'
    (d/(TASK+'-local-gates.txt')).write_bytes(b'')
    assert capture(root,base)==['S1_FULL_CAPTURE_STATUS=INCOMPLETE_GATE_EVIDENCE']


def test_current_stage_bounded_missing_even_honest_receipt_never_full(tmp_path):
    root=tmp_path/'repo';base=fixture(root);d=root/'.git'
    (d/(TASK+'-bounded-postcommit.txt')).unlink()
    for nm in (TASK+'-s1-evidence.json', TASK+'-s1-SHA256SUMS.txt'):
        (d/nm).unlink()
    create_metadata(root,TASK,'postcommit','POSTCOMMIT_NONZERO',validate_artifact=lambda _:None)
    assert capture(root,base)==['S1_FULL_CAPTURE_STATUS=INCOMPLETE_GATE_EVIDENCE']


def test_peer_created_bundle_after_precheck_is_not_overwritten(tmp_path, monkeypatch):
    root=tmp_path/'repo';base=fixture(root);d=root/'.git'
    import s1_full_capture as mod
    actual=mod._git
    sentinel=b'EXISTING_EVIDENCE_DO_NOT_REPLACE\n'
    created=[False]
    def raced(repo,*args,**kwargs):
        result=actual(repo,*args,**kwargs)
        if args[:2]==('bundle','create') and not created[0]:
            with (d/(TASK+'-s1-unpublished.bundle')).open('xb') as f:f.write(sentinel)
            created[0]=True
        return result
    monkeypatch.setattr(mod,'_git',raced)
    with pytest.raises(FullCaptureError,match='BUNDLE_EXISTS'):
        capture(root,base)
    assert created==[True]
    assert (d/(TASK+'-s1-unpublished.bundle')).read_bytes()==sentinel
    assert not (d/(TASK+'-s1-full-capture.zip')).exists()


def test_bundle_mutation_between_verify_and_bytes_cancels_ready(tmp_path, monkeypatch):
    root=tmp_path/'repo';base=fixture(root)
    import s1_full_capture as mod
    actual=mod._git
    injected=[False]
    def raced(repo,*args,**kwargs):
        result=actual(repo,*args,**kwargs)
        if args[:2]==('bundle','list-heads') and not injected[0]:
            Path(args[2]).write_bytes(b'INVALID_BUNDLE_AFTER_VERIFY\n')
            injected[0]=True
        return result
    monkeypatch.setattr(mod,'_git',raced)
    with pytest.raises(FullCaptureError,match='BUNDLE_SOURCE_DRIFT'):
        capture(root,base)
    assert injected==[True]


def test_worktree_modification_between_status_and_diff_cancels_ready(tmp_path,monkeypatch):
    root=tmp_path/'repo';base=fixture(root)
    import s1_full_capture as mod
    actual=mod._git;injected=[False]
    def raced(repo,*args,**kwargs):
        result=actual(repo,*args,**kwargs)
        if args[:1]==('status',) and not injected[0]:
            (root/'file.txt').write_bytes(b'CONCURRENT_WORKTREE_DRIFT\n')
            injected[0]=True
        return result
    monkeypatch.setattr(mod,'_git',raced)
    with pytest.raises(FullCaptureError,match='GIT_DRIFT'):
        capture(root,base)
    assert injected==[True]


def test_untracked_added_after_first_read_cancels_ready(tmp_path,monkeypatch):
    root=tmp_path/'repo';base=fixture(root)
    import s1_full_capture as mod
    actual=mod._git;injected=[False]
    def raced(repo,*args,**kwargs):
        result=actual(repo,*args,**kwargs)
        if args[:1]==('ls-files',) and '--others' in args and not injected[0]:
            (root/'concurrent-untracked.txt').write_bytes(b'NOT_IN_SNAPSHOT\n')
            injected[0]=True
        return result
    monkeypatch.setattr(mod,'_git',raced)
    with pytest.raises(FullCaptureError,match='GIT_DRIFT'):
        capture(root,base)
    assert injected==[True]


def test_final_bundle_mutation_between_card_and_ready_rejected(tmp_path,monkeypatch):
    root=tmp_path/'repo';base=fixture(root);d=root/'.git'
    import s1_full_capture as mod
    actual=mod._create_once
    def raced(git_dir,name,raw):
        result=actual(git_dir,name,raw)
        (d/(TASK+'-s1-unpublished.bundle')).write_bytes(b'INVALID_AFTER_CARD\n')
        return result
    monkeypatch.setattr(mod,'_create_once',raced)
    with pytest.raises(FullCaptureError,match='FINAL_BYTES_DRIFT'):
        capture(root,base)


def test_gate_log_truncated_producer_record_not_complete(tmp_path):
    root=tmp_path/'repo';base=fixture(root);d=root/'.git'
    f=d/(TASK+'-local-gates.txt');b=f.read_bytes()
    f.write_bytes(b.split(b'EXIT_CODE:')[0])
    assert capture(root,base)==['S1_FULL_CAPTURE_STATUS=INCOMPLETE_GATE_EVIDENCE']


def test_git_index_changes_between_collects_cancel_full(tmp_path,monkeypatch):
    root=tmp_path/'repo';base=fixture(root)
    import s1_full_capture as mod
    actual=mod._git;injected=[False]
    def raced(repo,*args,**kwargs):
        result=actual(repo,*args,**kwargs)
        if args[:2]==('ls-files','--stage') and not injected[0]:
            (root/'file.txt').write_bytes(b'CONCURRENT_INDEX_DRIFT\n')
            git(root,'add','file.txt')
            injected[0]=True
        return result
    monkeypatch.setattr(mod,'_git',raced)
    with pytest.raises(FullCaptureError,match='GIT_DRIFT'):
        capture(root,base)
    assert injected==[True]


def test_bundle_scratch_only_under_own_git_and_self_cleanup(tmp_path, monkeypatch):
    root=tmp_path/'repo';base=fixture(root)
    import s1_full_capture as mod
    actual=mod.tempfile.TemporaryDirectory
    observed=[]
    def constrained(*args, **kwargs):
        assert Path(kwargs['dir']).resolve() == (root/'.git').resolve()
        result=actual(*args, **kwargs)
        observed.append(Path(result.name))
        return result
    monkeypatch.setattr(mod.tempfile,'TemporaryDirectory',constrained)
    result=capture(root,base)
    assert result[0].startswith('S1_FULL_CAPTURE_FILE=')
    assert len(observed)==1
    assert not observed[0].exists()


def _fixture_push(root):
    base=fixture(root)
    d=root/'.git'
    for stage in ('PRECOMMIT','STAGED'):
        command=[[sys.executable,'-c',"print('native producer gate')"]]
        assert gate_runner.run_stage(str(root),stage,command,str(d/(TASK+'-local-gates.txt')),timeout=30)==0
        (d/(TASK+'-bounded-'+stage.lower()+'.txt')).write_bytes(b'native bounded '+stage.encode('ascii')+b'\n')
    (d/(TASK+'-control.json')).write_text(json.dumps({'task_id':TASK,'halted':'push:PUSH_FAILED','done':['preflight','precommit','stage','postcommit']}))
    for name in (TASK+'-s1-evidence.json',TASK+'-s1-SHA256SUMS.txt'):
        (d/name).unlink()
    create_metadata(root,TASK,'push','PUSH_FAILED',validate_artifact=lambda _:None)
    return base


def test_push_failure_uses_native_prior_gate_producers_without_fictitious_bounded_push(tmp_path):
    root=tmp_path/'repo';base=_fixture_push(root)
    result=create_full_capture(root,TASK,base,'batch/unit-s1-capture','push','PUSH_FAILED',validate_artifact=lambda _:None)
    assert result[0].startswith('S1_FULL_CAPTURE_FILE=')
    card=json.loads(result[2].split('=',1)[1])
    with zipfile.ZipFile(root/'.git'/card['archive_file']) as z:
        assert TASK+'-bounded-push.txt' not in z.namelist()
        for stage in ('precommit','staged','postcommit'):
            assert TASK+'-bounded-'+stage+'.txt' in z.namelist()


def test_push_missing_real_prior_bounded_is_incomplete(tmp_path):
    root=tmp_path/'repo';base=_fixture_push(root)
    (root/'.git'/(TASK+'-bounded-staged.txt')).unlink()
    # Honest metadata must be reconstructed when a producer output is absent.
    for name in (TASK+'-s1-evidence.json',TASK+'-s1-SHA256SUMS.txt'):
        (root/'.git'/name).unlink()
    create_metadata(root,TASK,'push','PUSH_FAILED',validate_artifact=lambda _:None)
    assert create_full_capture(root,TASK,base,'batch/unit-s1-capture','push','PUSH_FAILED',validate_artifact=lambda _:None)==['S1_FULL_CAPTURE_STATUS=INCOMPLETE_GATE_EVIDENCE']


@pytest.mark.parametrize('stage,code', [
    ('precommit','PRECOMMIT_GATE_TIMEOUT'),
    ('staged','STAGED_GATE_TIMEOUT'),
    ('postcommit','POSTCOMMIT_GATE_TIMEOUT'),
])
def test_r3_timeout_without_native_gate_log_is_explicitly_incomplete(tmp_path,stage,code):
    root=tmp_path/'repo';base=fixture(root);d=root/'.git'
    # The original receipt must be recomputed, never fabricated, after changing
    # the halted stage/code. All fixtures are disposable scratch repositories.
    (d/(TASK+'-control.json')).write_text(json.dumps({'task_id':TASK,'halted':stage+':'+code,'done':['preflight']}))
    (d/(TASK+'-bounded-'+stage+'.txt')).write_bytes(b'GATE_RUNNER FAIL stage='+stage.upper().encode()+b'\n')
    for nm in (TASK+'-s1-evidence.json',TASK+'-s1-SHA256SUMS.txt',TASK+'-local-gates.txt'):
        (d/nm).unlink(missing_ok=True)
    create_metadata(root,TASK,stage,code,validate_artifact=lambda rel:None)
    assert create_full_capture(root,TASK,base,'batch/unit-s1-capture',stage,code,validate_artifact=lambda rel:None)==['S1_FULL_CAPTURE_STATUS=INCOMPLETE_GATE_LOG']


def test_r3_real_timeout_log_keeps_s1_gate_grammar(tmp_path):
    import s1_full_capture as mod
    root=tmp_path/'repo';base=fixture(root);d=root/'.git'
    gates=[[sys.executable,'-c',"import time;time.sleep(3)"]]
    gate_path=d/(TASK+'-local-gates.txt')
    gate_path.unlink()
    (d/(TASK+'-local-gates.txt.postcommit-run1-gate1.raw')).unlink()
    assert gate_runner.run_stage(str(root),'POSTCOMMIT',gates,str(gate_path),timeout=1)==gate_runner.GATE_TIMEOUT_EXIT_CODE
    name=TASK+'-local-gates.txt.postcommit-run1-gate1.raw'
    files={TASK+'-local-gates.txt':gate_path.read_bytes(),name:(d/name).read_bytes(),TASK+'-bounded-postcommit.txt':b'GATE_RUNNER FAIL stage=POSTCOMMIT\n'}
    mod._validate_gate_log(TASK,files,'postcommit','POSTCOMMIT_GATE_TIMEOUT')
    assert b'ELAPSED_SEC' not in files[TASK+'-local-gates.txt']
    # Corrupted extension to the canonical grammar fails closed.
    files[TASK+'-local-gates.txt']=files[TASK+'-local-gates.txt'].replace(b'EXIT_CODE: TIMEOUT',b'ELAPSED_SEC: 1.0\nEXIT_CODE: TIMEOUT')
    with pytest.raises(FullCaptureError):mod._validate_gate_log(TASK,files,'postcommit','POSTCOMMIT_GATE_TIMEOUT')


def test_untracked_allowed_files_collected_in_nested_zip_and_drift_checked(tmp_path, monkeypatch):
    import io
    root = tmp_path / 'repo'
    base = fixture(root)
    allowed_1 = 'docs/note.md'
    allowed_2 = 'scripts/tests/test_extra.py'
    (root / 'docs').mkdir(parents=True)
    (root / 'scripts' / 'tests').mkdir(parents=True)
    (root / allowed_1).write_bytes(b'# clean note\n')
    (root / allowed_2).write_bytes(b'def test_clean():\n    assert True\n')
    (root / '.git' / (TASK + '-prompt.txt')).write_bytes(_prompt_with_spec([allowed_1, allowed_2]))
    for nm in (TASK + '-s1-evidence.json', TASK + '-s1-SHA256SUMS.txt'):
        (root / '.git' / nm).unlink()
    create_metadata(root, TASK, 'postcommit', 'POSTCOMMIT_NONZERO', validate_artifact=lambda _: None)

    result = capture(root, base)
    assert result[0].startswith('S1_FULL_CAPTURE_FILE=')
    card = json.loads(result[2].split('=', 1)[1])
    with zipfile.ZipFile(root / '.git' / card['archive_file']) as outer:
        snap = json.loads(outer.read('git-snapshot.json').decode('ascii'))
        assert snap['untracked_state'] == 'COLLECTED'
        assert snap['untracked_archive'] == TASK + '-s1-untracked.zip'
        assert snap['untracked_count'] == 2
        inner_raw = outer.read(TASK + '-s1-untracked.zip')
        assert hashlib.sha256(inner_raw).hexdigest() == snap['untracked_sha256']
        with zipfile.ZipFile(io.BytesIO(inner_raw)) as inner:
            assert inner.read(allowed_1) == b'# clean note\n'
            assert inner.read(allowed_2) == b'def test_clean():\n    assert True\n'
            sums = inner.read('SHA256SUMS.txt').decode('utf-8').splitlines()
            assert len(sums) == 2

    # Drift test: tamper allowed untracked file content between snapshots
    import s1_full_capture as mod
    root2 = tmp_path / 'repo_drift'
    base2 = fixture(root2)
    (root2 / 'docs').mkdir(parents=True)
    (root2 / allowed_1).write_bytes(b'v1\n')
    real_snap = mod._snapshot
    seen = [0]

    def mutating_snap(*a, **kw):
        res = real_snap(*a, **kw)
        seen[0] += 1
        if seen[0] == 1:
            (root2 / allowed_1).write_bytes(b'v2_drifted\n')
        return res

    monkeypatch.setattr(mod, '_snapshot', mutating_snap)
    with pytest.raises(FullCaptureError, match='GIT_DRIFT'):
        create_full_capture(root2, TASK, base2, 'batch/unit-s1-capture', 'postcommit', 'POSTCOMMIT_NONZERO',
                            validate_artifact=lambda _: None, allowed_paths=[allowed_1])


def test_untracked_outside_allowlist_rejected(tmp_path):
    root = tmp_path / 'repo'
    base = fixture(root)
    (root / 'scripts').mkdir(parents=True)
    (root / 'scripts' / 'outside.py').write_bytes(b'x = 1\n')
    res = create_full_capture(root, TASK, base, 'batch/unit-s1-capture', 'postcommit', 'POSTCOMMIT_NONZERO',
                              validate_artifact=lambda _: None, allowed_paths=['docs/allowed.md'])
    assert res == ['S1_FULL_CAPTURE_STATUS=INCOMPLETE_UNTRACKED_FILES']
    assert not (root / '.git' / (TASK + '-s1-full-capture.zip')).exists()
    assert not (root / '.git' / (TASK + '-s1-unpublished.bundle')).exists()


def test_untracked_forbidden_paths_in_allowed_dir_rejected(tmp_path):
    root = tmp_path / 'repo'
    base = fixture(root)
    rel_bads = (
        'docs/allowed/.env',
        'docs/allowed/.env.local',
        'docs/allowed/.env.example',
        'docs/allowed/a.key',
        'docs/allowed/b.pem',
        'docs/allowed/credentials.json',
        'docs/allowed/credentials.txt',
        'docs/allowed/my_secret.txt',
        'docs/allowed/id_rsa',
    )
    for rel_bad in rel_bads:
        target = root / rel_bad
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b'innocent_content\n')
        # Hard denylist must reject even if explicit exact path or parent dir is in allowed_paths
        res = create_full_capture(root, TASK, base, 'batch/unit-s1-capture', 'postcommit', 'POSTCOMMIT_NONZERO',
                                  validate_artifact=lambda _: None, allowed_paths=['docs/allowed/', rel_bad])
        assert res == ['S1_FULL_CAPTURE_STATUS=INCOMPLETE_UNTRACKED_FILES'], rel_bad
        assert not (root / '.git' / (TASK + '-s1-full-capture.zip')).exists()
        assert not (root / '.git' / (TASK + '-s1-unpublished.bundle')).exists()
        target.unlink()


def test_untracked_single_file_and_count_cap_rejected(tmp_path, monkeypatch):
    import s1_full_capture as mod
    monkeypatch.setattr(mod, 'MAX_UNTRACKED_FILE_BYTES', 64)
    root = tmp_path / 'repo'
    base = fixture(root)
    (root / 'docs').mkdir(parents=True)
    big = root / 'docs' / 'big.txt'
    big.write_bytes(b'A' * 65)
    res = create_full_capture(root, TASK, base, 'batch/unit-s1-capture', 'postcommit', 'POSTCOMMIT_NONZERO',
                              validate_artifact=lambda _: None, allowed_paths=['docs/'])
    assert res == ['S1_FULL_CAPTURE_STATUS=INCOMPLETE_UNTRACKED_FILES']
    assert not (root / '.git' / (TASK + '-s1-full-capture.zip')).exists()
    big.unlink()

    monkeypatch.setattr(mod, 'MAX_UNTRACKED_FILE_BYTES', 1024)
    monkeypatch.setattr(mod, 'MAX_UNTRACKED_FILES', 2)
    for i in range(3):
        (root / 'docs' / f'f{i}.txt').write_bytes(b'ok')
    res2 = create_full_capture(root, TASK, base, 'batch/unit-s1-capture', 'postcommit', 'POSTCOMMIT_NONZERO',
                               validate_artifact=lambda _: None, allowed_paths=['docs/'])
    assert res2 == ['S1_FULL_CAPTURE_STATUS=INCOMPLETE_UNTRACKED_FILES']
    assert not (root / '.git' / (TASK + '-s1-full-capture.zip')).exists()


def test_untracked_total_size_cap_rejected(tmp_path, monkeypatch):
    import s1_full_capture as mod
    monkeypatch.setattr(mod, 'MAX_UNTRACKED_FILE_BYTES', 100)
    monkeypatch.setattr(mod, 'MAX_UNTRACKED_TOTAL_BYTES', 250)
    root = tmp_path / 'repo'
    base = fixture(root)
    (root / 'docs').mkdir(parents=True)
    for i in range(5):
        (root / 'docs' / f'chunk{i}.txt').write_bytes(b'X' * 60)
    res = create_full_capture(root, TASK, base, 'batch/unit-s1-capture', 'postcommit', 'POSTCOMMIT_NONZERO',
                              validate_artifact=lambda _: None, allowed_paths=['docs/'])
    assert res == ['S1_FULL_CAPTURE_STATUS=INCOMPLETE_UNTRACKED_FILES']
    assert not (root / '.git' / (TASK + '-s1-full-capture.zip')).exists()
    assert not (root / '.git' / (TASK + '-s1-unpublished.bundle')).exists()


def test_untracked_symlink_and_reparse_outside_rejected(tmp_path, monkeypatch):
    import s1_full_capture as mod
    outside = tmp_path / 'outside_dir'
    outside.mkdir()
    outside_file = outside / 'outside_secret.txt'
    outside_file.write_bytes(b'TOP_SECRET_OUTSIDE\n')

    # 1. Mock lstat checks on both platforms (covers S_IFLNK & Windows 0x400 reparse attribute on both)
    root_mock = tmp_path / 'repo_mock'
    base_m = fixture(root_mock)
    (root_mock / 'docs' / 'sub').mkdir(parents=True)
    mock_target = root_mock / 'docs' / 'sub' / 'item.txt'
    mock_target.write_bytes(b'x')
    orig_lstat = Path.lstat

    for kind in ('symlink', 'reparse_dir'):
        def fake_lstat(self, _orig=orig_lstat, _kind=kind):
            st = _orig(self)
            if _kind == 'symlink' and self.name == 'item.txt':
                return os.stat_result((stat.S_IFLNK | 0o777, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, st.st_size, st.st_atime, st.st_mtime, st.st_ctime))
            if _kind == 'reparse_dir' and self.name == 'sub':
                class ReparseStat:
                    st_mode = st.st_mode
                    st_nlink = st.st_nlink
                    st_size = st.st_size
                    st_dev = st.st_dev
                    st_ino = st.st_ino
                    st_file_attributes = getattr(st, 'st_file_attributes', 0) | 0x400
                return ReparseStat()
            return st

        monkeypatch.setattr(Path, 'lstat', fake_lstat)
        res = create_full_capture(root_mock, TASK, base_m, 'batch/unit-s1-capture', 'postcommit', 'POSTCOMMIT_NONZERO',
                                  validate_artifact=lambda _: None, allowed_paths=['docs/'])
        monkeypatch.undo()
        assert res == ['S1_FULL_CAPTURE_STATUS=INCOMPLETE_UNTRACKED_FILES']
        assert not (root_mock / '.git' / (TASK + '-s1-full-capture.zip')).exists()

    # 2. Real OS filesystem link/reparse test with ZERO skip on either OS (M-261202-1511-SO-1 Q2)
    root_real = tmp_path / 'repo_real'
    base_r = fixture(root_real)
    (root_real / 'docs' / 'allowed').mkdir(parents=True)
    if sys.platform == 'win32':
        junc = root_real / 'docs' / 'allowed' / 'junc'
        cp = subprocess.run(['cmd', '/c', 'mklink', '/J', str(junc), str(outside)], capture_output=True, text=True)
        assert cp.returncode == 0, f'mklink /J failed: {cp.stdout} {cp.stderr}'
        try:
            res_r = create_full_capture(root_real, TASK, base_r, 'batch/unit-s1-capture', 'postcommit', 'POSTCOMMIT_NONZERO',
                                        validate_artifact=lambda _: None, allowed_paths=['docs/'])
        finally:
            if os.path.lexists(junc):
                os.rmdir(junc)
    else:
        link_file = root_real / 'docs' / 'allowed' / 'link.txt'
        link_file.symlink_to(outside_file)
        res_r = create_full_capture(root_real, TASK, base_r, 'batch/unit-s1-capture', 'postcommit', 'POSTCOMMIT_NONZERO',
                                    validate_artifact=lambda _: None, allowed_paths=['docs/'])
    assert res_r == ['S1_FULL_CAPTURE_STATUS=INCOMPLETE_UNTRACKED_FILES']
    assert not (root_real / '.git' / (TASK + '-s1-full-capture.zip')).exists()
    assert not (root_real / '.git' / (TASK + '-s1-unpublished.bundle')).exists()


def test_untracked_secret_content_fails_closed(tmp_path):
    root = tmp_path / 'repo'
    base = fixture(root)
    (root / 'docs').mkdir(parents=True)
    # Dynamically construct synthetic secret markers so static tracked secret_scan is never triggered
    tok = 'ghp_' + ('Ab12Cd34' * 4) + 'Xy90'
    hdr = '-----BEGIN ' + 'RSA PRIVATE KEY-----'
    note_rel = 'docs/allowed_note.txt'
    (root / note_rel).write_bytes(f'token={tok}\n{hdr}\n'.encode('utf-8'))
    with pytest.raises(FullCaptureError, match='S1_CAPTURE_UNTRACKED_SECRET_BLOCKED') as exc:
        create_full_capture(root, TASK, base, 'batch/unit-s1-capture', 'postcommit', 'POSTCOMMIT_NONZERO',
                            validate_artifact=lambda _: None, allowed_paths=[note_rel])
    err_str = str(exc.value)
    assert tok not in err_str
    assert 'allowed_note.txt' not in err_str
    assert not (root / '.git' / (TASK + '-s1-full-capture.zip')).exists()
    assert not (root / '.git' / (TASK + '-s1-unpublished.bundle')).exists()
    assert not (root / '.git' / (TASK + '-s1-full-capture.json')).exists()

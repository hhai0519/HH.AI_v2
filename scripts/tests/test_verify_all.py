import os
import sys
import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(REPO_ROOT, "scripts"))

import verify_all


def test_verify_all_gates_inventory():
    """C. webapp-testing suite 確實在 canonical inventory"""
    gate_names = [g["name"] for g in verify_all.GATES]
    assert "validate_skills" in gate_names
    assert "check_consistency" in gate_names
    assert "fingerprint" in gate_names
    assert "unit_tests" in gate_names
    assert "webapp_tests" in gate_names
    assert len(gate_names) == 5

    # 確認 webapp_tests 路徑正確
    webapp_gate = next(g for g in verify_all.GATES if g["name"] == "webapp_tests")
    cmd_str = " ".join(webapp_gate["cmd"])
    assert "webapp-testing" in cmd_str


def test_verify_all_success(monkeypatch):
    """A. 所有 child gate 全 PASS -> runner exit 0"""
    monkeypatch.setattr(verify_all, "run_gate", lambda gate, env, cwd: 0)
    assert verify_all.main([]) == 0


def test_verify_all_failure(monkeypatch):
    """Control A. verify_all child gate failure -> runner non-zero"""
    def mock_run_gate(gate, env, cwd):
        if gate["name"] == "fingerprint":
            return 1
        return 0

    monkeypatch.setattr(verify_all, "run_gate", mock_run_gate)
    assert verify_all.main([]) == 1


def test_ci_workflow_uses_canonical_entrypoint():
    """D. CI workflow 直接呼叫 canonical entrypoint，不得包含 fail-open tee pipeline"""
    workflow_path = os.path.join(REPO_ROOT, ".github", "workflows", "verify.yml")
    with open(workflow_path, "r", encoding="utf-8") as f:
        text = f.read()

    # CI 必須呼叫 verify_all.py
    assert "verify_all.py" in text
    assert "run: python3 scripts/verify_all.py" in text
    # 不得有 fail-open tee pipeline
    assert "tee" not in text
    # 不得再有個別分散的測試指令列表
    assert "skills/execution/webapp-testing/tests/" not in text


# B117 R3 — stdout visibility and slow-test diagnostics for Windows.
def test_r3_unit_test_durations_and_stdout_flush(monkeypatch, capsys):
    gate = next(g for g in verify_all.GATES if g['name'] == 'unit_tests')
    assert gate['cmd'][-1] == '--durations=25'
    seen = {}
    def child(g, env, cwd):
        seen.update(env=env)
        return 0
    original = verify_all.run_gate
    monkeypatch.setattr(verify_all, 'run_gate', child)
    assert verify_all.main([]) == 0
    assert seen['env']['PYTHONUNBUFFERED'] == '1'
    assert '[PASS] Gate' in capsys.readouterr().out
    from types import SimpleNamespace
    monkeypatch.setattr(verify_all.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=0))
    assert original(gate, {}, verify_all.REPO_ROOT) == 0
    assert '[GATE] Running unit_tests:' in capsys.readouterr().out


# X batch: preview quick mode of gate 4.
def test_x_quick_mode_only_changes_gate_4_and_never_prints_the_full_pass_line(monkeypatch, capsys):
    full = {g["name"]: g["cmd"] for g in verify_all.GATES}
    quick = {g["name"]: g["cmd"] for g in verify_all.quick_gates()}
    assert [n for n in full if full[n] != quick[n]] == ["unit_tests"]
    assert quick["unit_tests"][-2:] == ["--collect-only", "-qq"] and "--collect-only" not in " ".join(full["unit_tests"])
    seen = []
    monkeypatch.setattr(verify_all, "run_gate", lambda gate, env, cwd: seen.append((gate["name"], gate["cmd"])) or 0)
    assert verify_all.main(["--gate4-collect-only"]) == 0
    out = capsys.readouterr().out
    assert seen == [(g["name"], g["cmd"]) for g in verify_all.quick_gates()]  # main really runs the collect-only gate 4
    assert "PREVIEW QUICK GATES PASSED" in out and "ALL 5 GATES PASSED" not in out


def test_x_default_mode_is_unchanged_and_the_canonical_gate_table_is_never_mutated(monkeypatch, capsys):
    before = [(g["name"], list(g["cmd"])) for g in verify_all.GATES]
    verify_all.quick_gates()
    monkeypatch.setattr(verify_all, "run_gate", lambda gate, env, cwd: 0)
    assert verify_all.main([]) == 0
    assert "ALL 5 GATES PASSED" in capsys.readouterr().out
    assert [(g["name"], list(g["cmd"])) for g in verify_all.GATES] == before


def test_x_a_failing_quick_gate_fails_the_run(monkeypatch, capsys):
    monkeypatch.setattr(verify_all, "run_gate", lambda gate, env, cwd: 2 if gate["name"] == "unit_tests" else 0)
    assert verify_all.main(["--gate4-collect-only"]) == 1
    out = capsys.readouterr().out
    assert "FAILED gates (1): unit_tests" in out and "PREVIEW QUICK GATES PASSED" not in out

def test_n2_report_skipped_adds_rfes_only_under_ci_or_env(monkeypatch):
    """N2 + B1 + A_N2_VERIFY_ALL: Append SKIP_REPORT_ARGS only for canonical unit_tests when CI=true or HHAI_REPORT_SKIPPED=1."""
    unit_gate = next(g for g in verify_all.GATES if g["name"] == "unit_tests")
    webapp_gate = next(g for g in verify_all.GATES if g["name"] == "webapp_tests")
    quick_gate = next(g for g in verify_all.quick_gates() if g["name"] == "unit_tests")

    assert verify_all.SKIP_REPORT_ARGS == ("-rfEs", "--no-fold-skipped")

    # 1. Sequential CI=true -> unit_tests gets SKIP_REPORT_ARGS, webapp_tests and collect-only do NOT; run_grouped never called
    monkeypatch.setattr(verify_all.gate4_groups, "run_grouped", lambda *a, **kw: pytest.fail("unexpected run_grouped"))
    ran = []
    monkeypatch.setattr(verify_all.subprocess, "run", lambda cmd, **kw: ran.append(list(cmd)) or type("P", (), {"returncode": 0})())

    assert verify_all.run_gate(unit_gate, {"CI": "true"}, verify_all.REPO_ROOT) == 0
    assert verify_all.run_gate(webapp_gate, {"CI": "true"}, verify_all.REPO_ROOT) == 0
    assert verify_all.run_gate(quick_gate, {"CI": "true"}, verify_all.REPO_ROOT) == 0
    assert verify_all.run_gate(unit_gate, {}, verify_all.REPO_ROOT) == 0
    assert verify_all.run_gate(unit_gate, {"HHAI_REPORT_SKIPPED": "1"}, verify_all.REPO_ROOT) == 0
    assert ran == [
        list(unit_gate["cmd"]) + list(verify_all.SKIP_REPORT_ARGS),
        list(webapp_gate["cmd"]),
        list(quick_gate["cmd"]),
        list(unit_gate["cmd"]),
        list(unit_gate["cmd"]) + list(verify_all.SKIP_REPORT_ARGS),
    ]

    # 2. Grouped path inside docker-verify-all (HHAI_GATE_DURATIONS_PREFIX + HHAI_REPORT_SKIPPED=1); quick_gate stays ungrouped
    grouped_cmds = []
    monkeypatch.setattr(verify_all.gate4_groups, "run_grouped", lambda cmd, env, cwd, started=None: grouped_cmds.append(list(cmd)) or 0)
    assert verify_all.run_gate(unit_gate, {verify_all.gate4_groups.LOCAL_GATE_ENV: "/tmp/g4", "HHAI_REPORT_SKIPPED": "1"}, verify_all.REPO_ROOT) == 0
    assert verify_all.run_gate(webapp_gate, {verify_all.gate4_groups.LOCAL_GATE_ENV: "/tmp/g4"}, verify_all.REPO_ROOT) == 0
    assert verify_all.run_gate(quick_gate, {verify_all.gate4_groups.LOCAL_GATE_ENV: "/tmp/g4"}, verify_all.REPO_ROOT) == 0
    assert grouped_cmds == [list(unit_gate["cmd"]) + list(verify_all.SKIP_REPORT_ARGS)]
    assert ran[-1] == list(quick_gate["cmd"])


def test_c2_no_fold_skipped_line_shift_keeps_identical_nodeid(tmp_path):
    """C2: Shifting pytest.skip line numbers keeps identical nodeid keys under SKIP_REPORT_ARGS."""
    from pathlib import Path
    import docker_verify
    tests_dir = str(Path(__file__).resolve().parent)
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    from test_child_pytest_helper import assert_child_returncode, run_child_pytest

    tf = tmp_path / "test_shift.py"
    code = "import pytest\n\ndef test_shifted():\n    pytest.skip('same reason')\n"
    outs = []
    for idx, pad in enumerate(("", "# pad\n" * 20)):
        tf.write_text(pad + code, encoding="utf-8", newline="\n")
        p = run_child_pytest(tf, tmp_path, extra=["-q", *verify_all.SKIP_REPORT_ARGS])
        assert_child_returncode(p, 0, context=f"c2 line-shift run {idx}")
        out_txt = (p.stdout or b"").decode("utf-8", errors="replace") + (p.stderr or b"").decode("utf-8", errors="replace")
        entries, cnt = docker_verify.parse_pytest_skipped_entries(out_txt)
        assert cnt == 1 and entries == {"test_shift.py::test_shifted": 1}
        outs.append(entries)
    assert outs[0] == outs[1]

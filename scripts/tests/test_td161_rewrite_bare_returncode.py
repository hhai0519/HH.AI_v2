#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TD-161 (A1-A8 + N1 Popen + N2 AST equivalence + D5/R1 + TD-156) cross-platform tests (0 skips)."""

from __future__ import annotations

import ast
import json
import os
import stat
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "tests"))

import aud_pipeline as ap  # noqa: E402
import rewrite_bare_returncode as rbr  # noqa: E402
import test_child_pytest_helper as h  # noqa: E402
from test_child_pytest_helper import (  # noqa: E402
    assert_child_returncode,
    assert_child_returncode_nonzero,
    format_child_output,
)


def _win_short_path(path: Path) -> Path:
    if os.name != "nt":
        return path
    import ctypes
    buf = ctypes.create_unicode_buffer(32768)
    rc = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
    if rc <= 0:
        raise OSError(f"GetShortPathNameW failed: {path}")
    return Path(buf.value)


# ---- Fast unit tests (MUST precede subprocess integration tests per TD-153 (1)) -------------------------------------

def test_rewrite_rejects_not_equal_and_non_int_comparisons() -> None:
    """A1: != and non-int RHS (None, True, variable, <) are rejected without rewriting."""
    src = (
        "def test_cases(proc, expected):\n"
        "    assert proc.returncode != 0\n"
        "    assert proc.returncode == True\n"
        "    assert proc.returncode is None\n"
        "    assert proc.returncode is not None\n"
        "    assert proc.returncode == expected\n"
        "    assert proc.returncode < 2\n"
    )
    res = rbr.rewrite_source(src, "neg_a1.py")
    assert res["changed"] is False
    assert [r["reason_code"] for r in res["rejected"]] == [
        "UNSUPPORTED_OP_NOT_EQ",
        "NON_INT_EXPECTED",
        "NON_INT_EXPECTED",
        "NON_INT_EXPECTED",
        "NON_INT_EXPECTED",
        "UNSUPPORTED_OP_NOT_EQ",
    ]

    src_shapes = (
        "def test_shapes(res, items, y):\n"
        "    assert res.returncode\n"
        "    assert int(res.returncode) == 0\n"
        "    assert res.other == y.returncode\n"
        "    assert items[0].returncode == 0\n"
    )
    res_shapes = rbr.rewrite_source(src_shapes, "neg_shapes.py")
    assert res_shapes["changed"] is False and res_shapes["import_injected"] is False
    assert [r["reason_code"] for r in res_shapes["rejected"]] == [
        "UNSUPPORTED_ASSERT_SHAPE",
        "NON_NAME_RECEIVER",
        "NON_NAME_RECEIVER",
        "NON_NAME_RECEIVER",
    ]


def test_rewrite_skips_assert_with_diagnostic_message() -> None:
    """A2: Assertions already carrying a diagnostic message are safely skipped."""
    src = 'def test_ok(proc):\n    assert proc.returncode == 0, "already diagnosed"\n'
    res = rbr.rewrite_source(src, "neg_a2.py")
    assert res["changed"] is False
    assert res["rewritten"] == [] and res["rejected"] == []
    assert [s["reason_code"] for s in res["skipped"]] == ["HAS_ASSERT_MSG"]


def test_rewrite_rejects_multiline_and_compound_boolop() -> None:
    """A3: Multi-line asserts, BoolOp, and chained compares are rejected."""
    src = (
        "def test_multi(res):\n"
        "    assert (\n"
        "        res.returncode == 0\n"
        "    )\n"
        "    assert res.returncode == 0 and res.stdout == b''\n"
        "    assert 0 == res.returncode == 0\n"
    )
    res = rbr.rewrite_source(src, "neg_a3.py")
    assert res["changed"] is False
    assert [r["reason_code"] for r in res["rejected"]] == [
        "MULTILINE_ASSERT",
        "COMPOUND_BOOL_OP",
        "UNSUPPORTED_ASSERT_SHAPE",
    ]


def test_rewrite_rejects_non_name_receiver_such_as_call() -> None:
    """A4: Call/subscript/attribute receivers (not plain Name) are rejected."""
    src = (
        "import subprocess\n"
        "def test_calls(items):\n"
        "    assert subprocess.run(['true']).returncode == 0\n"
        "    assert items[0].returncode == 0\n"
    )
    res = rbr.rewrite_source(src, "neg_a4.py")
    assert res["changed"] is False
    assert [r["reason_code"] for r in res["rejected"]] == [
        "NON_NAME_RECEIVER",
        "NON_NAME_RECEIVER",
    ]


def test_rewrite_rejects_non_completed_process_object() -> None:
    """A5: Static receiver tracking rejects SimpleNamespace/Mock/dict/literal bindings."""
    assert rbr._is_non_proc_expr(ast.parse("make_cp()").body[0].value) is False
    assert rbr._is_non_proc_expr(ast.parse("other_var").body[0].value) is False
    src = (
        "from types import SimpleNamespace\n"
        "class Holder:\n"
        "    pass\n"
        "def helper_fn():\n"
        "    leaked = SimpleNamespace(returncode=0)\n"
        "mod_fake = SimpleNamespace(returncode=0)\n"
        "def test_fakes(ns, real_cp, leaked, cond):\n"
        "    d = {'returncode': 0}\n"
        "    ann: dict = dict(returncode=0)\n"
        "    bare_ann: int\n"
        "    real_call = make_cp()\n"
        "    attr_call = ns.make_cp()\n"
        "    good_ann: object = make_cp()\n"
        "    m = ns.Mock(returncode=0)\n"
        "    assert mod_fake.returncode == 0\n"
        "    assert d.returncode == 0\n"
        "    assert ann.returncode == 0\n"
        "    assert m.returncode == 0\n"
        "    assert leaked.returncode == 0\n"
        "    assert real_call.returncode == 0\n"
        "    assert attr_call.returncode == 0\n"
        "    assert good_ann.returncode == 0\n"
        "    if cond:\n"
        "        assert real_cp.returncode == 2\n"
    )
    res = rbr.rewrite_source(src, "neg_a5.py")
    assert len(res["rejected"]) == 4
    assert all(r["reason_code"] == "NON_COMPLETED_PROCESS_RECEIVER" for r in res["rejected"])
    assert len(res["rewritten"]) == 5
    for call_txt in (
        "assert_child_returncode(leaked, 0)",
        "assert_child_returncode(real_call, 0)",
        "assert_child_returncode(attr_call, 0)",
        "assert_child_returncode(good_ann, 0)",
        "assert_child_returncode(real_cp, 2)",
    ):
        assert call_txt in res["new_source"]


def test_helper_runtime_guard_rejects_non_process_objects() -> None:
    """A6: Runtime 3-attr guard rejects objects missing returncode, stdout, or stderr."""
    from types import SimpleNamespace

    for bad in (
        SimpleNamespace(returncode=0),
        SimpleNamespace(returncode=0, stdout="x"),
        object(),
        42,
    ):
        with pytest.raises(TypeError, match="UNSUPPORTED_PROCESS_RESULT"):
            assert_child_returncode(bad, 0)
        with pytest.raises(TypeError, match="UNSUPPORTED_PROCESS_RESULT"):
            assert_child_returncode_nonzero(bad)
        with pytest.raises(TypeError, match="UNSUPPORTED_PROCESS_RESULT"):
            format_child_output(bad)

    good = SimpleNamespace(returncode=0, stdout=b"ok", stderr="")
    assert_child_returncode(good, 0)
    with pytest.raises(AssertionError, match="expected returncode 1, got 0"):
        assert_child_returncode(good, 1, context="guard")


def test_assert_child_returncode_nonzero_accepts_nonzero_and_rejects_zero_or_none() -> None:
    """A7: assert_child_returncode_nonzero passes for !=0 int and rejects 0 and None with output."""
    assert_child_returncode_nonzero(
        subprocess.CompletedProcess(["x"], returncode=1, stdout=b"out", stderr=b"err")
    )
    for bad_rc in (0, None):
        cp = subprocess.CompletedProcess(["x"], returncode=bad_rc, stdout=b"DIAG_OUT", stderr=b"DIAG_ERR")
        with pytest.raises(AssertionError) as exc:
            assert_child_returncode_nonzero(cp, context="nz")
        msg = str(exc.value)
        assert "DIAG_OUT" in msg and "DIAG_ERR" in msg and "expected non-zero returncode" in msg


def test_rewrite_is_idempotent_and_rejects_crlf_bom(tmp_path: Path, capsys) -> None:
    """A8 + TD-156 #3: Second --apply is zero-diff & no double import; CRLF/BOM fail closed."""
    sample = tmp_path / "測試目錄" / "sample_test.py"
    sample.parent.mkdir()
    sample.write_bytes(
        (
            "import subprocess\n\n"
            "def test_ok(cp):\n"
            "    assert cp.returncode == 0  # 中文行內註解\n"
        ).encode("utf-8")
    )
    out1 = tmp_path / "r1.json"
    assert rbr.main(["--apply", "--json-out", str(out1), str(sample)]) == 0
    capsys.readouterr()
    rep1 = json.loads(out1.read_text(encoding="utf-8"))
    assert rep1["files_modified"] == 1 and rep1["rewritten_count"] == 1 and rep1["remaining_bare_count"] == 0
    bytes_after_1 = sample.read_bytes()
    assert b"\r" not in bytes_after_1
    assert b"# \xe4\xb8\xad\xe6\x96\x87\xe8\xa1\x8c\xe5\x85\xa7\xe8\xa8\xbb\xe8\xa7\xa3" in bytes_after_1
    assert bytes_after_1.decode("utf-8").count("from test_child_pytest_helper import assert_child_returncode") == 1

    # Add a second bare assertion into an already-imported file: import MUST NOT be injected again
    sample.write_bytes(bytes_after_1 + b"def test_ok2(cp2):\n    assert cp2.returncode == 1\n")
    res_preimp = rbr.rewrite_source(sample.read_text(encoding="utf-8"), str(sample))
    assert res_preimp["import_injected"] is False and len(res_preimp["rewritten"]) == 1
    assert res_preimp["new_source"].count("from test_child_pytest_helper import assert_child_returncode") == 1

    # Different module or different imported symbol MUST still inject
    assert rbr._has_helper_import(ast.parse("import os")) is False
    res_other_mod = rbr.rewrite_source(
        "from other_mod import assert_child_returncode\ndef f(cp):\n    assert cp.returncode == 0\n"
    )
    assert res_other_mod["import_injected"] is True
    res_other_sym = rbr.rewrite_source(
        "from test_child_pytest_helper import format_child_output\ndef f(cp):\n    assert cp.returncode == 0\n"
    )
    assert res_other_sym["import_injected"] is True

    # Re-apply cleanly then verify second run modifies 0 files and emits 0 rewrites
    assert rbr.main(["--apply", str(sample)]) == 0
    capsys.readouterr()
    bytes_clean = sample.read_bytes()
    out2 = tmp_path / "r2.json"
    assert rbr.main(["--apply", "--json-out", str(out2), str(sample)]) == 0
    capsys.readouterr()
    rep2 = json.loads(out2.read_text(encoding="utf-8"))
    assert rep2["files_modified"] == 0 and rep2["rewritten_count"] == 0 and rep2["remaining_bare_count"] == 0
    assert sample.read_bytes() == bytes_clean

    # Check mode passes cleanly on rewritten file
    assert rbr.main(["--check", str(sample)]) == 0
    capsys.readouterr()

    # CRLF rejected without modifying file
    crlf_f = tmp_path / "crlf.py"
    crlf_bytes = b"def test_a(p):\r\n    assert p.returncode == 0\r\n"
    crlf_f.write_bytes(crlf_bytes)
    assert rbr.main(["--apply", str(crlf_f)]) == 1
    assert "INPUT_CR" in capsys.readouterr().out
    assert crlf_f.read_bytes() == crlf_bytes

    # BOM rejected with INPUT_BOM without modifying file
    bom_f = tmp_path / "bom.py"
    bom_bytes = b"\xef\xbb\xbfdef test_b(p):\n    assert p.returncode == 0\n"
    bom_f.write_bytes(bom_bytes)
    assert rbr.main(["--apply", str(bom_f)]) == 1
    assert "INPUT_BOM" in capsys.readouterr().out
    assert bom_f.read_bytes() == bom_bytes


def test_find_bare_returncode_matches_helper_ast_guard() -> None:
    """N2: Standalone AST scanner in rewrite_bare_returncode.py matches test_child_pytest_helper."""
    fixtures = [
        "assert p.other_attr == 0\nassert p.returncode == 0\nassert p.returncode == 1, 'ok'\n",
        "assert res.returncode != 0\nassert_child_returncode(res, 0)\n",
        "def f():\n    assert (\n        a.returncode == 1\n    )\n",
        "def g():\n    s = 'line\\x0cafter_ff'\n    assert x.returncode == 0\n",
    ]
    for src in fixtures:
        assert rbr.find_bare_returncode_asserts(src) == h.find_bare_returncode_asserts(src)
    res_other = rbr.rewrite_source("def test_other(p):\n    assert p.other_attr == 0\n")
    assert res_other["changed"] is False and res_other["import_injected"] is False and res_other["rejected"] == [] and res_other["skipped"] == []


def test_rewrite_injection_positions_and_check_fail(tmp_path: Path, capsys) -> None:
    """Cover no-import docstring injection, late import boundary, process_files rejected/skipped, --check failure, and CLI flags."""
    # No imports, only docstring
    f_doc = tmp_path / "only_doc.py"
    f_doc.write_bytes(b'"""Header."""\ndef test_x(p):\n    assert p.returncode == 1\n')
    res_doc = rbr.process_files([f_doc], apply=True)
    assert res_doc["rewritten_count"] == 1 and res_doc["remaining_bare_count"] == 0
    doc_after = f_doc.read_text("utf-8")
    assert doc_after.startswith('"""Header."""\nimport os as _td161_os\n')
    assert "from test_child_pytest_helper import assert_child_returncode  # noqa: E402\ndef test_x(p):\n    assert_child_returncode(p, 1)\n" in doc_after

    # Top import followed by def containing an inner import + trailing module-level import after def
    late_src = (
        "import os\n\n"
        "def test_late(p):\n"
        "    import json\n"
        "    assert p.returncode == 0\n\n"
        "import sys\n"
    )
    late_res = rbr.rewrite_source(late_src, "late.py")
    assert late_res["import_injected"] is True
    assert late_res["new_source"].startswith("import os\nimport os as _td161_os\n")
    assert late_res["new_source"].index("import os as _td161_os") < late_res["new_source"].index("def test_late")

    # File with neither docstring nor imports
    f_bare_top = tmp_path / "bare_top.py"
    f_bare_top.write_bytes(b"def test_t(p):\n    assert p.returncode == 0\n")
    bare_res = rbr.rewrite_source(f_bare_top.read_text("utf-8"))
    assert bare_res["import_injected"] is True
    assert bare_res["new_source"].startswith("import os as _td161_os\n")
    assert "def test_t(p):\n    assert_child_returncode(p, 0)\n" in bare_res["new_source"]

    # Module starting with non-Expr assignment (not docstring) or Call Expr or empty injects at line 0
    assert rbr._import_insert_index(ast.parse("")) == 0
    assert rbr._import_insert_index(ast.parse("helper_setup()\n")) == 0
    assign_res = rbr.rewrite_source("X = 1\ndef test_a(p):\n    assert p.returncode == 0\n")
    assert assign_res["new_source"].startswith("import os as _td161_os\n")
    assert "X = 1\ndef test_a(p):\n    assert_child_returncode(p, 0)\n" in assign_res["new_source"]

    # process_files records rejected and skipped; --apply succeeds even when unrewritable bare exists
    mixed_f = tmp_path / "mixed.py"
    mixed_f.write_bytes(b'def test_m(p):\n    assert p.returncode != 0\n    assert p.returncode == 0, "ok"\n')
    rep_mix = rbr.process_files([mixed_f], apply=False)
    assert len(rep_mix["rejected"]) == 1 and len(rep_mix["skipped"]) == 1 and rep_mix["files_modified"] == 0
    assert rbr.main(["--apply", str(mixed_f)]) == 0
    capsys.readouterr()

    # Missing mode flag fails via argparse
    with pytest.raises(SystemExit):
        rbr.main([str(f_doc)])

    # Check mode on unrewritten file fails with CHECK_FAILED
    f_bad = tmp_path / "raw_bare.py"
    f_bad.write_bytes(b"def test_z(p):\n    assert p.returncode == 0\n")
    assert rbr.main(["--check", str(f_bad)]) == 1
    assert "REWRITE_BARE_RETURNCODE FAIL CHECK_FAILED" in capsys.readouterr().out

    # Missing, UTF-8 decode error, SyntaxError, and directory all fail closed
    assert rbr.main(["--check", str(tmp_path / "missing.py")]) == 1
    assert "INPUT_MISSING" in capsys.readouterr().out

    bad_u8 = tmp_path / "bad_u8.py"
    bad_u8.write_bytes(b"\xff\xfe\x00")
    assert rbr.main(["--check", str(bad_u8)]) == 1
    assert "INPUT_UNREADABLE" in capsys.readouterr().out

    bad_syn = tmp_path / "bad_syn.py"
    bad_syn.write_bytes(b"def broken(:\n")
    assert rbr.main(["--check", str(bad_syn)]) == 1
    assert "INPUT_SYNTAX_ERROR" in capsys.readouterr().out

    assert rbr.main(["--check", str(tmp_path)]) == 1
    assert "INPUT_UNREADABLE" in capsys.readouterr().out


def test_reparse_fifo_and_read_error_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cross-platform reparse/S_IFIFO/PermissionError guards reject without corruption."""
    f_ok = tmp_path / "ok.py"
    f_ok.write_bytes(b"def test_p():\n    assert True\n")
    orig_lstat = Path.lstat
    orig_read_bytes = Path.read_bytes

    def _reparse_lstat(self: Path):
        if self == f_ok:
            return types.SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return orig_lstat(self)

    monkeypatch.setattr(Path, "lstat", _reparse_lstat)
    with pytest.raises(rbr.ToolError, match="INPUT_UNREADABLE"):
        rbr._read_safe_lf_utf8(f_ok)

    def _fifo_lstat(self: Path):
        if self == f_ok:
            return types.SimpleNamespace(st_mode=stat.S_IFIFO | 0o600, st_file_attributes=0)
        return orig_lstat(self)

    monkeypatch.setattr(Path, "lstat", _fifo_lstat)
    with pytest.raises(rbr.ToolError, match="INPUT_UNREADABLE"):
        rbr._read_safe_lf_utf8(f_ok)
    monkeypatch.undo()

    def _perm_read(self: Path) -> bytes:
        if self == f_ok:
            raise PermissionError("denied")
        return orig_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", _perm_read)
    with pytest.raises(rbr.ToolError, match="INPUT_UNREADABLE"):
        rbr._read_safe_lf_utf8(f_ok)

    # Exercise _has_reparse_or_symlink ancestor & attr combinations via stand-ins
    class _FakePath:
        def __init__(self, res, parents=()):
            self._res = res
            self.parents = parents
        def lstat(self):
            if isinstance(self._res, OSError):
                raise self._res
            return self._res

    def _fstat(mode=stat.S_IFREG, attrs=None):
        ns = types.SimpleNamespace(st_mode=mode)
        if attrs is not None:
            ns.st_file_attributes = attrs
        return ns

    rep = stat.FILE_ATTRIBUTE_REPARSE_POINT
    ok_s = _fstat()
    bad_s = _fstat(attrs=rep)
    assert rbr._has_reparse_or_symlink(_FakePath(ok_s, (_FakePath(_fstat(attrs=0)), _FakePath(_fstat(attrs=1))))) is False
    assert rbr._has_reparse_or_symlink(_FakePath(_fstat(mode=stat.S_IFLNK))) is True
    assert rbr._has_reparse_or_symlink(_FakePath(bad_s, (_FakePath(ok_s),))) is True
    assert rbr._has_reparse_or_symlink(_FakePath(ok_s, (_FakePath(ok_s), _FakePath(bad_s)))) is True
    assert rbr._has_reparse_or_symlink(_FakePath(OSError("gone"), (_FakePath(bad_s),))) is False
    missing_parent = tmp_path / "nonexistent" / "child.py"
    assert rbr._has_reparse_or_symlink(missing_parent) is False


def test_r1_rewrite_tool_not_in_verifier_tools_and_d5_eligible() -> None:
    """scripts/rewrite_bare_returncode.py and scripts/run_report_gate.py remain outside VERIFIER_TOOLS."""
    vtools = ap.compute_verifier_tools(REPO_ROOT)
    assert "scripts/rewrite_bare_returncode.py" not in vtools
    assert "scripts/run_report_gate.py" not in vtools
    d5 = ap.evaluate_d5_eligibility(
        [
            "scripts/rewrite_bare_returncode.py",
            "scripts/run_report_gate.py",
            "scripts/tests/test_td161_rewrite_bare_returncode.py",
            "scripts/tests/test_child_pytest_helper.py",
        ],
        {"runner_update": False},
        linux_evidence="VERIFIED",
        spec_review_gate={"status": "VERIFIED"},
        verifier_tools=vtools,
    )
    assert d5["eligible"] is True and d5["touched_verifier_tools"] == []


# ---- Subprocess / Popen integration tests (placed at bottom for check_test_order_fast_first) ------------------------

def test_helper_popen_receiver_prints_streams_and_does_not_block_when_running() -> None:
    """N1: Popen receiver with PIPE prints full stream text after wait and avoids blocking when returncode is None."""
    running_mock = types.SimpleNamespace(returncode=None, stdout=sys.stdout, stderr=sys.stderr)
    out_running = format_child_output(running_mock)
    assert "<stream still open while returncode is None>" in out_running

    proc = subprocess.Popen(
        [sys.executable, "-c", "import sys; print('POPEN_OUT_99'); print('POPEN_ERR_99', file=sys.stderr); sys.exit(1)"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        proc.wait(timeout=15)
        with pytest.raises(AssertionError) as exc:
            assert_child_returncode(proc, 0, context="popen_diag")
        msg = str(exc.value)
        assert "POPEN_OUT_99" in msg and "POPEN_ERR_99" in msg
        assert_child_returncode(proc, 1, context="popen_second_read_after_closed")
    finally:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None and not stream.closed:
                stream.close()


def test_td156_cli_subprocess_color_env_isolation_and_83_short_path(tmp_path: Path) -> None:
    """TD-156 #1/#2/#5: Subprocess CLI under FORCE_COLOR/PY_COLORS/CI handles 8.3 short path without ANSI leakage."""
    sub = tmp_path / "very_long_directory_for_83_probe" / "測試_dir"
    sub.mkdir(parents=True)
    target = sub / "test_cli_sample.py"
    target.write_bytes(b"def test_ok(cp):\n    assert cp.returncode == 0\n")
    cli_target = _win_short_path(target)
    cli_env = dict(os.environ, FORCE_COLOR="1", PY_COLORS="1", CLICOLOR_FORCE="1", CI="true")
    proc = subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "scripts" / "rewrite_bare_returncode.py"), "--apply", str(cli_target)],
        cwd=str(tmp_path),
        env=cli_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert_child_returncode(proc, 0, context="CLI --apply")
    assert "\x1b" not in proc.stdout and "REWRITE_BARE_RETURNCODE PASS mode=apply files=1 rewritten=1 remaining=0" in proc.stdout
    chk = subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "scripts" / "rewrite_bare_returncode.py"), "--check", str(target)],
        cwd=str(tmp_path),
        env=cli_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert_child_returncode(chk, 0, context="CLI --check")
    assert "REWRITE_BARE_RETURNCODE PASS mode=check files=1 rewritten=0 remaining=0" in chk.stdout

    unrewritten = tmp_path / "unrewritten.py"
    unrewritten.write_bytes(b"def test_u(cp):\n    assert cp.returncode == 0\n")
    chk_fail = subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "scripts" / "rewrite_bare_returncode.py"), "--check", str(unrewritten)],
        cwd=str(tmp_path),
        env=cli_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert_child_returncode(chk_fail, 1, context="CLI --check on rewritable bare returncode")
    assert "CHECK_FAILED remaining=1" in chk_fail.stdout

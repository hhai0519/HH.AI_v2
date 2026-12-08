#!/usr/bin/env python3
"""Deterministic unit & counterexample tests for TD-177a Option A Docker hardening."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import aud_pipeline as ap  # noqa: E402
import docker_verify as dv  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_heavy_verify_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HHAI_HEAVY_VERIFY_LOCK", str(tmp_path / "dv_heavy_verify.lock"))


def _make_fake_runner(
    *,
    info_outcomes: list[tuple[int | None, bool, str | None, str]] | None = None,
    create_cmds: list[list[str]] | None = None,
    image_id_out: str = "sha256:" + "a" * 64,
    start_res: tuple[int | None, bool, str | None, str] = (0, False, None, "ALL OK\n"),
    inspect_res: tuple[int | None, bool, str | None, str] = (0, False, None, '{"OOMKilled": false}'),
    probe_doc: dict[str, Any] | None = None,
    write_probe: bool = True,
    create_out_files: dict[str, str] | None = None,
    call_log: list[list[str]] | None = None,
    on_rm: Any = None,
):
    iq = list(info_outcomes or [(0, False, None, "29.10.1")])
    info_calls = [0]
    last_create: list[list[str]] = []

    def _runner(cmd: list[str], cwd: str, timeout: float):
        if call_log is not None:
            call_log.append(list(cmd))
        if cmd[:2] == ["docker", "info"]:
            info_calls[0] += 1
            assert info_calls[0] <= 5, "unexpected docker info retry loop"
            return iq.pop(0) if len(iq) > 1 else iq[0]
        if cmd[:3] == ["docker", "image", "inspect"]:
            return (0, False, None, image_id_out + "\n")
        if cmd[:2] == ["docker", "create"]:
            last_create.append(list(cmd))
            if create_cmds is not None:
                create_cmds.append(list(cmd))
            return (0, False, None, "cid")
        if cmd[:2] == ["docker", "start"]:
            if last_create:
                out_dir = Path([a for a in last_create[-1] if "target=/work_out" in a][0].split("source=", 1)[1].split(",", 1)[0])
                if write_probe:
                    doc = probe_doc if probe_doc is not None else {"memory_events": {"oom_kill": 0}, "memory_peak_bytes": 1024, "pids_peak": 4}
                    (out_dir / "_probe_metrics.json").write_bytes(json.dumps(doc).encode("utf-8"))
                for fn, txt in (create_out_files or {}).items():
                    (out_dir / fn).write_bytes(txt.encode("utf-8"))
            return start_res
        if cmd[:2] == ["docker", "inspect"]:
            return inspect_res
        if cmd[:2] == ["docker", "rm"]:
            if on_rm:
                on_rm(cmd)
            return (0, False, None, cmd[-1])
        return (0, False, None, "")

    return _runner


def test_fast_unit_c1_posix_identity_permissions_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C1 + A_C1: non-root POSIX uses host uid:gid + 0o700 so host teardown removes outputs; root chowns 1000:1000."""
    assert dv.resolve_container_identity(is_windows=True) == (1000, 1000, "windows")
    assert dv.resolve_container_identity(is_windows=False, uid_gid_fn=lambda: (0, 0)) == (1000, 1000, "posix_root")
    assert dv.resolve_container_identity(is_windows=False, uid_gid_fn=lambda: (1001, 1001)) == (1001, 1001, "posix_nonroot")
    with monkeypatch.context() as mp:
        mp.setattr(dv.os, "name", "nt")
        assert dv.resolve_container_identity(uid_gid_fn=lambda: (1001, 1001)) == (1000, 1000, "windows")
        mp.setattr(dv.os, "name", "posix")
        assert dv.resolve_container_identity(uid_gid_fn=lambda: (1001, 1001)) == (1001, 1001, "posix_nonroot")

    in_f = tmp_path / "src.txt"
    in_f.write_bytes(b"ok")
    chowned: list[tuple[Path, int, int]] = []
    chmodded: list[tuple[str, int]] = []
    with monkeypatch.context() as mp:
        mp.setattr(dv.os, "chown", lambda p, u, g: chowned.append((Path(p), u, g)), raising=False)
        mp.setattr(dv.os, "chmod", lambda p, m, **_kw: chmodded.append((Path(p).name, m)))

        r_root = tmp_path / "r_root"
        (r_root / "in").mkdir(parents=True, exist_ok=True)
        (r_root / "out").mkdir(parents=True, exist_ok=True)
        _, out_r, uid_r, gid_r = dv.prepare_bind_dirs(r_root, [(in_f, "src.txt")], is_windows=False, uid_gid_fn=lambda: (0, 0))
        assert (uid_r, gid_r) == (1000, 1000) and chowned == [(out_r, 1000, 1000)]
        assert dict(chmodded) == {"src.txt": 0o644, "r_root": 0o711, "in": 0o755, "out": 0o700}

        chmodded.clear()
        exp_c: list[tuple[Path, int, int]] = []
        dv.prepare_bind_dirs(tmp_path / "p1" / "r_nr", [(in_f, "src.txt")], is_windows=False, uid_gid_fn=lambda: (1001, 1001))
        assert dict(chmodded) == {"src.txt": 0o600, "r_nr": 0o700, "in": 0o700, "out": 0o700}
        dv.prepare_bind_dirs(tmp_path / "r_ex_chown", [(in_f, "src.txt")], is_windows=False, uid_gid_fn=lambda: (0, 0), chown_fn=lambda p, u, g: exp_c.append((p, u, g)))
        assert len(exp_c) == 1 and exp_c[0][1:] == (1000, 1000)

    with monkeypatch.context() as mp:
        orig_is_sym = Path.is_symlink
        mp.setattr(Path, "is_symlink", lambda self: True if self.name == "out" else orig_is_sym(self))
        with pytest.raises(dv.DockerVerifyError) as e_sym:
            dv.prepare_bind_dirs(tmp_path / "r_sym", [])
        assert e_sym.value.reason_code == "DOCKER_UNSAFE_MOUNT" and e_sym.value.exit_code == 2

    create_cmds: list[list[str]] = []
    res = dv.run_isolated_container(
        docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "w1", timeout=90.0,
        in_files=[(in_f, "src.txt")], required_outputs=["r.json"], out_dir_dest=tmp_path / "dst",
        host_lock_path=tmp_path / "c1.lock",
        runner_fn=_make_fake_runner(create_cmds=create_cmds, create_out_files={"r.json": "{}"}),
        wall_fn=lambda: 1700000000.0, is_windows=False, uid_gid_fn=lambda: (1001, 1001),
    )
    assert "--user 1001:1001" in " ".join(create_cmds[0]) and "--cpuset-cpus=0,1" in create_cmds[0]
    assert "uid=1001,gid=1001" in " ".join(create_cmds[0])
    run_root = Path(res["out_dir"]).parent
    shutil.rmtree(run_root)
    assert not run_root.exists()


def test_fast_unit_c3_timeout_inequality_and_inner_124_no_retry(tmp_path: Path) -> None:
    """Slip #4 + C3 + A4 + A_C3: inner + 40 <= host; rc=124 fails closed without retry; host timeout runs rm -f before unlock."""
    err0 = dv.DockerVerifyError("CODE_X", "msg_x")
    assert err0.exit_code == 3 and str(err0) == "msg_x"
    assert dv.compute_inner_timeout(120.0) == 75
    assert dv.compute_inner_timeout(60.0) == 15
    assert dv.compute_inner_timeout(100.0, 60) == 60
    assert dv.compute_inner_timeout(41.0, 1) == 1
    for args in ((0.0,), (59.0,), (80.0, 41), (80.0, 0), (0.9, 0)):
        with pytest.raises(dv.DockerVerifyError) as e_sm:
            dv.compute_inner_timeout(*args)
        assert e_sm.value.reason_code == "DOCKER_TIMEOUT_TOO_SMALL" and e_sm.value.exit_code == 2

    calls: list[list[str]] = []
    with pytest.raises(dv.DockerVerifyError) as exc:
        dv.run_isolated_container(
            docker_ref="sha256:" + "a" * 64, sh_cmd="sleep 9", work_dir=tmp_path / "w124", timeout=90.0,
            host_lock_path=tmp_path / "l124.lock", runner_fn=_make_fake_runner(start_res=(124, False, None, ""), call_log=calls),
            wall_fn=lambda: 1700000000.0,
        )
    assert exc.value.reason_code == "DOCKER_INNER_TIMEOUT"
    assert sum(1 for c in calls if c[:2] == ["docker", "start"]) == 1

    # Host timeout must run docker rm -f BEFORE releasing host_heavy_lock
    events: list[str] = []
    lp_to = tmp_path / "lto.lock"

    def _on_rm(cmd):
        with pytest.raises(dv.DockerVerifyError) as e_busy:
            with dv.host_heavy_lock(lp_to):
                pass
        assert e_busy.value.reason_code == "HOST_HEAVY_VERIFY_BUSY"
        events.append("rm_while_locked")

    with pytest.raises(dv.DockerVerifyError) as e_to:
        dv.run_isolated_container(
            docker_ref="sha256:" + "a" * 64, sh_cmd="sleep", work_dir=tmp_path / "wto", timeout=90.0,
            host_lock_path=lp_to, runner_fn=_make_fake_runner(start_res=(None, True, None, "TIMEOUT"), on_rm=_on_rm),
            wall_fn=lambda: 1700000000.0,
        )
    assert e_to.value.reason_code == "DOCKER_TIMEOUT"
    assert events == ["rm_while_locked"]
    with dv.host_heavy_lock(lp_to):
        pass


def test_fast_unit_oom_killed_and_oom_events_fail_even_on_rc0(tmp_path: Path) -> None:
    """Slip #5 + A5: State.OOMKilled or memory.events.oom_kill > 0 fails even on rc == 0."""
    ref = "sha256:" + "a" * 64
    with pytest.raises(dv.DockerVerifyError) as e1:
        dv.run_isolated_container(
            docker_ref=ref, sh_cmd="true", work_dir=tmp_path / "w1", timeout=90.0,
            host_lock_path=tmp_path / "l1.lock",
            runner_fn=_make_fake_runner(inspect_res=(0, False, None, '{"OOMKilled": true}')),
            wall_fn=lambda: 1700000000.0,
        )
    assert e1.value.reason_code == "DOCKER_OOM_KILLED"
    with pytest.raises(dv.DockerVerifyError) as e2:
        dv.run_isolated_container(
            docker_ref=ref, sh_cmd="true", work_dir=tmp_path / "w2", timeout=90.0,
            host_lock_path=tmp_path / "l2.lock",
            runner_fn=_make_fake_runner(probe_doc={"memory_events": {"oom_kill": 1}}),
            wall_fn=lambda: 1700000000.0,
        )
    assert e2.value.reason_code == "DOCKER_OOM_KILLED"


def test_fast_unit_vanished_container_fails_closed(tmp_path: Path) -> None:
    """Slip #6 + A6: container disappeared or inspect invalid fails closed."""
    for insp, exp_code in (
        ((1, False, None, "Error: No such object: c"), "DOCKER_CONTAINER_VANISHED"),
        ((1, False, None, "daemon error"), "DOCKER_PROBE_FAILED"),
        ((0, False, None, "not-json"), "DOCKER_PROBE_FAILED"),
    ):
        with pytest.raises(dv.DockerVerifyError) as exc:
            dv.run_isolated_container(
                docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "wv", timeout=90.0,
                host_lock_path=tmp_path / "lv.lock", runner_fn=_make_fake_runner(inspect_res=insp),
                wall_fn=lambda: 1700000000.0,
            )
        assert exc.value.reason_code == exp_code


def test_fast_unit_docker_unavailable_fails_within_30s_no_restart() -> None:
    """Slip #7 + A7: fail within 30s without restarting Docker Desktop."""
    t = [0.0]
    seen: list[list[str]] = []

    def _run(cmd: list[str], cwd: str, to: float):
        seen.append(list(cmd))
        assert len(seen) <= 50, "wait_docker_ready loop did not terminate"
        return (1, False, None, "daemon down")

    with pytest.raises(dv.DockerVerifyError) as exc:
        dv.wait_docker_ready(_run, max_wait_sec=30.0, clock_fn=lambda: t[0], sleep_fn=lambda d: t.__setitem__(0, t[0] + d))
    assert exc.value.reason_code == "DOCKER_UNAVAILABLE"
    assert not any("restart" in " ".join(c).lower() for c in seen)
    assert t[0] >= 30.0

    # Exact deadline boundary & malformed docker info responses
    assert dv.wait_docker_ready(lambda c, w, to: (0, False, None, "info\n29.10.1\n"), max_wait_sec=0.0, clock_fn=lambda: 5.0) == "29.10.1"
    for bad_res in ((0, True, None, "29"), (0, False, "err", "29"), (0, False, None, "   ")):
        cnt = [0]
        def _run_once(c, w, to, br=bad_res, cnt=cnt):
            cnt[0] += 1
            assert cnt[0] <= 2, "wait_docker_ready exceeded max deadline boundary"
            return br
        with pytest.raises(dv.DockerVerifyError):
            dv.wait_docker_ready(_run_once, max_wait_sec=0.0, clock_fn=lambda: 5.0, sleep_fn=lambda d: None)


def test_fast_unit_image_id_mismatch_and_manifest_c2b(tmp_path: Path) -> None:
    """Slip #8 + A8 + C2(b) + A_C2 + S2 + S3: image ID mismatch, manifest/Dockerfile SHA parity, tampered tarball, 46-tool closure."""
    good_id = "sha256:" + "a" * 64
    assert dv.verify_image_id(good_id, _make_fake_runner(image_id_out=good_id)) == good_id
    assert dv.verify_image_id("repo/img@sha256:" + "c" * 64, _make_fake_runner(image_id_out=good_id), expected_image_id=good_id) == good_id
    assert dv.verify_image_id("repo/img@sha256:" + "c" * 64, _make_fake_runner(image_id_out=good_id)) == good_id
    with pytest.raises(dv.DockerVerifyError):
        dv.verify_image_id("repo/img@sha256:" + "c" * 64, _make_fake_runner(image_id_out="invalid"))
    with pytest.raises(dv.DockerVerifyError):
        dv.verify_image_id("repo/img@sha256:" + "c" * 64, _make_fake_runner(image_id_out=good_id), expected_image_id="sha256:" + "d" * 64)

    for bad_kw in (
        {"image_id_out": "sha256:" + "b" * 64},
        {"image_id_out": "invalid"},
    ):
        with pytest.raises(dv.DockerVerifyError) as exc:
            dv.verify_image_id(good_id, _make_fake_runner(**bad_kw))
        assert exc.value.reason_code == "DOCKER_IMAGE_ID_MISMATCH" and exc.value.exit_code == 1
    for insp_bad in ((1, False, None, good_id), (0, True, None, good_id), (0, False, "err", good_id)):
        with pytest.raises(dv.DockerVerifyError) as e_i:
            dv.verify_image_id(good_id, lambda c, w, to, r=insp_bad: r)
        assert e_i.value.reason_code == "DOCKER_IMAGE_ID_MISMATCH"

    mf_path = REPO_ROOT / "scripts/verify-runner-image-manifest.json"
    mf = dv.load_image_manifest(mf_path)
    assert mf["node_nvmrc"] == (REPO_ROOT / ".nvmrc").read_text(encoding="utf-8").strip()
    assert mf["node_lts"] == (REPO_ROOT / ".node-lts-version").read_text(encoding="utf-8").strip()
    for key, rel in (("pyproject_sha256", "pyproject.toml"), ("uv_lock_sha256", "uv.lock"), ("requirements_sha256", "requirements.txt")):
        assert mf[key] == hashlib.sha256((REPO_ROOT / rel).read_bytes()).hexdigest().upper()
    df_txt = (REPO_ROOT / "scripts/verify-runner.Dockerfile").read_text(encoding="utf-8")
    assert mf["node_nvmrc_xz_sha256"] in df_txt and mf["node_lts_xz_sha256"] in df_txt

    valid_mf = dict(mf)
    for bad_mod in (
        {"schema_version": 2},
        {"base_image_ref": "python:latest"},
        {"verify_runner": {"tag": "t", "image_id": "bad"}},
        {"node_nvmrc_xz_sha256": "abc"},
        {"node_lts_xz_sha256": "xyz"},
    ):
        bad_mf = tmp_path / "bad_mf.json"
        m2 = dict(valid_mf, **bad_mod)
        bad_mf.write_bytes(json.dumps(m2).encode("utf-8"))
        with pytest.raises(dv.DockerVerifyError) as e_mf:
            dv.load_image_manifest(bad_mf)
        assert e_mf.value.reason_code == "DOCKER_IMAGE_MANIFEST_INVALID" and e_mf.value.exit_code == 2

    tb = tmp_path / "node.tar.xz"
    tb.write_bytes(b"real")
    exp = hashlib.sha256(b"real").hexdigest()
    assert dv.verify_tarball_sha256(tb, exp) == exp
    tb.write_bytes(b"tampered")
    with pytest.raises(dv.DockerVerifyError) as e_tb:
        dv.verify_tarball_sha256(tb, exp)
    assert e_tb.value.reason_code == "DOCKER_TARBALL_SHA_MISMATCH"

    assert "scripts/docker_verify.py" in ap.VERIFIER_TOOLS
    assert ap.check_verifier_tools_closure(REPO_ROOT) == []


def test_fast_unit_probe_failures_and_s1_null_peaks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Slip #9 + A9 + S1: missing/corrupt oom_kill fails; null memory_peak_bytes/pids_peak allowed."""
    ref = "sha256:" + "a" * 64
    res_ok = dv.run_isolated_container(
        docker_ref=ref, sh_cmd="true", work_dir=tmp_path / "wok", timeout=90.0,
        host_lock_path=tmp_path / "ok.lock",
        runner_fn=_make_fake_runner(probe_doc={"memory_events": {"oom_kill": 0}, "memory_peak_bytes": None, "pids_peak": None}),
        wall_fn=lambda: 1700000000.0,
    )
    assert res_ok["probe_metrics"]["memory_events"]["oom_kill"] == 0 and res_ok["rc"] == 0
    for kw in (
        {"write_probe": False},
        {"probe_doc": {}},
        {"probe_doc": {"memory_events": {"oom_kill": -1}}},
        {"probe_doc": {"memory_events": {"oom_kill": True}}},
    ):
        with pytest.raises(dv.DockerVerifyError) as exc:
            dv.run_isolated_container(
                docker_ref=ref, sh_cmd="true", work_dir=tmp_path / "wbad", timeout=90.0,
                host_lock_path=tmp_path / "bad.lock", runner_fn=_make_fake_runner(**kw),
                wall_fn=lambda: 1700000000.0,
            )
        assert exc.value.reason_code == "DOCKER_PROBE_FAILED"

    p_sym = tmp_path / "psym"
    p_sym.mkdir()
    (p_sym / "_probe_metrics.json").write_bytes(b'{"memory_events":{"oom_kill":0}}')
    with monkeypatch.context() as mp:
        orig_sym = Path.is_symlink
        mp.setattr(Path, "is_symlink", lambda self: True if self.name == "_probe_metrics.json" else orig_sym(self))
        with pytest.raises(dv.DockerVerifyError) as e_ps:
            dv._read_probe_metrics(p_sym)
        assert e_ps.value.reason_code == "DOCKER_PROBE_FAILED"


def test_fast_unit_host_heavy_lock_rejects_concurrent_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Slip #11 + A11 + flock cross-platform: OS lock rejects concurrent runs and unlocks/closes deterministically."""
    real_path_cls = type(tmp_path)
    tmp_base = dv.tempfile.gettempdir()
    with monkeypatch.context() as mp:
        mp.setattr(dv, "Path", real_path_cls)
        mp.setattr(dv.tempfile, "gettempdir", lambda: tmp_base)
        mp.delenv("HHAI_HEAVY_VERIFY_LOCK", raising=False)
        mp.setattr(dv.os, "name", "nt")
        mp.delenv("LOCALAPPDATA", raising=False)
        assert dv.default_host_lock_path() == real_path_cls(tmp_base) / "hhai-heavy-verify" / "heavy_verify.lock"
        mp.setenv("LOCALAPPDATA", str(tmp_path / "la"))
        assert dv.default_host_lock_path() == real_path_cls(tmp_path / "la") / "hhai-heavy-verify" / "heavy_verify.lock"
        mp.setattr(dv.os, "name", "posix")
        assert dv.default_host_lock_path() == real_path_cls(tmp_base) / "heavy_verify.lock"
    lp = tmp_path / "nested" / "heavy.lock"
    monkeypatch.setenv("HHAI_HEAVY_VERIFY_LOCK", str(lp))
    assert dv.default_host_lock_path() == lp
    with dv.host_heavy_lock():
        with pytest.raises(dv.DockerVerifyError) as exc:
            with dv.host_heavy_lock(lp):
                pass
        assert exc.value.reason_code == "HOST_HEAVY_VERIFY_BUSY"
        with pytest.raises(ap.PipelineError) as exc_ap:
            ap._run_host_dso_verify(repo_p=tmp_path, out_zip=tmp_path / "x.zip", dso_timeout=60.0)
        assert exc_ap.value.reason_code == "HOST_HEAVY_VERIFY_BUSY"
    with dv.host_heavy_lock(lp):
        pass

    # Cross-platform _flock_op + open mode 0o600 + symlink rejection + unlock-only-when-locked
    import types
    ops: list[Any] = []
    with monkeypatch.context() as mp:
        ops.clear()
        mp.setattr(dv.os, "name", "nt")
        mp.setattr(dv.os, "lseek", lambda fd, pos, how: ops.append(("lseek", fd, pos, how)))
        fake_msvcrt = types.SimpleNamespace(LK_NBLCK=6, LK_UNLCK=0, locking=lambda fd, mode, n: ops.append(("msvcrt", fd, mode, n)))
        mp.setitem(sys.modules, "msvcrt", fake_msvcrt)
        dv._flock_op(7, True)
        dv._flock_op(7, False)
        assert ops == [("lseek", 7, 0, os.SEEK_SET), ("msvcrt", 7, 6, 1), ("lseek", 7, 0, os.SEEK_SET), ("msvcrt", 7, 0, 1)]

        ops.clear()
        mp.setattr(dv.os, "name", "posix")
        fake_fcntl = types.SimpleNamespace(LOCK_EX=2, LOCK_NB=4, LOCK_UN=8, flock=lambda fd, fl: ops.append(("fcntl", fd, fl)))
        mp.setitem(sys.modules, "fcntl", fake_fcntl)
        dv._flock_op(9, True)
        dv._flock_op(9, False)
        assert ops == [("fcntl", 9, 6), ("fcntl", 9, 8)]

    open_modes: list[int] = []
    closed_fds: list[int] = []
    flock_calls: list[bool] = []
    lp2 = tmp_path / "m1" / "m2" / "l.lock"
    orig_open = os.open
    orig_close = os.close
    with monkeypatch.context() as mp:
        mp.setattr(dv.os, "open", lambda path, flags, mode=0o777: open_modes.append(mode) or orig_open(path, flags, mode))
        mp.setattr(dv.os, "close", lambda fd: closed_fds.append(fd) or orig_close(fd))
        def _fail_lock(fd, lk):
            flock_calls.append(lk)
            if lk:
                raise OSError("busy")

        mp.setattr(dv, "_flock_op", _fail_lock)
        with pytest.raises(dv.DockerVerifyError):
            with dv.host_heavy_lock(lp2):
                pass
        assert open_modes == [0o600] and flock_calls == [True] and len(closed_fds) == 1

    flock_ok: list[bool] = []
    closed_ok: list[int] = []
    with monkeypatch.context() as mp:
        mp.setattr(dv.os, "close", lambda fd: closed_ok.append(fd) or orig_close(fd))
        mp.setattr(dv, "_flock_op", lambda fd, lk: flock_ok.append(lk))
        with dv.host_heavy_lock(lp2):
            pass
        assert flock_ok == [True, False] and len(closed_ok) == 1
        flock_ok.clear()
        closed_ok.clear()
        with pytest.raises(RuntimeError):
            with dv.host_heavy_lock(lp2):
                raise RuntimeError("boom")
        assert flock_ok == [True, False] and len(closed_ok) == 1

    with monkeypatch.context() as mp:
        orig_sym = Path.is_symlink
        mp.setattr(Path, "is_symlink", lambda self: True if self.name == "sym.lock" else orig_sym(self))
        with pytest.raises(dv.DockerVerifyError) as e_ls:
            with dv.host_heavy_lock(tmp_path / "sym.lock"):
                pass
        assert e_ls.value.reason_code == "DOCKER_UNSAFE_MOUNT" and e_ls.value.exit_code == 2


def test_fast_unit_option_a_mounts_readonly_and_missing_output_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Slip #12 + A12 + container edge paths + ap integration."""
    calls: list[list[str]] = []
    create_cmds: list[list[str]] = []
    in_f = tmp_path / "in.bin"
    in_f.write_bytes(b"hello")
    wd = tmp_path / "nested_w" / "w1"
    dst_d = tmp_path / "nested_d" / "dst"
    res = dv.run_isolated_container(
        docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=wd, timeout=90.0,
        in_files=[(in_f, "in.bin")], required_outputs=["out.json"], out_dir_dest=dst_d,
        deps_volume="deps_v", cpus=4, host_lock_path=tmp_path / "l1.lock",
        runner_fn=_make_fake_runner(
            call_log=calls, create_cmds=create_cmds, create_out_files={"out.json": "{}"},
            start_res=(None, False, None, "ok"), inspect_res=(0, False, None, 'warn\n{"OOMKilled": false}'),
        ),
        wall_fn=lambda: 1700000000.0,
    )
    assert res["rc"] == 0 and Path(res["outputs"]["out.json"]).is_file()
    assert len(res["container_name"].rsplit("-", 1)[-1]) == 8
    sess_lbl = [a for a in create_cmds[0] if a.startswith("hhai.session=")][0]
    assert len(sess_lbl.rsplit("-", 1)[-1]) == 8
    assert not any(c[:2] == ["docker", "cp"] for c in calls)
    cc = " ".join(create_cmds[0])
    assert "--read-only" in create_cmds[0] and "--cpus=4" in create_cmds[0] and "--cpuset-cpus=0,1" not in create_cmds[0]
    assert "type=bind" in cc and "readonly" in cc and "target=/work_out" in cc and "target=/opt/deps,readonly" in cc

    # Re-running with already-existing work_dir & out_dir_dest + default cpus=2 + explicit session_id + rc=2
    c2: list[list[str]] = []
    r2 = dv.run_isolated_container(
        docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=wd, timeout=90.0,
        session_id="my-sess-42", required_outputs=["out.json"], out_dir_dest=dst_d, host_lock_path=tmp_path / "l1b.lock",
        runner_fn=_make_fake_runner(create_cmds=c2, create_out_files={"out.json": "{}"}),
        wall_fn=lambda: 1700000000.0,
    )
    assert "--cpuset-cpus=0,1" in c2[0] and "hhai.session=my-sess-42" in c2[0] and r2["rc"] == 0
    r_rc2 = dv.run_isolated_container(
        docker_ref="sha256:" + "a" * 64, sh_cmd="false", work_dir=wd, timeout=90.0,
        host_lock_path=tmp_path / "l1c.lock",
        runner_fn=_make_fake_runner(start_res=(2, False, None, "err2")),
    )
    assert r_rc2["rc"] == 2

    for bad_cr in ((1, False, None, "bad"), (0, True, None, "to"), (0, False, "err", "e")):
        with pytest.raises(dv.DockerVerifyError) as e_cr:
            dv.run_isolated_container(
                docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "wcr", timeout=90.0,
                host_lock_path=tmp_path / "lcr.lock",
                runner_fn=lambda c, w, to, r=bad_cr: (0, False, None, "29.1") if c[:2] == ["docker", "info"] else ((0, False, None, "sha256:" + "a" * 64) if c[:2] == ["docker", "image"] else r),
            )
        assert e_cr.value.reason_code == "DOCKER_UNAVAILABLE"

    with pytest.raises(dv.DockerVerifyError) as e_se:
        dv.run_isolated_container(
            docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "wse", timeout=90.0,
            host_lock_path=tmp_path / "lse.lock",
            runner_fn=_make_fake_runner(start_res=(0, False, "boom", "")),
        )
    assert e_se.value.reason_code == "DOCKER_TIMEOUT"

    for bad_insp in ((0, True, None, "{}"), (0, False, "e", "{}")):
        with pytest.raises(dv.DockerVerifyError) as e_bi:
            dv.run_isolated_container(
                docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "wbi", timeout=90.0,
                host_lock_path=tmp_path / "lbi.lock",
                runner_fn=_make_fake_runner(inspect_res=bad_insp),
            )
        assert e_bi.value.reason_code == "DOCKER_PROBE_FAILED"

    with pytest.raises(dv.DockerVerifyError) as e_out:
        dv.run_isolated_container(
            docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "w2", timeout=90.0,
            required_outputs=["missing.json"], host_lock_path=tmp_path / "l2.lock",
            runner_fn=_make_fake_runner(), wall_fn=lambda: 1700000000.0,
        )
    assert e_out.value.reason_code == "DOCKER_OUTPUT_MISSING"

    with monkeypatch.context() as mp:
        orig_sym = Path.is_symlink
        mp.setattr(Path, "is_symlink", lambda self: True if self.name == "out.json" else orig_sym(self))
        with pytest.raises(dv.DockerVerifyError) as e_osym:
            dv.run_isolated_container(
                docker_ref="sha256:" + "a" * 64, sh_cmd="true", work_dir=tmp_path / "wsym", timeout=90.0,
                required_outputs=["out.json"], host_lock_path=tmp_path / "lsym.lock",
                runner_fn=_make_fake_runner(create_out_files={"out.json": "{}"}),
            )
        assert e_osym.value.reason_code == "DOCKER_OUTPUT_MISSING"

    with monkeypatch.context() as mp:
        seen_rb: list[tuple[Any, ...]] = []
        mp.setattr(dv.bounded_process, "run_bounded", lambda cmd, cwd, to, merge_stderr=False: seen_rb.append((cmd, cwd, to, merge_stderr)) or ap.bounded_process.BoundedResult(0, False, None, b"ok\n", b"", "NOT_NEEDED"))
        assert dv.default_runner(["echo"], ".", 5.0) == (0, False, None, "ok\n")
        assert seen_rb == [(["echo"], ".", 5.0, True)]

    # aud_pipeline Option A integration coverage (fast single-module test for mutation budget)
    cap_run: list[dict[str, Any]] = []
    monkeypatch.setattr(dv, "run_isolated_container", lambda **kw: cap_run.append(kw) or {"rc": 0, "stdout": "", "container_name": "c", "image_id": "sha256:" + "b" * 64})
    ap._docker_run_isolated(docker_ref="repo/img@sha256:" + "d" * 64, sh_cmd="true", work_dir=tmp_path, timeout=90.0, expected_image_id="sha256:" + "e" * 64)
    assert cap_run[0]["cpus"] == 2 and cap_run[0]["expected_image_id"] == "sha256:" + "e" * 64

    git_cmds: list[list[str]] = []
    monkeypatch.setattr(ap, "_clone_isolated", lambda r, dst, td, c, m: Path(dst).mkdir(parents=True, exist_ok=True))
    monkeypatch.setattr(ap, "_run_git_bounded", lambda repo, args, timeout=120.0: git_cmds.append(list(args)) or b"")
    monkeypatch.setattr(ap, "_docker_run_isolated", lambda **kw: (kw["out_dir_dest"].mkdir(parents=True, exist_ok=True) or (kw["out_dir_dest"] / "env_matrix_result.json").write_bytes(b"{}")) if kw.get("out_dir_dest") else None or {"rc": 0, "stdout": "ok\n", "container_name": "c", "image_id": "sha256:" + "b" * 64})
    dar_calls: list[dict[str, Any]] = []
    def _fake_dar_ctr(**kw):
        dar_calls.append(kw)
        if kw.get("out_dir_dest") is not None:
            kw["out_dir_dest"].mkdir(parents=True, exist_ok=True)
            (kw["out_dir_dest"] / "env_matrix_result.json").write_bytes(b'{"rc":0}')
        return {"rc": 0, "stdout": "ok\n", "container_name": "c", "image_id": "sha256:" + "b" * 64}
    monkeypatch.setattr(ap, "_docker_run_isolated", _fake_dar_ctr)
    monkeypatch.setattr(ap.time, "monotonic", iter([10.0, 10.1234, 20.0, 20.1234, 25.0, 25.1234]).__next__)

    d1 = ap._docker_archive_and_run(
        repo_p=tmp_path, base_oid="1" * 40, patch_path=None,
        docker_info={"ref": "sha256:" + "a" * 64, "image_id": None, "repo_digest": None},
        test_targets=["scripts/tests/t.py"], docker_timeout=90.0, host_tested_tree_oid="2" * 40,
    )
    assert d1["elapsed_sec"] == 0.123 and d1["docker_image_digest"] == "sha256:" + "b" * 64 and "env_matrix_result_json" not in d1
    assert dar_calls[0]["out_dir_dest"] is None and dar_calls[0]["required_outputs"] == [] and "exec env -i" in dar_calls[0]["sh_cmd"]
    assert ["add", "-A"] in git_cmds and any("commit" in c for c in git_cmds)
    art_nested = tmp_path / "p1" / "p2" / "res.json"
    d2 = ap._docker_archive_and_run(
        repo_p=tmp_path, base_oid="1" * 40, patch_path=None,
        docker_info={"ref": "repo/img@sha256:" + "a" * 64, "image_id": None, "repo_digest": "repo/img@sha256:" + "a" * 64},
        test_targets=["scripts/tests/t.py"], docker_timeout=90.0, host_tested_tree_oid="2" * 40,
        docker_artifact_json_out=art_nested,
    )
    assert d2["elapsed_sec"] == 0.123 and d2["docker_image_digest"] == "repo/img@sha256:" + "a" * 64 and art_nested.is_file() and d2["env_matrix_result_json"] == str(art_nested)
    assert dar_calls[1]["out_dir_dest"] is not None and dar_calls[1]["required_outputs"] == ["env_matrix_result.json"] and "/work_out/env_matrix_result.json" in dar_calls[1]["sh_cmd"]
    ap._docker_archive_and_run(
        repo_p=tmp_path, base_oid="1" * 40, patch_path=None,
        docker_info={"ref": "sha256:" + "a" * 64, "image_id": None, "repo_digest": None},
        test_targets=["scripts/tests/t.py"], docker_timeout=90.0, host_tested_tree_oid="2" * 40,
        docker_artifact_json_out=art_nested,
    )

    dso_calls: list[dict[str, Any]] = []
    def _fake_dso(**kw):
        dso_calls.append(kw)
        kw["out_dir_dest"].mkdir(parents=True, exist_ok=True)
        (kw["out_dir_dest"] / "dso_out.json").write_bytes(b'{"overall_status":"VERIFIED","canonical_sha256":"c","content_canonical_sha256":"cc","mutation":{"summary":{"survived":0,"caught_timeout":0}}}')
        return {"rc": 0, "stdout": "", "container_name": "d"}
    monkeypatch.setattr(ap, "_docker_run_isolated", _fake_dso)
    monkeypatch.setattr(ap.time, "monotonic", iter([30.0, 30.1234, 40.0, 40.1234]).__next__)
    oz = tmp_path / "p.zip"; oz.write_bytes(b"PK")
    tm = tmp_path / "tm.json"; tm.write_bytes(b"{}")
    ac = tmp_path / "ac.json"; ac.write_bytes(b"{}")
    dj = tmp_path / "d1" / "d2" / "out.json"
    r_dso = ap._run_docker_dso_verify(
        repo_p=tmp_path, base_oid="1" * 40, out_zip=oz,
        docker_info={"ref": "sha256:" + "a" * 64}, dso_timeout=90.0,
        test_map_path=tm, accept_path=ac, out_json_path=dj,
    )
    assert r_dso["elapsed_sec"] == 0.123 and dj.is_file()
    assert "--test-map /work_in/test_map.json" in dso_calls[0]["sh_cmd"] and "--accept /work_in/accept.json" in dso_calls[0]["sh_cmd"]
    assert [n for _, n in dso_calls[0]["in_files"]] == ["base.bundle", "pack.zip", "test_map.json", "accept.json"]
    ap._run_docker_dso_verify(
        repo_p=tmp_path, base_oid="1" * 40, out_zip=oz,
        docker_info={"ref": "sha256:" + "a" * 64}, dso_timeout=90.0, out_json_path=dj,
    )
    with monkeypatch.context() as mp:
        mp.setattr(ap, "_run_host_dso_verify_unlocked", lambda **kw: {"ok": 42})
        assert ap._run_host_dso_verify(repo_p=tmp_path, out_zip=oz, dso_timeout=60.0) == {"ok": 42}

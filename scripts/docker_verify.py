#!/usr/bin/env python3
"""Option A hardware-isolated Docker sandbox engine (TD-177a / Slip v2)."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import bounded_process  # noqa: E402

HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
DIGEST_REF_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9._-]+)?@sha256:[0-9a-f]{64}$")
ID_REF_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class DockerVerifyError(Exception):
    """Fail-closed sandbox error carrying stable exit code and reason code."""

    def __init__(self, reason_code: str, detail: str, *, exit_code: int = 3) -> None:
        super().__init__(detail)
        self.reason_code = reason_code
        self.detail = detail
        self.exit_code = exit_code


def default_runner(cmd: list[str], cwd: str, timeout: float) -> tuple[int | None, bool, str | None, str]:
    """Bounded subprocess helper."""
    r = bounded_process.run_bounded(cmd, cwd, timeout, merge_stderr=True)
    return r.returncode, r.timed_out, r.launch_error, r.stdout.decode("utf-8", errors="replace")


def resolve_container_identity(*, is_windows: bool | None = None, uid_gid_fn: Callable[[], tuple[int, int]] | None = None) -> tuple[int, int, str]:
    """C1: POSIX non-root runs as host uid:gid for 0o700 cleanability; root/Windows use 1000:1000."""
    win = (os.name == "nt") if is_windows is None else bool(is_windows)
    if win:
        return 1000, 1000, "windows"
    uid, gid = (uid_gid_fn() if uid_gid_fn is not None else (os.getuid(), os.getgid()))
    if uid == 0:
        return 1000, 1000, "posix_root"
    return int(uid), int(gid), "posix_nonroot"


def prepare_bind_dirs(
    run_dir: Path,
    in_files: list[tuple[Path, str]],
    *,
    is_windows: bool | None = None,
    uid_gid_fn: Callable[[], tuple[int, int]] | None = None,
    chown_fn: Callable[[Path, int, int], None] | None = None,
) -> tuple[Path, Path, int, int]:
    """Create Option A non-symlink bind mounts with tiered POSIX permissions (zero 0o777/0o1777)."""
    run_dir.mkdir(parents=True, exist_ok=True)
    in_dir, out_dir = run_dir / "in", run_dir / "out"
    in_dir.mkdir(exist_ok=True)
    out_dir.mkdir(exist_ok=True)
    if any(p.is_symlink() for p in (run_dir, in_dir, out_dir)):
        raise DockerVerifyError("DOCKER_UNSAFE_MOUNT", "symlink bind dir", exit_code=2)
    ctr_uid, ctr_gid, mode = resolve_container_identity(is_windows=is_windows, uid_gid_fn=uid_gid_fn)
    modes = {"posix_root": (0o711, 0o755, 0o700, 0o644), "posix_nonroot": (0o700, 0o700, 0o700, 0o600)}.get(mode)
    for src, rel_name in in_files:
        dst = in_dir / Path(rel_name).name
        shutil.copy2(src, dst)
        if modes:
            os.chmod(dst, modes[3])
    if modes:
        if mode == "posix_root":
            (chown_fn or os.chown)(out_dir, ctr_uid, ctr_gid)
        for d, pm in ((run_dir, modes[0]), (in_dir, modes[1]), (out_dir, modes[2])):
            os.chmod(d, pm)
    return in_dir, out_dir, ctr_uid, ctr_gid


def compute_inner_timeout(host_timeout: float, inner_timeout: int | float | None = None) -> int:
    """C3: Enforce inner_timeout + 30 (timeout -k grace) + 10 <= host_timeout."""
    inner = (int(host_timeout) - 45) if inner_timeout is None else int(inner_timeout)
    if host_timeout < (60.0 if inner_timeout is None else 1.0) or inner < 1 or inner + 40 > host_timeout:
        raise DockerVerifyError("DOCKER_TIMEOUT_TOO_SMALL", f"inner={inner}+40 > host={host_timeout}", exit_code=2)
    return inner


def default_host_lock_path() -> Path:
    override = os.environ.get("HHAI_HEAVY_VERIFY_LOCK")
    if override:
        return Path(override)
    base = (Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "hhai-heavy-verify") if os.name == "nt" else Path(tempfile.gettempdir())
    return base / "heavy_verify.lock"


def _flock_op(fd: int, lock: bool) -> None:
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK if lock else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, (fcntl.LOCK_EX | fcntl.LOCK_NB) if lock else fcntl.LOCK_UN)


@contextlib.contextmanager
def host_heavy_lock(lock_path: Path | str | None = None):
    """#11: OS non-blocking lock shared across Docker & host dso_verify (released by kernel on crash)."""
    lp = Path(lock_path) if lock_path else default_host_lock_path()
    lp.parent.mkdir(parents=True, exist_ok=True)
    if lp.is_symlink():
        raise DockerVerifyError("DOCKER_UNSAFE_MOUNT", f"symlink lock: {lp}", exit_code=2)
    fd = os.open(str(lp), os.O_CREAT | os.O_RDWR, 0o600)
    locked = False
    try:
        _flock_op(fd, True)
        locked = True
        yield lp
    except OSError as exc:
        raise DockerVerifyError("HOST_HEAVY_VERIFY_BUSY", f"heavy lock busy ({lp}): {exc}", exit_code=1) from None
    finally:
        if locked:
            try:
                _flock_op(fd, False)
            except OSError:
                pass
        os.close(fd)


def wait_docker_ready(
    runner_fn: Callable[[list[str], str, float], tuple[int | None, bool, str | None, str]],
    *,
    cwd: str = ".",
    max_wait_sec: float = 30.0,
    clock_fn: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> str:
    """#7: Poll `docker info` up to 30s without restarting Docker Desktop."""
    deadline = clock_fn() + max_wait_sec
    while True:
        rc, to, err, out = runner_fn(["docker", "info", "--format", "{{.ServerVersion}}"], cwd, 10.0)
        if rc == 0 and not to and not err and out.strip():
            return out.strip().splitlines()[-1].strip()
        if clock_fn() >= deadline:
            raise DockerVerifyError("DOCKER_UNAVAILABLE", f"docker unavailable within {max_wait_sec}s: {out.strip()}")
        sleep_fn(1.0)


def load_image_manifest(manifest_path: Path) -> dict[str, Any]:
    try:
        doc = json.loads(manifest_path.read_bytes().decode("utf-8"))
        vr = doc["verify_runner"]
        if not (
            doc.get("schema_version") == 1
            and DIGEST_REF_RE.fullmatch(str(doc.get("base_image_ref", "")))
            and ID_REF_RE.fullmatch(str(vr.get("image_id", "")))
            and HEX64_RE.fullmatch(str(doc.get("node_nvmrc_xz_sha256", "")))
            and HEX64_RE.fullmatch(str(doc.get("node_lts_xz_sha256", "")))
        ):
            raise ValueError("invalid manifest fields")
        return doc
    except (OSError, ValueError, TypeError, KeyError, UnicodeDecodeError) as exc:
        raise DockerVerifyError("DOCKER_IMAGE_MANIFEST_INVALID", str(exc), exit_code=2) from None


def verify_tarball_sha256(file_path: Path, expected_sha256: str) -> str:
    """C2(b): Verify downloaded Node tarball SHA-256 against pinned digest."""
    actual = hashlib.sha256(file_path.read_bytes()).hexdigest().lower()
    if actual != expected_sha256.strip().lower():
        raise DockerVerifyError("DOCKER_TARBALL_SHA_MISMATCH", f"{file_path.name}: {actual} != {expected_sha256}", exit_code=1)
    return actual


def verify_image_id(
    docker_ref: str,
    runner_fn: Callable[[list[str], str, float], tuple[int | None, bool, str | None, str]],
    *,
    cwd: str = ".",
    expected_image_id: str | None = None,
) -> str:
    """#8: Verify local `docker image inspect {{.Id}}` matches pinned digest/ID."""
    rc, to, err, out = runner_fn(["docker", "image", "inspect", "--format", "{{.Id}}", docker_ref], cwd, 15.0)
    actual = out.strip()
    if rc != 0 or to or err or not ID_REF_RE.fullmatch(actual):
        raise DockerVerifyError("DOCKER_IMAGE_ID_MISMATCH", f"inspect failed for {docker_ref}: {actual!r}", exit_code=1)
    target = expected_image_id or (docker_ref if ID_REF_RE.fullmatch(docker_ref) else None)
    if target and actual != target:
        raise DockerVerifyError("DOCKER_IMAGE_ID_MISMATCH", f"actual={actual} expected={target}", exit_code=1)
    return actual


def _probe_wrapper_sh(inner_timeout: int, sh_cmd: str) -> str:
    b64 = base64.b64encode(sh_cmd.encode("utf-8")).decode("ascii")
    py_probe = (
        "import json,os,platform,sys; ev={}; "
        "[(ev.__setitem__(k,int(v)) if v.isdigit() else None) for ln in open('/sys/fs/cgroup/memory.events',encoding='utf-8') for k,_,v in [ln.strip().partition(' ')] if k]; "
        "rd=lambda p: (int(open(p,encoding='utf-8').read().strip()),None) if os.path.exists(p) else (None,'unavailable'); "
        "mp,mpr=rd('/sys/fs/cgroup/memory.peak'); pp,ppr=rd('/sys/fs/cgroup/pids.peak'); sv=os.statvfs('/tmp'); "
        "open('/work_out/_probe_metrics.json','w',encoding='utf-8').write(json.dumps({'rc':int(sys.argv[1]),'kernel_version':platform.release(),'memory_events':ev,'memory_peak_bytes':mp,'memory_peak_reason':mpr,'pids_peak':pp,'pids_peak_reason':ppr,'tmpfs_tmp_used_bytes':(sv.f_blocks-sv.f_bavail)*sv.f_frsize,'tmpfs_tmp_avail_bytes':sv.f_bavail*sv.f_frsize}))"
    )
    return (
        f"timeout -k 30 {inner_timeout} sh -c "
        f"\"python3 -c \\\"import base64,os; os.execvp('sh',['sh','-c',base64.b64decode('{b64}').decode()])\\\"\"; "
        f"RC=$?; python3 -c {json.dumps(py_probe)} \"$RC\" || true; exit $RC"
    )


def build_create_cmd(
    *,
    cname: str,
    docker_ref: str,
    wrapped_sh: str,
    in_dir: Path,
    out_dir: Path,
    ctr_uid: int,
    ctr_gid: int,
    cpus: int,
    role: str,
    session_id: str,
    started_epoch: int,
    deps_volume: str | None = None,
) -> list[str]:
    cmd = [
        "docker", "create", "--init", "--network=none", "--user", f"{ctr_uid}:{ctr_gid}", f"--cpus={cpus}",
        *(["--cpuset-cpus=0,1"] if cpus == 2 else []),
        "--memory=3g", "--memory-swap=3g", "--pids-limit=512", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only",
        "--tmpfs", "/tmp:rw,exec,nosuid,size=1536m",
        "--tmpfs", f"/home/tester:rw,exec,nosuid,size=128m,uid={ctr_uid},gid={ctr_gid}",
        "--label", "hhai.bench=1", "--label", f"hhai.role={role}", "--label", f"hhai.session={session_id}", "--label", f"hhai.started={started_epoch}",
        "-e", "PYTHONPYCACHEPREFIX=/tmp/pyc", "-e", "HOME=/home/tester", "-e", "USER=tester", "-e", "LOGNAME=tester", "-e", "LANG=C.UTF-8",
        "-e", f"PYTHON_CPU_COUNT={cpus}",
        "--mount", f"type=bind,source={in_dir},target=/work_in,readonly",
        "--mount", f"type=bind,source={out_dir},target=/work_out",
        *(["--mount", f"type=volume,source={deps_volume},target=/opt/deps,readonly"] if deps_volume else []),
        "--name", cname, docker_ref, "sh", "-c", wrapped_sh,
    ]
    return cmd


def _read_probe_metrics(out_dir: Path) -> dict[str, Any]:
    mp = out_dir / "_probe_metrics.json"
    if mp.is_symlink():
        raise DockerVerifyError("DOCKER_PROBE_FAILED", "_probe_metrics.json symlink")
    try:
        doc = json.loads(mp.read_bytes().decode("utf-8"))
        oom_kill = doc["memory_events"]["oom_kill"]
        if type(oom_kill) is not int or oom_kill < 0:
            raise ValueError("invalid oom_kill")
        return doc
    except (OSError, ValueError, TypeError, KeyError, UnicodeDecodeError) as exc:
        raise DockerVerifyError("DOCKER_PROBE_FAILED", f"corrupt _probe_metrics.json: {exc}") from None


def run_isolated_container(
    *,
    docker_ref: str,
    sh_cmd: str,
    work_dir: Path,
    timeout: float,
    in_files: list[tuple[Path, str]] = (),
    required_outputs: list[str] = (),
    out_dir_dest: Path | None = None,
    deps_volume: str | None = None,
    name_prefix: str = "hhai-ctr",
    cpus: int = 2,
    inner_timeout: int | None = None,
    expected_image_id: str | None = None,
    role: str = "auditor",
    session_id: str | None = None,
    host_lock_path: Path | str | None = None,
    runner_fn: Callable[[list[str], str, float], tuple[int | None, bool, str | None, str]] = default_runner,
    clock_fn: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
    wall_fn: Callable[[], float] = time.time,
    is_windows: bool | None = None,
    uid_gid_fn: Callable[[], tuple[int, int]] | None = None,
    chown_fn: Callable[[Path, int, int], None] | None = None,
) -> dict[str, Any]:
    """Run Option A read-only container with host lock, post-run probes, and guaranteed rm -f before unlock."""
    inner_to = compute_inner_timeout(timeout, inner_timeout)
    sess = session_id or f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
    work_dir.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="hhai-run-", dir=str(work_dir)))
    cname = f"{name_prefix}-{os.getpid()}-{uuid.uuid4().hex[:8]}"

    with host_heavy_lock(host_lock_path):
        docker_ver = wait_docker_ready(runner_fn, cwd=str(work_dir), clock_fn=clock_fn, sleep_fn=sleep_fn)
        actual_id = verify_image_id(docker_ref, runner_fn, cwd=str(work_dir), expected_image_id=expected_image_id)
        in_dir, out_dir, ctr_uid, ctr_gid = prepare_bind_dirs(run_dir, list(in_files), is_windows=is_windows, uid_gid_fn=uid_gid_fn, chown_fn=chown_fn)
        c_cmd = build_create_cmd(
            cname=cname, docker_ref=docker_ref, wrapped_sh=_probe_wrapper_sh(inner_to, sh_cmd),
            in_dir=in_dir, out_dir=out_dir, ctr_uid=ctr_uid, ctr_gid=ctr_gid,
            cpus=cpus, role=role, session_id=sess, started_epoch=int(wall_fn()), deps_volume=deps_volume,
        )
        rc, to, err, out = runner_fn(c_cmd, str(work_dir), 60.0)
        if rc != 0 or to or err:
            raise DockerVerifyError("DOCKER_UNAVAILABLE", out)
        try:
            s_rc, s_to, s_err, s_out = runner_fn(["docker", "start", "-a", cname], str(work_dir), timeout)
            i_rc, i_to, i_err, i_out = runner_fn(["docker", "inspect", "--format", "{{json .State}}", cname], str(work_dir), 20.0)
            if i_rc != 0 or i_to or i_err:
                raise DockerVerifyError("DOCKER_CONTAINER_VANISHED" if "No such object" in i_out else "DOCKER_PROBE_FAILED", i_out)
            try:
                state_doc = json.loads(i_out.strip().splitlines()[-1])
            except (ValueError, TypeError, IndexError) as exc:
                raise DockerVerifyError("DOCKER_PROBE_FAILED", f"inspect json error: {exc}") from None
            if state_doc.get("OOMKilled"):
                raise DockerVerifyError("DOCKER_OOM_KILLED", "State.OOMKilled=true", exit_code=1)
            if s_to or s_err:
                raise DockerVerifyError("DOCKER_TIMEOUT", "docker start timed out")
            if s_rc == 124:
                raise DockerVerifyError("DOCKER_INNER_TIMEOUT", f"inner timeout -k 30 {inner_to} expired", exit_code=1)
            probe = _read_probe_metrics(out_dir)
            if probe["memory_events"]["oom_kill"] > 0:
                raise DockerVerifyError("DOCKER_OOM_KILLED", f"oom_kill={probe['memory_events']['oom_kill']}", exit_code=1)
            copied_out: dict[str, Path] = {}
            if out_dir_dest is not None:
                out_dir_dest.mkdir(parents=True, exist_ok=True)
            for req in required_outputs:
                src_p = out_dir / req
                if src_p.is_symlink() or not src_p.is_file():
                    raise DockerVerifyError("DOCKER_OUTPUT_MISSING", f"missing output: {req}", exit_code=1)
                dst_p = (out_dir_dest / req) if out_dir_dest is not None else src_p
                if out_dir_dest is not None:
                    shutil.copy2(src_p, dst_p)
                copied_out[req] = dst_p
            return {
                "rc": 0 if s_rc is None else int(s_rc), "stdout": s_out, "container_name": cname, "docker_version": docker_ver,
                "image_id": actual_id, "probe_metrics": probe, "out_dir": str(out_dir),
                "outputs": {k: str(v) for k, v in copied_out.items()},
            }
        finally:
            runner_fn(["docker", "rm", "-f", cname], str(work_dir), 30.0)

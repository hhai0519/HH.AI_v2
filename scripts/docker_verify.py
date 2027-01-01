#!/usr/bin/env python3
"""Option A hardware-isolated Docker sandbox engine (TD-177a / TD-177b / Slip v2)."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any, Callable

DEFAULT_EXPECTED_SKIP_DELTA: dict[str, int] = {}
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_TS_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T[0-9:.]+Z\s+")
_HEX40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_CHECKOUT_SHA_RE = re.compile(r"git checkout --progress --force ([0-9a-fA-F]{40})\b")
_TRACK_SPLIT_RE = re.compile(r"^NODE_VERSION_ACTUAL=(v\d+\.\d+\.\d+)$", re.MULTILINE)
_CHECK18_CNT_RE = re.compile(r"audited-\* tag 共 (\d+) 個")
_CHECK18_NONE_RE = re.compile(r"repo 中無 audited-\* tag")

import bounded_process  # noqa: E402

HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
DIGEST_REF_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9._-]+)?@sha256:[0-9a-f]{64}$")
ID_REF_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
BENCH_NAME_PREFIXES = ("hhai-bench-", "hhai-dso-", "hhai-envm-", "hhai-ctr-")
EXECUTOR_CMDLINE_RE = re.compile(r"(?:^|[\s\"'/])(?:scripts/)?(?:batch_runner|prompt_intake)\.py(?=$|[\s\"'])", re.IGNORECASE)
WIN_PROC_PS_CMD = (
    "Get-CimInstance Win32_Process | Select-Object ProcessId,CommandLine | "
    "ForEach-Object { if ($_.CommandLine) { ('{0}' + [char]9 + '{1}') -f $_.ProcessId, ($_.CommandLine -replace '[\\r\\n]+',' ') } }"
)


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
    """#11 + NB#1: OS non-blocking lock shared across Docker & host dso_verify; body OSError propagates."""
    lp = Path(lock_path) if lock_path else default_host_lock_path()
    lp.parent.mkdir(parents=True, exist_ok=True)
    if lp.is_symlink():
        raise DockerVerifyError("DOCKER_UNSAFE_MOUNT", f"symlink lock: {lp}", exit_code=2)
    fd = os.open(str(lp), os.O_CREAT | os.O_RDWR, 0o600)
    locked = False
    try:
        try:
            _flock_op(fd, True)
        except OSError as exc:
            raise DockerVerifyError("HOST_HEAVY_VERIFY_BUSY", f"heavy lock busy ({lp}): {exc}", exit_code=1) from None
        locked = True
        yield lp
    finally:
        if locked:
            try:
                _flock_op(fd, False)
            except OSError:
                pass
        os.close(fd)


HOST_PROC_PROBE_TIMEOUT_SEC = 45.0
HOST_PROC_PROBE_MAX_ATTEMPTS = 2
HOST_PROC_PROBE_ERR_MSG_LIMIT = 300
_POSIX_PS_ROW_RE = re.compile(r"^\s*\d+\s+")


def _safe_probe_err_excerpt(out: str, *, posix_ps: bool = False) -> str:
    """Drop process rows carrying command lines/tokens and bound probe error text."""
    kept: list[str] = []
    for ln in out.split("\n"):
        if "\t" in ln:
            continue
        if posix_ps and _POSIX_PS_ROW_RE.match(ln):
            continue
        s = ln.strip()
        if s:
            kept.append(s)
    return "; ".join(kept)[:HOST_PROC_PROBE_ERR_MSG_LIMIT]


def _run_host_proc_probe(
    cmd: list[str],
    cwd: str,
    runner_fn: Callable[[list[str], str, float], tuple[int | None, bool, str | None, str]],
    timeout: float,
    label: str,
    *,
    posix_ps: bool = False,
) -> str:
    """Run host process probe with timeout-only retry (max 2 attempts) and secret-safe errors."""
    for attempt in range(1, HOST_PROC_PROBE_MAX_ATTEMPTS + 1):
        rc, to, err, out = runner_fn(cmd, cwd, timeout)
        if rc == 0 and not to and err is None:
            if attempt > 1:
                sys.stderr.write(f"HOST_PROCESS_PROBE_RETRY attempt={attempt}\n")
            return out
        if to is True and err is None and attempt < HOST_PROC_PROBE_MAX_ATTEMPTS:
            continue
        out_bytes = len(out.encode("utf-8", errors="replace"))
        excerpt = _safe_probe_err_excerpt(out, posix_ps=posix_ps)
        raise DockerVerifyError(
            "DOCKER_PROBE_FAILED",
            f"{label} failed: attempt={attempt} rc={rc} timed_out={to} err={err!r} out_bytes={out_bytes} msg={excerpt}",
        )
    raise DockerVerifyError("DOCKER_PROBE_FAILED", f"{label} failed: exhausted attempts")


def list_host_processes(
    *,
    is_windows: bool | None = None,
    runner_fn: Callable[[list[str], str, float], tuple[int | None, bool, str | None, str]] = default_runner,
    proc_root: Path = Path("/proc"),
    cwd: str = ".",
    timeout: float = HOST_PROC_PROBE_TIMEOUT_SEC,
) -> list[tuple[int, str]]:
    """C4(a): Read-only host process table via Win32_Process (Windows) or /proc|ps (POSIX)."""
    win = (os.name == "nt") if is_windows is None else bool(is_windows)
    if win:
        out = _run_host_proc_probe(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", WIN_PROC_PS_CMD],
            cwd,
            runner_fn,
            timeout,
            "Win32_Process",
            posix_ps=False,
        )
        rows = []
        for ln in out.splitlines():
            p_s, sep, cmd = ln.partition("\t")
            if sep and p_s.strip().isdigit():
                rows.append((int(p_s.strip()), cmd))
        if not rows:
            raise DockerVerifyError("DOCKER_PROBE_FAILED", "Win32_Process returned empty host process list")
        return rows
    if proc_root.is_dir():
        rows = []
        for ent in proc_root.iterdir():
            if ent.name.isdigit():
                try:
                    raw = (ent / "cmdline").read_bytes()
                    rows.append((int(ent.name), raw.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()))
                except OSError:
                    pass
        if not rows:
            raise DockerVerifyError("DOCKER_PROBE_FAILED", "/proc returned empty host process list")
        return rows
    out = _run_host_proc_probe(
        ["ps", "-eo", "pid=,args="],
        cwd,
        runner_fn,
        timeout,
        "ps",
        posix_ps=True,
    )
    rows = [(int(ps[0]), ps[1]) for ln in out.splitlines() if len(ps := ln.strip().split(None, 1)) == 2 and ps[0].isdigit()]
    if not rows:
        raise DockerVerifyError("DOCKER_PROBE_FAILED", "ps returned empty host process list")
    return rows


def check_host_executor_busy(
    *,
    is_windows: bool | None = None,
    proc_list_fn: Callable[[], list[tuple[int, str]]] | None = None,
    runner_fn: Callable[[list[str], str, float], tuple[int | None, bool, str | None, str]] = default_runner,
    current_pid: int | None = None,
    cwd: str = ".",
) -> None:
    """C4(a): Fail-closed HOST_EXECUTOR_BUSY if batch_runner.py or prompt_intake.py is running."""
    self_pid = os.getpid() if current_pid is None else int(current_pid)
    procs = proc_list_fn() if proc_list_fn is not None else list_host_processes(is_windows=is_windows, runner_fn=runner_fn, cwd=cwd)
    if not any(pid == self_pid for pid, _ in procs):
        raise DockerVerifyError("DOCKER_PROBE_FAILED", f"host process probe missing self pid={self_pid}")
    for pid, cmdline in procs:
        if pid != self_pid and EXECUTOR_CMDLINE_RE.search(cmdline.replace("\\", "/")):
            raise DockerVerifyError("HOST_EXECUTOR_BUSY", f"active executor pid={pid}", exit_code=1)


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


def sweep_stale_bench_containers(
    runner_fn: Callable[[list[str], str, float], tuple[int | None, bool, str | None, str]],
    *,
    session_id: str,
    now_epoch: float,
    stale_sec: float = 7200.0,
    cwd: str = ".",
) -> list[str]:
    """Slip #2: Sweep only hhai.bench=1 containers owned by session_id or stale/invalid started."""
    fmt = '{{.ID}}\t{{.Names}}\t{{.State}}\t{{.Label "hhai.bench"}}\t{{.Label "hhai.session"}}\t{{.Label "hhai.started"}}'
    rc, to, err, out = runner_fn(["docker", "ps", "-a", "--format", fmt], cwd, 15.0)
    if rc != 0 or to or err:
        raise DockerVerifyError("DOCKER_PROBE_FAILED", f"docker ps -a failed: {out}")
    removed: list[str] = []
    for ln in out.splitlines():
        cols = (ln.split("\t") + ["", "", "", "", "", ""])[:6]
        cid, _nm, _st, bench_lbl, sess_lbl, started_lbl = (c.strip() for c in cols)
        if bench_lbl != "1":
            continue
        stale = (not started_lbl.isdigit()) or (int(now_epoch) - int(started_lbl) > stale_sec)
        if cid and (sess_lbl == session_id or stale):
            r_rc, r_to, r_err, r_out = runner_fn(["docker", "rm", "-f", cid], cwd, 30.0)
            if r_rc != 0 or r_to or r_err:
                raise DockerVerifyError("DOCKER_PROBE_FAILED", f"docker rm -f {cid} failed: {r_out}")
            removed.append(cid)
    return removed


def check_busy_bench_containers(
    runner_fn: Callable[[list[str], str, float], tuple[int | None, bool, str | None, str]],
    *,
    cwd: str = ".",
) -> None:
    """Slip #1: Reject active bench containers (hhai.bench=1 or bench prefixes); ignore hhai-dashboard."""
    fmt = '{{.ID}}\t{{.Names}}\t{{.Label "hhai.bench"}}'
    rc, to, err, out = runner_fn(["docker", "ps", "--format", fmt], cwd, 15.0)
    if rc != 0 or to or err:
        raise DockerVerifyError("DOCKER_PROBE_FAILED", f"docker ps failed: {out}")
    for ln in out.splitlines():
        cols = (ln.split("\t") + ["", "", ""])[:3]
        _cid, raw_name, bench_lbl = (c.strip() for c in cols)
        cname = raw_name.lstrip("/")
        if bench_lbl == "1" or cname.startswith(BENCH_NAME_PREFIXES):
            raise DockerVerifyError("DOCKER_VERIFY_BUSY", f"busy container: {cname}", exit_code=1)


def check_container_clock_skew(
    docker_ref: str,
    runner_fn: Callable[[list[str], str, float], tuple[int | None, bool, str | None, str]],
    *,
    wall_fn: Callable[[], float] = time.time,
    ctr_uid: int = 1000,
    ctr_gid: int = 1000,
    role: str = "auditor",
    session_id: str = "clock",
    max_skew_sec: float = 5.0,
    cwd: str = ".",
) -> float:
    """Slip #3: Verify interval-bounded host-vs-container UTC clock skew <= 5.0s."""
    t0 = wall_fn()
    cmd = [
        "docker", "run", "--rm", "--init", "--network=none", "--user", f"{ctr_uid}:{ctr_gid}",
        "--memory=128m", "--pids-limit=64", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only",
        "--label", "hhai.bench=1", "--label", f"hhai.role={role}", "--label", f"hhai.session={session_id}",
        "--label", f"hhai.started={int(t0)}", docker_ref, "date", "-u", "+%s",
    ]
    rc, to, err, out = runner_fn(cmd, cwd, 20.0)
    t1 = wall_fn()
    tok = out.strip().splitlines()[-1].strip() if out.strip() else ""
    if rc != 0 or to or err or not tok.isdigit():
        raise DockerVerifyError("DOCKER_PROBE_FAILED", f"clock probe failed: {out!r}")
    ctr_epoch = int(tok)
    skew = max(0.0, t0 - ctr_epoch, ctr_epoch - t1)
    if skew > max_skew_sec:
        raise DockerVerifyError("DOCKER_CLOCK_SKEW", f"clock skew {skew:.2f}s > {max_skew_sec}s", exit_code=1)
    return skew


def _slice_gate4_text(txt: str) -> str:
    g4 = "\n".join(_TS_PREFIX_RE.sub("", _ANSI_RE.sub("", ln)) for ln in txt.replace("\r\n", "\n").splitlines())
    _, sep, rest = g4.partition("[GATE] Running unit_tests:")
    return (rest if sep else g4).partition("[GATE] Running webapp_tests:")[0]


def _extract_check18_tag_info(txt: str) -> tuple[str | None, int | None]:
    m = _CHECK18_CNT_RE.search(txt)
    if m:
        return m.group(0), int(m.group(1))
    m0 = _CHECK18_NONE_RE.search(txt)
    if m0:
        return m0.group(0), 0
    return None, None


def parse_pytest_skipped_entries(txt: str) -> tuple[dict[str, int], int]:
    """C2: Parse unfolded 'SKIPPED <nodeid> - <reason>' rows in Gate 4 summaries."""
    counts: dict[str, int] = {}
    in_sum = False
    for raw in _slice_gate4_text(txt).splitlines():
        s = raw.strip()
        if re.match(r"^=+ short test summary info =+$", s):
            in_sum = True
        elif not in_sum:
            continue
        elif s.startswith(("===", "[GATE]")) or re.match(r"^\d+\s+(?:passed|failed|skipped|error)", s):
            in_sum = False
        else:
            m = re.match(r"^SKIPPED\s+(.+)$", s)
            if m:
                head, sep, tail = m.group(1).split(" - ", 1)[0].strip().partition("::")
                key = head.replace("\\", "/").removeprefix("./") + sep + tail
                counts[key] = counts.get(key, 0) + 1
    sorted_counts = dict(sorted(counts.items()))
    return sorted_counts, sum(sorted_counts.values())


def build_verify_all_sh(
    *,
    host_tested_tree_oid: str,
    tracks: list[tuple[str, str, str]],
    verify_mode: str,
    expected_audited_tag_count: int | None = None,
) -> str:
    """Slip #10 + R2 + N1 + C2: Build container script running verify_all.py across selected Node tracks."""
    inner_py = (
        "import glob,json,os,re,shutil,subprocess,sys,time\n"
        f"oid,tracks,mode,exp_tags={host_tested_tree_oid!r},{tracks!r},{verify_mode!r},{expected_audited_tag_count!r}\n"
        "def clean():\n"
        "  for p in ['/tmp/pyc','/tmp/g4dur',*glob.glob('/tmp/pytest-of-*'),*glob.glob('/tmp/g4dur.*'),*glob.glob('/tmp/hhai-gate4-*')]:\n"
        "    shutil.rmtree(p,ignore_errors=True) if os.path.isdir(p) else (os.unlink(p) if os.path.lexists(p) else None)\n"
        "def parse_sum(txt):\n"
        "  g4,sep,g5=txt.partition('[GATE] Running webapp_tests:')\n"
        "  mw=re.search(r'(\\d+) passed',g5) if sep else None; wp=int(mw.group(1)) if mw else None\n"
        "  mg=re.search(r'GATE4_GROUPS_RESULT status=\\w+ collected=\\d+ counted=\\d+ passed=(\\d+) skipped=(\\d+) failures=(\\d+) errors=(\\d+)',g4)\n"
        "  if mg: return {'passed':int(mg.group(1)),'skipped':int(mg.group(2)),'failed':int(mg.group(3)),'errors':int(mg.group(4)),'webapp_passed':wp,'reason':'parsed'},'parsed'\n"
        "  ms=re.findall(r'^(\\d+ (?:passed|failed|skipped|error)[^\\n]*) in [0-9.]+s',g4,re.M)\n"
        "  if ms:\n"
        "    d={'passed':0,'skipped':0,'failed':0,'errors':0}\n"
        "    for tk in ms[-1].split(','):\n"
        "      m=re.match(r'\\s*(\\d+)\\s+(passed|skipped|failed|errors?)',tk)\n"
        "      if m: k=m.group(2); d['errors' if k.startswith('error') else k]=int(m.group(1))\n"
        "    return {**d,'webapp_passed':wp,'reason':'parsed'},'parsed'\n"
        "  return None,'unparsed'\n"
        "def parse_skips(txt):\n"
        "  g4=txt.partition('[GATE] Running webapp_tests:')[0]; c={}; ins=False\n"
        "  for ln in g4.splitlines():\n"
        "    s=ln.strip()\n"
        "    if re.match(r'^=+ short test summary info =+$',s): ins=True; continue\n"
        "    if not ins: continue\n"
        "    if s.startswith('===') or re.match(r'^\\d+\\s+(?:passed|failed|skipped|error)',s): ins=False; continue\n"
        "    m=re.match(r'^SKIPPED\\s+(.+)$',s)\n"
        "    if m: k=m.group(1).split(' - ',1)[0].strip(); c[k]=c.get(k,0)+1\n"
        "  sc={k:c[k] for k in sorted(c)}; return sc,sum(sc.values())\n"
        "clean()\n"
        "subprocess.run(['git','clone','-q','-c','core.autocrlf=false','/work_in/repo.bundle','/tmp/work'],check=True)\n"
        "toid=subprocess.check_output(['git','-C','/tmp/work','rev-parse','HEAD^{tree}'],text=True).strip()\n"
        "ctags=len([l for l in subprocess.check_output(['git','-C','/tmp/work','tag','-l','audited-*'],text=True).splitlines() if l.strip()])\n"
        "print(f'CONTAINER_TREE_OID={toid} CONTAINER_AUDITED_TAGS={ctags}',flush=True)\n"
        "if toid!=oid: print('TREE_OID_MISMATCH',flush=True); sys.exit(9)\n"
        "runs=[]\n"
        "for tname,ever,nbin in tracks:\n"
        "  clean(); subprocess.run(['git','-C','/tmp/work','clean','-fdx','-q'],check=True); os.makedirs('/tmp/pyc',exist_ok=True)\n"
        "  env={'PATH':nbin+':/usr/local/bin:/usr/bin:/bin','HOME':'/home/tester','USER':'tester','LOGNAME':'tester','PYTHONPYCACHEPREFIX':'/tmp/pyc','LANG':'C.UTF-8','PYTHONUTF8':'1','PYTHONIOENCODING':'utf-8','PYTHON_CPU_COUNT':os.environ.get('PYTHON_CPU_COUNT','4')}\n"
        "  if mode=='grouped': env['HHAI_GATE_DURATIONS_PREFIX']='/tmp/g4dur'; env['HHAI_REPORT_SKIPPED']='1'\n"
        "  else: env['CI']='true'; env['GITHUB_ACTIONS']='true'\n"
        "  nv=subprocess.check_output(['node','--version'],env=env,text=True).strip()\n"
        "  print(f'NODE_TRACK={tname} EXPECTED=v{ever} ACTUAL={nv}',flush=True)\n"
        "  if nv!=f'v{ever}': sys.exit(8)\n"
        "  st=time.monotonic()\n"
        "  p=subprocess.run(['python3','scripts/verify_all.py'],cwd='/tmp/work',env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding='utf-8',errors='replace')\n"
        "  el=round(time.monotonic()-st,3); sys.stdout.write(p.stdout); sys.stdout.flush()\n"
        "  ps,pr=parse_sum(p.stdout); sk,skc=parse_skips(p.stdout)\n"
        "  mc=re.search(r'audited-\\* tag 共 (\\d+) 個',p.stdout); mn=re.search(r'repo 中無 audited-\\* tag',p.stdout)\n"
        "  tinfo,tcnt=(mc.group(0),int(mc.group(1))) if mc else ((mn.group(0),0) if mn else (None,None))\n"
        "  runs.append({'track':tname,'expected_node_version':ever,'actual_node_version':nv,'rc':p.returncode,'attempt_count':1,'has_all_5_gates_passed':'ALL 5 GATES PASSED' in p.stdout,'has_gate4_groups_pass':'GATE4_GROUPS_RESULT status=PASS' in p.stdout,'pytest_summary':ps,'pytest_summary_reason':pr,'check18_audited_tag_info':tinfo,'check18_audited_tag_count':tcnt,'skipped_entries':sk,'skipped_entries_count':skc,'elapsed_sec':el,'output_tail':p.stdout.splitlines()[-15:]})\n"
        "  clean()\n"
        "open('/work_out/verify_all_result.json','w',encoding='utf-8').write(json.dumps({'schema_version':1,'verify_mode':mode,'tested_tree_oid':toid,'expected_audited_tag_count':exp_tags,'container_audited_tag_count':ctags,'runs':runs},indent=2))\n"
        "sys.exit(0 if all(r['rc']==0 for r in runs) else 1)\n"
    )
    b64 = base64.b64encode(inner_py.encode("utf-8")).decode("ascii")
    return f"python3 -c \"import base64; exec(base64.b64decode('{b64}').decode())\""


def _validate_verify_all_doc(
    doc: Any,
    *,
    expected_tracks: list[tuple[str, str]],
    verify_mode: str,
    expected_audited_tag_count: int | None = None,
) -> dict[str, Any]:
    if not isinstance(doc, dict) or doc.get("schema_version") != 1 or not isinstance(doc.get("runs"), list):
        raise DockerVerifyError("DOCKER_PROBE_FAILED", "corrupt verify_all_result.json schema")
    runs = doc["runs"]
    if len(runs) != len(expected_tracks):
        raise DockerVerifyError("DOCKER_VERIFY_ALL_FAILED", f"tracks len={len(runs)} expected={len(expected_tracks)}", exit_code=1)
    for row, (tname, ever) in zip(runs, expected_tracks):
        if row.get("track") != tname or row.get("attempt_count") != 1 or row.get("actual_node_version") != f"v{ever}":
            raise DockerVerifyError("DOCKER_VERIFY_ALL_FAILED", f"track/node/attempt mismatch: {row.get('track')}", exit_code=1)
        if row.get("rc") != 0:
            raise DockerVerifyError("DOCKER_VERIFY_ALL_FAILED", f"verify_all rc={row.get('rc')} on {tname}", exit_code=1)
        if not row.get("has_all_5_gates_passed") or (verify_mode == "grouped" and not row.get("has_gate4_groups_pass")):
            raise DockerVerifyError("DOCKER_VERIFY_ALL_MARKER_MISSING", f"missing gate pass marker on {tname}", exit_code=1)
    if expected_audited_tag_count is not None:
        if doc.get("container_audited_tag_count") != expected_audited_tag_count:
            raise DockerVerifyError("DOCKER_VERIFY_ALL_TAG_MISMATCH", f"container tags={doc.get('container_audited_tag_count')} expected={expected_audited_tag_count}", exit_code=1)
        for row in runs:
            if row.get("check18_audited_tag_count") != expected_audited_tag_count:
                raise DockerVerifyError("DOCKER_VERIFY_ALL_TAG_MISMATCH", f"check18 tags={row.get('check18_audited_tag_count')} expected={expected_audited_tag_count}", exit_code=1)
    return doc


def validate_verify_all_result(
    result_path: Path,
    *,
    expected_tracks: list[tuple[str, str]],
    verify_mode: str,
    expected_audited_tag_count: int | None = None,
) -> dict[str, Any]:
    """Slip #10 + R2 + N1: Validate verify_all_result.json fail-closed without retry."""
    if result_path.is_symlink():
        raise DockerVerifyError("DOCKER_PROBE_FAILED", "verify_all_result.json symlink")
    try:
        doc = json.loads(result_path.read_bytes().decode("utf-8"))
    except (OSError, ValueError, TypeError, UnicodeDecodeError) as exc:
        raise DockerVerifyError("DOCKER_PROBE_FAILED", f"corrupt verify_all_result.json: {exc}") from None
    return _validate_verify_all_doc(
        doc, expected_tracks=expected_tracks, verify_mode=verify_mode,
        expected_audited_tag_count=expected_audited_tag_count,
    )


def _parse_sequential_gate4_counts(seg_txt: str) -> tuple[int, int, int, int]:
    g4_txt = _slice_gate4_text(seg_txt)
    ms = re.findall(r"^(\d+ (?:passed|failed|skipped|error)[^\n]*) in [0-9.]+s", g4_txt, re.M)
    if not ms:
        raise DockerVerifyError("PARITY_CI_LOG_INVALID", "missing Gate 4 pytest summary line", exit_code=1)
    d = {"passed": 0, "skipped": 0, "failed": 0, "errors": 0}
    for tk in ms[-1].split(","):
        m = re.match(r"\s*(\d+)\s+(passed|skipped|failed|errors?)", tk)
        if m:
            k = m.group(2)
            d["errors" if k.startswith("error") else k] = int(m.group(1))
    return d["passed"], d["skipped"], d["failed"], d["errors"]


def parse_ci_verify_log_tracks(ci_log_bytes: bytes) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """C1 + N2: Extract checkout SHAs and per-Node verify stats from raw GitHub verify log."""
    norm_txt = "\n".join(_TS_PREFIX_RE.sub("", _ANSI_RE.sub("", ln)) for ln in ci_log_bytes.decode("utf-8", errors="replace").splitlines())
    seen_shas = list(dict.fromkeys(m.group(1).lower() for m in _CHECKOUT_SHA_RE.finditer(norm_txt)))
    parts = _TRACK_SPLIT_RE.split(norm_txt)
    tracks: dict[str, dict[str, Any]] = {}
    for idx in range(1, len(parts), 2):
        ver, seg = parts[idx], parts[idx + 1]
        passed, skipped, failed, errors = _parse_sequential_gate4_counts(seg)
        _, sep, g5 = seg.partition("[GATE] Running webapp_tests:")
        mw = re.search(r"(\d+)\s+passed\s+in\s+[0-9.]+s", g5) if sep else None
        sk_entries, sk_cnt = parse_pytest_skipped_entries(seg)
        _, tag_cnt = _extract_check18_tag_info(seg)
        tracks[ver] = {
            "passed": passed,
            "skipped": skipped,
            "failed": failed,
            "errors": errors,
            "webapp_passed": int(mw.group(1)) if mw else None,
            "has_all_5_gates_passed": "ALL 5 GATES PASSED" in seg,
            "check18_audited_tag_count": tag_cnt,
            "skipped_entries": sk_entries,
            "skipped_entries_count": sk_cnt,
        }
    return seen_shas, tracks


def _parity_req(cond: bool, code: str, detail: str) -> None:
    if not cond:
        raise DockerVerifyError(code, detail, exit_code=1)


def compare_docker_ci_parity(
    docker_doc: dict[str, Any],
    ci_log_bytes: bytes,
    *,
    expected_ci_head_sha: str,
    expected_tree_oid: str,
    expected_audited_tag_count: int | None = None,
    expected_skip_delta: dict[str, int] | None = None,
) -> dict[str, Any]:
    """C1 + N1 + C2 + N2: Enforce SHA/tree binding and 3 Docker-vs-CI parity rules."""
    want_sha = expected_ci_head_sha.lower()
    checkout_shas, ci_tracks = parse_ci_verify_log_tracks(ci_log_bytes)
    _parity_req(checkout_shas == [want_sha], "PARITY_SHA_MISMATCH", f"checkout={checkout_shas} expected={[want_sha]}")
    _parity_req(isinstance(docker_doc, dict) and docker_doc.get("tested_tree_oid") == expected_tree_oid, "PARITY_TREE_MISMATCH", f"tree mismatch")

    runs_raw = docker_doc.get("runs")
    _parity_req(isinstance(runs_raw, list) and bool(runs_raw), "DOCKER_VERIFY_ALL_FAILED", "empty runs")
    v_mode = docker_doc.get("verify_mode")
    if v_mode not in ("sequential", "grouped"):
        raise DockerVerifyError("DOCKER_PROBE_FAILED", f"invalid verify_mode: {v_mode}")
    exp_tracks = [(r.get("track"), r.get("expected_node_version")) for r in runs_raw]
    vdoc = _validate_verify_all_doc(
        docker_doc, expected_tracks=exp_tracks, verify_mode=v_mode,
        expected_audited_tag_count=expected_audited_tag_count,
    )

    docker_by_ver = {r["actual_node_version"]: r for r in vdoc["runs"]}
    _parity_req(set(docker_by_ver) == set(ci_tracks), "PARITY_TRACK_MISMATCH", f"docker={sorted(docker_by_ver)} ci={sorted(ci_tracks)}")

    want_delta = Counter(dict(DEFAULT_EXPECTED_SKIP_DELTA if expected_skip_delta is None else expected_skip_delta))
    track_reports: dict[str, Any] = {}
    for ver in sorted(docker_by_ver):
        dr, cr = docker_by_ver[ver], ci_tracks[ver]
        ps = dr.get("pytest_summary")
        _parity_req(isinstance(ps, dict) and ps.get("failed") == 0 and ps.get("errors") == 0, "PARITY_GATES_FAILED", f"docker failed {ver}")
        _parity_req(cr["has_all_5_gates_passed"] and cr["failed"] == 0 and cr["errors"] == 0, "PARITY_GATES_FAILED", f"ci failed {ver}")
        dt, ct = dr.get("check18_audited_tag_count"), cr["check18_audited_tag_count"]
        _parity_req(dt is not None and dt == ct, "PARITY_TAG_COUNT_MISMATCH", f"tags {ver}: {dt} vs {ct}")

        d_total = int(ps["passed"]) + int(ps["skipped"])
        _parity_req(d_total == cr["passed"] + cr["skipped"], "PARITY_TOTAL_MISMATCH", f"total {ver}: {d_total}")

        d_ent = dr.get("skipped_entries")
        _parity_req(isinstance(d_ent, dict) and sum(int(v) for v in d_ent.values()) == int(ps["skipped"]), "PARITY_SKIPPED_ENTRIES_INCOMPLETE", f"docker entries {ver}")
        _parity_req(cr["skipped_entries_count"] == cr["skipped"], "PARITY_SKIPPED_ENTRIES_INCOMPLETE", f"ci entries {ver}")

        c_docker, c_ci = Counter({k: int(v) for k, v in d_ent.items()}), Counter(cr["skipped_entries"])
        _parity_req((c_docker - c_ci) == want_delta and not (c_ci - c_docker), "PARITY_SKIP_SET_MISMATCH", f"skip delta {ver}")

        dw, cw = ps.get("webapp_passed"), cr["webapp_passed"]
        _parity_req(isinstance(dw, int) and dw >= 1 and dw == cw, "PARITY_WEBAPP_MISMATCH", f"webapp {ver}: {dw} vs {cw}")
        track_reports[ver] = {"total": d_total, "docker_skipped": ps["skipped"], "ci_skipped": cr["skipped"], "webapp_passed": dw, "audited_tags": dt}

    return {"status": "PASS", "ci_head_sha": want_sha, "tested_tree_oid": expected_tree_oid, "tracks": track_reports}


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
    wall_fn: Callable[[], float] | None = None,
    is_windows: bool | None = None,
    uid_gid_fn: Callable[[], tuple[int, int]] | None = None,
    chown_fn: Callable[[Path, int, int], None] | None = None,
    proc_list_fn: Callable[[], list[tuple[int, str]]] | None = None,
) -> dict[str, Any]:
    """Run Option A read-only container with C4(a), C1 sweep->busy order, #3 clock, rm -f, and OBS#1 cleanup."""
    inner_to = compute_inner_timeout(timeout, inner_timeout)
    sess = session_id or f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
    wf = wall_fn or time.time
    work_dir.mkdir(parents=True, exist_ok=True)
    cname = f"{name_prefix}-{os.getpid()}-{uuid.uuid4().hex[:8]}"

    with host_heavy_lock(host_lock_path):
        check_host_executor_busy(is_windows=is_windows, proc_list_fn=proc_list_fn, runner_fn=runner_fn, cwd=str(work_dir))
        docker_ver = wait_docker_ready(runner_fn, cwd=str(work_dir), clock_fn=clock_fn, sleep_fn=sleep_fn)
        actual_id = verify_image_id(docker_ref, runner_fn, cwd=str(work_dir), expected_image_id=expected_image_id)
        sweep_stale_bench_containers(runner_fn, session_id=sess, now_epoch=wf(), cwd=str(work_dir))
        check_busy_bench_containers(runner_fn, cwd=str(work_dir))
        run_dir = Path(tempfile.mkdtemp(prefix="hhai-run-", dir=str(work_dir)))
        created = False
        ok_return = False
        try:
            in_dir, out_dir, ctr_uid, ctr_gid = prepare_bind_dirs(run_dir, list(in_files), is_windows=is_windows, uid_gid_fn=uid_gid_fn, chown_fn=chown_fn)
            clock_skew = check_container_clock_skew(
                docker_ref, runner_fn, wall_fn=wf, ctr_uid=ctr_uid, ctr_gid=ctr_gid, role=role, session_id=sess, cwd=str(work_dir),
            )
            c_cmd = build_create_cmd(
                cname=cname, docker_ref=docker_ref, wrapped_sh=_probe_wrapper_sh(inner_to, sh_cmd),
                in_dir=in_dir, out_dir=out_dir, ctr_uid=ctr_uid, ctr_gid=ctr_gid,
                cpus=cpus, role=role, session_id=sess, started_epoch=int(wf()), deps_volume=deps_volume,
            )
            rc, to, err, out = runner_fn(c_cmd, str(work_dir), 60.0)
            if rc != 0 or to or err:
                raise DockerVerifyError("DOCKER_UNAVAILABLE", out)
            created = True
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
            ok_return = True
            return {
                "rc": 0 if s_rc is None else int(s_rc), "stdout": s_out, "container_name": cname, "docker_version": docker_ver,
                "image_id": actual_id, "clock_skew_sec": round(clock_skew, 3), "probe_metrics": probe, "out_dir": str(out_dir),
                "outputs": {k: str(v) for k, v in copied_out.items()},
            }
        finally:
            if created:
                runner_fn(["docker", "rm", "-f", cname], str(work_dir), 30.0)
            if (not ok_return) or (out_dir_dest is not None) or (not required_outputs):
                shutil.rmtree(run_dir, ignore_errors=not ok_return)

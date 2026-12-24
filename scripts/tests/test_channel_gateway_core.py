#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/tests/test_channel_gateway_core.py

Canonical CI unit test gate integration for Channel Gateway pure control core.
Validates:
A. runtime/channel-gateway/package.json exists with zero dependencies and zero devDependencies.
B. runtime/channel-gateway/package-lock.json exists with zero third-party packages.
C. test-policy.json schema and zero-unregistered-skips enforcement.
D. .nvmrc and package.json engines / test script consistency.
E. Dynamic discovery of runtime/channel-gateway/tests/*.test.js test suites.
F. Per-file and combined Node test runner execution via TAP reporter.
G. Node.js built-in SQLite smoke contract (DatabaseSync, in-memory, no ExperimentalWarning).
H. Negative policy canary tests ensuring TAP parser and skip registry fail closed.
Every child process started by this referee runs through scripts/bounded_process.py:
a timeout terminates the whole process tree and fails the test (B-107 slice 2).
"""

import ast
import base64
import json
import os
import re
import sys
import time
import types
import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
GATEWAY_DIR = os.path.join(REPO_ROOT, "runtime", "channel-gateway")
PACKAGE_JSON_PATH = os.path.join(GATEWAY_DIR, "package.json")
PACKAGE_LOCK_PATH = os.path.join(GATEWAY_DIR, "package-lock.json")
TEST_POLICY_PATH = os.path.join(GATEWAY_DIR, "test-policy.json")
NVMRC_PATH = os.path.join(REPO_ROOT, ".nvmrc")
TESTS_DIR = os.path.join(GATEWAY_DIR, "tests")

if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)
from scripts.bounded_process import process_alive as bounded_process_alive  # noqa: E402
from scripts.bounded_process import run_bounded, tasklist_alive  # noqa: E402

# Time limits for child processes started by this referee. Observed Windows CI durations:
# longest single suite about 20 s, combined run about 45 s.
NODE_TEST_FILE_TIMEOUT_SEC = 300
NODE_COMBINED_TIMEOUT_SEC = 600
SHORT_COMMAND_TIMEOUT_SEC = 120


def _universal_newlines(data: bytes) -> str:
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def run_bounded_text(cmd: list[str], timeout: int) -> types.SimpleNamespace:
    """Run cmd from REPO_ROOT with a time limit and whole-tree termination; a timeout or launch error fails."""
    res = run_bounded(cmd, cwd=REPO_ROOT, timeout=timeout)
    stdout = _universal_newlines(res.stdout)
    stderr = _universal_newlines(res.stderr)
    assert res.launch_error is None, f"{cmd[0]} could not be started: {res.launch_error}"
    assert not res.timed_out, (
        f"{' '.join(cmd[:3])} exceeded {timeout}s; process tree {res.kill_status}\n"
        f"STDOUT:\n{stdout}\nSTDERR:\n{stderr}"
    )
    return types.SimpleNamespace(returncode=res.returncode, stdout=stdout, stderr=stderr)


FORBIDDEN_LAUNCH_MODULES = ("subprocess", "importlib", "multiprocessing", "pty")
OS_LAUNCH_NAMES = ("system", "popen", "fork", "forkpty")
OS_LAUNCH_PREFIXES = ("spawn", "exec", "posix_spawn")


def _is_os_launcher(name: str) -> bool:
    return name in OS_LAUNCH_NAMES or name.startswith(OS_LAUNCH_PREFIXES)


def find_unbounded_process_calls(source: str) -> list[str]:
    """Return process-launch references that bypass run_bounded.

    Syntactic guard: imports of subprocess, importlib, multiprocessing or pty (any alias or
    from-import), __import__, os launch functions (system, popen, fork, spawn*, exec*,
    posix_spawn*) through os, an alias of os or a from-import, and "from os import *".
    Dynamic lookups such as getattr(os, name) or eval are outside its reach.
    """
    tree = ast.parse(source)
    os_names = {"os"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            os_names.update(a.asname for a in node.names if a.name == "os" and a.asname)
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] in FORBIDDEN_LAUNCH_MODULES:
                    hits.append((node.lineno, f"import {a.name}"))
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module.split(".")[0] in FORBIDDEN_LAUNCH_MODULES:
                hits.append((node.lineno, f"from {module} import"))
            elif module == "os":
                for a in node.names:
                    if a.name == "*" or _is_os_launcher(a.name):
                        hits.append((node.lineno, f"from os import {a.name}"))
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id == "subprocess" or (node.value.id in os_names and _is_os_launcher(node.attr)):
                hits.append((node.lineno, f"{node.value.id}.{node.attr}"))
        elif isinstance(node, ast.Name) and node.id == "__import__":
            hits.append((node.lineno, "__import__"))
    return [f"line {n}: {what}" for n, what in sorted(hits)]


def process_alive(pid: int) -> bool:
    """Shared liveness probe (scripts/bounded_process.py); a failed platform query raises, never reports death."""
    return bounded_process_alive(pid)


def discover_gateway_test_files() -> list[str]:
    """Dynamically discover all regular *.test.js files in TESTS_DIR in deterministic sorted order."""
    if not os.path.isdir(TESTS_DIR):
        raise AssertionError(f"Gateway tests directory missing: {TESTS_DIR}")

    files = []
    for entry in os.listdir(TESTS_DIR):
        full_path = os.path.join(TESTS_DIR, entry)
        if os.path.isfile(full_path) and entry.endswith(".test.js"):
            files.append(os.path.abspath(full_path))

    files.sort()
    if len(files) == 0:
        raise AssertionError(f"No .test.js files found in {TESTS_DIR}")
    return files


def load_gateway_test_policy() -> dict:
    """Strictly load and validate runtime/channel-gateway/test-policy.json."""
    if not os.path.isfile(TEST_POLICY_PATH):
        raise AssertionError(f"test-policy.json missing at {TEST_POLICY_PATH}")

    with open(TEST_POLICY_PATH, "r", encoding="utf-8") as f:
        policy = json.load(f)

    if not isinstance(policy, dict):
        raise AssertionError("test-policy.json must be a JSON object")

    allowed_top_keys = {"schemaVersion", "approvedSkips"}
    actual_top_keys = set(policy.keys())
    if actual_top_keys != allowed_top_keys:
        raise AssertionError(
            f"test-policy.json top-level keys mismatch. Expected {allowed_top_keys}, got {actual_top_keys}"
        )

    if policy.get("schemaVersion") != 1:
        raise AssertionError(f"test-policy.json schemaVersion must be 1, got {policy.get('schemaVersion')}")

    approved_skips = policy.get("approvedSkips")
    if not isinstance(approved_skips, list):
        raise AssertionError("approvedSkips must be a list")

    allowed_entry_keys = {"platform", "testName", "reasonPrefix"}
    seen_entries = set()

    for idx, entry in enumerate(approved_skips):
        if not isinstance(entry, dict):
            raise AssertionError(f"approvedSkips[{idx}] must be a dict")
        entry_keys = set(entry.keys())
        if entry_keys != allowed_entry_keys:
            raise AssertionError(
                f"approvedSkips[{idx}] keys mismatch. Expected {allowed_entry_keys}, got {entry_keys}"
            )
        for key in allowed_entry_keys:
            val = entry.get(key)
            if not isinstance(val, str) or not val.strip():
                raise AssertionError(f"approvedSkips[{idx}].{key} must be a non-empty string, got {val!r}")

        entry_tuple = (entry["platform"], entry["testName"], entry["reasonPrefix"])
        if entry_tuple in seen_entries:
            raise AssertionError(f"Duplicate approvedSkips entry detected: {entry_tuple}")
        seen_entries.add(entry_tuple)

    return policy


def parse_node_tap_skips(tap_output: str) -> tuple[dict, list[dict]]:
    """
    Parse Node TAP output summary and individual skipped test lines.
    Fails closed if TAP summary lacks skipped or todo count, or if parsed count != summary count.
    """
    m_tests = re.search(r"^#\s+tests\s+(\d+)", tap_output, re.MULTILINE)
    m_pass = re.search(r"^#\s+pass\s+(\d+)", tap_output, re.MULTILINE)
    m_fail = re.search(r"^#\s+fail\s+(\d+)", tap_output, re.MULTILINE)
    m_cancelled = re.search(r"^#\s+cancelled\s+(\d+)", tap_output, re.MULTILINE)
    m_skipped = re.search(r"^#\s+skipped\s+(\d+)", tap_output, re.MULTILINE)
    m_todo = re.search(r"^#\s+todo\s+(\d+)", tap_output, re.MULTILINE)

    if not m_skipped:
        raise AssertionError("TAP summary missing '# skipped N' line (FAIL-CLOSED)")
    if not m_todo:
        raise AssertionError("TAP summary missing '# todo N' line (FAIL-CLOSED)")

    summary = {
        "tests": int(m_tests.group(1)) if m_tests else None,
        "pass": int(m_pass.group(1)) if m_pass else None,
        "fail": int(m_fail.group(1)) if m_fail else 0,
        "cancelled": int(m_cancelled.group(1)) if m_cancelled else 0,
        "skipped": int(m_skipped.group(1)),
        "todo": int(m_todo.group(1)),
    }

    skip_pattern = re.compile(
        r"^(?:ok|not ok)\s+\d+\s+-\s+(?P<name>.+?)\s+#\s*SKIP(?:\s+(?P<reason>.*))?$",
        re.MULTILINE
    )
    parsed_skips = []
    for match in skip_pattern.finditer(tap_output):
        test_name = match.group("name").strip()
        reason = (match.group("reason") or "").strip()
        parsed_skips.append({"testName": test_name, "reason": reason})

    if len(parsed_skips) != summary["skipped"]:
        raise AssertionError(
            f"TAP summary skipped count ({summary['skipped']}) does not match parsed individual skip count ({len(parsed_skips)}) (FAIL-CLOSED)"
        )

    return summary, parsed_skips


def assert_registered_skips(tap_output: str, policy: dict, current_platform: str = sys.platform):
    """
    Enforce ZERO UNREGISTERED SKIPS policy:
    1. fail == 0, cancelled == 0, todo == 0.
    2. Every skipped test must match an approved entry in test-policy.json for current_platform.
    """
    summary, skips = parse_node_tap_skips(tap_output)

    if summary["fail"] > 0:
        raise AssertionError(f"TAP reported fail > 0: {summary['fail']}")
    if summary["cancelled"] > 0:
        raise AssertionError(f"TAP reported cancelled > 0: {summary['cancelled']}")
    if summary["todo"] > 0:
        raise AssertionError(f"TAP reported todo > 0: {summary['todo']}")

    approved_for_platform = [
        entry for entry in policy.get("approvedSkips", [])
        if entry.get("platform") == current_platform
    ]

    for skip in skips:
        matched = False
        for approved in approved_for_platform:
            if approved["testName"] == skip["testName"] and skip["reason"].startswith(approved["reasonPrefix"]):
                matched = True
                break
        if not matched:
            raise AssertionError(
                f"Unregistered skip on platform '{current_platform}': "
                f"testName='{skip['testName']}', reason='{skip['reason']}'"
            )


TIMING_MARKER_PREFIX = "KNOWN_FOLDER_BRIDGE_MS="
STRICT_TIMING_REGEX = re.compile(r"^(?:#\s*)?KNOWN_FOLDER_BRIDGE_MS=(\d+)$")


def parse_and_validate_timing_markers(tap_output: str) -> list[int]:
    r"""
    Parse and validate KNOWN_FOLDER_BRIDGE_MS timing markers from captured stdout.
    Strict fail-closed grammar:
    - If any line contains KNOWN_FOLDER_BRIDGE_MS=, the complete logical line must match:
      ^(?:#\s*)?KNOWN_FOLDER_BRIDGE_MS=(\d+)$
    - Otherwise raises AssertionError (FAIL CLOSED).
    - Returns list of parsed non-negative integer millisecond values.
    """
    markers = []
    for line in tap_output.splitlines():
        trimmed = line.strip()
        if TIMING_MARKER_PREFIX in trimmed:
            m = STRICT_TIMING_REGEX.match(trimmed)
            if not m:
                raise AssertionError(
                    f"Malformed or contaminated KNOWN_FOLDER_BRIDGE_MS line (FAIL-CLOSED): {trimmed!r}"
                )
            val = int(m.group(1))
            markers.append(val)
    return markers


def get_expected_timing_marker_count(test_file: str | None, current_platform: str) -> int:
    """
    Returns the expected number of timing markers:
    - On non-win32 platforms: 0
    - On win32:
      - If test_file is None (combined runner): 1
      - If test_file basename is 'local-config-loader.test.js': 1
      - For every other test_file: 0
    """
    if current_platform != "win32":
        return 0
    if test_file is None:
        return 1
    if os.path.basename(test_file) == "local-config-loader.test.js":
        return 1
    return 0


def assert_timing_marker_count(markers: list[int], test_file: str | None, current_platform: str):
    """
    Pure validation helper asserting exact expected timing marker count for platform and suite.
    """
    expected = get_expected_timing_marker_count(test_file, current_platform)
    if len(markers) != expected:
        suite_desc = os.path.basename(test_file) if test_file else "combined"
        raise AssertionError(
            f"Expected {expected} timing marker(s) for '{suite_desc}' on platform '{current_platform}', "
            f"got {len(markers)}: {markers} (FAIL-CLOSED)"
        )


def forward_timing_markers(markers: list[int]):
    """
    Re-emit ONLY normalized KNOWN_FOLDER_BRIDGE_MS=<integer> lines.
    Never re-emit surrounding successful Node TAP stdout/stderr.
    """
    for val in markers:
        print(f"KNOWN_FOLDER_BRIDGE_MS={val}")


CREDM_MARKER_KEYS = [
    "CREDM_SYN_WRITE_MS",
    "CREDM_PROV_READ_EXISTING_MS",
    "CREDM_SYN_DEL_MS",
    "CREDM_PROV_READ_MISSING_MS",
]
CREDM_PROVIDER_MAX_MS = 15000
CREDM_LINE_REGEX = re.compile(r"^(?:#\s*)?([A-Za-z0-9_]+)=(.*)$")
STRICT_INT_REGEX = re.compile(r"^\d+$")


def parse_and_validate_credman_timing_markers(tap_output: str, expect_markers: bool) -> dict[str, int]:
    r"""
    Parse and validate CREDM timing markers from captured stdout/TAP.
    - If expect_markers is True:
        - Must contain exact four markers, each exactly once.
        - Any unknown CREDM_* marker -> AssertionError (FAIL CLOSED).
        - Any duplicate marker -> AssertionError (FAIL CLOSED).
        - Any malformed line containing CREDM_ -> AssertionError (FAIL CLOSED).
        - Any negative / non-integer value -> AssertionError (FAIL CLOSED).
        - CREDM_PROV_READ_EXISTING_MS <= 15000, else AssertionError.
        - CREDM_PROV_READ_MISSING_MS <= 15000, else AssertionError.
    - If expect_markers is False:
        - Must contain zero CREDM markers. Any CREDM line -> AssertionError (FAIL CLOSED).
    Returns dict mapping marker key to integer value.
    """
    found_markers = {}
    for line in tap_output.splitlines():
        trimmed = line.strip()
        if "CREDM_" in trimmed:
            m = CREDM_LINE_REGEX.match(trimmed)
            if not m:
                raise AssertionError(f"Malformed CREDM line (FAIL-CLOSED): {trimmed!r}")
            key, val_str = m.group(1), m.group(2)
            if not key.startswith("CREDM_"):
                raise AssertionError(f"Malformed CREDM key prefix (FAIL-CLOSED): {trimmed!r}")
            if key not in CREDM_MARKER_KEYS:
                raise AssertionError(f"Unknown CREDM marker key '{key}' (FAIL-CLOSED)")
            if not STRICT_INT_REGEX.match(val_str):
                raise AssertionError(f"Malformed or negative CREDM value '{val_str}' for '{key}' (FAIL-CLOSED)")
            if key in found_markers:
                raise AssertionError(f"Duplicate CREDM marker '{key}' (FAIL-CLOSED)")
            found_markers[key] = int(val_str)

    if not expect_markers:
        if found_markers:
            raise AssertionError(f"Expected zero CREDM markers, got {list(found_markers.keys())} (FAIL-CLOSED)")
        return found_markers

    for expected_key in CREDM_MARKER_KEYS:
        if expected_key not in found_markers:
            raise AssertionError(f"Missing required CREDM marker '{expected_key}' (FAIL-CLOSED)")

    read_existing = found_markers["CREDM_PROV_READ_EXISTING_MS"]
    if read_existing > CREDM_PROVIDER_MAX_MS:
        raise AssertionError(
            f"CREDM_PROV_READ_EXISTING_MS ({read_existing}ms) exceeded threshold {CREDM_PROVIDER_MAX_MS}ms (FAIL-CLOSED)"
        )

    read_missing = found_markers["CREDM_PROV_READ_MISSING_MS"]
    if read_missing > CREDM_PROVIDER_MAX_MS:
        raise AssertionError(
            f"CREDM_PROV_READ_MISSING_MS ({read_missing}ms) exceeded threshold {CREDM_PROVIDER_MAX_MS}ms (FAIL-CLOSED)"
        )

    return found_markers


def should_expect_credman_markers(test_file: str | None, current_platform: str) -> bool:
    """
    Returns True if exact four CREDM markers are expected for the suite and platform:
    - On non-win32 platforms: False
    - On win32:
      - If test_file is None (combined runner): True
      - If test_file basename is 'windows-credential-manager-provider.test.js': True
      - For every other test_file: False
    """
    if current_platform != "win32":
        return False
    if test_file is None:
        return True
    return os.path.basename(test_file) == "windows-credential-manager-provider.test.js"


DISCOVERED_TEST_FILES = discover_gateway_test_files()


def test_channel_gateway_package_json_zero_dependencies():
    """Requirement A: package.json exists, is private, and has zero dependencies."""
    assert os.path.isfile(PACKAGE_JSON_PATH), f"package.json missing at {PACKAGE_JSON_PATH}"

    with open(PACKAGE_JSON_PATH, "r", encoding="utf-8") as f:
        pkg = json.load(f)

    assert pkg.get("private") is True, "package.json must have private: true"

    deps = pkg.get("dependencies", {})
    assert len(deps) == 0, f"dependencies must be empty/absent, found: {deps}"

    dev_deps = pkg.get("devDependencies", {})
    assert len(dev_deps) == 0, f"devDependencies must be empty/absent, found: {dev_deps}"


def test_channel_gateway_package_lock_exists():
    """Requirement B: package-lock.json exists and contains no third-party packages."""
    assert os.path.isfile(PACKAGE_LOCK_PATH), f"package-lock.json missing at {PACKAGE_LOCK_PATH}"

    with open(PACKAGE_LOCK_PATH, "r", encoding="utf-8") as f:
        lock = json.load(f)

    packages = lock.get("packages", {})
    non_root_packages = [k for k in packages.keys() if k != ""]
    assert len(non_root_packages) == 0, f"package-lock.json must not have dependencies: {non_root_packages}"


def test_channel_gateway_test_policy_schema():
    """Requirement C: test-policy.json strictly complies with approved skips schema."""
    policy = load_gateway_test_policy()
    assert policy.get("schemaVersion") == 1
    assert isinstance(policy.get("approvedSkips"), list)


def _g12_semver(text: str) -> tuple[int, int, int]:
    """Strict three-component stable semver; do not pin a particular major."""
    match = re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", text)
    assert match is not None, f"Invalid stable Node semver: {text!r}"
    return tuple(int(part) for part in match.groups())


def _g12_engine_floor(text: str) -> tuple[int, int, int]:
    """Single lower bound, open upper bound; reject unreviewed range syntax."""
    match = re.fullmatch(r">=([0-9]+\.[0-9]+\.[0-9]+)", text)
    assert match is not None, f"Node engines must have open upper bound: {text!r}"
    return _g12_semver(match.group(1))


def _g12_load_node_policy() -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    assert os.path.isfile(NVMRC_PATH), f".nvmrc missing at {NVMRC_PATH}"
    with open(NVMRC_PATH, 'r', encoding='utf-8') as f:
        baseline = _g12_semver(f.read().strip())
    with open(PACKAGE_JSON_PATH, 'r', encoding='utf-8') as f:
        pkg = json.load(f)
    floor = _g12_engine_floor(pkg.get('engines', {}).get('node', ''))
    assert baseline >= floor, f".nvmrc baseline {baseline} is below engines floor {floor}"
    return baseline, floor


def test_channel_gateway_nvmrc_and_engines_consistency():
    """Requirement D: .nvmrc is validated source; engines is open-ended lower bound."""
    _g12_load_node_policy()
    with open(PACKAGE_JSON_PATH, 'r', encoding='utf-8') as f:
        pkg = json.load(f)
    with open(PACKAGE_LOCK_PATH, 'r', encoding='utf-8') as f:
        lock = json.load(f)
    engine = pkg['engines']['node']
    assert lock.get('packages', {}).get('', {}).get('engines', {}).get('node') == engine, (
        'package-lock root engines must equal package.json engines')
    # Scoped policy is executable-facing authority; prevent future drift back to Node 24-only.
    with open(os.path.join(GATEWAY_DIR, 'AGENTS.md'), 'r', encoding='utf-8') as f:
        scoped = f.read()
    assert '## 9. Node.js' in scoped
    node_section = scoped.split('## 9. Node.js', 1)[1].split('## 10.', 1)[0]
    assert engine in node_section
    assert '>=24.15.0 <25' not in node_section
    assert '.node-lts-version' in node_section
    assert '`verify`' in node_section and '`gateway-windows`' in node_section
    test_script = pkg.get('scripts', {}).get('test', '')
    assert test_script == 'node --test --test-reporter=tap "tests/*.test.js"', (
        f"package.json scripts.test must be automatic quoted glob, got: {test_script!r}")
    assert 'channel-control.test.js' not in test_script
    assert 'durable-state-store.test.js' not in test_script


def test_g12_node_range_semver_canaries():
    """Version tests must fail closed independent of a hard-coded Node major."""
    baseline, floor = _g12_load_node_policy()
    assert baseline >= floor
    assert _g12_semver('.'.join(map(str, floor))) == floor
    newer = (floor[0] + 2, 0, 0)
    assert newer >= floor  # Open upper bound admits newer majors (feature smoke still required).
    for bad in ('24', 'v24.21.0', '24.21.0-alpha', '024.21.0', '24.x.0', ''):
        with pytest.raises(AssertionError):
            _g12_semver(bad)
    for bad in ('^24.15.0', '>=24.15.0 <25', '>=24.15.0 || >=26', '', '24.15.0'):
        with pytest.raises(AssertionError):
            _g12_engine_floor(bad)


def test_g12_runtime_admission_uses_live_repo_sources(monkeypatch):
    """A1 guard: use real repo .nvmrc/engines, mock only external version probes.

    This is a parser canary, NOT a real Windows/Node26 runtime or CI test.
    """
    from scripts import runtime_readiness as rr

    # This is a Node range parser canary, not a production uv/Python admission test.
    # The latter has separate fail-closed tests and must never be bypassed in the CLI.
    monkeypatch.setattr(rr, 'uv_admission', lambda root: None)
    pytest_pin, baseline, clauses = rr._pins(REPO_ROOT)
    assert baseline == _g12_load_node_policy()[0]
    assert pytest_pin
    assert clauses
    node_bin = 'C:/G12-Synthetic/node.exe'
    monkeypatch.setattr(rr.shutil, 'which', lambda name: node_bin if name == 'node' else None)

    def read_admission(version):
        def fake_invoke(argv, *, pytest_probe=False):
            if list(argv) == [sys.executable, '-m', 'pytest', '--version']:
                assert pytest_probe
                return f'pytest {pytest_pin}'
            assert list(argv) == [node_bin, '--version']
            assert not pytest_probe
            return version
        monkeypatch.setattr(rr, '_invoke', fake_invoke)
        return rr.check(REPO_ROOT)

    pinned = os.path.join(REPO_ROOT, '.node-lts-version')
    pinned_release = _g12_semver(open(pinned, encoding='utf-8').read().strip())
    assert pinned_release[0] > baseline[0]
    for candidate in ('v' + '.'.join(map(str, baseline)), 'v26.12.1', 'v' + '.'.join(map(str, pinned_release))):
        assert read_admission(candidate)['node'] == candidate
    with pytest.raises(rr.RuntimeMismatch, match='^NODE_RANGE_MISMATCH$'):
        read_admission('v24.20.9')


def test_g12_lts_version_file_is_a_reviewed_source():
    with open(os.path.join(REPO_ROOT, '.node-lts-version'), encoding='utf-8') as f:
        target = _g12_semver(f.read().strip())
    baseline, floor = _g12_load_node_policy()
    assert target > baseline and target >= floor
    assert (baseline[0], target[0]) == (24, 26), (
        'G12/B-126 reviewed Node majors are exactly baseline 24 and target 26; '
        'any future LTS upgrade (including 27) requires new G12/B-126 acceptance'
    )


def test_g12_required_ci_jobs_cover_baseline_and_pinned_node26():
    """Baseline and pinned Node26 must stay inside existing fail-closed required jobs."""
    workflow = os.path.join(REPO_ROOT, '.github', 'workflows', 'verify.yml')
    with open(workflow, 'r', encoding='utf-8') as f:
        body = f.read()
    assert body.count('\n  verify:\n') == 1
    assert body.count('\n  gateway-windows:\n') == 1
    first, second = body.split('\n  gateway-windows:\n')
    for segment, test_command in ((first, 'python3 scripts/verify_all.py'),
                                  (second, 'python -m pytest scripts/tests/test_channel_gateway_core.py -v -rfEP')):
        baseline = segment.index('node-version-file: ".nvmrc"')
        linux = test_command.startswith('python3 ')
        expected_guard = ('test "$actual" = "v$expected"' if linux else
                          'if ($actual -cne "v$expected") { throw "NODE_VERSION_MISMATCH" }')
        expected_read_baseline = ('< .nvmrc)' if linux else "Get-Content -LiteralPath '.nvmrc' -Raw")
        expected_read_target = ('< .node-lts-version)' if linux else
                                "Get-Content -LiteralPath '.node-lts-version' -Raw")
        first_read = segment.index(expected_read_baseline, baseline)
        first_guard = segment.index(expected_guard, first_read)
        first_test = segment.index(test_command, first_guard)
        pinned_node26 = segment.index('node-version-file: ".node-lts-version"', first_test)
        second_read = segment.index(expected_read_target, pinned_node26)
        second_guard = segment.index(expected_guard, second_read)
        second_test = segment.index(test_command, second_guard)
        assert baseline < first_read < first_guard < first_test < pinned_node26 < second_read < second_guard < second_test
        assert segment.count(expected_guard) == 2, 'Both node versions must be checked fail-closed'
        assert segment.count('NODE_VERSION_ACTUAL') == 2, 'Both actual Node versions must be logged'
        assert segment.count('NODE_VERSION_EXPECTED') == 2, 'Both expected Node versions must be logged'
        assert segment.count(test_command) == 2
        assert segment.count('node-version-file: ".nvmrc"') == 1
        assert segment.count('node-version-file: ".node-lts-version"') == 1
        assert 'continue-on-error: true' not in segment
        assert 'if: always()' not in segment


def test_channel_gateway_discovery_contract():
    """Requirement E: Dynamic discovery finds regular .test.js files deterministically."""
    files = discover_gateway_test_files()
    assert len(files) >= 1, "At least 1 test file must be discovered"
    for path in files:
        assert os.path.isfile(path), f"Discovered path must be a regular file: {path}"
        assert path.endswith(".test.js"), f"Discovered file must have .test.js extension: {path}"


@pytest.mark.parametrize("test_file", DISCOVERED_TEST_FILES, ids=[os.path.basename(f) for f in DISCOVERED_TEST_FILES])
def test_channel_gateway_individual_test_file(test_file):
    """Requirement F: Run each discovered test suite via Node TAP runner and verify zero unregistered skips."""
    assert os.path.isfile(test_file), f"Test file missing: {test_file}"
    rel_path = os.path.relpath(test_file, REPO_ROOT).replace("\\", "/")

    res = run_bounded_text(["node", "--test", "--test-reporter=tap", rel_path], NODE_TEST_FILE_TIMEOUT_SEC)

    markers = parse_and_validate_timing_markers(res.stdout)
    forward_timing_markers(markers)

    expect_credman = should_expect_credman_markers(test_file, current_platform=sys.platform)
    credman_markers = parse_and_validate_credman_timing_markers(res.stdout, expect_markers=expect_credman)
    if sys.platform == "win32" and os.path.basename(test_file) == "windows-credential-manager-provider.test.js":
        for k in CREDM_MARKER_KEYS:
            print(f"{k}={credman_markers[k]}")

    assert res.returncode == 0, (
        f"{os.path.basename(test_file)} failed with code {res.returncode}:\n"
        f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    )

    assert_timing_marker_count(markers, test_file, current_platform=sys.platform)

    policy = load_gateway_test_policy()
    assert_registered_skips(res.stdout, policy)


def test_channel_gateway_combined_node_test_runner():
    """Requirement F: Run all discovered test suites together and verify zero unregistered skips."""
    files = discover_gateway_test_files()
    rel_paths = [os.path.relpath(p, REPO_ROOT).replace("\\", "/") for p in files]

    cmd = ["node", "--test", "--test-reporter=tap"] + rel_paths
    res = run_bounded_text(cmd, NODE_COMBINED_TIMEOUT_SEC)

    markers = parse_and_validate_timing_markers(res.stdout)
    forward_timing_markers(markers)

    expect_credman = should_expect_credman_markers(None, current_platform=sys.platform)
    parse_and_validate_credman_timing_markers(res.stdout, expect_markers=expect_credman)

    assert res.returncode == 0, (
        f"Combined node --test failed with code {res.returncode}:\n"
        f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    )

    assert_timing_marker_count(markers, None, current_platform=sys.platform)

    policy = load_gateway_test_policy()
    assert_registered_skips(res.stdout, policy)


def test_channel_gateway_node_sqlite_smoke():
    """Requirement G: current Node satisfies engine floor; SQLite read/write/close without ExperimentalWarning."""
    _, floor = _g12_load_node_policy()
    ver_res = run_bounded_text(['node', '--version'], SHORT_COMMAND_TIMEOUT_SEC)
    assert ver_res.returncode == 0, f"node --version failed: {ver_res.stderr}"
    raw_ver = ver_res.stdout.strip()
    assert raw_ver.startswith('v'), f"Node --version output invalid: {raw_ver!r}"
    actual = _g12_semver(raw_ver[1:])
    assert actual >= floor, f"Node {actual} is below supported engines floor {floor}"

    smoke_script = (
        "const { DatabaseSync } = require('node:sqlite');\n"
        "if (!DatabaseSync) { throw new Error('DatabaseSync missing'); }\n"
        "const db = new DatabaseSync(':memory:');\n"
        "try {\n"
        "  db.exec('CREATE TABLE g12_probe (id INTEGER PRIMARY KEY, value TEXT NOT NULL)');\n"
        "  const result = db.prepare('INSERT INTO g12_probe (value) VALUES (?)').run('roundtrip');\n"
        "  if (result.changes !== 1) { throw new Error('Insert failed'); }\n"
        "  const row = db.prepare('SELECT value FROM g12_probe WHERE id = ?').get(result.lastInsertRowid);\n"
        "  if (!row || row.value !== 'roundtrip') { throw new Error('Readback failed'); }\n"
        "} finally { db.close(); }\n"
    )
    smoke_res = run_bounded_text(['node', '-e', smoke_script], SHORT_COMMAND_TIMEOUT_SEC)
    assert smoke_res.returncode == 0, (
        f"node:sqlite CRUD smoke failed: {smoke_res.stderr}\nstdout: {smoke_res.stdout}")
    assert 'ExperimentalWarning' not in smoke_res.stderr, (
        f"node:sqlite emitted ExperimentalWarning: {smoke_res.stderr}")


def test_canary_a_registered_windows_skip_passes():
    """Requirement H (Canary A): registered Windows skip passes under win32 platform."""
    policy = load_gateway_test_policy()
    tap = (
        "TAP version 13\n"
        "ok 1 - normal test\n"
        "ok 2 - LocalConfigLoader - 9. repo-external symlink resolving into repo rejected 或 capability-aware skip # SKIP Symlink creation not permitted in this environment (EPERM)\n"
        "1..2\n"
        "# tests 2\n"
        "# suites 0\n"
        "# pass 1\n"
        "# fail 0\n"
        "# cancelled 0\n"
        "# skipped 1\n"
        "# todo 0\n"
    )
    assert_registered_skips(tap, policy, current_platform="win32")


def test_canary_b_unknown_test_skip_fails():
    """Requirement H (Canary B): unknown test skip fails closed."""
    policy = load_gateway_test_policy()
    tap = (
        "TAP version 13\n"
        "ok 1 - normal test\n"
        "ok 2 - UnregisteredSuite - 1. unknown test # SKIP Symlink creation not permitted in this environment\n"
        "1..2\n"
        "# tests 2\n"
        "# suites 0\n"
        "# pass 1\n"
        "# fail 0\n"
        "# cancelled 0\n"
        "# skipped 1\n"
        "# todo 0\n"
    )
    with pytest.raises(AssertionError, match="Unregistered skip"):
        assert_registered_skips(tap, policy, current_platform="win32")


def test_canary_c_known_test_unknown_reason_fails():
    """Requirement H (Canary C): known test with unapproved reason fails closed."""
    policy = load_gateway_test_policy()
    tap = (
        "TAP version 13\n"
        "ok 1 - normal test\n"
        "ok 2 - LocalConfigLoader - 9. repo-external symlink resolving into repo rejected 或 capability-aware skip # SKIP Unapproved random reason\n"
        "1..2\n"
        "# tests 2\n"
        "# suites 0\n"
        "# pass 1\n"
        "# fail 0\n"
        "# cancelled 0\n"
        "# skipped 1\n"
        "# todo 0\n"
    )
    with pytest.raises(AssertionError, match="Unregistered skip"):
        assert_registered_skips(tap, policy, current_platform="win32")


def test_canary_d_known_windows_skip_on_linux_fails():
    """Requirement H (Canary D): known Windows skip evaluated under linux platform fails closed."""
    policy = load_gateway_test_policy()
    tap = (
        "TAP version 13\n"
        "ok 1 - normal test\n"
        "ok 2 - LocalConfigLoader - 9. repo-external symlink resolving into repo rejected 或 capability-aware skip # SKIP Symlink creation not permitted in this environment (EPERM)\n"
        "1..2\n"
        "# tests 2\n"
        "# suites 0\n"
        "# pass 1\n"
        "# fail 0\n"
        "# cancelled 0\n"
        "# skipped 1\n"
        "# todo 0\n"
    )
    with pytest.raises(AssertionError, match="Unregistered skip on platform 'linux'"):
        assert_registered_skips(tap, policy, current_platform="linux")


def test_canary_e_summary_skip_count_mismatch_fails():
    """Requirement H (Canary E): summary skipped count mismatch with parsed entries fails closed."""
    policy = load_gateway_test_policy()
    tap = (
        "TAP version 13\n"
        "ok 1 - normal test\n"
        "ok 2 - LocalConfigLoader - 9. repo-external symlink resolving into repo rejected 或 capability-aware skip # SKIP Symlink creation not permitted in this environment (EPERM)\n"
        "1..2\n"
        "# tests 2\n"
        "# suites 0\n"
        "# pass 1\n"
        "# fail 0\n"
        "# cancelled 0\n"
        "# skipped 2\n"
        "# todo 0\n"
    )
    with pytest.raises(AssertionError, match="does not match parsed individual skip count"):
        assert_registered_skips(tap, policy, current_platform="win32")


def test_canary_f_todo_greater_than_zero_fails():
    """Requirement H (Canary F): todo count > 0 fails closed."""
    policy = load_gateway_test_policy()
    tap = (
        "TAP version 13\n"
        "ok 1 - normal test\n"
        "1..1\n"
        "# tests 1\n"
        "# suites 0\n"
        "# pass 1\n"
        "# fail 0\n"
        "# cancelled 0\n"
        "# skipped 0\n"
        "# todo 1\n"
    )
    with pytest.raises(AssertionError, match="todo > 0"):
        assert_registered_skips(tap, policy, current_platform="win32")


def test_t9_retirement_structural_guard():
    """Requirement I: Deterministic T9 retirement structural anti-resurrection guard."""
    core_dir = os.path.join(GATEWAY_DIR, "core")
    tests_dir = os.path.join(GATEWAY_DIR, "tests")

    retired_core_modules = [
        "durable-state-store.js",
        "channel-state-recovery.js",
        "channel-state-persistence.js",
    ]
    for mod in retired_core_modules:
        path = os.path.join(core_dir, mod)
        assert not os.path.exists(path), f"Retired core module must not exist: {path}"

    retired_test_files = [
        "durable-state-store.test.js",
        "channel-state-recovery.test.js",
        "channel-state-persistence.test.js",
    ]
    for t_file in retired_test_files:
        path = os.path.join(tests_dir, t_file)
        assert not os.path.exists(path), f"Retired test file must not exist: {path}"

    with open(TEST_POLICY_PATH, "r", encoding="utf-8") as f:
        policy_content = f.read()
    assert "DurableStateStore" not in policy_content, "test-policy.json must not contain 'DurableStateStore'"

    retired_import_targets = [
        "./durable-state-store",
        "./channel-state-recovery",
        "./channel-state-persistence",
    ]

    for fname in os.listdir(core_dir):
        if fname.endswith(".js"):
            fpath = os.path.join(core_dir, fname)
            with open(fpath, "r", encoding="utf-8") as f:
                content = f.read()
            for target in retired_import_targets:
                assert target not in content, f"Active core module {fname} must not reference {target}"
            assert "channel-gateway-state.json" not in content, (
                f"Active core module {fname} must not reference 'channel-gateway-state.json'"
            )

    for fname in os.listdir(tests_dir):
        if fname.endswith(".js"):
            fpath = os.path.join(tests_dir, fname)
            with open(fpath, "r", encoding="utf-8") as f:
                content = f.read()
            for target in retired_import_targets:
                assert target not in content, f"Gateway test {fname} must not import {target}"


def test_channel_gateway_sqlite_gitignore_protection():
    """Requirement J: Verify .gitignore contains SQLite patterns and does not ignore tracked source files."""
    gitignore_path = os.path.join(REPO_ROOT, ".gitignore")
    assert os.path.isfile(gitignore_path), f".gitignore missing at {gitignore_path}"
    with open(gitignore_path, "r", encoding="utf-8") as f:
        gitignore_content = f.read()

    required_patterns = ["*.sqlite3", "*.sqlite3-wal", "*.sqlite3-shm"]
    for pat in required_patterns:
        assert pat in gitignore_content, f".gitignore missing pattern {pat}"

    # Negative canary: verify tracked source and test files are not ignored by git
    tracked_sample_files = [
        "runtime/channel-gateway/core/sqlite-state-repository.js",
        "runtime/channel-gateway/tests/sqlite-state-repository.test.js",
        "runtime/channel-gateway/adapters/telegram-inbound-adapter.js",
        "runtime/channel-gateway/tests/telegram-inbound-adapter.test.js",
    ]
    for rel_f in tracked_sample_files:
        res = run_bounded_text(["git", "check-ignore", "-q", rel_f], SHORT_COMMAND_TIMEOUT_SEC)
        assert res.returncode == 1, f"Tracked file {rel_f} must NOT be ignored by .gitignore (check-ignore exit 1 expected)"

    # Positive check: verify a runtime sqlite3 file is ignored
    res_pos = run_bounded_text(
        ["git", "check-ignore", "-q", "runtime/channel-gateway/state/channel-gateway-state.sqlite3"],
        SHORT_COMMAND_TIMEOUT_SEC,
    )
    assert res_pos.returncode == 0, "Runtime sqlite3 file must be ignored by .gitignore (check-ignore exit 0 expected)"


# ==========================================
# K. Layer 2 Timing Marker Canaries (Synthetic & Platform-Injected)
# ==========================================

def test_canary_timing_marker_valid_parsing():
    """Canary: valid timing marker parsing from plain and TAP comment lines."""
    tap = (
        "TAP version 13\n"
        "# KNOWN_FOLDER_BRIDGE_MS=250\n"
        "ok 1 - test\n"
        "KNOWN_FOLDER_BRIDGE_MS=0\n"
    )
    markers = parse_and_validate_timing_markers(tap)
    assert markers == [250, 0]


def test_canary_c3_path_suffixed_timing_marker_rejected():
    """Canary C3: path-suffixed timing marker rejected fail-closed."""
    tap = "ok 1 - test\nKNOWN_FOLDER_BRIDGE_MS=12 C:\\synthetic\\path\n"
    with pytest.raises(AssertionError, match="FAIL-CLOSED"):
        parse_and_validate_timing_markers(tap)


def test_canary_c4_negative_timing_value_rejected():
    """Canary C4: negative timing value rejected fail-closed."""
    tap = "ok 1 - test\nKNOWN_FOLDER_BRIDGE_MS=-1\n"
    with pytest.raises(AssertionError, match="FAIL-CLOSED"):
        parse_and_validate_timing_markers(tap)


def test_canary_c5_fractional_timing_value_rejected():
    """Canary C5: fractional timing value rejected fail-closed."""
    tap = "ok 1 - test\nKNOWN_FOLDER_BRIDGE_MS=1.5\n"
    with pytest.raises(AssertionError, match="FAIL-CLOSED"):
        parse_and_validate_timing_markers(tap)


def test_canary_malformed_marker_trailing_text_rejected():
    """Canary: malformed timing marker with extra payload rejected fail-closed."""
    tap = "ok 1 - test\nKNOWN_FOLDER_BRIDGE_MS=12 extra\n"
    with pytest.raises(AssertionError, match="FAIL-CLOSED"):
        parse_and_validate_timing_markers(tap)


def test_canary_c6_windows_expected_one_marker_absent_fails():
    """Canary C6: Windows expected-one with marker absent fails closed (platform injected)."""
    assert get_expected_timing_marker_count("local-config-loader.test.js", current_platform="win32") == 1
    assert get_expected_timing_marker_count(None, current_platform="win32") == 1

    with pytest.raises(AssertionError, match="FAIL-CLOSED"):
        assert_timing_marker_count([], "local-config-loader.test.js", current_platform="win32")
    with pytest.raises(AssertionError, match="FAIL-CLOSED"):
        assert_timing_marker_count([], None, current_platform="win32")


def test_canary_c7_non_windows_expected_zero_injected_marker_fails():
    """Canary C7: non-Windows expected-zero with injected marker fails closed (platform injected)."""
    assert get_expected_timing_marker_count("local-config-loader.test.js", current_platform="linux") == 0
    assert get_expected_timing_marker_count(None, current_platform="linux") == 0

    with pytest.raises(AssertionError, match="FAIL-CLOSED"):
        assert_timing_marker_count([42], "local-config-loader.test.js", current_platform="linux")
    with pytest.raises(AssertionError, match="FAIL-CLOSED"):
        assert_timing_marker_count([42], None, current_platform="linux")


def test_canary_non_target_individual_suite_zero_behavior():
    """Canary: non-target individual suite expects zero markers even on win32 (platform injected)."""
    assert get_expected_timing_marker_count("sqlite-state-repository.test.js", current_platform="win32") == 0
    assert_timing_marker_count([], "sqlite-state-repository.test.js", current_platform="win32")
    with pytest.raises(AssertionError, match="FAIL-CLOSED"):
        assert_timing_marker_count([42], "sqlite-state-repository.test.js", current_platform="win32")


def test_credman_timing_marker_parser_canaries():
    """
    Parser canary suite covering all required cases:
    - valid four PASS
    - missing FAIL
    - duplicate FAIL
    - malformed FAIL
    - negative FAIL
    - unknown CREDM marker FAIL
    - read-existing 15000 PASS
    - read-existing 15001 FAIL
    - read-missing 15000 PASS
    - read-missing 15001 FAIL
    - synthetic write >15000 PASS
    - synthetic delete >15000 PASS
    - expected-zero + zero PASS
    - expected-zero + marker present FAIL
    """
    base_tap = (
        "ok 1 - test\n"
        "CREDM_SYN_WRITE_MS=120\n"
        "CREDM_PROV_READ_EXISTING_MS=350\n"
        "CREDM_SYN_DEL_MS=85\n"
        "CREDM_PROV_READ_MISSING_MS=210\n"
    )

    # 1. valid four PASS
    parsed = parse_and_validate_credman_timing_markers(base_tap, expect_markers=True)
    assert parsed == {
        "CREDM_SYN_WRITE_MS": 120,
        "CREDM_PROV_READ_EXISTING_MS": 350,
        "CREDM_SYN_DEL_MS": 85,
        "CREDM_PROV_READ_MISSING_MS": 210,
    }

    # 2. missing FAIL
    missing_tap = (
        "CREDM_SYN_WRITE_MS=120\n"
        "CREDM_PROV_READ_EXISTING_MS=350\n"
        "CREDM_SYN_DEL_MS=85\n"
    )
    with pytest.raises(AssertionError, match="Missing required CREDM marker"):
        parse_and_validate_credman_timing_markers(missing_tap, expect_markers=True)

    # 3. duplicate FAIL
    dup_tap = base_tap + "CREDM_SYN_WRITE_MS=99\n"
    with pytest.raises(AssertionError, match="Duplicate CREDM marker"):
        parse_and_validate_credman_timing_markers(dup_tap, expect_markers=True)

    # 4. malformed FAIL
    malformed_tap = base_tap.replace("CREDM_SYN_WRITE_MS=120", "CREDM_SYN_WRITE_MS=not_a_number")
    with pytest.raises(AssertionError, match="Malformed or negative CREDM value"):
        parse_and_validate_credman_timing_markers(malformed_tap, expect_markers=True)

    # 5. negative FAIL
    neg_tap = base_tap.replace("CREDM_SYN_WRITE_MS=120", "CREDM_SYN_WRITE_MS=-10")
    with pytest.raises(AssertionError, match="Malformed or negative CREDM value"):
        parse_and_validate_credman_timing_markers(neg_tap, expect_markers=True)

    # 6. unknown CREDM marker FAIL
    unk_tap = base_tap + "CREDM_UNKNOWN_MS=100\n"
    with pytest.raises(AssertionError, match="Unknown CREDM marker key"):
        parse_and_validate_credman_timing_markers(unk_tap, expect_markers=True)

    # 7. read-existing 15000 PASS
    p_15000 = base_tap.replace("CREDM_PROV_READ_EXISTING_MS=350", "CREDM_PROV_READ_EXISTING_MS=15000")
    res_15000 = parse_and_validate_credman_timing_markers(p_15000, expect_markers=True)
    assert res_15000["CREDM_PROV_READ_EXISTING_MS"] == 15000

    # 8. read-existing 15001 FAIL
    f_15001 = base_tap.replace("CREDM_PROV_READ_EXISTING_MS=350", "CREDM_PROV_READ_EXISTING_MS=15001")
    with pytest.raises(AssertionError, match="CREDM_PROV_READ_EXISTING_MS.*exceeded threshold"):
        parse_and_validate_credman_timing_markers(f_15001, expect_markers=True)

    # 9. read-missing 15000 PASS
    pm_15000 = base_tap.replace("CREDM_PROV_READ_MISSING_MS=210", "CREDM_PROV_READ_MISSING_MS=15000")
    res_m15000 = parse_and_validate_credman_timing_markers(pm_15000, expect_markers=True)
    assert res_m15000["CREDM_PROV_READ_MISSING_MS"] == 15000

    # 10. read-missing 15001 FAIL
    fm_15001 = base_tap.replace("CREDM_PROV_READ_MISSING_MS=210", "CREDM_PROV_READ_MISSING_MS=15001")
    with pytest.raises(AssertionError, match="CREDM_PROV_READ_MISSING_MS.*exceeded threshold"):
        parse_and_validate_credman_timing_markers(fm_15001, expect_markers=True)

    # 11. synthetic write >15000 PASS
    sw_large = base_tap.replace("CREDM_SYN_WRITE_MS=120", "CREDM_SYN_WRITE_MS=25000")
    res_sw = parse_and_validate_credman_timing_markers(sw_large, expect_markers=True)
    assert res_sw["CREDM_SYN_WRITE_MS"] == 25000

    # 12. synthetic delete >15000 PASS
    sd_large = base_tap.replace("CREDM_SYN_DEL_MS=85", "CREDM_SYN_DEL_MS=30000")
    res_sd = parse_and_validate_credman_timing_markers(sd_large, expect_markers=True)
    assert res_sd["CREDM_SYN_DEL_MS"] == 30000

    # 13. expected-zero + zero PASS
    zero_tap = "ok 1 - test without credman\n# tests 1\n"
    res_zero = parse_and_validate_credman_timing_markers(zero_tap, expect_markers=False)
    assert res_zero == {}

    # 14. expected-zero + marker present FAIL
    with pytest.raises(AssertionError, match="Expected zero CREDM markers"):
        parse_and_validate_credman_timing_markers(base_tap, expect_markers=False)


def test_windows_gateway_powershell_bridges_have_no_external_cmdlets():
    """
    Mechanical authority: Gateway production PowerShell bridges have no external cmdlets.
    Requires Windows platform (skips on non-Windows).
    Uses Windows PowerShell 5.1 exact executable and -EncodedCommand.
    Validates exact set:
    - runtime/channel-gateway/bin/windows-credential-manager-access.ps1
    - runtime/channel-gateway/bin/windows-credential-manager-read.ps1
    - runtime/channel-gateway/bin/windows-known-folder-resolve.ps1
    Deterministic controls:
    - New-Object -> FAIL
    - Add-Type -> FAIL
    - Local function definition + invocation -> PASS
    """
    if sys.platform != "win32":
        pytest.skip("PowerShell bridge AST verification requires Windows platform")

    bin_dir = os.path.join(GATEWAY_DIR, "bin")
    actual_ps1_files = sorted([
        os.path.relpath(os.path.join(bin_dir, f), REPO_ROOT).replace("\\", "/")
        for f in os.listdir(bin_dir)
        if f.endswith(".ps1")
    ])
    expected_ps1_files = sorted([
        "runtime/channel-gateway/bin/windows-credential-manager-access.ps1",
        "runtime/channel-gateway/bin/windows-credential-manager-read.ps1",
        "runtime/channel-gateway/bin/windows-known-folder-resolve.ps1",
    ])
    assert actual_ps1_files == expected_ps1_files, (
        f"Production bridge exact set mismatch: expected {expected_ps1_files}, got {actual_ps1_files} (FAIL-CLOSED)"
    )

    ps_code = """
$PSModuleAutoLoadingPreference = 'None'
$ErrorActionPreference = 'Stop'

function Analyze-Code([string]$name, [string]$code) {
    $tokens = $null
    $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseInput($code, [ref]$tokens, [ref]$errors)
    if ($errors.Count -gt 0) {
        return $false
    }
    $functionDefs = $ast.FindAll({ $args[0] -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)
    $localFns = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($fn in $functionDefs) {
        [void]$localFns.Add($fn.Name)
    }
    $commandNodes = $ast.FindAll({ $args[0] -is [System.Management.Automation.Language.CommandAst] }, $true)
    foreach ($cmd in $commandNodes) {
        $cmdName = $cmd.GetCommandName()
        if ([string]::IsNullOrWhiteSpace($cmdName)) {
            return $false
        }
        if (-not $localFns.Contains($cmdName)) {
            return $false
        }
    }
    return $true
}

$bridges = @(
    'runtime/channel-gateway/bin/windows-credential-manager-access.ps1',
    'runtime/channel-gateway/bin/windows-credential-manager-read.ps1',
    'runtime/channel-gateway/bin/windows-known-folder-resolve.ps1'
)

foreach ($b in $bridges) {
    if (-not [System.IO.File]::Exists($b)) {
        [Console]::Error.WriteLine([string]::Concat('MISSING_FILE: ', $b))
        exit 10
    }
    $code = [System.IO.File]::ReadAllText($b)
    if (-not (Analyze-Code $b $code)) {
        [Console]::Error.WriteLine([string]::Concat('FAIL_BRIDGE: ', $b))
        exit 11
    }
}

# Deterministic controls
# Control 1: New-Object should fail
if (Analyze-Code 'ctl_new_object' '$x = New-Object System.Object') {
    [Console]::Error.WriteLine('CONTROL_FAILED: New-Object unexpectedly passed')
    exit 21
}

# Control 2: Add-Type should fail
if (Analyze-Code 'ctl_add_type' 'Add-Type "public class X {}"') {
    [Console]::Error.WriteLine('CONTROL_FAILED: Add-Type unexpectedly passed')
    exit 22
}

# Control 3: Local function definition + invocation should pass
if (-not (Analyze-Code 'ctl_local_fn' 'function My-Local { 42 }; My-Local')) {
    [Console]::Error.WriteLine('CONTROL_FAILED: local function unexpectedly failed')
    exit 23
}

exit 0
"""

    b64 = base64.b64encode(ps_code.encode("utf-16le")).decode("ascii")
    system_root = os.environ.get("SystemRoot", "C:\\Windows")
    powershell_path = os.path.join(system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    assert os.path.isfile(powershell_path), f"Windows PowerShell executable missing: {powershell_path}"

    res = run_bounded_text([
        powershell_path,
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy", "Bypass",
        "-EncodedCommand", b64
    ], SHORT_COMMAND_TIMEOUT_SEC)

    assert res.returncode == 0, (
        f"PowerShell AST verification failed (code {res.returncode}):\n"
        f"STDOUT: {res.stdout}\nSTDERR: {res.stderr}"
    )


# ==========================================
# L. Bounded child-process canaries (B-107 slice 2)
# ==========================================

def test_bounded_child_timeout_fails_closed():
    """A child that outlives its limit must fail the referee instead of hanging it."""
    # G3 F R4: Windows launcher process trees need the same >=10 s start-up allowance as the
    # sibling tree tests before TREE_SIGNALLED can be asserted deterministically (R2 Gate4 S1 class).
    with pytest.raises(AssertionError, match="exceeded 10s; process tree TREE_SIGNALLED"):
        run_bounded_text([sys.executable, "-c", "import time; time.sleep(120)"], 10)


def test_referee_child_processes_are_bounded():
    """Structural guard: this referee starts child processes only through run_bounded."""
    with open(os.path.abspath(__file__), "r", encoding="utf-8") as f:
        assert find_unbounded_process_calls(f.read()) == []
    unbounded = (
        "import subprocess\n"
        "import os\n"
        "subprocess.run(['node', '--version'])\n"
        "os.system('node --version')\n"
        "import subprocess as sp\n"
        "from subprocess import run\n"
        "import os as o\n"
        "o.popen('node --version')\n"
        "from os import system, execvp, getcwd\n"
        "__import__('subprocess')\n"
        "import importlib\n"
        "from multiprocessing import Process\n"
        "os.posix_spawn\n"
        "os.getcwd()\n"
        "from os import *\n"
    )
    assert find_unbounded_process_calls(unbounded) == [
        "line 1: import subprocess", "line 3: subprocess.run", "line 4: os.system", "line 5: import subprocess",
        "line 6: from subprocess import", "line 8: o.popen", "line 9: from os import execvp",
        "line 9: from os import system", "line 10: __import__", "line 11: import importlib",
        "line 12: from multiprocessing import", "line 13: os.posix_spawn", "line 15: from os import *"]


def test_bounded_child_timeout_terminates_nested_tree(tmp_path):
    """A timed-out referee child is terminated together with a nested bounded worker in its own group."""
    pid_file = tmp_path / "nested.pid"
    nested = (
        "import sys\n"
        "sys.path.insert(0, sys.argv[2])\n"
        "from scripts.bounded_process import run_bounded\n"
        "worker = \"import os, sys, time\\nopen(sys.argv[1], 'w').write(str(os.getpid()))\\ntime.sleep(120)\\n\"\n"
        "run_bounded([sys.executable, '-c', worker, sys.argv[1]], cwd='.', timeout=120)\n"
    )
    with pytest.raises(AssertionError, match="exceeded 15s; process tree TREE_SIGNALLED"):
        run_bounded_text([sys.executable, "-c", nested, str(pid_file), REPO_ROOT], 15)
    assert pid_file.exists(), "nested worker must have started before the timeout"
    worker = int(pid_file.read_text())
    try:
        deadline = time.monotonic() + 15
        while process_alive(worker) and time.monotonic() < deadline:
            time.sleep(0.2)
        assert not process_alive(worker), "nested worker must be terminated with the referee child tree"
    finally:
        try:
            still_running = process_alive(worker)
        except RuntimeError:
            still_running = True
        if still_running:
            try:
                os.kill(worker, 9 if sys.platform != "win32" else 15)
            except OSError:
                pass


def test_liveness_probe_query_failure_is_not_death():
    """The Windows liveness probe must fail closed: a failed tasklist query is never read as a dead process."""
    def failed_query(cmd, cwd, timeout):
        return types.SimpleNamespace(returncode=1, stdout=b"", timed_out=False, launch_error=None)
    with pytest.raises(RuntimeError):
        tasklist_alive(4321, runner=failed_query)

    def other_pid(cmd, cwd, timeout):
        return types.SimpleNamespace(returncode=0, stdout=b'"python.exe","43210","Console","1","9 K"\r\n',
                                     timed_out=False, launch_error=None)
    assert tasklist_alive(4321, runner=other_pid) is False


# ==========================================
# M. Native PowerShell timing budgets (B-107; runtime/channel-gateway/AGENTS.md F2-A)
# ==========================================

NATIVE_TEST_FILES = (
    "windows-credential-manager-access.test.js",
    "windows-credential-manager-provider.test.js",
)
FIXTURE_TEST_FILE = "windows-credential-manager-access.test.js"
# Closed world: the only lines in NATIVE_TEST_FILES that may reference child_process.
ALLOWED_CHILD_PROCESS_LINES = frozenset({
    "const child_process = require('node:child_process');",
    "return child_process.spawnSync(file, args, nativeSpawnOptions(extra));",
    "const proc = child_process.spawn(powershellPath, args, {",
    "const originalSpawnSync = child_process.spawnSync;",
    "child_process.spawnSync = (file, args, options) => {",
    "child_process.spawnSync = originalSpawnSync;",
})
# Exact lines that must appear once in every NATIVE_TEST_FILES entry (helper + runtime guard).
REQUIRED_NATIVE_LINES = (
    "const NATIVE_SPAWN_TIMEOUT_MS = DEFAULT_TIMEOUT_MS;",
    "function nativeSpawnOptions(extra) {",
    "return Object.assign({}, extra, { timeout: NATIVE_SPAWN_TIMEOUT_MS, windowsHide: true });",
    "function runNativeBridge(file, args, extra) {",
    "return child_process.spawnSync(file, args, nativeSpawnOptions(extra));",
    "assert.strictEqual(DEFAULT_TIMEOUT_MS, 60000);",
    "assert.strictEqual(NATIVE_SPAWN_TIMEOUT_MS, DEFAULT_TIMEOUT_MS);",
    "child_process.spawnSync = originalSpawnSync;",
)
ALLOWED_TIMEOUT_VALUES = frozenset({"NATIVE_SPAWN_TIMEOUT_MS", "NATIVE_TEST_TIMEOUT_MS"})
ALLOWED_WAIT_CALLS = frozenset({
    "cleanup()", "cleanup(FIXTURE_WAIT_MS)", "waitForClose(FIXTURE_WAIT_MS)", "waitForClose(timeoutMs)",
})
REQUIRE_CALL_RE = re.compile(r"\brequire\s*\(")
LITERAL_REQUIRE_RE = re.compile(r"\brequire\(\s*(['\"])([^'\"\n]+)\1\s*\)")
DYNAMIC_CODE_RE = re.compile(r"\bimport\s*\(|\beval\s*\(|\bnew\s+Function\b|\bprocess\s*\.\s*binding\b")
TIMEOUT_KEY_RE = re.compile(r"\btimeout\s*:\s*([^,}\n]*)")
TIMEOUT_OTHER_RE = re.compile(r"\.\s*timeout\s*=(?!=)|\[\s*['\"`]timeout['\"`]\s*\]")
WAIT_CALL_RE = re.compile(r"\b(waitForSignal|waitForClose|cleanup)\s*\(")
FIXTURE_TOKEN_RE = re.compile(r"\b(?:waitForSignal|waitForClose|FIXTURE_WAIT_MS)\b")
WAIT_ALLOWED_RE = re.compile(r"waitForSignal\('[A-Z_]+', FIXTURE_WAIT_MS\)|waitForSignal\(expectedSignal, timeoutMs\)"
                             r"|(?:cleanup|waitForClose)\((?:FIXTURE_WAIT_MS|timeoutMs)?\)")
WAIT_DEFAULT_RE = re.compile(r"\btimeoutMs\s*=(?!=)\s*([^,)\n;]*)")


def _line_no(source: str, pos: int) -> int:
    return source.count("\n", 0, pos) + 1


def find_native_budget_violations(source: str, name: str) -> list[str]:
    """Return 'line N: reason' for every F2-A budget violation in one gateway test source (B-107).

    Text-level lint; the effective spawnSync options are checked at runtime by the guard tests in the
    native test files. Fail-closed: comments or strings that look like a budget are also reported.
    """
    hits = []
    literal_requires = list(LITERAL_REQUIRE_RE.finditer(source))
    if len(literal_requires) != len(REQUIRE_CALL_RE.findall(source)):
        hits.append("line 0: non-literal require()")
    for m in DYNAMIC_CODE_RE.finditer(source):
        hits.append(f"line {_line_no(source, m.start())}: dynamic code loading {m.group(0)!r}")
    for m in literal_requires:
        if m.group(2) in ("child_process", "node:child_process") and name not in NATIVE_TEST_FILES:
            hits.append(f"line {_line_no(source, m.start())}: child_process outside {NATIVE_TEST_FILES}")
        if m.group(2).startswith("./"):
            hits.append(f"line {_line_no(source, m.start())}: test-local helper module {m.group(2)!r}")
    if name not in NATIVE_TEST_FILES:
        return hits
    lines = source.split("\n")
    for idx, line in enumerate(lines, 1):
        if re.search(r"\bchild_process\b", line) and line.strip() not in ALLOWED_CHILD_PROCESS_LINES:
            hits.append(f"line {idx}: unapproved child_process use {line.strip()!r}")
    stripped = [ln.strip() for ln in lines]
    for required in REQUIRED_NATIVE_LINES:
        if stripped.count(required) != 1:
            hits.append(f"line 0: expected exactly one {required!r}, found {stripped.count(required)}")
    for m in TIMEOUT_KEY_RE.finditer(source):
        if m.group(1).strip() not in ALLOWED_TIMEOUT_VALUES:
            hits.append(f"line {_line_no(source, m.start())}: timeout: {m.group(1).strip()}")
    for m in TIMEOUT_OTHER_RE.finditer(source):
        hits.append(f"line {_line_no(source, m.start())}: indirect timeout {m.group(0)!r}")
    if name != FIXTURE_TEST_FILE:
        for m in FIXTURE_TOKEN_RE.finditer(source):
            hits.append(f"line {_line_no(source, m.start())}: fixture outside {FIXTURE_TEST_FILE}")
    for m in WAIT_CALL_RE.finditer(source if name == FIXTURE_TEST_FILE else ""):
        if not WAIT_ALLOWED_RE.match(source, m.start()):
            hits.append(f"line {_line_no(source, m.start())}: fixture wait {source[m.start():source.find(chr(10), m.start())].strip()!r}")
    for m in WAIT_DEFAULT_RE.finditer(source):
        if m.group(1).strip() != "FIXTURE_WAIT_MS":
            hits.append(f"line {_line_no(source, m.start())}: fixture wait default {m.group(1).strip()!r}")
    if name == FIXTURE_TEST_FILE and stripped.count("const FIXTURE_WAIT_MS = 30000;") != 1:
        hits.append("line 0: expected exactly one 'const FIXTURE_WAIT_MS = 30000;'")
    return hits


def test_native_powershell_budgets_match_production():
    """F2-A: Windows live credential tests run PowerShell only through the locked production budget."""
    files = discover_gateway_test_files()
    names = [os.path.basename(p) for p in files]
    for required in NATIVE_TEST_FILES:
        assert required in names, f"native test file missing: {required}"
    for path in files:
        with open(path, "r", encoding="utf-8") as f:
            hits = find_native_budget_violations(f.read(), os.path.basename(path))
        assert hits == [], f"{os.path.basename(path)} violates the native budget rule: {hits}"

    access = os.path.join(TESTS_DIR, FIXTURE_TEST_FILE)
    with open(access, "r", encoding="utf-8") as f:
        clean = f.read()
    helper = "return child_process.spawnSync(file, args, nativeSpawnOptions(extra));"
    options = "return Object.assign({}, extra, { timeout: NATIVE_SPAWN_TIMEOUT_MS, windowsHide: true });"
    mutations = {
        "arithmetic on the shared budget": (options, options.replace("NATIVE_SPAWN_TIMEOUT_MS", "NATIVE_SPAWN_TIMEOUT_MS / 12")),
        "caller override allowed": (options, "return Object.assign({ timeout: NATIVE_SPAWN_TIMEOUT_MS, windowsHide: true }, extra);"),
        "helper bypassed": (helper, "return child_process.spawnSync(file, args, extra);"),
        "second direct spawn": (helper, helper + "\n  child_process.spawnSync(file, args, { windowsHide: true });"),
        "aliased module": (helper, helper + "\n  const cp = child_process;"),
        "dynamic require": (helper, helper + "\n  require('child_' + 'process').spawnSync(file, args);"),
        "dynamic import": (helper, helper + "\n  import('node:child_process');"),
        "literal budget": ("{ input: validBlob4 }", "{ input: validBlob4, timeout: 5000 }"),
        "spaced literal budget": ("{ input: validBlob4 }", "{ input: validBlob4, timeout : 5000 }"),
        "separated literal budget": ("{ input: validBlob4 }", "{ input: validBlob4, timeout: 60_000 }"),
        "over the upper bound": ("{ input: validBlob4 }", "{ input: validBlob4, timeout: 120000 }"),
        "variable budget": ("{ input: validBlob4 }", "{ input: validBlob4, timeout: budget }"),
        "assigned budget": ("{ input: validBlob4 }", "Object.assign({ input: validBlob4 }, { ['timeout']: 5 })"),
        "fixture wait arithmetic": ("waitForSignal('HELD', FIXTURE_WAIT_MS)", "waitForSignal('HELD', FIXTURE_WAIT_MS / 6)"),
        "fixture wait literal": ("cleanup(FIXTURE_WAIT_MS)", "cleanup(5000)"),
        "fixture wait nested call": ("waitForClose(FIXTURE_WAIT_MS)", "waitForClose(Math.min(FIXTURE_WAIT_MS, 5000))"),
        "fixture default": ("timeoutMs = FIXTURE_WAIT_MS", "timeoutMs = 5000"),
        "fixture budget lowered": ("const FIXTURE_WAIT_MS = 30000;", "const FIXTURE_WAIT_MS = 5000;"),
        "runtime guard removed": ("assert.strictEqual(DEFAULT_TIMEOUT_MS, 60000);", ""),
    }
    for label, (old, new) in mutations.items():
        assert old in clean, f"mutation anchor missing: {label}"
        mutated = clean.replace(old, new, 1)
        assert find_native_budget_violations(mutated, FIXTURE_TEST_FILE), f"guard missed mutation: {label}"
    other = "const child_process = require('node:child_process');\n"
    assert find_native_budget_violations(other, "other.test.js"), "child_process outside native files must fail"
    assert find_native_budget_violations("const h = require('./helper');\n", "other.test.js")
    assert find_native_budget_violations("const m = require(name);\n", "other.test.js")
    assert find_native_budget_violations("// timeout: 5000\n", "other.test.js") == []
# ==========================================
# N. SEC-03 INC-2 PowerShell Entry Point Guards & Live Synthetic E2E
# ==========================================

EXPECTED_ALL_PS1_FILES = (
    "setup-gateway.ps1",
    "setup-mcp.ps1",
    "runtime/channel-gateway/bin/windows-credential-manager-access.ps1",
    "runtime/channel-gateway/bin/windows-credential-manager-read.ps1",
    "runtime/channel-gateway/bin/windows-known-folder-resolve.ps1",
)
PS1_HEX_CHAR_RE = re.compile(r"\[char\]\s*0x[0-9a-fA-F]+", re.IGNORECASE)
FORBIDDEN_SECURESTRING_APIS = (
    "PtrToStringBSTR",
    "PtrToStringAuto",
    "PtrToStringUni",
    "NetworkCredential",
    "ConvertFrom-SecureString",
    "GetNetworkCredential",
)


def find_ps1_ascii_violations(raw_bytes: bytes, rel_path: str) -> list[str]:
    """Fail-closed pure 7-bit ASCII, zero-BOM, zero-hex-concatenation guard for PowerShell scripts."""
    hits: list[str] = []
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        hits.append(f"{rel_path}:1 UTF-8 BOM forbidden")
    for idx, b in enumerate(raw_bytes):
        if b > 0x7E:
            hits.append(f"{rel_path}: byte {idx} non-ASCII 0x{b:02X}")
            break
        if b < 0x20 and b not in (0x09, 0x0A, 0x0D):
            hits.append(f"{rel_path}: byte {idx} control char 0x{b:02X}")
            break
    text = raw_bytes.decode("ascii", errors="replace")
    m = PS1_HEX_CHAR_RE.search(text)
    if m:
        hits.append(f"{rel_path}: hex char-code concatenation forbidden ({m.group(0)})")
    return hits


def find_ps1_forbidden_securestring_apis(text: str, rel_path: str) -> list[str]:
    """N3 guard: forbid converting SecureString into managed immutable strings."""
    lowered = text.lower()
    return [f"{rel_path}: forbidden API {api}" for api in FORBIDDEN_SECURESTRING_APIS if api.lower() in lowered]


def test_gateway_powershell_scripts_are_pure_ascii():
    """Cross-platform (0 skip) explicit PS1 ASCII guard + N3 SecureString API guard + canaries."""
    for rel in EXPECTED_ALL_PS1_FILES:
        abs_path = os.path.join(REPO_ROOT, *rel.split("/"))
        assert os.path.isfile(abs_path), f"Required PS1 file missing: {rel}"
        with open(abs_path, "rb") as fh:
            raw = fh.read()
        ascii_hits = find_ps1_ascii_violations(raw, rel)
        assert ascii_hits == [], f"PS1 ASCII violation(s): {ascii_hits}"
        if rel in ("setup-gateway.ps1", "setup-mcp.ps1"):
            api_hits = find_ps1_forbidden_securestring_apis(raw.decode("ascii"), rel)
            assert api_hits == [], f"{rel} forbidden SecureString API(s): {api_hits}"
    discovered_root_ps1 = {f for f in os.listdir(REPO_ROOT) if f.lower().endswith(".ps1")}
    assert discovered_root_ps1.issubset(set(EXPECTED_ALL_PS1_FILES)), (
        f"Unguarded root PS1 file(s): {sorted(discovered_root_ps1 - set(EXPECTED_ALL_PS1_FILES))}"
    )

    # 5 deterministic ASCII/BOM/control/hex canaries (#1)
    assert find_ps1_ascii_violations(b"Write-Host 'ok'\t\r\n", "ctl_ok.ps1") == []
    assert any("UTF-8 BOM forbidden" in h for h in find_ps1_ascii_violations(b"\xef\xbb\xbfWrite-Host 'x'\n", "ctl_bom.ps1"))
    assert find_ps1_ascii_violations("Write-Host '中文'\n".encode("utf-8"), "ctl_nonascii.ps1") != []
    assert find_ps1_ascii_violations(b"Write-Host 'x\x07y'\n", "ctl_ctrl.ps1") != []
    assert find_ps1_ascii_violations(b"$c = [char]0x4E2D\n", "ctl_hex.ps1") != []

    # 6 deterministic forbidden SecureString API canaries (#16)
    for api in FORBIDDEN_SECURESTRING_APIS:
        assert find_ps1_forbidden_securestring_apis(f"$x = {api}($p)\n", "ctl_api.ps1") != [], (
            f"Canary failed to catch forbidden API: {api}"
        )
    assert find_ps1_forbidden_securestring_apis("$x = [Marshal]::ReadInt16($bstr, 0)\n", "ctl_ok.ps1") == []


def _win_ps51_path() -> str:
    system_root = os.environ.get("SystemRoot", "C:\\Windows")
    ps_path = os.path.join(system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    assert os.path.isfile(ps_path), f"Windows PowerShell 5.1 missing: {ps_path}"
    return ps_path


def _run_ps51_encoded(script_text: str) -> types.SimpleNamespace:
    b64 = base64.b64encode(script_text.encode("utf-16le")).decode("ascii")
    return run_bounded_text(
        [_win_ps51_path(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", b64],
        SHORT_COMMAND_TIMEOUT_SEC,
    )


def _ps_single_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def test_sec03_setup_gateway_ps1_argv_and_stdin_guards(tmp_path):
    """Windows-only guards: #3/#14/#15 (N2), #4/#5 (BOM/oversize), #8 (i18n), #9 (clipboard), #17 (N4)."""
    if sys.platform != "win32":
        pytest.skip("setup-gateway.ps1 execution requires Windows PowerShell 5.1")

    ps_exe = _win_ps51_path()
    entry = os.path.join(REPO_ROOT, "setup-gateway.ps1")
    fake_tok = "123456:" + ("A" * 24)

    # #3, #14, #15: N2 remaining args / positional token / unknown flag
    for label, extra_args, exp_code, forbidden_vals in [
        ("token_flag", ["-Action", "set-token", "-Token", "abc123"], "SECRET_IN_ARGV_FORBIDDEN", ["abc123"]),
        ("secret_eq", ["-Action", "set-token", "--SECRET=xyz987"], "SECRET_IN_ARGV_FORBIDDEN", ["xyz987"]),
        ("bottoken", ["-Action", "set-token", "-BotToken", "tok999"], "SECRET_IN_ARGV_FORBIDDEN", ["tok999"]),
        ("pos_token", ["set-token", fake_tok], "SECRET_IN_ARGV_FORBIDDEN", ["123456:", "AAAA"]),
        ("unknown_flag", ["-Action", "status", "-Foo", "bar"], "UNKNOWN_ARGUMENT", ["bar"]),
    ]:
        res = run_bounded_text(
            [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry, *extra_args],
            SHORT_COMMAND_TIMEOUT_SEC,
        )
        assert res.returncode == 2, f"{label} expected rc=2, got {res.returncode}\nOUT={res.stdout}\nERR={res.stderr}"
        payload = json.loads(res.stderr.strip().splitlines()[-1])
        assert payload.get("ok") is False and payload.get("code") == exp_code, f"{label} bad payload: {payload}"
        if exp_code == "SECRET_IN_ARGV_FORBIDDEN":
            assert payload.get("guidance") == "ROTATE_TOKEN_AND_CLEAR_PSREADLINE_HISTORY", f"{label} missing guidance: {payload}"
        combined = res.stdout + "\n" + res.stderr
        for fv in forbidden_vals:
            assert fv not in combined, f"{label} leaked forbidden arg value {fv!r}"

    # #4 (EF BB BF BOM) & #5 (5123 B oversize) piped as raw bytes before launching Node
    for label, hex_expr in [
        ("bom", "[byte[]](0xEF,0xBB,0xBF,0x74,0x6F,0x6B)"),
        ("oversize", "[System.Text.Encoding]::ASCII.GetBytes('A' * 5123)"),
    ]:
        driver = (
            "[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
            f"$psi = [System.Diagnostics.ProcessStartInfo]::new({_ps_single_quote(ps_exe)}, "
            f"{_ps_single_quote('-NoProfile -ExecutionPolicy Bypass -File \"' + entry + '\" -Action set-token -AccountId syn-guard -ReadSecretFromStdin -JsonOutput')})\n"
            "$psi.UseShellExecute = $false; $psi.RedirectStandardInput = $true; "
            "$psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true; $psi.CreateNoWindow = $true\n"
            "$p = [System.Diagnostics.Process]::Start($psi)\n"
            f"$b = {hex_expr}\n"
            "$p.StandardInput.BaseStream.Write($b, 0, $b.Length)\n"
            "$p.StandardInput.BaseStream.Flush(); $p.StandardInput.Close()\n"
            "$out = $p.StandardOutput.ReadToEnd(); $err = $p.StandardError.ReadToEnd(); $p.WaitForExit()\n"
            "[Console]::Out.WriteLine('RC=' + $p.ExitCode)\n"
            "[Console]::Out.WriteLine('ERR=' + $err.Trim())\n"
        )
        res = _run_ps51_encoded(driver)
        assert res.returncode == 0, f"driver failed for {label}: rc={res.returncode}\nOUT={res.stdout}\nERR={res.stderr}"
        m_rc = re.search(r"^RC=(\d+)$", res.stdout, re.MULTILINE)
        m_err = re.search(r"^ERR=(.+)$", res.stdout, re.MULTILINE)
        assert m_rc and int(m_rc.group(1)) == 2, f"{label} expected child rc=2: {res.stdout}"
        assert m_err, f"{label} missing ERR json: {res.stdout}"
        err_obj = json.loads(m_err.group(1))
        assert err_obj.get("code") == "SECRET_ENCODING_INVALID", f"{label} bad code: {err_obj}"
        assert err_obj.get("stage") == "PS1_STDIN_GUARD", f"{label} must reject in PS1 pre-Node guard: {err_obj}"

    # #8: missing i18n file fails closed
    missing_i18n = str(tmp_path / "does-not-exist.json")
    res_i18n = run_bounded_text(
        [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry, "-Action", "status", "-I18nPath", missing_i18n],
        SHORT_COMMAND_TIMEOUT_SEC,
    )
    assert res_i18n.returncode == 1, f"missing i18n expected rc=1, got {res_i18n.returncode}\nOUT={res_i18n.stdout}\nERR={res_i18n.stderr}"
    assert json.loads(res_i18n.stderr.strip().splitlines()[-1]).get("code") == "I18N_LOAD_FAILED"

    # #9: clear-clipboard without -ClearClipboard performs zero clear calls and preserves reminder
    res_clip = run_bounded_text(
        [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry, "-Action", "clear-clipboard", "-JsonOutput"],
        SHORT_COMMAND_TIMEOUT_SEC,
    )
    assert res_clip.returncode == 0, f"clear-clipboard expected rc=0, got {res_clip.returncode}\nOUT={res_clip.stdout}\nERR={res_clip.stderr}"
    clip_obj = json.loads(res_clip.stdout.strip().splitlines()[-1])["result"]["clipboard"]
    assert clip_obj["clipboardClearAttempted"] is False and clip_obj["cleared"] is False
    assert clip_obj["historyClearAttempted"] is False and clip_obj["historyCleared"] is False
    assert clip_obj["reminderCode"] == "CLIPBOARD_HISTORY_MANUAL_CHECK_REQUIRED"

    # #17 (N4): OutputEncoding.CodePage preserved across status -JsonOutput (use 437 so removing restore fails)
    driver_cp = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::GetEncoding(437)\n"
        "$before = [Console]::OutputEncoding.CodePage\n"
        f"& {_ps_single_quote(entry)} -Action status -JsonOutput | Out-Null\n"
        "$after = [Console]::OutputEncoding.CodePage\n"
        "[Console]::Out.WriteLine('CP=' + $before + ':' + $after)\n"
    )
    res_cp = _run_ps51_encoded(driver_cp)
    assert res_cp.returncode == 0, f"cp driver failed rc={res_cp.returncode}\nOUT={res_cp.stdout}\nERR={res_cp.stderr}"
    m_cp = re.search(r"CP=(\d+):(\d+)", res_cp.stdout)
    assert m_cp and m_cp.group(1) == m_cp.group(2) == "437", f"OutputEncoding CodePage changed: {res_cp.stdout!r}"


def test_sec03_setup_gateway_ps1_live_windows_synthetic():
    """Windows live synthetic E2E using ONLY syn-<UUID> (never touches real HMAC or real accounts)."""
    if sys.platform != "win32":
        pytest.skip("setup-gateway.ps1 live synthetic E2E requires Windows PowerShell 5.1")

    import shutil
    import tempfile
    import uuid

    ps_exe = _win_ps51_path()
    entry = os.path.join(REPO_ROOT, "setup-gateway.ps1")

    # Best-effort stale syn-<UUID> marker cleanup (SO non-blocking §4)
    marker_path = os.path.join(tempfile.gettempdir(), "hhai_sec03_inc2_last_syn.txt")
    if os.path.isfile(marker_path):
        try:
            stale_id = open(marker_path, "r", encoding="ascii").read().strip()
            if re.fullmatch(r"syn-[0-9a-f-]{36}", stale_id):
                run_bounded_text(
                    [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry,
                     "-Action", "remove-token", "-AccountId", stale_id, "-JsonOutput"],
                    SHORT_COMMAND_TIMEOUT_SEC,
                )
        except OSError:
            pass

    syn_id = "syn-" + str(uuid.uuid4())
    with open(marker_path, "w", encoding="ascii", newline="\n") as mf:
        mf.write(syn_id)

    short_base = tempfile.mkdtemp(prefix="s3e2-")
    # Keep archiveRoot <= 70 chars (TD-205 / topic-manager.js::validatePathBudget)
    use_root = short_base if len(os.path.join(short_base, "a")) <= 70 else "C:\\s3e2_" + syn_id[-6:]
    os.makedirs(use_root, exist_ok=True)
    cfg_path = os.path.join(use_root, "cfg.json")
    launcher_path = os.path.join(use_root, "gw.cmd")
    arch_path = os.path.join(use_root, "a")

    try:
        # #6: init with explicit short custom archive root (zero HMAC creation, zero real account mutation)
        res_init = run_bounded_text(
            [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry,
             "-Action", "init", "-ConfigPath", cfg_path, "-AccountId", syn_id,
             "-ArchiveRootChoice", "custom", "-CustomArchiveRoot", arch_path,
             "-NoCreateDirs", "-JsonOutput"],
            SHORT_COMMAND_TIMEOUT_SEC,
        )
        assert res_init.returncode == 0, f"init failed rc={res_init.returncode}\nOUT={res_init.stdout}\nERR={res_init.stderr}"
        init_obj = json.loads(res_init.stdout.strip().splitlines()[-1])
        assert init_obj.get("ok") is True, f"init not ok: {init_obj}"
        assert os.path.isfile(cfg_path), "cfg.json must be created"
        user_name = os.environ.get("USERNAME", "")
        if user_name and use_root.lower().startswith(os.environ.get("USERPROFILE", "").lower()):
            assert user_name.lower() not in res_init.stdout.lower(), "init output leaked username"

        # status(absent)
        res_st0 = run_bounded_text(
            [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry,
             "-Action", "status", "-ConfigPath", cfg_path, "-JsonOutput"],
            SHORT_COMMAND_TIMEOUT_SEC,
        )
        assert res_st0.returncode == 0, f"status(absent) failed rc={res_st0.returncode}\nOUT={res_st0.stdout}\nERR={res_st0.stderr}"
        accts0 = json.loads(res_st0.stdout.strip().splitlines()[-1])["result"]["telegramAccounts"]
        assert any(a["accountId"] == syn_id and a["present"] is False for a in accts0), f"expected absent: {accts0}"

        # #13 (N1): Outer driver sends raw NO-BOM bytes into inner PS; inner PS forces
        # [Console]::InputEncoding = [Text.Encoding]::UTF8 (WITH BOM) before invoking setup-gateway.ps1,
        # reproducing .NET 4.8 BOM injection on setup-gateway.ps1 -> node stdin (kills A11!).
        inner_set_cmd = (
            "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
            f"& {_ps_single_quote(entry)} -Action set-token -AccountId {syn_id} -ReadSecretFromStdin -JsonOutput"
        )
        driver_set = (
            "[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
            f"$psi = [System.Diagnostics.ProcessStartInfo]::new({_ps_single_quote(ps_exe)}, "
            f"{_ps_single_quote('-NoProfile -ExecutionPolicy Bypass -Command \"' + inner_set_cmd.replace('\"', '\\\\\"') + '\"')})\n"
            "$psi.UseShellExecute = $false; $psi.RedirectStandardInput = $true; "
            "$psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true; $psi.CreateNoWindow = $true\n"
            "$p = [System.Diagnostics.Process]::Start($psi)\n"
            "$b = [System.Text.UTF8Encoding]::new($false).GetBytes('synthetic-sec03-inc2-tok-1')\n"
            "$p.StandardInput.BaseStream.Write($b, 0, $b.Length)\n"
            "$p.StandardInput.BaseStream.Flush(); $p.StandardInput.Close()\n"
            "$out = $p.StandardOutput.ReadToEnd(); $err = $p.StandardError.ReadToEnd(); $p.WaitForExit()\n"
            "[Console]::Out.WriteLine('RC=' + $p.ExitCode)\n"
            "[Console]::Out.WriteLine('OUT=' + $out.Trim())\n"
            "[Console]::Out.WriteLine('ERR=' + $err.Trim())\n"
        )
        res_set = _run_ps51_encoded(driver_set)
        assert res_set.returncode == 0, f"set driver failed rc={res_set.returncode}\nOUT={res_set.stdout}\nERR={res_set.stderr}"
        m_rc = re.search(r"^RC=(\d+)$", res_set.stdout, re.MULTILINE)
        assert m_rc and int(m_rc.group(1)) == 0 and '"CREATED"' in res_set.stdout, (
            f"N1 set-token under UTF8-BOM InputEncoding failed: {res_set.stdout}"
        )

        # status(present)
        res_st1 = run_bounded_text(
            [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry,
             "-Action", "status", "-ConfigPath", cfg_path, "-JsonOutput"],
            SHORT_COMMAND_TIMEOUT_SEC,
        )
        assert res_st1.returncode == 0, f"status(present) failed rc={res_st1.returncode}\nOUT={res_st1.stdout}\nERR={res_st1.stderr}"
        accts1 = json.loads(res_st1.stdout.strip().splitlines()[-1])["result"]["telegramAccounts"]
        assert any(a["accountId"] == syn_id and a["present"] is True for a in accts1), f"expected present: {accts1}"

        # Duplicate set-token -> CREDENTIAL_ALREADY_EXISTS
        driver_dup = driver_set.replace("synthetic-sec03-inc2-tok-1", "synthetic-sec03-inc2-tok-dup")
        res_dup = _run_ps51_encoded(driver_dup)
        assert res_dup.returncode == 0, f"dup driver failed rc={res_dup.returncode}\nOUT={res_dup.stdout}\nERR={res_dup.stderr}"
        assert "CREDENTIAL_ALREADY_EXISTS" in res_dup.stdout, f"expected CREDENTIAL_ALREADY_EXISTS: {res_dup.stdout}"

        # rotate-token
        driver_rot = driver_set.replace("-Action set-token", "-Action rotate-token").replace("synthetic-sec03-inc2-tok-1", "synthetic-sec03-inc2-tok-2")
        res_rot = _run_ps51_encoded(driver_rot)
        assert res_rot.returncode == 0, f"rot driver failed rc={res_rot.returncode}\nOUT={res_rot.stdout}\nERR={res_rot.stderr}"
        m_rot = re.search(r"^RC=(\d+)$", res_rot.stdout, re.MULTILINE)
        assert m_rot and int(m_rot.group(1)) == 0 and '"ROTATED"' in res_rot.stdout, f"rotate-token failed: {res_rot.stdout}"

        # write-launcher (.cmd pure ASCII + CRLF)
        res_ln = run_bounded_text(
            [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry,
             "-Action", "write-launcher", "-ConfigPath", cfg_path, "-LauncherPath", launcher_path, "-JsonOutput"],
            SHORT_COMMAND_TIMEOUT_SEC,
        )
        assert res_ln.returncode == 0, f"write-launcher failed rc={res_ln.returncode}\nOUT={res_ln.stdout}\nERR={res_ln.stderr}"
        with open(launcher_path, "rb") as lf:
            lbytes = lf.read()
        assert b"\r\n" in lbytes and all(b <= 0x7E for b in lbytes), "launcher must be CRLF printable ASCII"
    finally:
        # Always remove synthetic credential and verify ABSENT
        res_rm = run_bounded_text(
            [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry,
             "-Action", "remove-token", "-AccountId", syn_id, "-JsonOutput"],
            SHORT_COMMAND_TIMEOUT_SEC,
        )
        assert res_rm.returncode == 0, f"cleanup remove-token failed rc={res_rm.returncode}\nOUT={res_rm.stdout}\nERR={res_rm.stderr}"
        res_st2 = run_bounded_text(
            [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry,
             "-Action", "status", "-AccountId", syn_id, "-JsonOutput"],
            SHORT_COMMAND_TIMEOUT_SEC,
        )
        assert res_st2.returncode == 0, f"cleanup status failed rc={res_st2.returncode}\nOUT={res_st2.stdout}\nERR={res_st2.stderr}"
        accts2 = json.loads(res_st2.stdout.strip().splitlines()[-1])["result"]["telegramAccounts"]
        assert any(a["accountId"] == syn_id and a["present"] is False for a in accts2), f"cleanup left syn credential: {accts2}"
        try:
            os.remove(marker_path)
        except OSError:
            pass
        for d in {short_base, use_root}:
            shutil.rmtree(d, ignore_errors=True)


def test_sec04_setup_mcp_ps1_guards_and_prefix_live(tmp_path):
    """Windows-only SEC-04 INC-2 guards + prefix-sliced Invoke-McpCli N1/TD-209 live tests (zero real secret/env touch)."""
    if sys.platform != "win32":
        pytest.skip("setup-mcp.ps1 execution requires Windows PowerShell 5.1")

    ps_exe = _win_ps51_path()
    entry = os.path.join(REPO_ROOT, "setup-mcp.ps1")
    fake_notion = "ntn" + "_" + ("A" * 30)
    fake_notion_path = "ntn" + "_" + ("B" * 30)

    # 1. print-config has zero env blocks
    res_pc = run_bounded_text(
        [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry, "-Action", "print-config", "-JsonOutput"],
        SHORT_COMMAND_TIMEOUT_SEC,
    )
    assert res_pc.returncode == 0, f"print-config failed rc={res_pc.returncode}\nOUT={res_pc.stdout}\nERR={res_pc.stderr}"
    pc_obj = json.loads(res_pc.stdout.strip().splitlines()[-1])
    assert pc_obj.get("ok") is True and '"env"' not in res_pc.stdout

    # 2. doctor reports pinned npmBefore, @2.6.2, npxCache, and 3-scope presence (read-only)
    res_doc = run_bounded_text(
        [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry, "-Action", "doctor", "-JsonOutput"],
        SHORT_COMMAND_TIMEOUT_SEC,
    )
    assert res_doc.returncode == 0, f"doctor failed rc={res_doc.returncode}\nOUT={res_doc.stdout}\nERR={res_doc.stderr}"
    doc_res = json.loads(res_doc.stdout.strip().splitlines()[-1])["result"]
    assert doc_res["pinned"]["notionPackage"] == "@notionhq/notion-mcp-server@2.6.2"
    assert doc_res["pinned"]["npmBefore"] == "2026-12-14T00:00:00Z"
    assert "npxCache" in doc_res and "dependencies" in doc_res["npxCache"]
    assert set(doc_res["legacyEnvPresenceByScope"].keys()) == {"process", "user", "machine"}

    # 3. cleanup-plan keeps GEMINI_API_KEY protected and exposes machinePresentNames
    res_cp = run_bounded_text(
        [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry, "-Action", "cleanup-plan", "-JsonOutput"],
        SHORT_COMMAND_TIMEOUT_SEC,
    )
    assert res_cp.returncode == 0, f"cleanup-plan failed rc={res_cp.returncode}\nOUT={res_cp.stdout}\nERR={res_cp.stderr}"
    cp_res = json.loads(res_cp.stdout.strip().splitlines()[-1])["result"]
    gemini_item = next(i for i in cp_res["items"] if i["name"] == "GEMINI_API_KEY")
    assert gemini_item["eligible"] is False and gemini_item["reason"] == "OWNER_SEC05_DEFERRED"
    assert isinstance(cp_res.get("machinePresentNames"), list)

    # 4. cleanup-env without -ConfirmCleanup fails closed BEFORE Load-I18nCatalog with exit 2 (kills A11 safely: zero env mutation)
    res_cln = run_bounded_text(
        [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry, "-Action", "cleanup-env", "-I18nPath", str(tmp_path / "missing_cleanup_guard.json"), "-JsonOutput"],
        SHORT_COMMAND_TIMEOUT_SEC,
    )
    assert res_cln.returncode == 2, f"cleanup-env unconfirmed expected rc=2, got {res_cln.returncode}\nERR={res_cln.stderr}"
    assert json.loads(res_cln.stderr.strip().splitlines()[-1]).get("code") == "CLEANUP_CONFIRMATION_REQUIRED"

    # 5. Day-1 TD-208: remaining args + bound -I18nPath scanned BEFORE i18n or Node (kills A8)
    for label, extra_args, exp_code, forbidden_vals in [
        ("token_flag", ["-Action", "set-notion-token", "-Token", "abc123"], "SECRET_IN_ARGV_FORBIDDEN", ["abc123"]),
        ("pos_notion_tok", ["doctor", fake_notion], "SECRET_IN_ARGV_FORBIDDEN", ["ntn_", "AAAA"]),
        ("bound_i18n_secret", ["-Action", "doctor", "-I18nPath", str(tmp_path / fake_notion_path)], "SECRET_IN_ARGV_FORBIDDEN", ["ntn_", "BBBB"]),
        ("unknown_flag", ["-Action", "doctor", "-Foo", "bar"], "UNKNOWN_ARGUMENT", ["bar"]),
    ]:
        res = run_bounded_text(
            [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry, *extra_args],
            SHORT_COMMAND_TIMEOUT_SEC,
        )
        assert res.returncode == 2, f"{label} expected rc=2, got {res.returncode}\nOUT={res.stdout}\nERR={res.stderr}"
        payload = json.loads(res.stderr.strip().splitlines()[-1])
        assert payload.get("ok") is False and payload.get("code") == exp_code, f"{label} bad payload: {payload}"
        if exp_code == "SECRET_IN_ARGV_FORBIDDEN":
            assert payload.get("guidance") == "ROTATE_TOKEN_AND_CLEAR_PSREADLINE_HISTORY"
        combined = res.stdout + "\n" + res.stderr
        for fv in forbidden_vals:
            assert fv not in combined, f"{label} leaked forbidden arg value {fv!r}"

    # 6. Missing i18n fails closed
    missing_i18n = str(tmp_path / "does-not-exist.json")
    res_i18n = run_bounded_text(
        [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry, "-Action", "doctor", "-I18nPath", missing_i18n],
        SHORT_COMMAND_TIMEOUT_SEC,
    )
    assert res_i18n.returncode == 1, f"missing i18n expected rc=1, got {res_i18n.returncode}"
    assert json.loads(res_i18n.stderr.strip().splitlines()[-1]).get("code") == "I18N_LOAD_FAILED"

    # 7. BOM and oversize stdin rejected BEFORE Node (zero CredMan touch)
    for label, hex_expr in [
        ("bom", "[byte[]](0xEF,0xBB,0xBF,0x74,0x6F,0x6B)"),
        ("oversize", "[System.Text.Encoding]::ASCII.GetBytes('A' * 5123)"),
    ]:
        driver = (
            "[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
            f"$psi = [System.Diagnostics.ProcessStartInfo]::new({_ps_single_quote(ps_exe)}, "
            f"{_ps_single_quote('-NoProfile -ExecutionPolicy Bypass -File "' + entry + '" -Action set-notion-token -ReadSecretFromStdin -JsonOutput')})\n"
            "$psi.UseShellExecute = $false; $psi.RedirectStandardInput = $true; "
            "$psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true; $psi.CreateNoWindow = $true\n"
            "$p = [System.Diagnostics.Process]::Start($psi)\n"
            f"$b = {hex_expr}\n"
            "$p.StandardInput.BaseStream.Write($b, 0, $b.Length)\n"
            "$p.StandardInput.BaseStream.Flush(); $p.StandardInput.Close()\n"
            "$out = $p.StandardOutput.ReadToEnd(); $err = $p.StandardError.ReadToEnd(); $p.WaitForExit()\n"
            "[Console]::Out.WriteLine('RC=' + $p.ExitCode)\n"
            "[Console]::Out.WriteLine('ERR=' + $err.Trim())\n"
        )
        res = _run_ps51_encoded(driver)
        assert res.returncode == 0, f"driver failed for {label}: rc={res.returncode}\nOUT={res.stdout}\nERR={res.stderr}"
        m_rc = re.search(r"^RC=(\d+)$", res.stdout, re.MULTILINE)
        m_err = re.search(r"^ERR=(.+)$", res.stdout, re.MULTILINE)
        assert m_rc and int(m_rc.group(1)) == 2, f"{label} expected rc=2: {res.stdout}"
        assert m_err, f"{label} missing ERR json: {res.stdout}"
        err_obj = json.loads(m_err.group(1))
        assert err_obj.get("code") == "SECRET_ENCODING_INVALID" and err_obj.get("stage") == "PS1_STDIN_GUARD"

    # 8. clear-clipboard without -ClearClipboard keeps historyCleared=False
    res_clip = run_bounded_text(
        [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry, "-Action", "clear-clipboard", "-JsonOutput"],
        SHORT_COMMAND_TIMEOUT_SEC,
    )
    assert res_clip.returncode == 0, f"clear-clipboard failed rc={res_clip.returncode}"
    clip_obj = json.loads(res_clip.stdout.strip().splitlines()[-1])["result"]["clipboard"]
    assert clip_obj["clipboardClearAttempted"] is False and clip_obj["historyCleared"] is False
    assert clip_obj["reminderCode"] == "CLIPBOARD_HISTORY_MANUAL_CHECK_REQUIRED"

    # 9. OutputEncoding CodePage 437 preserved across -JsonOutput
    driver_cp437 = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::GetEncoding(437)\n"
        "$before = [Console]::OutputEncoding.CodePage\n"
        f"& {_ps_single_quote(entry)} -Action print-config -JsonOutput | Out-Null\n"
        "$after = [Console]::OutputEncoding.CodePage\n"
        "[Console]::Out.WriteLine('CP=' + $before + ':' + $after)\n"
    )
    res_cp437 = _run_ps51_encoded(driver_cp437)
    assert res_cp437.returncode == 0, f"cp437 driver failed rc={res_cp437.returncode}"
    m_cp = re.search(r"CP=(\d+):(\d+)", res_cp437.stdout)
    assert m_cp and m_cp.group(1) == m_cp.group(2) == "437", f"CodePage changed: {res_cp437.stdout!r}"

    # 10. Prefix-sliced Invoke-McpCli live tests (NO production backdoor flags!)
    with open(entry, "r", encoding="ascii") as fh:
        full_ps1 = fh.read()
    marker = "# === ENTRYPOINT_MAIN ==="
    assert full_ps1.count(marker) == 1, "setup-mcp.ps1 missing unique ENTRYPOINT_MAIN marker"
    prefix_path = tmp_path / "setup_mcp_prefix.ps1"
    prefix_path.write_text(full_ps1.split(marker, 1)[0], encoding="ascii", newline="\n")

    # 10a. N1 BOM test (kills A10): force [Console]::InputEncoding = UTF8 (with BOM) before Invoke-McpCli
    echo_js = tmp_path / "echo_hex.js"
    echo_js.write_text(
        "const chunks=[];process.stdin.on('data',c=>chunks.push(c));"
        "process.stdin.on('end',()=>process.stdout.write(Buffer.concat(chunks).toString('hex')));\n",
        encoding="ascii",
        newline="\n",
    )
    n1_driver = (
        f". {_ps_single_quote(str(prefix_path))}\n"
        "[Console]::InputEncoding = [System.Text.Encoding]::UTF8\n"
        "$beforePreamble = [Console]::InputEncoding.GetPreamble().Length\n"
        "$secret = [System.Text.UTF8Encoding]::new($false).GetBytes('syn-n1-ok')\n"
        f"$r = Invoke-McpCli {_ps_single_quote(str(echo_js))} @() $secret 10000\n"
        "$afterPreamble = [Console]::InputEncoding.GetPreamble().Length\n"
        "[Console]::Out.WriteLine('PRE=' + $beforePreamble + ':' + $afterPreamble)\n"
        "[Console]::Out.WriteLine('RC=' + $r.exitCode)\n"
        "[Console]::Out.WriteLine('HEX=' + $r.stdout.Trim())\n"
    )
    res_n1 = _run_ps51_encoded(n1_driver)
    assert res_n1.returncode == 0, f"N1 prefix driver failed rc={res_n1.returncode}\nOUT={res_n1.stdout}\nERR={res_n1.stderr}"
    m_pre = re.search(r"PRE=(\d+):(\d+)", res_n1.stdout)
    m_hex = re.search(r"HEX=([0-9a-fA-F]*)", res_n1.stdout)
    assert m_pre and int(m_pre.group(1)) == 3 and int(m_pre.group(2)) == 3, f"InputEncoding preamble not restored: {res_n1.stdout!r}"
    assert m_hex and m_hex.group(1).lower() == b"syn-n1-ok".hex(), f"N1 BOM leaked or wrong bytes: {res_n1.stdout!r}"

    # 10b. TD-209 bounded timeout test (kills A9): child sleeps 15s, TimeoutMs=1500 -> MCP_CLI_TIMEOUT & PID dead
    sleep_js = tmp_path / "sleep_pid.js"
    pid_file = tmp_path / "child_pid.txt"
    sleep_js.write_text(
        f"require('node:fs').writeFileSync({json.dumps(str(pid_file))}, String(process.pid));"
        "setTimeout(()=>{}, 15000);\n",
        encoding="ascii",
        newline="\n",
    )
    tmo_driver = (
        f". {_ps_single_quote(str(prefix_path))}\n"
        "$sw = [System.Diagnostics.Stopwatch]::StartNew()\n"
        f"$r = Invoke-McpCli {_ps_single_quote(str(sleep_js))} @() $null 1500\n"
        "$sw.Stop()\n"
        "[Console]::Out.WriteLine('TMO=' + $r.timedOut)\n"
        "[Console]::Out.WriteLine('RC=' + $r.exitCode)\n"
        "[Console]::Out.WriteLine('PID=' + $r.killedPid)\n"
        "[Console]::Out.WriteLine('MS=' + [int]$sw.ElapsedMilliseconds)\n"
        "[Console]::Out.WriteLine('ERR=' + $r.stderr.Trim())\n"
    )
    res_tmo = _run_ps51_encoded(tmo_driver)
    assert res_tmo.returncode == 0, f"TD-209 driver failed rc={res_tmo.returncode}\nOUT={res_tmo.stdout}\nERR={res_tmo.stderr}"
    assert "TMO=True" in res_tmo.stdout, f"Expected timeout: {res_tmo.stdout!r}"
    m_err_tmo = re.search(r"^ERR=(.+)$", res_tmo.stdout, re.MULTILINE)
    assert m_err_tmo and json.loads(m_err_tmo.group(1)).get("code") == "MCP_CLI_TIMEOUT"
    m_ms = re.search(r"MS=(\d+)", res_tmo.stdout)
    assert m_ms and int(m_ms.group(1)) < 10000, f"Timeout took too long: {res_tmo.stdout!r}"
    m_pid = re.search(r"PID=(\d+)", res_tmo.stdout)
    assert m_pid and int(m_pid.group(1)) > 0
    alive_chk = _run_ps51_encoded(
        f"$p = Get-Process -Id {m_pid.group(1)} -ErrorAction SilentlyContinue; "
        "if ($null -eq $p) { 'DEAD' } else { 'ALIVE' }"
    )
    assert "DEAD" in alive_chk.stdout, f"Timed-out child PID {m_pid.group(1)} still alive: {alive_chk.stdout!r}"


def test_b1_ps1_timeout_constants_exceed_credman_contract():
    """Cross-platform (0 skip) B1 parity check against windows-credential-manager-access.js MAX_TIMEOUT_MS."""
    access_path = os.path.join(GATEWAY_DIR, "core", "windows-credential-manager-access.js")
    with open(access_path, "r", encoding="utf-8") as fh:
        access_src = fh.read()
    m_max = re.search(r"const\s+MAX_TIMEOUT_MS\s*=\s*(\d+)\s*;", access_src)
    assert m_max is not None, "MAX_TIMEOUT_MS missing in windows-credential-manager-access.js"
    credman_max = int(m_max.group(1))
    assert credman_max == 60000, f"Unexpected MAX_TIMEOUT_MS={credman_max}"

    for rel_name in ("setup-gateway.ps1", "setup-mcp.ps1"):
        ps_path = os.path.join(REPO_ROOT, rel_name)
        with open(ps_path, "r", encoding="ascii") as fh:
            ps_src = fh.read()
        m_def = re.search(r"\[int\]\$TimeoutMs\s*=\s*(\d+)", ps_src)
        m_min = re.search(r"\$script:MinTimeoutMs\s*=\s*(\d+)", ps_src)
        m_cap = re.search(r"\$script:MaxTimeoutMs\s*=\s*(\d+)", ps_src)
        m_rot = re.search(r"\$script:MinRotateTimeoutMs\s*=\s*(\d+)", ps_src)
        assert m_def and m_min and m_cap and m_rot, f"{rel_name} missing timeout constant(s)"
        default_ms = int(m_def.group(1))
        min_ms = int(m_min.group(1))
        cap_ms = int(m_cap.group(1))
        rot_ms = int(m_rot.group(1))
        assert min_ms == 1000, f"{rel_name} expected MinTimeoutMs=1000, got {min_ms}"
        assert default_ms > 3 * credman_max, f"{rel_name} default {default_ms} must exceed 3 * {credman_max}"
        assert rot_ms > 2 * credman_max, f"{rel_name} MinRotateTimeoutMs {rot_ms} must exceed 2 * {credman_max}"
        assert cap_ms >= default_ms, f"{rel_name} MaxTimeoutMs {cap_ms} must be >= default {default_ms}"
        assert ps_src.count("# === ENTRYPOINT_MAIN ===") == 1, f"{rel_name} missing unique ENTRYPOINT_MAIN marker"


def test_td208_setup_gateway_ps1_bound_args_and_nb2_unanchored(tmp_path):
    """Windows-only TD-208 + NB2: all 6 bound string params scanned with unanchored secret-shape regexes before i18n/Node."""
    if sys.platform != "win32":
        pytest.skip("setup-gateway.ps1 bound-arg tests require Windows PowerShell 5.1")

    ps_exe = _win_ps51_path()
    entry = os.path.join(REPO_ROOT, "setup-gateway.ps1")
    missing_i18n = str(tmp_path / "missing_td208_i18n.json")
    fake_tg = "123456:" + ("A" * 24)
    fake_ntn = "ntn" + "_" + ("B" * 24)

    cases = [
        ("config_path", ["-Action", "status", "-ConfigPath", str(tmp_path / fake_tg), "-I18nPath", missing_i18n], ["123456:", "AAAA"]),
        ("account_id_ws", ["-Action", "status", "-AccountId", f"  {fake_tg}  ", "-I18nPath", missing_i18n], ["123456:", "AAAA"]),
        ("account_label_emb", ["-Action", "status", "-AccountLabel", f"lbl-{fake_tg}-end", "-I18nPath", missing_i18n], ["123456:", "AAAA"]),
        ("custom_archive", ["-Action", "status", "-CustomArchiveRoot", str(tmp_path / fake_ntn), "-I18nPath", missing_i18n], ["ntn_", "BBBB"]),
        ("launcher_path", ["-Action", "status", "-LauncherPath", str(tmp_path / f"{fake_tg}.cmd"), "-I18nPath", missing_i18n], ["123456:", "AAAA"]),
        ("i18n_path", ["-Action", "status", "-I18nPath", str(tmp_path / fake_tg)], ["123456:", "AAAA"]),
    ]
    for label, extra_args, forbidden in cases:
        res = run_bounded_text(
            [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry, *extra_args],
            SHORT_COMMAND_TIMEOUT_SEC,
        )
        assert res.returncode == 2, f"{label} expected rc=2, got {res.returncode}\nOUT={res.stdout}\nERR={res.stderr}"
        payload = json.loads(res.stderr.strip().splitlines()[-1])
        assert payload.get("ok") is False and payload.get("code") == "SECRET_IN_ARGV_FORBIDDEN", f"{label}: {payload}"
        assert payload.get("guidance") == "ROTATE_TOKEN_AND_CLEAR_PSREADLINE_HISTORY", f"{label}: {payload}"
        combined = res.stdout + "\n" + res.stderr
        for fv in forbidden:
            assert fv not in combined, f"{label} leaked {fv!r}"


def test_td209_b1_ps1_timeout_bounds_rotate_guard_and_bounded_kill(tmp_path):
    """Windows-only TD-209 + B1 + NB4: bounds, pre-Node rotate guard, state=UNKNOWN, and bounded stdin write timeout."""
    if sys.platform != "win32":
        pytest.skip("setup-gateway.ps1 / setup-mcp.ps1 timeout tests require Windows PowerShell 5.1")

    ps_exe = _win_ps51_path()
    gw_entry = os.path.join(REPO_ROOT, "setup-gateway.ps1")
    mcp_entry = os.path.join(REPO_ROOT, "setup-mcp.ps1")
    missing_i18n = str(tmp_path / "missing_tmo_i18n.json")

    # 1. Timeout range guard [1000..600000] rejected BEFORE i18n/Node (rc=2, INVALID_ARGUMENT)
    for label, entry, action, bad_ms in [
        ("gw_low", gw_entry, "status", "999"),
        ("gw_high", gw_entry, "status", "600001"),
        ("mcp_low", mcp_entry, "doctor", "999"),
        ("mcp_high", mcp_entry, "doctor", "600001"),
    ]:
        res = run_bounded_text(
            [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry,
             "-Action", action, "-TimeoutMs", bad_ms, "-I18nPath", missing_i18n],
            SHORT_COMMAND_TIMEOUT_SEC,
        )
        assert res.returncode == 2, f"{label} expected rc=2, got {res.returncode}\nERR={res.stderr}"
        payload = json.loads(res.stderr.strip().splitlines()[-1])
        assert payload.get("code") == "INVALID_ARGUMENT" and payload.get("stage") == "PS1_TIMEOUT_GUARD", f"{label}: {payload}"

    # 2. B1(b) Rotate minimum guard (< 150000 ms) rejected BEFORE i18n/Node
    for label, entry, action in [
        ("gw_rotate_token", gw_entry, "rotate-token"),
        ("gw_rotate_hmac", gw_entry, "rotate-hmac"),
        ("mcp_rotate_notion", mcp_entry, "rotate-notion-token"),
    ]:
        res = run_bounded_text(
            [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", entry,
             "-Action", action, "-TimeoutMs", "149999", "-I18nPath", missing_i18n],
            SHORT_COMMAND_TIMEOUT_SEC,
        )
        assert res.returncode == 2, f"{label} expected rc=2, got {res.returncode}\nERR={res.stderr}"
        payload = json.loads(res.stderr.strip().splitlines()[-1])
        assert payload.get("code") == "TIMEOUT_TOO_LOW_FOR_ROTATE", f"{label}: {payload}"
        assert payload.get("guidance") == "MIN_ROTATE_TIMEOUT_150000_MS", f"{label}: {payload}"
        assert payload.get("stage") == "PS1_TIMEOUT_GUARD", f"{label}: {payload}"

    # 3. Prefix-sliced live timeout tests (NO production backdoor flags)
    marker = "# === ENTRYPOINT_MAIN ==="
    with open(gw_entry, "r", encoding="ascii") as fh:
        gw_full = fh.read()
    gw_prefix = tmp_path / "setup_gw_prefix.ps1"
    gw_prefix.write_text(gw_full.split(marker, 1)[0], encoding="ascii", newline="\n")

    with open(mcp_entry, "r", encoding="ascii") as fh:
        mcp_full = fh.read()
    mcp_prefix = tmp_path / "setup_mcp_prefix.ps1"
    mcp_prefix.write_text(mcp_full.split(marker, 1)[0], encoding="ascii", newline="\n")

    sleep_js = tmp_path / "sleep_gw_pid.js"
    sleep_js.write_text("setTimeout(()=>{}, 15000);\n", encoding="ascii", newline="\n")

    for label, prefix_path, fn_name, secret_expr, is_write_expr, exp_code, exp_guidance in [
        ("gw_read_tmo", gw_prefix, "Invoke-SetupCli", "$null", "$false", "SETUP_CLI_TIMEOUT", None),
        ("gw_write_tmo", gw_prefix, "Invoke-SetupCli", "$null", "$true", "SETUP_CLI_TIMEOUT", "RUN_STATUS_BEFORE_RETRY"),
        ("gw_nb4_stdin_tmo", gw_prefix, "Invoke-SetupCli", "[System.Text.Encoding]::ASCII.GetBytes('A' * 5122)", "$true", "SETUP_CLI_TIMEOUT", "RUN_STATUS_BEFORE_RETRY"),
        ("mcp_write_tmo", mcp_prefix, "Invoke-McpCli", "$null", "$true", "MCP_CLI_TIMEOUT", "RUN_DOCTOR_BEFORE_RETRY"),
    ]:
        driver = (
            f". {_ps_single_quote(str(prefix_path))}\n"
            f"$sec = {secret_expr}\n"
            "$sw = [System.Diagnostics.Stopwatch]::StartNew()\n"
            f"$r = {fn_name} {_ps_single_quote(str(sleep_js))} @() $sec 1500 {is_write_expr}\n"
            "$sw.Stop()\n"
            "[Console]::Out.WriteLine('TMO=' + $r.timedOut)\n"
            "[Console]::Out.WriteLine('PID=' + $r.killedPid)\n"
            "[Console]::Out.WriteLine('MS=' + [int]$sw.ElapsedMilliseconds)\n"
            "[Console]::Out.WriteLine('ERR=' + $r.stderr.Trim())\n"
        )
        res = _run_ps51_encoded(driver)
        assert res.returncode == 0, f"{label} driver failed rc={res.returncode}\nOUT={res.stdout}\nERR={res.stderr}"
        assert "TMO=True" in res.stdout, f"{label} expected TMO=True: {res.stdout!r}"
        m_err = re.search(r"^ERR=(.+)$", res.stdout, re.MULTILINE)
        assert m_err, f"{label} missing ERR line: {res.stdout!r}"
        err_obj = json.loads(m_err.group(1))
        assert err_obj.get("code") == exp_code, f"{label} bad code: {err_obj}"
        if exp_guidance is None:
            assert "state" not in err_obj, f"{label} non-write must not set state: {err_obj}"
        else:
            assert err_obj.get("state") == "UNKNOWN", f"{label} missing state=UNKNOWN: {err_obj}"
            assert err_obj.get("guidance") == exp_guidance, f"{label} bad guidance: {err_obj}"
        m_ms = re.search(r"MS=(\d+)", res.stdout)
        assert m_ms and int(m_ms.group(1)) < 10000, f"{label} timeout took too long: {res.stdout!r}"
        m_pid = re.search(r"PID=(\d+)", res.stdout)
        assert m_pid and int(m_pid.group(1)) > 0, f"{label} missing killedPid: {res.stdout!r}"
        alive_chk = _run_ps51_encoded(
            f"$p = Get-Process -Id {m_pid.group(1)} -ErrorAction SilentlyContinue; "
            "if ($null -eq $p) { 'DEAD' } else { 'ALIVE' }"
        )
        assert "DEAD" in alive_chk.stdout, f"{label} child PID {m_pid.group(1)} still alive: {alive_chk.stdout!r}"

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/run_report_gate.py
Standalone 2-hour RUN-REPORT threshold & 4-section format gate (TD-158, SO R1/R2/Q2).

Stdlib-only by design (outside VERIFIER_TOOLS closure); zero dependency on delivery_pack.py:
  python scripts/run_report_gate.py check --recv-time <ISO> [--reply-time <ISO>] [--reply <md>] [--run-report <md>]

Fails closed with "RUN_REPORT_GATE FAIL <CODE>" and exit 1; never prints file contents.
"""

import argparse
import datetime
import os
import re
import stat
import sys
from pathlib import Path

TAIWAN = datetime.timezone(datetime.timedelta(hours=8))
RUN_REPORT_WARN_SEC = 5400
RUN_REPORT_FAIL_SEC = 7200
NOTICE_MIN_DRIFT_TOLERANCE = 5

RUN_REPORT_NAME_RE = re.compile(
    r'^HHAI_[A-Z0-9][A-Z0-9-]*_RUN-REPORT_RECV-(?P<recv>\d{6}-\d{4})_(?P<prod>\d{6}-\d{4})\.md$'
)
PRODUCED_LINE_RE = re.compile(r'^產出時間：(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})（台灣，UTC\+8）$')
OVER_2H_NOTICE_RE = re.compile(r'本輪工作超過 2 小時（約 (\d+) 分鐘）')
_ISO_EXACT_RE = re.compile(r'^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$')
_FENCE_RE = re.compile(r'^\s*(?:```|~~~)')

RUN_REPORT_SECTION_RES = (
    ('steps_timing', re.compile(r'^##\s+(?:[一1][、.．\s]+)?各步驟起訖時間與(?:耗時|實測成果|執行明細)(?:（[^）\n]*）)?\s*$')),
    ('bottleneck', re.compile(r'^##\s+(?:[二2][、.．\s]+)?最耗時(?:之)?步驟與原因\s*$')),
    ('remaining', re.compile(r'^##\s+(?:[三3][、.．\s]+)?未完成事項與(?:預估|下輪預估|續跑預估)\s*$')),
    ('second_opinion', re.compile(r'^##\s+(?:[四4][、.．\s]+)?需要第二意見協助之處\s*$')),
)
_ANY_H2_RE = re.compile(r'^##\s+\S')


class GateError(Exception):
    """Fixed failure code; never carries sensitive file content."""


def _require(cond, code):
    if not cond:
        raise GateError(code)


def _is_reparse_stat(st):
    attrs = getattr(st, 'st_file_attributes', None)
    return stat.S_ISLNK(st.st_mode) or (attrs is not None and bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _has_reparse_or_symlink(path_obj):
    for cur in (path_obj, *path_obj.parents):
        try:
            st = cur.lstat()
        except OSError:
            return False
        if _is_reparse_stat(st):
            return True
    return False


def _outside_fence_indices(lines, *, code='RUN_REPORT_FENCE_UNCLOSED'):
    outside, in_fence = [], False
    for i, line in enumerate(lines):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
        elif not in_fence:
            outside.append(i)
    _require(not in_fence, code)
    return outside


def parse_aware_iso_timestamp(value, *, code='RECV_TIME_INVALID'):
    """Parse strict ISO-8601 timestamp with seconds and explicit UTC offset."""
    _require(isinstance(value, str) and _ISO_EXACT_RE.fullmatch(value) is not None, code)
    try:
        return datetime.datetime.fromisoformat(value)
    except ValueError:
        raise GateError(code) from None


def parse_reply_produced_time(reply_text):
    """Extract aware Taiwan datetime from line 1 '產出時間：YYYY-MM-DD HH:MM:SS（台灣，UTC+8）'."""
    _require(isinstance(reply_text, str) and '\r' not in reply_text, 'REPLY_PRODUCED_TIME_INVALID')
    first_line = reply_text.split('\n', 1)[0]
    m = PRODUCED_LINE_RE.fullmatch(first_line)
    _require(m is not None, 'REPLY_PRODUCED_TIME_INVALID')
    try:
        dt = datetime.datetime.strptime(m.group(1), '%Y-%m-%d %H:%M:%S')
    except ValueError:
        raise GateError('REPLY_PRODUCED_TIME_INVALID') from None
    return dt.replace(tzinfo=TAIWAN)


def parse_run_report_filename_stamps(name):
    """Parse RECV-YYMMDD-HHMM and trailing YYMMDD-HHMM from RUN-REPORT filename in Taiwan time."""
    _require(isinstance(name, str), 'RUN_REPORT_NAME_INVALID')
    m = RUN_REPORT_NAME_RE.fullmatch(name)
    _require(m is not None, 'RUN_REPORT_NAME_INVALID')
    try:
        recv_dt = datetime.datetime.strptime(m.group('recv'), '%y%m%d-%H%M').replace(tzinfo=TAIWAN)
        prod_dt = datetime.datetime.strptime(m.group('prod'), '%y%m%d-%H%M').replace(tzinfo=TAIWAN)
    except ValueError:
        raise GateError('RUN_REPORT_NAME_INVALID') from None
    return recv_dt, prod_dt


def validate_run_report_text(text):
    """Validate RUN-REPORT UTF-8 LF text, header timestamp, and ordered 4 non-empty sections."""
    _require(isinstance(text, str), 'RUN_REPORT_UNREADABLE')
    _require('\r' not in text, 'RUN_REPORT_CR')
    _require(not text.startswith('\ufeff'), 'RUN_REPORT_BOM')
    _require('<' + '!--' not in text, 'RUN_REPORT_HIDDEN_CONTENT')
    lines = text.split('\n')
    m_hdr = PRODUCED_LINE_RE.fullmatch(lines[0])
    _require(m_hdr is not None, 'RUN_REPORT_HEADER_INVALID')
    try:
        produced_at = datetime.datetime.strptime(m_hdr.group(1), '%Y-%m-%d %H:%M:%S').replace(tzinfo=TAIWAN)
    except ValueError:
        raise GateError('RUN_REPORT_HEADER_INVALID') from None

    outside = _outside_fence_indices(lines, code='RUN_REPORT_FENCE_UNCLOSED')
    outside_set = set(outside)
    all_h2 = [idx for idx in outside if _ANY_H2_RE.match(lines[idx])]

    found_idx = {}
    for key, rx in RUN_REPORT_SECTION_RES:
        hits = [idx for idx in all_h2 if rx.fullmatch(lines[idx])]
        _require(bool(hits), 'RUN_REPORT_SECTIONS_MISSING')
        found_idx[key] = hits[0]

    ordered = [found_idx[key] for key, _ in RUN_REPORT_SECTION_RES]
    _require(ordered == sorted(ordered), 'RUN_REPORT_SECTIONS_ORDER')

    for key, _ in RUN_REPORT_SECTION_RES:
        start = found_idx[key]
        next_h2 = [idx for idx in all_h2 if idx > start]
        end = next_h2[0] if next_h2 else len(lines)
        body = [
            lines[i].strip()
            for i in range(start + 1, end)
            if i in outside_set and lines[i].strip() and lines[i].strip() != '---'
        ]
        _require(bool(body), 'RUN_REPORT_SECTION_EMPTY')

    return {'produced_at': produced_at.isoformat(timespec='seconds'), 'section_lines': found_idx}


def _read_safe_utf8_file(path, *, missing_code, unreadable_code, bom_code):
    p = Path(os.fspath(path))
    _require(not _has_reparse_or_symlink(p), unreadable_code)
    try:
        st = p.lstat()
    except OSError:
        raise GateError(missing_code) from None
    _require(stat.S_ISREG(st.st_mode), unreadable_code)
    try:
        raw = p.read_bytes()
    except OSError:
        raise GateError(unreadable_code) from None
    _require(not raw.startswith(b'\xef\xbb\xbf'), bom_code)
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        raise GateError(unreadable_code) from None


def validate_run_report_file(path, *, recv_dt=None):
    """Validate RUN-REPORT filename binding (R2), safe regular file, and 4-section content."""
    p = Path(os.fspath(path))
    name_recv, name_prod = parse_run_report_filename_stamps(p.name)
    if recv_dt is not None:
        recv_tw = recv_dt.astimezone(TAIWAN).replace(second=0, microsecond=0)
        _require(name_recv == recv_tw and name_prod >= recv_tw, 'RUN_REPORT_NOT_THIS_ROUND')
    text = _read_safe_utf8_file(
        p,
        missing_code='RUN_REPORT_MISSING',
        unreadable_code='RUN_REPORT_UNREADABLE',
        bom_code='RUN_REPORT_BOM',
    )
    res = validate_run_report_text(text)
    res['name'] = p.name
    return res


def verify_over_2h_notice(reply_text, *, run_report_name=None, elapsed_sec=None):
    """Verify Layer-1 first bullet over-2h declaration, minute tolerance (<=5m), and filename reference."""
    _require(isinstance(reply_text, str) and '\r' not in reply_text, 'RUN_REPORT_NOTICE_MISSING')
    lines = reply_text.split('\n')
    outside = _outside_fence_indices(lines, code='RUN_REPORT_FENCE_UNCLOSED')
    l1_hits = [pos for pos, idx in enumerate(outside) if lines[idx].startswith('# 第一層：')]
    _require(bool(l1_hits), 'RUN_REPORT_NOTICE_MISSING')
    bullets = []
    for idx in outside[l1_hits[0]:]:
        if lines[idx].startswith('# 第二層：'):
            break
        if lines[idx].startswith('- '):
            bullets.append(lines[idx][2:].strip().replace('**', ''))
    _require(bool(bullets), 'RUN_REPORT_NOTICE_MISSING')
    m = OVER_2H_NOTICE_RE.search(bullets[0])
    _require(m is not None, 'RUN_REPORT_NOTICE_MISSING')
    mins = int(m.group(1))
    _require(mins >= 120, 'RUN_REPORT_NOTICE_MISSING')
    if elapsed_sec is not None:
        expected_mins = round(elapsed_sec / 60)
        _require(abs(mins - expected_mins) <= NOTICE_MIN_DRIFT_TOLERANCE, 'RUN_REPORT_NOTICE_DURATION_MISMATCH')
    if run_report_name is not None:
        _require(run_report_name in reply_text, 'RUN_REPORT_NOT_REFERENCED_IN_REPLY')
    return {'minutes': mins}


def check_run_report_gate(recv_time, reply_time, *, run_report_path=None, reply_text=None):
    """Evaluate 90m approaching warning & >120m fail-closed RUN-REPORT gate."""
    recv_dt = parse_aware_iso_timestamp(recv_time, code='RECV_TIME_INVALID')
    if isinstance(reply_time, datetime.datetime):
        _require(reply_time.utcoffset() is not None, 'REPLY_TIME_INVALID')
        reply_dt = reply_time
    else:
        reply_dt = parse_aware_iso_timestamp(reply_time, code='REPLY_TIME_INVALID')

    elapsed_sec = (reply_dt - recv_dt).total_seconds()
    _require(elapsed_sec >= 0, 'RECV_TIME_AFTER_REPLY')
    elapsed_int = int(elapsed_sec)

    report_info = None
    if run_report_path is not None:
        report_info = validate_run_report_file(run_report_path, recv_dt=recv_dt)

    if elapsed_sec > RUN_REPORT_FAIL_SEC:
        _require(report_info is not None, 'RUN_REPORT_REQUIRED_OVER_2H')
        if reply_text is not None:
            verify_over_2h_notice(
                reply_text,
                run_report_name=report_info['name'],
                elapsed_sec=elapsed_sec,
            )
        return {'status': 'OVERDUE_OK', 'elapsed_sec': elapsed_int, 'remaining_sec': 0, 'warning': None}

    if elapsed_sec >= RUN_REPORT_WARN_SEC:
        rem = max(0, RUN_REPORT_FAIL_SEC - elapsed_int)
        return {
            'status': 'APPROACHING',
            'elapsed_sec': elapsed_int,
            'remaining_sec': rem,
            'warning': f'RUN_REPORT_GATE WARN RUN_REPORT_APPROACHING elapsed_sec={elapsed_int} remaining_sec={rem}',
        }

    return {'status': 'OK', 'elapsed_sec': elapsed_int, 'remaining_sec': RUN_REPORT_FAIL_SEC - elapsed_int, 'warning': None}


def main(argv=None):
    parser = argparse.ArgumentParser(description='Standalone 2-hour RUN-REPORT gate (TD-158).')
    sub = parser.add_subparsers(dest='cmd', required=True)
    chk = sub.add_parser('check')
    chk.add_argument('--recv-time', required=True)
    chk.add_argument('--reply-time', default=None)
    chk.add_argument('--reply', default=None)
    chk.add_argument('--run-report', default=None)
    args = parser.parse_args(argv)
    try:
        reply_text = None
        if args.reply is not None:
            reply_text = _read_safe_utf8_file(
                args.reply,
                missing_code='REPLY_UNREADABLE',
                unreadable_code='REPLY_UNREADABLE',
                bom_code='REPLY_UNREADABLE',
            )
        reply_time = args.reply_time
        if reply_time is None:
            reply_time = parse_reply_produced_time(reply_text) if reply_text is not None else datetime.datetime.now(TAIWAN)
        res = check_run_report_gate(
            args.recv_time,
            reply_time,
            run_report_path=args.run_report,
            reply_text=reply_text,
        )
        if res['warning'] is not None:
            print(res['warning'])
        print(f"RUN_REPORT_GATE PASS status={res['status']} elapsed_sec={res['elapsed_sec']}")
        return 0
    except GateError as e:
        print('RUN_REPORT_GATE FAIL ' + str(e))
        return 1


if __name__ == '__main__':
    sys.exit(main())

#!/usr/bin/env python3
"""Wait until a worker with no wait process of its own has finished a turn: a `watch` argv.

usage: native_wait.py claude <session record> [--timeout SECONDS] [--interval SECONDS]
       native_wait.py <transport> <target> [--timeout SECONDS] [--interval SECONDS]

claude, a native subagent: exits 0 once the record's last assistant row ended its turn (`stop_reason` is `end_turn`)
with no user row after it (tool results are user rows, so a turn in progress always has one); a missing record is
waited for. Arm it after the assignment is sent: an end_turn already followed by no user row counts as finished.

A registered transport with `supports_native_wait` (such as `t3`): polls `transport.poll_state(...)` and exits 0 once
its turn completed, or 1 (printing the transport's answer) once the turn ended any other way, waits on a user answer,
or is gone. A busy turn and a silent read are waited on.

All modes exit 124 when the timeout passes first, and 2 for any unsupported runtime/transport.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import worker_transport  # noqa: E402


def turn_ended(path):
    """Whether the record's last assistant row ended its turn with no user row after it; a half-written line is ignored."""
    for line in reversed(path.read_bytes().splitlines()):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get('type') == 'user':
            return False
        if row.get('type') == 'assistant':
            return row.get('message', {}).get('stop_reason') == 'end_turn'
    return False


def transport_turn(transport, target):
    """(Exit code once the worker's turn is over, None while busy or silent; the transport's answer as one line)."""
    line, state, raw = transport.poll_state(transport.wait_target(target, os.environ))
    return transport.wait_exit_code(state, raw), line


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('runtime')
    parser.add_argument('target', help='the claude session record, or the transport target id')
    parser.add_argument('--timeout', type=float, default=3600)
    parser.add_argument('--interval', type=float, default=2)
    args = parser.parse_args()
    wait_transports = {t.name: t for t in worker_transport.all_transports() if t.supports_native_wait}
    supported = ('claude', *wait_transports)
    if args.runtime not in supported:
        parser.exit(2, f'native_wait.py waits for {", ".join(supported)}, not {args.runtime}\n')
    transport = wait_transports.get(args.runtime)
    deadline, last = time.monotonic() + args.timeout, ''
    while time.monotonic() < deadline:
        if transport is not None:
            code, answer = transport_turn(transport, args.target)
            if code is not None:
                print(answer)
                return code
            last = f' ({answer})'
        elif Path(args.target).is_file() and turn_ended(Path(args.target)):
            return 0
        time.sleep(args.interval)
    print(f'The worker did not end a turn within {args.timeout:g} seconds{last}', file=sys.stderr)
    return 124


if __name__ == '__main__':
    sys.exit(main())

#!/usr/bin/env python3
"""Run a noninteractive POSIX check with a deadline and a private output log."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time
import uuid

import check_receipts
import state_files


def stop_group(process):
    # A launcher can exit on TERM while its descendants still hold the build lock.
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, signal.SIG_IGN)
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    time.sleep(1)
    process.poll()
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--timeout', type=float, required=True, help='check deadline in seconds')
    parser.add_argument('--log', required=True, help='new full-output log path')
    parser.add_argument('--require-output', action='append', default=[],
                        help='literal execution output required in the log; repeatable')
    parser.add_argument('--classify-failure', metavar='JOURNAL',
                        help='absolute decisions journal: journal a hidden failure-cause label when the check fails')
    parser.add_argument('--assignment-id', help='with --classify-failure: stable assignment/check identity')
    parser.add_argument('--repo', help='with --classify-failure: canonical project checkout')
    parser.add_argument('--gate', action='store_true',
                        help='mark this run as the project\'s full gate: the summary then records its command and '
                        'the log digest, the receipt a workstream review requires')
    parser.add_argument('--phase', choices=('red', 'green', 'revert'),
                        help='verify a claimed test for a managed ticket')
    parser.add_argument('--revert', nargs='+', metavar='PATH',
                        help='with --phase revert: product paths changed since the base, '
                        'restored to their base content')
    parser.add_argument('--claim', help='declared test ID')
    parser.add_argument('--format', choices=('marker', 'unittest'),
                        help='phase output format, default: exact FAIL/PASS marker')
    parser.add_argument('--state', type=Path, help='absolute worker lifecycle state for a phase check')
    parser.add_argument('--attempt', help='worker attempt for a phase check')
    parser.add_argument('--blockers', help='absolute blockers.json: record a failing check there as blocker evidence')
    parser.add_argument('--kind', help='with --blockers: what the check gates')
    parser.add_argument('--thread', help='with --blockers: the worker thread running the check')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if bool(args.classify_failure) != bool(args.assignment_id and args.repo) or (
            args.classify_failure and not os.path.isabs(args.classify_failure)):
        parser.error('--classify-failure takes an absolute journal, with --assignment-id and --repo')
    blocker_options = [args.blockers, args.kind, args.thread]
    if any(value is not None for value in blocker_options) and (
            not all(value and value.strip() for value in blocker_options) or not os.path.isabs(args.blockers)):
        parser.error('--blockers takes an absolute file, with a nonblank --kind and --thread')
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error('--timeout must be finite and greater than zero')
    if any(not value.strip() or '\n' in value or '\r' in value for value in args.require_output):
        parser.error('--require-output must be nonblank single-line text')
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        parser.error('a command is required after --')
    if args.gate and args.phase:
        parser.error('--gate marks a full gate; a claimed test phase is a focused check')
    if (args.phase == 'revert') != bool(args.revert):
        parser.error('--phase revert requires --revert, which no other phase takes')
    if args.phase:
        if not (check_receipts.valid_claim(args.claim) and args.state and args.attempt):
            parser.error('--phase requires --claim TEST_ID, --state and --attempt')
        output_format = args.format or 'marker'
        if output_format == 'unittest' and not check_receipts.UNITTEST_CLAIM.fullmatch(args.claim):
            parser.error('--format unittest requires a fully qualified unittest test ID')
        saved = check_receipts.assigned_attempt(args.state, args.attempt, args.claim)
        test_file = saved['check_receipts'].get('test_files', {}).get(args.claim)
        if output_format == 'marker' and not test_file:
            raise ValueError(f'{args.claim}: marker format requires a declared Test file')
        root = Path(saved['worktree'])
        phase_source = check_receipts.source_snapshot(root, args.phase, args.claim, saved['head'], test_file,
                                                      args.revert or ())
        phase_started = time.time_ns()
    elif args.claim or args.state or args.attempt or args.format:
        parser.error('--claim, --state, --attempt and --format require --phase')
    timed_out = False
    interrupted = None
    cleanup_required = False
    started = current_head(clean=True)  # What the check tests is the commit only when nothing else is there.
    worktree = Path.cwd()
    if args.gate:
        try:
            root = subprocess.check_output(['git', 'rev-parse', '--show-toplevel'], text=True).rstrip('\n')
        except (OSError, subprocess.SubprocessError):
            parser.error('--gate requires a Git worktree root')
        if worktree != Path(root).resolve():
            parser.error(f'--gate must run from the worktree root: {root}')
    try:
        gate_command = state_files.full_gate_command(worktree) if args.gate and started else None
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.error(f'cannot read the configured full gate: {error}')

    def interrupt(signum, frame):
        nonlocal interrupted
        # Raising here could interrupt Popen before the new child's handle is saved.
        interrupted = signum

    with os.fdopen(os.open(args.log, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as log:
        # A summary an earlier run left under this log name never describes this one.
        try:
            os.remove(args.log + '.summary.json')
        except FileNotFoundError:
            pass
        handlers = {sig: signal.signal(sig, interrupt) for sig in (signal.SIGTERM, signal.SIGINT)}
        try:
            deadline = time.monotonic() + args.timeout
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log,
                                       stderr=subprocess.STDOUT, start_new_session=True)
            while True:
                remaining = deadline - time.monotonic()
                if interrupted is not None or remaining <= 0:
                    stop_group(process)
                    timed_out = interrupted is None
                    code = 124 if timed_out else 128 + interrupted
                    break
                try:
                    code = process.wait(timeout=min(remaining, .1))
                    code = code if code >= 0 else 128 - code
                    break
                except subprocess.TimeoutExpired:
                    continue
            if not timed_out and interrupted is None:
                try:
                    os.killpg(process.pid, 0)
                except ProcessLookupError:
                    pass
                else:
                    cleanup_required = True
                    stop_group(process)
                    code = code or 125
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
    command_code = process.wait()
    command_code = command_code if command_code >= 0 else 128 - command_code
    missing = args.require_output[:]
    if missing:
        with open(args.log, 'rb') as output:
            for line in output:
                missing = [value for value in missing if value.encode() not in line]
                if not missing:
                    break
    source = 'deadline' if timed_out else 'signal' if interrupted is not None else 'command'
    if cleanup_required and command_code == 0:
        source = 'cleanup'
    if code == 0 and missing:
        code, source = 1, 'required-output'
    summary = {'exit_code': code, 'command_exit_code': command_code,
               'exit_source': source, 'timed_out': timed_out,
               'cleanup_required': cleanup_required,
               'interrupted_signal': interrupted, 'missing_output': missing,
               'log': os.path.abspath(args.log)}
    # The commit the check ran at, when it ran in a git checkout and nothing moved it meanwhile: a delivery gate
    # takes a run only at its head.
    finished = current_head(clean=args.gate)
    if started and finished == started:
        summary['head'] = started
    if args.gate:
        with open(args.log, 'rb') as output:
            summary['gate'] = {'command': command, 'cwd': str(worktree),
                               'log_sha256': hashlib.sha256(output.read()).hexdigest()}
        if started and finished == started and code == 0 and command == gate_command:
            run_id = uuid.uuid4().hex
            summary['gate']['run_id'] = run_id
            records = state_files.full_gate_records(worktree)
            records.mkdir(mode=0o700, exist_ok=True)
            state_files.write_atomic(records / f'{run_id}.json', json.dumps(summary), mode=0o600)
    if args.phase:
        log_path = Path(summary['log'])
        try:
            after = check_receipts.source_snapshot(root, args.phase, args.claim, saved['head'], test_file,
                                                   args.revert or ())
            if after != phase_source:
                raise ValueError('source changed while the claim ran')
            expected_code = 0 if args.phase == 'green' else 1
            if (code != expected_code or source != 'command' or cleanup_required or missing
                    or not check_receipts.observed_claim(log_path, args.phase, args.claim, output_format)):
                expected = 'pass' if args.phase == 'green' else 'fail'
                raise ValueError(f'{args.claim} did not {expected} as a {output_format} result')
            summary['tdd'] = check_receipts.receipt(saved, args.phase, args.claim, phase_source,
                                                    phase_started, time.time_ns(), log_path, output_format, command)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            code = 125
            summary.update(exit_code=code, exit_source='test-claim', test_claim_error=str(error))
    keep(summary)
    if code and args.classify_failure:
        summary['failure_cause'] = classify(summary, args)
        keep(summary)
    if code and args.blockers:
        try:
            record_blocker(args.blockers, args.kind, command, code, summary['log'], args.thread)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            # The gate's own exit stands; the unusable evidence file is left as it is for the operator.
            summary['blocker_error'] = (f'could not record the failure in {args.blockers} ({error!r}); '
                                        'repair or remove that file, then rerun the gate')
            keep(summary)
    print(json.dumps(summary))
    return code


def record_blocker(path, kind, command, code, log, thread):
    """Append the failing check to the workstream's blocker evidence, schema: schemas/blockers.schema.json."""
    with state_files.locked(path):
        try:
            with open(path) as stored:
                record = json.load(stored)
        except FileNotFoundError:
            record = {'blockers': []}
        state_files.validate_blockers(record)
        record['blockers'].append({'kind': kind, 'command': command, 'exit': code, 'log': log, 'thread': thread})
        state_files.write_atomic(path, json.dumps(record, indent=2) + '\n')


def current_head(clean=False):
    """The commit checked out where the check runs; with clean, only when no file differs from it (a changed or new
    file git does not ignore). None outside a git checkout or without git."""
    try:
        if not clean:
            head = subprocess.run(['git', 'rev-parse', '--verify', 'HEAD'], capture_output=True, text=True)
            return None if head.returncode else head.stdout.strip()
        # One status: its `# branch.oid` header is the commit, and any line that is not a `# ` header a change.
        status = subprocess.run(['git', 'status', '--porcelain=v2', '--branch', '--no-ahead-behind'],
                                capture_output=True, text=True)
    except OSError:
        return None
    lines = status.stdout.splitlines()
    oids = [line.removeprefix('# branch.oid ') for line in lines if line.startswith('# branch.oid ')]
    if status.returncode or oids in ([], ['(initial)']) or any(not line.startswith('# ') for line in lines):
        return None
    return oids[0]


def keep(summary):
    """Keep the summary beside its log, replacing one a reused log name left."""
    path = summary['log'] + '.summary.json'
    with os.fdopen(os.open(path + '.tmp', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as output:
        json.dump(summary, output)
    os.replace(path + '.tmp', path)


def classify(summary, args):
    """Journal System One's hidden failure-cause label for this failed check; the host diagnoses as usual."""
    path = summary['log'] + '.summary.json'
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    # Reading executor configuration needs the plugin environment's dependencies.
    python = os.path.join(root, '.venv/bin/python')
    try:
        result = subprocess.run(
            [python if os.path.exists(python) else sys.executable, '-B', os.path.join(root, 'scripts/decisions.py'),
             'classify-failure', '--repo', args.repo, '--summary', path, '--journal', args.classify_failure,
             '--assignment-id', args.assignment_id], stdin=subprocess.DEVNULL, capture_output=True,
            text=True, timeout=120)
        return json.loads(result.stdout) if result.returncode == 0 else {
            'status': 'unavailable', 'error': result.stderr.strip()}
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {'status': 'unavailable', 'error': str(error)}


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(f'run-check: {exc}', file=sys.stderr)
        raise SystemExit(125)

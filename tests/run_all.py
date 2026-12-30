#!/usr/bin/env python3
"""Run every tests/test_*.py regression script in parallel, split into units, sharing a slot budget across runs.

usage: tests/run_all.py [--shard K/N] [tests/test_<name>.py ...]

Named scripts run alone, a focused run while editing; with none, every script runs, the full gate.
--shard K/N runs the K-th of N disjoint parts of the units that would run (1 <= K <= N), so N runs on separate
machines cover them exactly once; the parts balance by test count and are the same on every machine.

Uses the plugin environment's .venv (the main checkout's, from a worktree) unless
PYTHON names another interpreter, and first compiles the checkout's Python with it. Concurrent runs on the machine share one budget of
ZLOOP_TEST_SLOTS units (default: up to eight CPUs, respecting cpu.max), held as file locks in ZLOOP_TEST_SLOT_DIR
(default: zloop-test-slots-<uid> under the temporary directory, $TMPDIR); a lock vanishes with its run, so a killed run frees its slots.
A run started by one of those scripts (ZLOOP_TEST_SLOT_HELD is set) counts its own units against a private
budget, so it never waits on the slot its parent script already holds. A unittest script is split into one unit per
test class, and a class of more than MAX_UNIT_TESTS tests into balanced shards of at most that many, so a script's
work spreads over the cores; any other script is one unit. Prints a failed collector's output tail to stderr and runs
no unit; otherwise prints each failing unit's output tail, named
<script>.<class> for a split script, then the slowest units with their wall seconds, and exits 1 when any unit fails. Native checks (ZLOOP_NATIVE=1) stay opt-in; see docs/development.md.
"""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
# A class with more tests than this runs as several units; a smaller one runs whole.
MAX_UNIT_TESTS = 8
# The summary at the end of a run lists this many of the slowest units.
SLOWEST_UNITS = 10
# Each failed collector or unit prints at most this many trailing lines and bytes.
TAIL_LINES = 20
TAIL_BYTES = 16384
# Keep discovery output separate from anything a script prints during import.
COLLECT = """
import importlib.util, json, sys, unittest
output = sys.argv.pop()
sys.path.insert(0, sys.argv[1].rpartition('/')[0])
def walk(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from walk(test)
        else:
            yield type(test).__qualname__ + '.' + test._testMethodName
try:
    spec = importlib.util.spec_from_file_location('collected', sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    ids = list(walk(unittest.defaultTestLoader.loadTestsFromModule(module)))
except (Exception, SystemExit):
    ids = []
with open(output, 'w') as stream:
    json.dump(ids, stream)
"""
# A Git hook exports these; the tests' temporary repositories must not inherit them.
GIT_VARIABLES = ('GIT_DIR', 'GIT_INDEX_FILE', 'GIT_WORK_TREE', 'GIT_PREFIX', 'GIT_OBJECT_DIRECTORY', 'GIT_COMMON_DIR',
                 'GIT_CEILING_DIRECTORIES')


def worktree_temp(path, env):
    """Return the resolved temporary path if it is inside a Git worktree."""
    path = Path(path).resolve()
    for parent in (path, *path.parents):
        if (parent / '.git').exists():
            result = subprocess.run(['git', 'rev-parse', '--is-inside-work-tree'], cwd=parent, env=env,
                                    capture_output=True, text=True)
            if result.stdout.strip() == 'true':
                return path
    return None


def unit_environment(env, logs):
    """Own a fresh temporary directory and homes for a collector or unit until the run exits."""
    root = Path(tempfile.mkdtemp(prefix='p', dir=logs)).resolve()
    unit = {key: value for key, value in env.items()
            if key not in ('ZLOOP_SESSION', 'CODEX_THREAD_ID')
            and not (key.endswith('_SESSION_ID') or key.startswith(('HERDR_', 'T3', 'ANTIGRAVITY_', 'ORCA_', 'ZLOOP_ORCA_')))}
    for name, directory in (('HOME', 'home'), ('CODEX_HOME', 'codex'), ('XDG_STATE_HOME', 'state'),
                            ('XDG_CONFIG_HOME', 'config'), ('XDG_CACHE_HOME', 'cache'), ('XDG_DATA_HOME', 'data'),
                            ('TMPDIR', 'tmp')):
        path = root / directory
        path.mkdir()
        unit[name] = str(path)
    unit.update(TEMP=unit['TMPDIR'], TMP=unit['TMPDIR'], GIT_CEILING_DIRECTORIES=str(root))
    return unit


def interpreter(env):
    if os.environ.get('PYTHON'):
        return os.environ['PYTHON']
    common = subprocess.run(['git', 'rev-parse', '--git-common-dir'], cwd=ROOT, env=env,
                            capture_output=True, text=True).stdout.strip()
    main = (ROOT / common).resolve().parent if common else ROOT
    for candidate in (ROOT / '.venv/bin/python', main / '.venv/bin/python'):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return shutil.which('python3') or sys.executable


def prefer_developer_git(env, logs):
    """Resolve the macOS shim once, preserving Git installations selected by the caller."""
    if sys.platform != 'darwin' or shutil.which('git', path=env.get('PATH')) != '/usr/bin/git':
        return
    try:
        git = Path(subprocess.check_output(['/usr/bin/xcrun', '-f', 'git'], env=env, text=True,
                                           stderr=subprocess.DEVNULL).strip())
    except (OSError, subprocess.CalledProcessError):
        return
    if git.is_absolute() and git.name == 'git' and git.is_file() and os.access(git, os.X_OK):
        tools = Path(logs, 'bin')
        tools.mkdir()
        (tools / 'git').symlink_to(git)
        # Apple Git locates helpers and templates relative to the bin directory it was launched from.
        for name in ('libexec', 'share'):
            (tools.parent / name).symlink_to(git.parent.parent / name, target_is_directory=True)
        env['PATH'] = str(tools) + os.pathsep + env.get('PATH', os.defpath)


def default_slots(quota=Path('/sys/fs/cgroup/cpu.max')):
    """Cap parallelism at eight and round fractional cgroup v2 quotas up to a whole slot."""
    slots = min(8, os.cpu_count() or 1)
    try:
        limit, period = map(int, quota.read_text().split())
    except (OSError, ValueError):  # Includes the unlimited "max" value.
        return slots
    return min(slots, -(-limit // period)) if limit > 0 and period > 0 else slots


def try_slot(directory, count):
    """Return an open file holding a slot's lock, or None when all `count` slots are taken."""
    for index in range(count):
        slot = open(directory / f'slot-{index}', 'w')
        try:
            fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return slot
        except OSError:
            slot.close()
    return None


def units(stem, ids):
    """The (name, test names, test count) units of a script whose tests are `ids`, largest first."""
    classes = {}
    for test in ids:
        classes.setdefault(test.partition('.')[0], []).append(test)
    result = []
    for name, tests in classes.items():
        count = -(-len(tests) // MAX_UNIT_TESTS)
        if count == 1:
            result.append((f'{stem}.{name}', [name], len(tests)))
            continue
        size = -(-len(tests) // count)
        for number in range(count):
            shard = tests[number * size:(number + 1) * size]
            result.append((f'{stem}.{name}[{number + 1}/{count}]', shard, len(shard)))
    return sorted(result, key=lambda unit: -unit[2])


def tail(path, *, lines=TAIL_LINES, max_bytes=TAIL_BYTES):
    """At most the last `lines` lines and `max_bytes` UTF-8 bytes of `path`."""
    if lines <= 0 or max_bytes <= 0:
        return ''
    with open(path, 'rb') as stream:
        stream.seek(0, os.SEEK_END)
        size = stream.tell()
        stream.seek(max(0, size - max_bytes))
        data = stream.read(max_bytes)
    text = ''.join(data.decode('utf-8', errors='replace').splitlines(keepends=True)[-lines:])
    encoded = text.encode('utf-8')
    if len(encoded) <= max_bytes:
        return text
    # Trim from the front and drop leading UTF-8 continuation bytes so the suffix stays valid UTF-8.
    trimmed = encoded[len(encoded) - max_bytes:]
    index = 0
    while index < len(trimmed) and (trimmed[index] & 0xC0) == 0x80:
        index += 1
    return trimmed[index:].decode('utf-8')


def partition(pending, count):
    """Split `pending` units, largest first, into `count` shards: each unit goes to the shard holding the fewest tests so
    far, the lowest-numbered on a tie, so the result depends only on the units and their order."""
    loads = [0] * count
    shards = [[] for _ in range(count)]
    for unit in pending:
        index = min(range(count), key=lambda number: (loads[number], number))
        loads[index] += unit[2]
        shards[index].append(unit)
    return shards


def command_line(argv):
    """The ((K, N) or None, paths) of `argv`, or None after saying its --shard is no K/N with 1 <= K <= N."""
    arguments = list(argv)
    if '--shard' not in arguments:
        return None, arguments
    index = arguments.index('--shard')
    spec = arguments[index + 1] if index + 1 < len(arguments) else None
    found = re.fullmatch('([0-9]+)/([0-9]+)', spec or '')
    if not found or not 1 <= int(found[1]) <= int(found[2]):
        print(f'run_all: --shard needs K/N with 1 <= K <= N, got: {spec!r}', file=sys.stderr)
        return None
    return (int(found[1]), int(found[2])), arguments[:index] + arguments[index + 2:]


def chosen(paths):
    """The scripts `paths` name, or None after saying which path is no test script of this checkout."""
    tests = (ROOT / 'tests').resolve()
    scripts = set()
    for path in paths:
        script = Path(path).resolve()
        if not (script.is_file() and script.parent == tests and script.match('test_*.py')):
            print(f'run_all: not a tests/test_*.py script of this checkout: {path}', file=sys.stderr)
            return None
        scripts.add(script)
    return scripts


def main(argv=()):
    parsed = command_line(argv)
    if parsed is None:
        return 2
    shard, paths = parsed
    named = chosen(paths)
    if named is None:
        return 2
    try:
        slots = int(os.environ.get('ZLOOP_TEST_SLOTS') or default_slots())
        if slots < 1:
            raise ValueError
    except ValueError:
        print('run_all: ZLOOP_TEST_SLOTS must be a positive integer', file=sys.stderr)
        return 2
    # Exit through the context manager on a hook's teardown, so the log directory is removed.
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda number, frame: sys.exit(128 + number))
    env = {key: value for key, value in os.environ.items() if key not in GIT_VARIABLES}
    for key in ('TMPDIR', 'TEMP', 'TMP'):
        if env.get(key) and (inside := worktree_temp(env[key], env)):
            print(f'run_all: {key} resolves inside a Git worktree: {inside}', file=sys.stderr)
            return 2
    temp = tempfile.gettempdir()
    if inside := worktree_temp(temp, env):
        print(f'run_all: temporary directory resolves inside a Git worktree: {inside}', file=sys.stderr)
        return 2
    python = interpreter(env)
    # Units run with -B, which writes no bytecode: compile the checkout's Python once, so no process a test starts in a
    # fresh checkout compiles what it imports. A file that does not compile fails in its own test instead.
    listed = subprocess.run(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard', '--', '*.py'],
                            cwd=ROOT, env=env, capture_output=True).stdout.decode(errors='surrogateescape')
    sources = [name for name in listed.split('\0') if name]
    if sources:  # compileall given no file compiles the interpreter's whole sys.path instead.
        subprocess.run([python, '-m', 'compileall', '-q', '-i', '-'], cwd=ROOT, env=env, input='\n'.join(sources),
                       text=True, errors='surrogateescape', stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with tempfile.TemporaryDirectory(dir=temp) as logs:
        prefer_developer_git(env, logs)
        env['ZLOOP_TEST_SLOTS'] = str(slots)
        if os.environ.get('ZLOOP_TEST_SLOT_HELD'):
            directory = Path(logs) / 'slots'
        else:
            directory = Path(os.environ.get('ZLOOP_TEST_SLOT_DIR') or Path(tempfile.gettempdir()) / f'zloop-test-slots-{os.getuid()}')
        directory.mkdir(parents=True, exist_ok=True)
        env['ZLOOP_TEST_SLOT_HELD'] = '1'
        held = []
        started, ended = {}, {}

        def release():
            """Drop the slot of every unit that has ended."""
            for pair in [pair for pair in held if pair[1].poll() is not None]:
                held.remove(pair)
                ended[pair[1]] = time.monotonic()
                pair[0].close()

        def launch(argv, log_path):
            """Start argv once a slot is free, holding the slot until it exits."""
            while True:
                release()
                slot = try_slot(directory, slots)
                if slot:
                    break
                time.sleep(0.05)
            try:
                with open(log_path, 'wb') as log:
                    process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                               env=unit_environment(env, logs))
            except OSError:
                slot.close()
                raise
            started[process] = time.monotonic()
            held.append((slot, process))
            return process

        scripts = sorted(named or (ROOT / 'tests').glob('test_*.py'))
        # Imports can change process-wide state even when the module cache is restored.
        collectors = {}
        for test in scripts:
            if 'unittest.main(' in test.read_text(errors='replace'):
                output = Path(logs) / f'{test.stem}.json'
                log = Path(logs) / f'{test.stem}.log'
                # Unbuffered, so output printed before an abnormal exit reaches the log.
                process = launch([python, '-B', '-u', '-c', COLLECT, str(test), str(output)], log)
                collectors[test] = process, output, log
        pending = []
        collection_failed = False
        for test in scripts:
            ids = []
            if test in collectors:
                process, output, log = collectors[test]
                if process.wait() or not output.is_file():
                    print(f'test collection failed: {test.name}', file=sys.stderr)
                    diagnostic = tail(log)
                    if diagnostic:
                        print(diagnostic, end='' if diagnostic.endswith('\n') else '\n', file=sys.stderr)
                    collection_failed = True
                    continue
                ids = json.loads(output.read_text())
            # An import failure or empty discovery runs the whole script.
            pending += units(test.stem, ids) or [(test.stem, [], 1)]
        if collection_failed:
            return 1
        pending.sort(key=lambda unit: -unit[2])
        if shard:
            pending = partition(pending, shard[1])[shard[0] - 1]
        jobs = []
        for index, (name, names, _) in enumerate(pending):
            log = Path(logs) / f'{index}.log'
            test = ROOT / 'tests' / f"{name.partition('.')[0]}.py"
            jobs.append((name, log, launch([python, '-B', str(test), *names], log)))
        while held:
            release()
            time.sleep(0.05)
        failed_scripts = set()
        failed_units = 0
        for name, log, process in jobs:
            if process.wait():
                failed_scripts.add(name.partition('.')[0])
                failed_units += 1
                print(f'FAIL {name}')
                diagnostic = tail(log)
                if diagnostic:
                    print(diagnostic, end='' if diagnostic.endswith('\n') else '\n')
    seconds = {name: ended[process] - started[process] for name, _, process in jobs}
    print(f"{f'shard {shard[0]}/{shard[1]}: ' if shard else ''}{len(jobs)} units, {sum(seconds.values()):.0f} unit-seconds; slowest:")
    for name in sorted(seconds, key=lambda unit: -seconds[unit])[:SLOWEST_UNITS]:
        print(f'{seconds[name]:7.1f}s {name}')
    run_scripts = {name.partition('.')[0] for name, _, _ in pending}
    if not failed_units:
        print(f'{len(run_scripts)} regression scripts passed ({python})')
    print(f'{len(run_scripts) - len(failed_scripts)} scripts passed, {len(failed_scripts)} failed; '
          f'{len(jobs) - failed_units} scheduled units passed, {failed_units} failed')
    return 1 if failed_units else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

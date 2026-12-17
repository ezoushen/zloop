"""Measure named tests from a clean, pinned checkout. Run from its root with a full commit SHA.

Use --trace separately to count subprocess requests in Python processes inheriting PYTHONPATH.
Shell internals and children clearing that environment are invisible. Startup CPU estimates use
local no-op probes, not the time spent doing Git work. Alternate clean checkouts for A/B timings.
"""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import tempfile
import time


def measure(command, env):
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic()
    result = subprocess.run(command, env=env, stdout=sys.stderr)
    wall = time.monotonic() - start
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return dict(wall=wall, user=after.ru_utime - before.ru_utime, sys=after.ru_stime - before.ru_stime,
                status=result.returncode)


def startup(command):
    samples = [measure(command, os.environ) for _ in range(10)]
    if any(s['status'] for s in samples):
        sys.exit('startup probe failed')
    return sum(s['user'] + s['sys'] for s in samples) / len(samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sha')
    parser.add_argument('--trace', action='store_true')
    parser.add_argument('--group', action='store_true', help='time all named files together')
    parser.add_argument('files', nargs='+')
    args = parser.parse_args()
    if args.trace and args.group:
        parser.error('trace one file at a time')
    if subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip() != args.sha or subprocess.check_output(
            ['git', 'status', '--porcelain']):
        parser.error('expected clean checkout at the supplied SHA')
    if args.trace:
        costs = {'git': startup(['git', '--version']), 'python': startup([sys.executable, '-c', 'pass'])}
    failed = False
    for files in ([args.files] if args.group else [[file] for file in args.files]):
        with tempfile.TemporaryDirectory() as temp:
            env = dict(os.environ, PYTHON=sys.executable)
            log = Path(temp, 'events')
            if args.trace:
                log.touch()
                Path(temp, 'sitecustomize.py').write_text(Path(__file__).with_name('spawn_trace.py').read_text())
                env.update(SPAWN_LOG=str(log), PYTHONPATH=os.pathsep.join(filter(None, [temp, env.get('PYTHONPATH')])))
            row = measure([sys.executable, 'tests/run_all.py', *files], env)
            failed |= row['status'] != 0
            if args.trace:
                counts = Counter(log.read_text().splitlines())
                row.update(counts=counts, startup_cpu_estimate={k: v * costs[k.split()[0]] for k, v in counts.items()})
            print(json.dumps(dict(row, sha=args.sha, files=files, slots=env.get('ZLOOP_TEST_SLOTS'))), flush=True)
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())

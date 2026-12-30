"""Preflight CLI for zloop's built-in t3 executor route: verify the T3 Code environment a route needs before any
launch. Layered, each layer with its own reason:

- home: T3CODE_HOME (default ~/.t3) with userdata/server-runtime.json — installed and has run here;
- server + project: `t3 thread list --json --project <path>` exits 0 AND its body parses as a JSON array —
  the server answers and the project is registered. Exit 1 means no server answers; exit 0 with a
  "No T3 Code project matches" message means the server is up but the project is not registered, so the
  body is parsed, never the exit code alone.
- environment: `t3 environment list --json` answers with the linked environments and whether each answers now;
  a route naming one of them needs it linked, answering, and granting access at or above the route's need.

`t3 status` and bare `t3 doctor` are never liveness probes: both exit 0 while no service is installed (a
desktop-app server can still be serving), and bare doctor repairs and restarts the service. Diagnostics use
`--dry-run` only.
"""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_defs  # noqa: E402
from transport_t3 import (  # noqa: E402
    ACCESS_RANK,
    NEED_FLOOR,
    PREFLIGHT_LOOKUP_SECONDS as LOOKUP_SECONDS,
    diagnose,
    home_dir,
    launch_arguments,
    list_threads,
    verify,
    verify_environment,
)

__all__ = (
    'ACCESS_RANK',
    'LOOKUP_SECONDS',
    'NEED_FLOOR',
    'diagnose',
    'home_dir',
    'launch_arguments',
    'list_threads',
    'verify',
    'verify_environment',
)


def main():
    parser = argparse.ArgumentParser(description='Inspect T3 readiness without repairing or starting threads.')
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--home', type=Path)
    parser.add_argument('--environment')
    parser.add_argument('--writes', choices=tuple(NEED_FLOOR),
                        help='required with --environment unless --execution is supplied')
    parser.add_argument('--execution', type=Path, help='resolved route; also emit native delegation arguments')
    parser.add_argument('--diagnose', action='store_true', help='read-only doctor diagnostics')
    args = parser.parse_args()
    try:
        execution = json.loads(args.execution.read_text()) if args.execution else None
        environment, writes = args.environment, args.writes
        if execution:
            environment = execution.get('environment', environment)
            definitions = agent_defs.load()
            writes = definitions['agents'][definitions['jobs'][execution['job']]['agent']]['writes']
        if environment and not writes:
            raise ValueError('--environment requires --writes or --execution')
        result = verify(args.project, args.home)
        if result['ok'] and environment:
            result = verify_environment(environment, writes)
        if execution:
            result['launch_arguments'] = launch_arguments(execution)
        if args.diagnose:
            result['diagnostics'] = diagnose(args.project)
        print(json.dumps(result, indent=2))
        return int(not result['ok'])
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f'{error}\n')


if __name__ == '__main__':
    sys.exit(main())

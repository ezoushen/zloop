#!/usr/bin/env python3
"""Supply the registered host adapter and applicable environment guidance."""
import argparse
import json
import os
from pathlib import Path
import sys

parser = argparse.ArgumentParser()
parser.add_argument('host', choices=('claude', 'codex', 'antigravity'))
args = parser.parse_args()
root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root / 'scripts'))
import plugin_lag  # noqa: E402
import worker_transport  # noqa: E402
context = f'zloop host: {args.host}. When using a zloop skill, first read {root}/bootstrap.md and {root}/hosts/{args.host}/session.md. Plugin root: {root}. Load only this host session part; pass its absolute path, the agent file and the job file to workers.'
for transport in worker_transport.detect_sessions(os.environ, ambient_only=True):
    hint = transport.session_start_hint(args.host, root)
    if hint:
        context += hint
try:
    # Antigravity runs a hook in the plugin's folder and names the session's own directory, if any, in its input.
    cwd = json.load(sys.stdin).get('cwd') if args.host == 'antigravity' else Path.cwd()
    lag = plugin_lag.lagging(Path(cwd), root) if cwd else None
except OSError:  # The session's directory is gone: nothing to judge, and the rest of the context stands.
    lag = None
if lag:
    context += f'\nzloop plugin lag: {lag}'
print(json.dumps({'injectSteps': [{'systemMessage': {'systemMessage': context}}]} if args.host == 'antigravity' else {
    'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': context}}))

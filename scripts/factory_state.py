#!/usr/bin/env python3
"""The facts both the panel and the factory view read about a workstream: which exist, who runs each, and its live
workers. Imports no board module, so the board and the panel can both read it."""
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_control  # noqa: E402
import state_files  # noqa: E402
from worker_lifecycle import card_sessions, card_state, recorded_sessions  # noqa: E402

SCRATCH = '.scratch'
CARD = run_control.CARD_NAME


def workstreams(repo):
    """Every workstream directory of the checkout: those with a run card, tickets, workers or a decision journal."""
    found = []
    for path in sorted((repo / SCRATCH).glob('*')):
        if path.is_dir() and (run_control.present(path / CARD) or (path / 'issues').is_dir()
                              or (path / 'reports' / 'workers.sqlite').is_file()
                              or any(path.glob('decisions-*.jsonl'))
                              or any((path / 'reports').glob('decisions-*.jsonl'))):
            found.append(path)
    return found


def snapshot_workers(state, target):
    """Copy a stable main database and WAL generation so opening SQLite cannot write source sidecars."""
    sources = (state, state.with_name(state.name + '-wal'))

    def stamps():
        found = []
        for source in sources:
            try:
                info = source.stat()
            except FileNotFoundError:
                found.append(None)
            else:
                found.append((info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
        return found

    for _ in range(3):
        try:
            before = stamps()
            shutil.copyfile(state, target)
            wal = target.with_name(target.name + '-wal')
            if before[1] is not None:
                shutil.copyfile(sources[1], wal)
            else:
                wal.unlink(missing_ok=True)
            if before == stamps():
                return
        except FileNotFoundError:
            continue
    raise ValueError('database or WAL changed while copying')


def live_attempts(workstream, now, sessions):
    """The workstream's attempts, registered by one of these host sessions, that have no closure, most recently active
    first (all of them when `sessions` is None), each with what it waits on: `result ready` for an unacknowledged result, `wait ended` for an unconsumed
    wait receipt when it has no result and no wait runs (nothing watches it), `retained` for a collected result kept
    open for its next use (until a later attempt of its conversation is that use), None while it runs."""
    state = workstream / 'reports' / 'workers.sqlite'
    if not state.is_file():
        return []
    try:
        with tempfile.TemporaryDirectory(prefix='zloop-workers-') as directory:
            copy = Path(directory) / state.name
            snapshot_workers(state, copy)
            db = sqlite3.connect(f'{copy.as_uri()}?mode=ro', uri=True)
            try:
                rows = [json.loads(row[0]) for row in db.execute('SELECT data FROM attempts')]
                seen, registered = {}, []
                for attempt, kind, payload in db.execute('SELECT attempt, kind, payload FROM events ORDER BY id'):
                    seen[attempt] = json.loads(payload).get('recorded_at')
                    if kind == 'register':
                        registered.append(attempt)
                unconsumed = db.execute("SELECT attempt, kind FROM events WHERE acknowledged = 0 "
                                        "AND kind IN ('result', 'wait-finished')").fetchall()
            finally:
                db.close()
    except (sqlite3.DatabaseError, OSError, ValueError) as error:
        print(f'{Path(sys.argv[0]).stem}: workers.sqlite unreadable ({error}): {state}', file=sys.stderr)
        return []
    pending = {(attempt, kind) for attempt, kind in unconsumed}
    # A closure of the conversation, through whichever of its attempts recorded it, closes them all.
    closed = {(data.get('runtime'), data.get('native_session')) for data in rows
              if isinstance(data, dict) and data.get('closed')}
    # Each conversation's latest registered attempt: a retention its earlier attempts kept was for it.
    conversations = {data['attempt']: (data.get('runtime'), data.get('native_session'))
                     for data in rows if isinstance(data, dict) and isinstance(data.get('attempt'), str)}
    latest = {conversations[attempt]: attempt for attempt in registered if attempt in conversations}
    shown = []
    for data in rows:
        if not isinstance(data, dict):
            continue
        conversation = (data.get('runtime'), data.get('native_session'))
        if conversation in closed or (sessions is not None and not sessions.intersection(recorded_sessions(data))):
            continue
        if data.get('result'):
            if (data['attempt'], 'result') in pending:
                label = 'result ready'
            elif data.get('retained') and latest.get(conversation) in (None, data['attempt']):
                label = 'retained'
            else:
                continue
        else:
            ended = ((data['attempt'], 'wait-finished') in pending
                     and (data.get('monitor') or {}).get('state') != 'running')
            label = 'wait ended' if ended else None
        shown.append((seen.get(data['attempt']) or now, data, label))
    shown.sort(key=lambda row: row[0], reverse=True)
    return [(now - when, data, label) for when, data, label in shown]


def bound_sessions(workstream):
    """The host sessions the workstream's orchestrator binding names, or None when it keeps no binding."""
    saved, _ = state_files.read_binding(workstream / 'reports' / state_files.BINDING)
    return saved['sessions'] if saved is not None else None


def blocker_evidence(workstream):
    """(failing-gate entries, why the file cannot be read or None) of the workstream's reports/blockers.json
    (schemas/blockers.schema.json); a workstream with none has no entries."""
    path = workstream / 'reports' / 'blockers.json'
    try:
        stored = json.loads(path.read_text())
        state_files.validate_blockers(stored)
    except FileNotFoundError:
        return [], None
    except (OSError, ValueError) as error:
        return [], f'{path}: {error}'
    return stored['blockers'], None


def owner_of(workstream):
    """The owner, sessions and Herdr pane running the workstream: its orchestrator lease, else the sessions its card
    names (first of them the owner, no pane), else None."""
    saved, _ = state_files.read_binding(workstream / 'reports' / state_files.BINDING)
    if saved is not None and state_files.is_lease(saved):
        return {'name': saved['owner'], 'sessions': saved['sessions'], 'pane': saved.get('pane')}
    sessions = card_sessions(card_state(workstream / CARD))
    return {'name': sessions[0], 'sessions': sessions, 'pane': None} if sessions else None


def factory(repo, now):
    """Every workstream of the checkout with its phase, owner, failing-gate evidence and live workers (schemas/
    factory.schema.json), whatever session asks; reads only, and writes nothing."""
    found = []
    for workstream in workstreams(repo):
        state = card_state(workstream / CARD)
        blockers, error = blocker_evidence(workstream)
        found.append({'workstream': workstream.name, 'phase': state.get('phase') or None,
                      'terminal': state.get('terminal') or None, 'owner': owner_of(workstream),
                      'blockers': blockers, 'blockers_error': error,
                      'workers': [{'assignment': data.get('assignment', ''), 'agent': data.get('agent', 'worker'),
                                   'waiting': label}
                                  for _, data, label in live_attempts(workstream, now, None)]})
    return {'workstreams': found}

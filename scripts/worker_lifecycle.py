#!/usr/bin/env python3
"""Retain worker attempts, wait receipts and design holds until the host collects them."""

import argparse
from contextlib import closing, contextmanager
import errno
import fcntl
import hashlib
import json
import math
import os
import re
from pathlib import Path
import shlex
import signal
import sqlite3
import subprocess
import sys
import time
import uuid

# Find the sibling decision modules even under an isolated interpreter (python -I).
sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_defs  # noqa: E402
import capability_probe  # noqa: E402
import capacity  # noqa: E402
import check_receipts  # noqa: E402
from capacity import process_stamp  # noqa: E402
import decisions  # noqa: E402
import dispatch_state  # noqa: E402
import finding_record  # noqa: E402
import front_matter  # noqa: E402
import journal_store  # noqa: E402
import native_settings  # noqa: E402
import outcomes  # noqa: E402
import run_control  # noqa: E402
import run_criteria  # noqa: E402
import source_identity  # noqa: E402
from state_files import state_fields  # noqa: E402
import worker_transport  # noqa: E402
import workstream_spend  # noqa: E402

DEFINITIONS = agent_defs.load()
REAP_SECONDS = 5  # All a stop's reap may spend, inside the hosts' 20 s hook timeout, which the gate's other checks share.
# The terminal states a run card may record: ENDED after which nothing of the run is used again,
# PAUSED leaving a resume step on the card's `resume:` line.
ENDED = run_control.ENDED
PAUSED = run_control.PAUSED
TERMINAL_STATES = ENDED + PAUSED
# Native write-scope controls: a launch requests them (its `verify`) and startup observes them.
SCOPE = ('permission_mode', 'sandbox', 'approval', 'filesystem', 'tools', 'permissions')
TOP_LEVEL = ('claude', 'codex', 'opencode', 'pi')  # Runtimes whose own process the resolver gives launch controls.
# The host session IDs exported to the orchestrator's shell.
SESSION_VARIABLES = run_control.SESSION_VARIABLES


def host_sessions():
    """The host sessions that answer at stop for what this process does: each one exported, and for a pi-subagents
    runner child's own Pi session, which is never held, its parent session too, under which Pi's extension logs the
    child's launches. A Claude or Codex session the child started answers for itself."""
    names = [name for name in SESSION_VARIABLES if os.environ.get(name)]
    sessions = [os.environ[name] for name in names]
    parent = os.environ.get('PI_SUBAGENT_PARENT_SESSION', '').strip()
    if names[:1] == ['PI_SESSION_ID'] and os.environ.get('PI_SUBAGENT_CHILD') == '1' and parent:
        sessions.append(parent)
    return sessions


def require(value, message):
    if not value:
        raise ValueError(message)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def read_object(path):
    require(Path(path).is_absolute(), 'Input paths must be absolute')
    data = json.loads(Path(path).read_text())
    require(isinstance(data, dict), 'Input must be a JSON object')
    return data


def connect(path):
    require(path.is_absolute(), '--state must be absolute')
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():  # An existing state is not touched: its age is a fact the stop gate reads.
        path.touch(mode=0o600)
    db = sqlite3.connect(path, timeout=10)
    db.execute('CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, data TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS holds (assignment TEXT PRIMARY KEY, data TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS criteria (assignment TEXT PRIMARY KEY, data TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS plans (job TEXT PRIMARY KEY, assignments TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS findings (finding TEXT PRIMARY KEY)')  # The repair plan's, in plan order.
    db.execute('CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, attempt TEXT NOT NULL, '
               'kind TEXT NOT NULL, payload TEXT NOT NULL, acknowledged INTEGER NOT NULL)')
    return db


def attempts(db):
    return [json.loads(row[0]) for row in db.execute('SELECT data FROM attempts ORDER BY id')]


def get(db, attempt):
    row = db.execute('SELECT data FROM attempts WHERE id = ?', (attempt,)).fetchone()
    require(row is not None, 'Unknown attempt')
    return json.loads(row[0])


def closed_sessions(db):
    return {(row['runtime'], row['native_session']): row for row in attempts(db) if row.get('closed')}


def report_owed(saved, declined=False):
    """Whether the attempt's report is settled: only a completed result owes an intact report, or its decline (a
    changed report can never be accepted, and its attempt still closes); an accepted attempt owes none, since
    acceptance consumed its report."""
    return (saved['result']['status'] != 'completed' or bool(saved.get('accepted')) or bool(declined)
            or report_intact(saved))


def conversation(db, saved):
    """(the attempts of the saved attempt's native conversation by id, in registration order; the id of the final
    registered one)."""
    siblings = {row['attempt']: row for row in attempts(db)
                if (row['runtime'], row['native_session']) == (saved['runtime'], saved['native_session'])}
    order = [row[0] for row in db.execute("SELECT attempt FROM events WHERE kind = 'register' ORDER BY id")
             if row[0] in siblings]
    return {name: siblings[name] for name in order}, order[-1]


def final_retirement(db, saved, declined=False):
    """Every attempt of the conversation is collected with its report settled (see report_owed), and nothing of it
    is still waiting. A completed attempt whose report path a later attempt of the conversation also recorded owes no
    intact report: the later one is the conversation's."""
    siblings, latest = conversation(db, saved)
    require(latest == saved['attempt'], 'Retire the final registered attempt of the native conversation')
    state, script = shlex.quote(state_path(db)), shlex.quote(str(Path(__file__).resolve()))
    reports = [(row.get('result') or {}).get('report') for row in siblings.values()]
    problems = []
    for number, row in enumerate(siblings.values()):
        name, lacks = row['attempt'], []
        if not row.get('result'):
            lacks.append(f'a collected result (`python3 {script} collect --state {state} --attempt {name} '
                         '--input <request>`)')
        elif not (reports[number] in reports[number + 1:]
                  or report_owed(row, row.get('declined') or declined and name == saved['attempt'])):
            lacks.append(f'an intact report (record it declined: `python3 {script} record --state {state} --input '
                         f'<JSON {{"kind": "declined", "attempt": "{name}", "reason", "evidence"}}>`)')
        lacks += [f'receipt {receipt["id"]} acknowledged (`python3 {script} ack --state {state} --event-id '
                  f'{receipt["id"]}`)' for receipt in pending(db, name)]
        if watching(row) or wait_running(row):
            lacks.append(f'its wait stopped (`python3 {script} status --state {state} --attempt {name}`, then '
                         'reconcile it)')
        if lacks:
            problems.append(f'{name} lacks ' + ', and '.join(lacks))
    require(not problems, 'Settle each attempt of the conversation before closing it: ' + '; '.join(problems))


def plan(db, job, assignments, replace=False):
    """Add assignments to a job's plan, or with replace make them the whole plan (partitions cut again)."""
    require(text(job) and assignments and all(text(x) for x in assignments),
            'Plan requires --job and at least one --assignment')
    require(job in DEFINITIONS['jobs'], f'Plan requires a known job, not {job}')
    db.execute('BEGIN IMMEDIATE')  # The plan extended is read under the lock, so concurrent additions add up.
    with db:
        planned = list(dict.fromkeys([*([] if replace else planned_of(db, job) or []), *assignments]))
        db.execute('INSERT OR REPLACE INTO plans VALUES (?, ?)', (job, json.dumps(planned)))
    return {'job': job, 'assignments': planned}


def plan_findings(db, job, findings, replace=False):
    """Add findings to the repair plan, or with replace make them its whole set: the confirmed findings to repair, each
    of which one repair assignment holds."""
    require(job == 'repair', 'Only the repair job takes --finding')
    for finding in findings:
        require(text(finding) and not re.search(r'[\s,]', finding),
                f'A finding is one ID with no comma or space, not {finding!r}')
    db.execute('BEGIN IMMEDIATE')
    with db:
        if replace:
            db.execute('DELETE FROM findings')
        add_findings(db, findings)
        if findings or replace:
            event(db, 'plan', 'plan-findings', {'job': job, 'findings': list(findings), 'replace': replace})
    return {'job': job, 'findings': planned_findings(db)}


def add_findings(db, findings):
    db.executemany('INSERT OR IGNORE INTO findings VALUES (?)', [(finding,) for finding in findings])


def planned_findings(db):
    """The repair plan's findings, in the order first planned."""
    return [row[0] for row in db.execute('SELECT finding FROM findings ORDER BY rowid')]


def assigned_findings(db, assignment, value):
    """The planned findings a repair packet's findings: line names, none of which another assignment holds."""
    planned = set(planned_findings(db))
    command = shlex.join(['python3', str(Path(__file__).resolve()), 'plan', '--state', state_path(db), '--job',
                          'repair']) + ' --finding <ID>'
    require(planned, 'The repair plan holds no finding. A repair takes findings confirmed before it starts and '
                     f'establishes none itself: plan each one confirmed and cleared for repair with `{command}`')
    named = list(dict.fromkeys(finding for finding in re.split(r'[\s,]+', value) if finding))
    require(named, "The repair packet's findings: names no finding; list the IDs of the planned findings this "
                   'assignment repairs, separated by commas or spaces')
    unknown = [finding for finding in named if finding not in planned]
    require(not unknown, "The repair packet's findings: names what the repair plan does not hold: "
                         + ', '.join(unknown[:5]) + (f' and {len(unknown) - 5} more' if len(unknown) > 5 else '')
                         + '; list the IDs of the planned findings this assignment repairs, separated by commas or '
                         f'spaces, after planning one confirmed and cleared for repair with `{command}`')
    holders = {finding: row['assignment'] for row in attempts(db) if row['assignment'] != assignment
               for finding in row.get('findings', [])}
    taken = [f'{finding} ({holders[finding]})' for finding in named if finding in holders]
    require(not taken, f'Another repair assignment already holds {", ".join(taken)}; each planned finding is repaired '
                       'under one assignment: leave it out of this packet, or repair it in a new attempt of the '
                       'assignment that holds it')
    return named


# The fields of a register event, in its own order: every other field of an attempt the lifecycle records itself, from
# its packet, its host and its later events. Registered worker transports add their own placement field names.
BASE_REGISTERED = ('assignment', 'attempt', 'execution', 'head', 'journal', 'kind', 'local_owner', 'native',
                   'native_session', 'owned', 'packet', 'premise', 'repairs', 'repo', 'runtime', 'worker', 'worktree')


def registered_fields():
    return tuple(sorted((*BASE_REGISTERED, *worker_transport.names())))


SETTLED = ('repaired', 'open', 'runtime-bug')  # What a repair attempt's result says of each finding it holds.


def require_settled(held, settled, started, rows, report):
    """Refuse a result that does not give each finding its attempt holds, and only those, one of SETTLED: only open
    when nothing shows its worker `started`, and repaired only when its report names each instance listed for the
    finding in `rows` (matched across the last `## Fixed round` section as a whole)."""
    settled = settled if isinstance(settled, dict) else {}
    missing = [finding for finding in held if finding not in settled]
    problems = [f'missing {", ".join(missing)}'] if missing else []
    extra = [finding for finding in settled if finding not in held]
    problems += [f'{", ".join(extra)} not held by this attempt'] if extra else []
    problems += [f'{finding}: {value!r} is not repaired, open or runtime-bug' for finding, value in settled.items()
                 if finding in held and value not in SETTLED]
    require(not problems, f"This attempt's result settles each finding it holds ({', '.join(held)}) as repaired, open "
                          'or runtime-bug in findings: ' + '; '.join(problems))
    claimed = [f'{finding} as {value}' for finding, value in settled.items() if value != 'open']
    require(started or not claimed, 'This attempt has no recorded startup, so nothing shows a worker had the findings '
            f'it holds: settle each as open, not {", ".join(claimed)}; or, if its worker started, record `startup` '
            'with native: its session record first')
    left = [f"{finding} is repaired, but the report's last `## Fixed round` leaves out {', '.join(places)}"
            for finding, value in settled.items() if value == 'repaired' and finding in rows
            and (places := finding_record.left_out(rows[finding], report))]
    require(not left, '; '.join(left) + ": name each instance as the finding's row does, with what closed it, or settle "
                      'the finding as open')


def decode_text(raw):
    """Decode bytes with universal newlines so CRLF/CR reports parse the same as Path.read_text()."""
    return raw.decode(errors='replace').replace('\r\n', '\n').replace('\r', '\n')


HEX_SHA = re.compile(r'[0-9a-fA-F]{4,64}')


def _git_rev(directory, commit):
    """The full commit hash for `commit` in `directory`, or None when Git cannot resolve it there."""
    found = subprocess.run(['git', '-C', directory, 'rev-parse', '--verify', '-q', f'{commit}^{{commit}}'],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return found.stdout.strip() if found.returncode == 0 and found.stdout.strip() else None


def _git_rev_in(commit, worktree, *fallbacks, cache=None):
    """The full commit hash for `commit` in `worktree`, or (when `commit` is a hex SHA) in the first fallback
    directory that knows it, or None."""
    if not text(commit):
        return None
    directories = (worktree, *fallbacks) if HEX_SHA.fullmatch(commit) else (worktree,)
    for directory in directories:
        if not (text(directory) and Path(directory).is_dir()):
            continue
        if cache is not None:
            key = ('rev', directory, commit)
            if key not in cache:
                cache[key] = _git_rev(directory, commit)
            resolved = cache[key]
        else:
            resolved = _git_rev(directory, commit)
        if resolved:
            return resolved
    return None


def resolve_commit(worktree, commit, *fallbacks):
    """The full commit hash for `commit` in `worktree`, or (for hex SHAs) the first fallback directory that knows it,
    or `commit` unchanged if Git cannot resolve it."""
    return _git_rev_in(commit, worktree, *fallbacks) or commit


def is_ancestor(directory, older, newer):
    """Whether hex commit `older` is an ancestor of (or equal to) hex commit `newer` in `directory`."""
    if not (text(older) and text(newer) and HEX_SHA.fullmatch(older) and HEX_SHA.fullmatch(newer)):
        return False
    return subprocess.run(['git', '-C', directory, 'merge-base', '--is-ancestor', older, newer],
                          capture_output=True, stdin=subprocess.DEVNULL).returncode == 0


def review_after_repair(review_row, review_event, repair_row, repair_event, repair_registered, cache):
    """Whether a review's planned findings supersede a repair's `repaired` settlement: by Git ancestry of their
    reviewed commits when both resolve in Git, else by event collection order."""
    review_result = review_row.get('result') or {}
    repair_result = repair_row.get('result') or {}
    review_head = review_result.get('resolved_head') or review_result.get('head')
    repair_head = repair_result.get('resolved_head') or repair_result.get('head')
    if text(review_head) and text(repair_head):
        r_sha = _git_rev_in(review_head, review_row.get('worktree'), repair_row.get('worktree'),
                            review_row.get('repo'), repair_row.get('repo'), cache=cache)
        f_sha = _git_rev_in(repair_head, repair_row.get('worktree'), review_row.get('worktree'),
                            repair_row.get('repo'), review_row.get('repo'), cache=cache)
        if r_sha and f_sha:
            if r_sha == f_sha:
                return review_event > repair_registered
            for directory in (review_row.get('worktree'), repair_row.get('worktree'),
                              review_row.get('repo'), repair_row.get('repo')):
                if not (_git_rev_in(r_sha, directory, cache=cache) and _git_rev_in(f_sha, directory, cache=cache)):
                    continue
                a_key = ('anc', directory, r_sha, f_sha)
                if a_key not in cache:
                    cache[a_key] = is_ancestor(directory, r_sha, f_sha)
                if cache[a_key]:
                    return False
                b_key = ('anc', directory, f_sha, r_sha)
                if b_key not in cache:
                    cache[b_key] = is_ancestor(directory, f_sha, r_sha)
                if cache[b_key]:
                    return True
                break
    return review_event > repair_event


def finding_states(db, rows):
    """Each finding an attempt of rows holds or a review planned: as the latest registered attempt with a result settles
    it, else pending. A non-declined review of a repaired finding's commit or a later one (or collected later for
    non-repaired settlements or when commits cannot be compared in Git) reopens it until a repair holds it."""
    rows, found, settled_by, held = {row['attempt']: row for row in rows}, {}, {}, set()
    collected = dict(db.execute("SELECT attempt, id FROM events WHERE kind = 'result'"))
    for reg_id, name in db.execute("SELECT id, attempt FROM events WHERE kind = 'register' ORDER BY id"):
        for finding in rows.get(name, {}).get('findings', []):
            settled = ((rows[name].get('result') or {}).get('findings') or {}).get(finding)
            found[finding] = settled or found.get(finding, 'pending')
            if settled:
                settled_by[finding] = (collected[name], reg_id, rows[name], settled)
            else:
                held.add(finding)
    cache = {}
    for name, row in rows.items():
        if row.get('declined'):
            continue
        for finding in (row.get('result') or {}).get('planned', []):
            prior = settled_by.get(finding)
            if prior is None or (review_after_repair(row, collected[name], prior[2], prior[0], prior[1], cache)
                                 if prior[3] == 'repaired' else collected[name] > prior[0]):
                found[finding] = 'pending' if finding in held else 'unassigned'
    return found


def finding_totals(db):
    """Each planned finding in one bucket, its state or unassigned when no attempt holds it; each bucket's count, and
    its IDs but the repaired."""
    found = finding_states(db, attempts(db))
    buckets = {bucket: [] for bucket in (*SETTLED, 'pending', 'unassigned')}
    planned = planned_findings(db)
    for finding in planned:
        buckets[found.get(finding, 'unassigned')].append(finding)
    return {'planned': len(planned), 'counts': {bucket: len(ids) for bucket, ids in buckets.items()},
            **{bucket: ids for bucket, ids in buckets.items() if bucket != 'repaired'}}


def planned_of(db, job):
    """The assignments a job's plan holds, or None when it has no plan."""
    row = db.execute('SELECT assignments FROM plans WHERE job = ?', (job,)).fetchone()
    return json.loads(row[0]) if row else None


def save(db, data):
    db.execute('INSERT OR REPLACE INTO attempts VALUES (?, ?)',
               (data['attempt'], json.dumps(data)))


def event(db, attempt, kind, payload, *, pending=False):
    cursor = db.execute('INSERT INTO events (attempt, kind, payload, acknowledged) VALUES (?, ?, ?, ?)',
                        (attempt, kind, json.dumps(dict(payload, recorded_at=time.time())), int(not pending)))
    return cursor.lastrowid


def watching(data):
    monitor = data.get('monitor', {})
    return monitor.get('state') == 'running'


def native_notifies(data):
    """Whether a live native child has startup evidence for its automatic host completion notification."""
    return bool((data.get('execution_snapshot') or {}).get('native_dispatch') and data.get('startup_evidence')
                and not (data.get('submitted') or data.get('submission_requested') or data.get('result')
                         or data.get('closed')))


def wake_gap(data):
    """Why a running wait of an attempt will not wake the host, None when it will."""
    monitor = data['monitor']
    if process_stamp(monitor['pid']) != monitor['stamp']:
        return 'wait process lost'
    return None if monitor.get('notify') else 'wait has no wake channel'


def wait_running(data):
    pgid = data.get('monitor', {}).get('wait_pid')
    if pgid is None:
        return False
    failure = 'Owned wait check could not run: {}; retry the same lifecycle command'
    try:
        process = subprocess.run(['ps', '-ax', '-o', 'pgid=,stat='], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as error:
        reason = 'ps timed out' if isinstance(error, subprocess.TimeoutExpired) else str(error)
        raise ValueError(failure.format(reason)) from None
    require(process.returncode == 0, failure.format(f'ps exited {process.returncode}'))
    return any(int(fields[0]) == pgid and not fields[1].startswith('Z')
               for line in process.stdout.splitlines() if len(fields := line.split()) == 2)


def hold(db, assignment):
    row = db.execute('SELECT data FROM holds WHERE assignment = ?', (assignment,)).fetchone()
    return json.loads(row[0]) if row else None


def pending(db, attempt=None):
    rows = db.execute('SELECT id, attempt, kind, payload FROM events WHERE acknowledged = 0 ORDER BY id')
    return [dict(id=row[0], attempt=row[1], kind=row[2], payload=json.loads(row[3]))
            for row in rows if attempt is None or row[1] == attempt]


def gaps(db, data, stage, revision=None):
    missing = []
    if not data.get('verified'):
        missing.append('runtime settings verification')
    if hold(db, data['assignment']):
        missing.append('design ruling and updated criteria')
    row = db.execute('SELECT data FROM criteria WHERE assignment = ?', (data['assignment'],)).fetchone()
    if row:
        approval = json.loads(row[0])
        if any(not Path(approval[key]).is_file()
               or hashlib.sha256(Path(approval[key]).read_bytes()).hexdigest() != approval[key + '_sha256']
               for key in ('criteria', 'ruling_source')):
            missing.append('approved criteria integrity')
    if stage == 'work' and ((data['runtime'], data['native_session']) in closed_sessions(db) or data.get('result')):
        missing.append('unfinished worker attempt')
    if stage == 'accept':
        if unclaimed_launch(data):
            missing.append('unclaimed-launch')
        result = data.get('result', {})
        if result.get('status') != 'completed':
            missing.append('completed assignment report')
        if not text(revision) or result.get('head') != revision:
            missing.append('report for the checked revision')
        if not report_intact(data):
            missing.append('retained report integrity')
        if result.get('missing_returns'):
            missing.append('job report sections ' + ', '.join(result['missing_returns']))
        if result.get('read_only_changes'):
            missing.append(f'unchanged worktree for a read-only agent ({result["read_only_changes"]})')
        if result.get('status') == 'completed':
            missing.extend(check_receipts.problems(data, revision))
    return missing


class UnclaimedLaunch(str):
    """A managed launch gap that cannot expire through repeated stops."""


def unclaimed_launch(saved):
    """Whether a managed admission still needs matching launch evidence or a recorded exception."""
    if not saved.get('dispatch_assignment') or saved.get('accept_unclaimed') or saved.get('accepted'):
        return False
    return not dispatch_state.claim_matches(saved.get('launch_claim'), saved['assignment'], saved['execution_snapshot'])


def unresolved_launch_claim(saved):
    return (unclaimed_launch(saved) and not saved.get('declined')
            and saved.get('result', {}).get('status') in (None, 'completed'))


def require_launch_claim(saved):
    require(not unclaimed_launch(saved), f"{saved['attempt']}: unclaimed-launch; accept with --accept-unclaimed <reason>")


def audit_unclaimed(db, saved, reason):
    """Persist the explicit exception with the completed report it permits accepting."""
    if unclaimed_launch(saved) and text(reason):
        result = saved['result']
        saved['accept_unclaimed'] = reason.strip()
        event(db, saved['attempt'], 'accept-unclaimed', dict(reason=reason.strip(), head=result['head'],
              report_sha256=result['report_sha256']))
    require_launch_claim(saved)


def yield_gaps(db, include=None, rows=None):
    """Name each way a host that yields now would miss an event of an included worker (`include` None: every one, and
    the run's own gaps with them); `rows`, when given, are the attempts to judge instead of every row of db."""
    missing = []
    rows = attempts(db) if rows is None else rows
    closed = {(row['runtime'], row['native_session']) for row in rows if row.get('closed')}
    included = [saved for saved in rows if include is None or include(saved)]
    names = {saved['attempt'] for saved in included}
    unconsumed = [row for row in pending(db) if row['attempt'] in names]
    receipts = [row for row in unconsumed if row['kind'] in ('wait-finished', 'hold')]
    for saved in included:
        if unresolved_launch_claim(saved):
            missing.append(UnclaimedLaunch(f"{saved['attempt']}: unclaimed-launch; reconcile the attempt or "
                                           'accept with --accept-unclaimed <reason>'))
        monitor = saved.get('monitor', {})
        submitted = saved.get('submitted') or saved.get('submission_requested')
        if saved.get('result') or (saved['runtime'], saved['native_session']) in closed:
            continue
        # A worker started as its own process wakes the host only through a wait, submitted or not; a native child
        # wakes it natively until submitted, once its recorded startup shows it exists, and an assignment under a
        # design hold waits for the user.
        if not submitted and hold(db, saved.get('assignment')):
            continue
        if not submitted and (saved.get('execution_snapshot') or {}).get('native_dispatch'):
            if not native_notifies(saved):
                missing.append(f"{saved['attempt']}: native child with no recorded startup; record `startup` with "
                               'native: its session record, or `collect` a cancelled result if it never started')
            continue
        if watching(saved):
            if gap := wake_gap(saved):
                missing.append(f"{saved['attempt']}: {gap}")
        else:
            # Only the current wait's unconsumed receipt can still wake the host.
            current = [row for row in receipts if monitor.get('state') == 'finished'
                       and row['attempt'] == saved['attempt'] and row['kind'] == 'wait-finished'
                       and row['payload'].get('token') == monitor.get('token')]
            if not current:
                missing.append(f"{saved['attempt']}: no armed wait" if submitted else
                               f"{saved['attempt']}: never submitted and no armed wait; `submit` its assignment, or "
                               'record `submitted` with evidence the worker already has it, then arm `watch`')
            # A delivered wake the host has not consumed: stopping now, it would never be told again.
            missing += [f"{row['attempt']}: receipt {row['id']} was delivered and not consumed; collect the result "
                        'or ack it and arm the next wait' for row in current
                        if row['payload'].get('delivery', {}).get('state') == 'sent']
    missing += [f"{row['attempt']}: result receipt {row['id']} was not collected; collect it or ack it"
                for row in unconsumed if row['kind'] == 'result']
    missing += [f"{row['attempt']}: receipt {row['id']} was not delivered" for row in receipts
                if row['payload'].get('delivery', {}).get('state') != 'sent']
    return missing + unassigned_findings(db, None if include is None else included, rows, closed)


def unassigned_findings(db, included, rows, closed):
    """Name planned findings that no attempt holds (including any a later review reopened), once no repair attempt is
    unfinished. Reported to the run's own check (`included` None), or to a host that registered a repair for that
    plan."""
    try:
        planned = planned_findings(db)
    except sqlite3.OperationalError:  # A state no lifecycle command has opened lacks the findings table, so it plans none.
        return []
    found = finding_states(db, rows)
    unassigned = [finding for finding in planned if found.get(finding, 'unassigned') == 'unassigned']
    if not unassigned or included is not None and not any(set(saved.get('findings', [])) & set(planned)
                                                          for saved in included) or any(
            row.get('job') == 'repair' and not row.get('result')
            and (row['runtime'], row['native_session']) not in closed for row in rows):
        return []
    command = shlex.join(['python3', str(Path(__file__).resolve()), 'plan', '--state', state_path(db), '--job',
                          'repair', '--replace']) + ' [--finding <ID>...]'
    return [f'No repair assignment holds {len(unassigned)} of the {len(planned)} planned repair findings '
            f'({", ".join(unassigned[:5])}'
            + (f' and {len(unassigned) - 5} more' if len(unassigned) > 5 else '')
            + "): register a repair attempt whose packet's findings: names them, or, on the user's decision, narrow "
            f'the plan with `{command}`']


# A review or E2E report's own verdict; collection keeps the values the worker returned.
VERDICT_FIELDS = ('review_status', 'documentation_status', 'review_head', 'review_base', 'review_diff_base',
                  'e2e_status', 'e2e_head')


def report_verdict(report, content=None):
    """The verdict fields a report's front matter gives: strings unquoted, any other value as written."""
    raw = Path(report).read_text(errors='replace') if content is None else content
    fields = front_matter.parse(raw) or {}
    return {key: front_matter.unquoted(value) if isinstance(value, str) else value for key, value in fields.items()
            if key in VERDICT_FIELDS}


def report_intact(data):
    result = data.get('result', {})
    path = Path(result.get('report', ''))
    return (path.is_absolute() and path.is_file()
            and hashlib.sha256(path.read_bytes()).hexdigest() == result.get('report_sha256'))


# A collected assignment status as the routing decision's outcome.
OUTCOMES = outcomes.STATUSES


def linked_decision(execution):
    """The worker-selection decision that this resolved route applied, when the resolver journaled one."""
    decision = execution.get('decision_model') or {}
    if (execution.get('selection_source') == 'decision-model'
            and text(decision.get('decision_id')) and text(decision.get('journal'))):
        return {key: decision[key] for key in ('journal', 'decision_id', 'choice')}
    return None


def annotate(saved, kind, **fields):
    """Append to the linked decision's journal; a capture failure is a warning, never a lifecycle error."""
    link = saved.get('decision')
    if not link:
        return None
    try:
        _, latest = journal_store._find(journal_store.read(link['journal']), link['decision_id'])
        previous = latest.get(kind, {})
        if kind == 'action' and previous or kind == 'execution' and all(
                previous.get(key) == fields[key] for key in ('requested', 'observed', 'revision')):
            return {kind: 'already recorded'}
        journal_store.record(link['journal'], dict(fields, event=kind, decision_id=link['decision_id']))
        return {kind: 'recorded'}
    except (OSError, ValueError, KeyError) as error:
        return {kind: f'not recorded: {error}'}


# Later quality signals about an attempt's work, as outcome metric names.
ATTRIBUTIONS = outcomes.METRICS


SEVERITIES = ('critical', 'high', 'medium', 'low')


def attribute(db, attempt, kind, count, evidence, incident_id=None, feedback=None, severity=None):
    """Attribute a later quality signal to the collected attempt whose work it concerns."""
    require(kind in ATTRIBUTIONS, 'Attribution kind must be ' + ', '.join(ATTRIBUTIONS))
    require(type(count) is int and count > 0, 'Attribution count must be a positive integer')
    require(isinstance(evidence, list) and evidence and all(text(x) for x in evidence),
            'Attribution requires evidence references')
    feedback = feedback or {}
    require(severity is None or kind == 'review-defect' and severity in SEVERITIES,
            'Severity is one of ' + ', '.join(SEVERITIES) + ' and rates only a review-defect')
    require(not feedback or text(incident_id), 'Feedback links require a stable incident ID')
    require(not set(feedback) - {'failure_class', 'owner', 'check', 'negative_control'}
            and all(text(value) for value in feedback.values()), 'Invalid feedback links')
    db.execute('BEGIN IMMEDIATE')
    with db:
        saved = get(db, attempt)
        require(saved.get('result'), 'Attribute quality signals to a collected attempt')
        previous = [(row[0], json.loads(row[1])) for row in db.execute(
            "SELECT id,payload FROM events WHERE attempt = ? AND kind = 'attribution'", (attempt,))]
        found = next(((eid, payload) for eid, payload in previous
                      if incident_id and payload.get('incident_id') == incident_id and payload['kind'] == kind), None)
        if found:
            event_id, payload = found
            require(payload['count'] == count, 'Incident count changed; reconcile the attribution')
            require(severity is None or payload.get('severity', severity) == severity,
                    'Incident severity changed; reconcile the attribution')
            require(all(key not in payload or payload[key] == value for key, value in feedback.items()),
                    'Incident feedback changed; reconcile its existing links')
            payload.update(feedback)
            if severity is not None:
                payload['severity'] = severity
            payload['evidence'] = list(dict.fromkeys([*payload['evidence'], *evidence]))
            db.execute('UPDATE events SET payload = ? WHERE id = ?', (json.dumps(payload), event_id))
        else:
            event_id = event(db, attempt, 'attribution', dict(kind=kind, count=count, evidence=evidence,
                            **({'incident_id': incident_id} if incident_id else {}),
                            **({'severity': severity} if severity is not None else {}), **feedback))
        signals = [json.loads(row[0]) for row in db.execute(
            "SELECT payload FROM events WHERE attempt = ? AND kind = 'attribution' ORDER BY id", (attempt,))]
    counts = {}
    for row in signals:
        counts[ATTRIBUTIONS[row['kind']]] = counts.get(ATTRIBUTIONS[row['kind']], 0) + row['count']
    result = saved['result']
    unrecorded = ledger(db, saved)
    journal = annotate(saved, 'outcome', status='failed' if counts.get('reverts') else OUTCOMES[result['status']],
                       revision=result['head'], metrics=dict(result.get('metrics', {}), **counts),
                       evidence=[result['report'], *result['evidence'], *(x for row in signals for x in row['evidence'])])
    return {'event_id': event_id, 'attempt': attempt, 'signals': counts, **({'journal': journal} if journal else {}),
            **({'ledger': unrecorded} if unrecorded else {})}


def fixes_in_chain(db, attempt):
    """How many repairs the `repairs` chain holds from this attempt back to the first, the attempt included."""
    count, saved = 0, get(db, attempt)
    while saved.get('repairs'):
        count, saved = count + 1, get(db, saved['repairs'])
    return count


def census(db):
    """Per route (runtime/model), the collected attempts of this state that wrote work and the review defects and
    repair rounds attributed to them."""
    routes = {}
    for saved in attempts(db):
        if saved.get('result') and DEFINITIONS['agents'].get(saved.get('agent'), {}).get('writes', 'none') != 'none':
            row = outcomes.attempt_row(db, saved, '')
            counts = routes.setdefault(f"{row['runtime']}/{row['model']}",
                                       dict(attempts=0, review_defects=0, repair_rounds=0))
            counts['attempts'] += 1
            for key in ('review_defects', 'repair_rounds'):
                counts[key] += row.get(key, 0)
    return routes


def state_path(db):
    return str(Path(db.execute('PRAGMA database_list').fetchone()[2]).resolve())


def retain_copy(db, content, suffix):
    """Write bytes to a new private file in the state's own directory; its path."""
    directory = Path(state_path(db) + '.native')
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / (uuid.uuid4().hex + suffix)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
        stream.write(content)
    return str(path)


def autofix_on(db):
    """Whether repairs are authorized for the workstream or standalone review whose state this is: the review report's
    own `autofix` once it records one, else the orchestrator binding's, written at dispatch start; both sit beside the
    state."""
    state = Path(state_path(db))
    report = next(filter(Path.is_file, map(state.with_name, ('spec-review.md', 'review.md'))), None)
    recorded = (front_matter.parse(report.read_text()) or {}).get('autofix') if report else None
    if recorded in ('true', 'false'):
        return recorded == 'true'
    try:
        return json.loads(state.with_name('orchestrator.json').read_text()).get('autofix') is True
    except (OSError, ValueError):
        return False


def readiness_missing(reports, saved_attempts):
    """Whether the workstream reporting into `reports` still needs a completed readiness attempt: its dispatch binding
    authorized repairs and planned E2E (a binding without `e2e_planned` planned it)."""
    try:
        binding = json.loads((reports / 'orchestrator.json').read_text())
    except (OSError, ValueError):
        return False
    return (binding.get('autofix') is True and binding.get('e2e_planned', True)
            and not any(saved.get('job') == 'readiness' and saved.get('result', {}).get('status') == 'completed'
                        for saved in saved_attempts))


def ledger(db, saved, waiting=30):
    """Write a collected attempt's outcome to the machine-wide ledger, waiting up to `waiting` seconds for it; a failed
    write is reported, never fatal."""
    if not saved.get('result'):
        return None
    state = state_path(db)
    try:
        outcomes.put(f"{state}#{saved['attempt']}", outcomes.attempt_row(db, saved, state), waiting)
    except (OSError, ValueError, sqlite3.Error) as error:
        return f'not recorded: {error}'
    return None


def decisions_journal(saved):
    return saved.get('journal') or saved.get('decision', {}).get('journal')


def triage(db, state, saved, event_id, capture):
    """Journal a hidden wake-triage label for this wake; nothing the host does depends on it."""
    policy = saved['execution_snapshot'].get('decision_policy') or {}
    journal = decisions_journal(saved)
    if 'wake-triage' not in policy.get('enabled', []) or not journal:
        return
    path = state.parent / (state.name + '.logs') / (uuid.uuid4().hex + '.capture.log')
    try:
        path.write_bytes(subprocess.run(capture, cwd=saved['worktree'], stdin=subprocess.DEVNULL,
                                        capture_output=True, timeout=15).stdout)
        trace = journal_store.trace_config(journal, saved['repo'], f"{saved['attempt']}/wake-{event_id}")
        result = decisions.shadow(policy, decisions.wake_request(path), trace=trace)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        result = {'status': 'unavailable', 'error': str(error)}
    try:
        with db:
            db.execute('BEGIN IMMEDIATE')
            payload = json.loads(db.execute('SELECT payload FROM events WHERE id = ?', (event_id,)).fetchone()[0])
            payload['triage'] = dict({key: result[key] for key in ('status', 'decision_id', 'error') if key in result},
                                     journal=journal, capture=str(path))
            db.execute('UPDATE events SET payload = ? WHERE id = ?', (json.dumps(payload), event_id))
    except sqlite3.Error:
        pass  # The receipt is already delivered; a lost shadow label must not fail the wait.


def assess_wake(db, saved, report):
    """A completed report that existed at the last, settled wake shows the worker was done then."""
    rows = [(kind, json.loads(payload)) for kind, payload in db.execute(
        "SELECT kind, payload FROM events WHERE attempt = ? AND kind IN ('wait-started', 'wait-finished') "
        'ORDER BY id', (saved['attempt'],))]
    if not rows or rows[-1][0] != 'wait-finished':
        return None
    receipt = rows[-1][1]
    label = receipt.get('triage', {})
    if (receipt.get('reason') != 'settled' or label.get('status') != 'recorded'
            or Path(report).stat().st_mtime > receipt['recorded_at'] + 1):
        return None
    try:
        journal_store.record(label['journal'], {
            'event': 'assessment', 'decision_id': label['decision_id'], 'actor': 'worker-lifecycle',
            'expected': ['done'], 'category': 'unknown', 'source': 'objective', 'evidence': [report],
            'reason': 'The completed report the host collected was written before this settled wake.'})
        return {'assessment': 'recorded'}
    except (OSError, ValueError, KeyError) as error:
        return {'assessment': f'not recorded: {error}'}


def declining(saved, acceptance):
    """Whether the attempt is declined, or this closure's acceptance decision will decline it (an attempt already
    accepted is never declined by it)."""
    return bool(saved.get('declined')) or (unsettled(saved) and isinstance(acceptance, dict)
                                           and acceptance.get('decision') == 'declined')


def unsettled(saved):
    """A completed attempt whose job requires acceptance, with neither an acceptance nor a decline on record."""
    return (outcomes.needs_acceptance(saved.get('job')) and saved.get('result', {}).get('status') == 'completed'
            and not saved.get('accepted') and not saved.get('declined'))


def return_check(saved, report, now, content=None):
    """What a completed result owes its job and agent: the job's report sections, and an untouched
    worktree for an agent that writes nothing (`now` is its observed_state)."""
    raw = report.read_text(errors='replace') if content is None else content
    lines = [line.rstrip() for line, outside in finding_record.outside_fences(raw) if outside]
    # A heading names the section exactly, or continues it after a space, as in `## Fixed round 2`.
    missing = [heading for heading in DEFINITIONS['jobs'][saved['job']]['returns']
               if not any(line == heading or line.startswith(heading + ' ') for line in lines)]
    return missing, read_only_change(saved, now)


def observed_state(saved):
    """The checkout states a read-only attempt is checked against at collection, read once: its worktree's and each
    other checkout's its native record put it in; None for any other attempt."""
    if not saved.get('worktree_baseline'):
        return None
    return {'worktree': worktree_state(saved['worktree']),
            'checkouts': {checkout: worktree_state(checkout) for checkout in saved.get('checkout_baselines', {})}}


def checkout_root(path):
    """The top of the Git checkout holding path, resolved, or None outside one."""
    found = subprocess.run(['git', '-C', str(path), 'rev-parse', '--show-toplevel'], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL)
    return str(Path(found.stdout.strip()).resolve()) if found.returncode == 0 else None


def main_checkout_status(path):
    """Read Git's branch, HEAD, index and worktree status without refreshing the index."""
    status = subprocess.run(['git', '--no-optional-locks', '-C', path, 'status', '--porcelain=v2', '--branch',
                             '--no-ahead-behind', '--untracked-files=all', '--ignore-submodules=none', '-z'],
                            capture_output=True, timeout=10)
    require(status.returncode == 0, f'Main checkout Git status unavailable: {os.fsdecode(status.stderr).strip()}')
    return os.fsdecode(status.stdout)


def main_checkout_baseline(repo):
    worktrees = subprocess.run(['git', '-C', repo, 'worktree', 'list', '--porcelain', '-z'],
                               capture_output=True, timeout=10)
    first = os.fsdecode(worktrees.stdout).split('\0', 1)[0]
    require(worktrees.returncode == 0 and first.startswith('worktree '), 'Main Git checkout unavailable at registration')
    path = first.removeprefix('worktree ')
    return dict(path=path, status=main_checkout_status(path))


def require_unchanged_main_checkout(saved):
    baseline = saved.get('main_checkout_baseline')
    if baseline:
        require(baseline['status'] == main_checkout_status(baseline['path']),
                f"Main checkout Git status changed since registration: {baseline['path']}; reconcile it before collection")


def is_whole_range(saved):
    """Whether an attempt covers the whole review range (`angle` matching `all` or `sweep`, or a job without an angle
    input). Refuses an attempt whose job takes `angle` when no saved `angle` is on record."""
    job = DEFINITIONS['jobs'][saved['job']]
    if 'angle' not in job['inputs']:
        return True
    angle = saved.get('angle')
    label = f"Attempt {saved['attempt']}" if text(saved.get('attempt')) else f"This {saved['job']} attempt"
    require(text(angle),
            f'{label} has no saved angle, so whole-range review checks cannot decide its scope; '
            'cancel this attempt and register a new review attempt so its angle is recorded')
    return bool(re.match(r'\W*(all|sweep)\b', angle, re.I))


def finding_instances(records, worktree=None):
    """For each finding ID, a row holding the combined unique instances across all rows for that ID at its latest
    reviewed commit (never moving back to an ancestor commit collected later)."""
    by_commit, latest, anc_cache = {}, {}, {}
    for _job, commit, record, _declined, rec_worktree in records:
        for row in record:
            fid = row['id']
            current = latest.get(fid)
            older = False
            if current is not None and commit != current[0]:
                for directory in (rec_worktree, current[1], worktree):
                    if not (text(directory) and Path(directory).is_dir()):
                        continue
                    key = (directory, commit, current[0])
                    if key not in anc_cache:
                        anc_cache[key] = is_ancestor(directory, commit, current[0])
                    if anc_cache[key]:
                        older = True
                        break
            if current is None or (commit != current[0] and not older):
                latest[fid] = (commit, rec_worktree)
            places = by_commit.setdefault((fid, commit), [])
            for place in row['instances']:
                if place not in places:
                    places.append(place)
    return {fid: {'instances': by_commit[(fid, commit)]} for fid, (commit, _) in latest.items()}


def collected_records(db, *, include_declined=False, worktree=None):
    """The job, resolved reviewed commit, rows, declined flag and worktree of each collected report that ends with a
    record a script can still read, in collection order; declined attempts are left out unless `include_declined` is
    true."""
    rows = [get(db, name) for (name,) in db.execute("SELECT attempt FROM events WHERE kind = 'result' ORDER BY id")]
    records = []
    for row in rows:
        if not (DEFINITIONS['jobs'].get(row['job'], {}).get('record') and row['result']['status'] == 'completed'
                and (include_declined or not row.get('declined')) and 'report_copy' in row['result']):
            continue
        try:
            record = finding_record.read(Path(row['result']['report_copy']).read_text(errors='replace'), strict=False)
        except (OSError, TypeError, ValueError):  # A lost report; delivery asks for the full read that covers it.
            continue
        commit = (row['result'].get('resolved_head')
                  or resolve_commit(row['worktree'], row['result']['head'], worktree, row.get('repo')))
        records.append((row['job'], commit, record, bool(row.get('declined')), row['worktree']))
    return records


def order_earlier_records(items, worktree):
    """Order `(commit, record)` pairs so an ancestor commit's record precedes any descendant's, keeping collection
    order otherwise."""
    ordered, anc_cache = [], {}

    def precedes(older, newer):
        if older == newer:
            return False
        key = (older, newer)
        if key not in anc_cache:
            anc_cache[key] = is_ancestor(worktree, older, newer)
        return anc_cache[key]

    for commit, record in items:
        index = next((i for i, (other, _) in enumerate(ordered) if precedes(commit, other)), len(ordered))
        ordered.insert(index, (commit, record))
    return [record for _, record in ordered]


def check_record(db, saved, data, content=None):
    """The rows of the record a result's report ends with, refused unless sound at the reviewed commit and against the
    state's earlier rounds; none for a job that names no record schema."""
    schema, report = DEFINITIONS['jobs'][saved['job']]['record'], Path(data.get('report') or '')
    if saved['job'] == 'reproduce' and (content is not None or report.is_file()):
        try:
            finding_record.check_verdicts(finding_record.verdict_rows(
                report.read_text(errors='replace') if content is None else content), saved['reproduces'])
        except ValueError as error:
            raise ValueError(f'{error}; correct {report} and collect again') from None
    if not schema or (content is None and not report.is_file()):
        return []
    head = data.get('head')
    resolved_head = resolve_commit(saved['worktree'], head, saved.get('repo'))

    def lines(file):
        shown = subprocess.run(['git', '-C', saved['worktree'], 'cat-file', 'blob', f'{resolved_head}:{file}'],
                               capture_output=True)
        return None if shown.returncode else shown.stdout.decode(errors='replace').split('\n')

    others = [(commit, record, commit == resolved_head, declined)
              for job, commit, record, declined, _ in collected_records(
                  db, include_declined=True, worktree=saved['worktree'])
              if job == saved['job']]
    raw = report.read_text(errors='replace') if content is None else content
    verdict = report_verdict(report, raw)
    whole_range = verdict.get('review_status') == 'clean' and is_whole_range(saved)
    try:
        rows = finding_record.read(raw)
        finding_record.check(rows, agent_defs.ROOT / schema, head, lines)
        finding_record.distinct(rows, [(row, same, declined) for _, record, same, declined in others for row in record],
                                lines)
        here = {row['id']: row for _, record, same, declined in others if same and not declined for row in record}
        settled_here = {name for name, row in here.items() if finding_record.settles(row)}
        before = [(commit, record) for commit, record, same, declined in others
                  if not same and not declined and not is_ancestor(saved['worktree'], resolved_head, commit)]
        # A round is a reviewed commit, however many reviewers read it.
        held = {commit: is_ancestor(saved['worktree'], commit, resolved_head) for commit, _ in before}
        before = order_earlier_records([(commit, (commit, record)) for commit, record in before], saved['worktree'])
        finding_record.follow(rows, [record for _, record in before], clean=whole_range, settled=settled_here,
                              number=len(held) + 1, held=[held[commit] for commit, _ in before])
        require(verdict.get('review_status') != 'findings'
                or not all(map(finding_record.closed, rows)),
                f'review_status is findings, but no row under `{finding_record.HEADING}` is open: give each finding its row')
        left = finding_record.unresolved(rows)
        require(verdict.get('review_status') != 'clean' or not left,
                f'review_status is clean, but `{finding_record.HEADING}` holds unresolved CONFIRMED rows '
                f'(comment, question or blocked): {", ".join(left)}')
        return rows
    except ValueError as error:
        raise ValueError(f'{error}; correct the record in {report} and collect again') from None


def check_criteria(db, saved, data, content=None):
    """What a reviewer's or verifier's report says of the run's criteria; None for other jobs, outside a run, and for a
    report that judges none where building saved none. A clean review of the whole range leaves no criterion that nobody
    judged at its commit."""
    root, report = Path(state_path(db)).parent.parent, Path(data.get('report') or '')
    card = root / run_control.CARD_NAME
    owed = run_criteria.saved(root)
    if saved['job'] not in run_criteria.JUDGES or (content is None and not report.is_file()) or not (owed or card.is_file()):
        return None
    try:
        raw = report.read_text(errors='replace') if content is None else content
        rows = run_criteria.rows(raw)
        if not owed and not rows:
            return None
        judged = run_criteria.resolve(rows, root, saved['worktree'])
        verdict = report_verdict(report, raw)
        commit = verdict.get(run_criteria.JUDGES[saved['job']], data['head'])
        require(not judged or commit == data['head'], f"the report judges commit {commit}, not {data['head']}")
        clean = verdict.get('review_status') == 'clean'
    except (OSError, ValueError) as error:
        raise ValueError(f'{error}; correct that and collect {report} again') from None
    whole_range = clean and is_whole_range(saved)
    try:
        if whole_range:
            known = {**run_criteria.standing(attempts(db), data['head']), **judged}
            left = [f'{number} ({run_criteria.title(text)})'
                    for number, text in enumerate(run_criteria.required(root), 1) if text not in known]
            require(not left, f'a clean review judges every criterion of the run, and no row under '
                              f'`{run_criteria.HEADING}` judges criterion {", ".join(left)}')
        run_criteria.save(card)
    except (OSError, ValueError) as error:
        raise ValueError(f'{error}; correct that and collect {report} again') from None
    return dict(at=time.time_ns(), judged=judged)


def read_only_change(saved, now):
    """How a read-only agent's worktree, or another checkout its native record put it in, differs from when it was
    recorded, as (reason, restorable), or None when each is as it was."""
    change = checkout_change(saved.get('worktree_baseline', False), now and now['worktree'])
    if change or not now:
        return change
    for checkout, baseline in saved.get('checkout_baselines', {}).items():
        found = checkout_change(baseline, now['checkouts'].get(checkout))
        if found:
            return f'in {checkout}, where its native record put it: {found[0]}', found[1]
    return None


def checkout_change(baseline, now):
    """How a checkout differs from its recorded state, as (reason, restorable), or None when it is as it was. An
    edited or deleted untracked file, or a checkout that cannot be verified, cannot be restored."""
    if baseline is None:
        return 'not a readable Git checkout at registration; read-only work cannot be verified', False
    if not baseline:
        return None
    if now is None:
        return 'worktree state unreadable at collection', False
    if now['head'] != baseline['head']:
        return f'HEAD moved from {baseline["head"]} to {now["head"]}', True
    # A submodule is compared before the tracked changes its own changes also show in, so the reason names it.
    for link in sorted(set(baseline['submodules']) | set(now['submodules'])):
        old, new = baseline['submodules'].get(link), now['submodules'].get(link)
        if old == new:
            continue
        found = is_checkout(old) and is_checkout(new) and checkout_change(old, new)
        return ((f'in submodule {link}: {found[0]}', found[1]) if found
                else (f'submodule {link} is not the checkout it was at registration', False))
    if now['changes'] != baseline['changes']:
        return 'tracked files differ from their state at registration', True
    if now['index'] != baseline['index']:
        return 'the Git index (staging) differs from its state at registration', True
    before, after = baseline['untracked'], now['untracked']
    if appeared := sorted(set(after) - set(before)):
        return f'an untracked file appeared: {appeared[0]}', True
    if deleted := sorted(set(before) - set(after)):
        return f'an untracked file was deleted: {deleted[0]}', False
    for name in sorted(name for name in before if after[name] != before[name]):
        found = is_checkout(before[name]) and is_checkout(after[name]) and checkout_change(before[name], after[name])
        if found:
            return f'in nested repository {name}: {found[0]}', found[1]
        return f'an {"unreadable directory" if name.endswith("/") else "untracked file"} changed: {name}', False


def is_checkout(entry):
    """Whether a snapshot entry is a nested checkout's state, not a file's digest or a directory's record."""
    return isinstance(entry, dict) and 'head' in entry


def partly_checked(state, prefix=''):
    """The directories, by path, a snapshot holds only to what can be read of them."""
    entries = [*state.get('untracked', {}).items(), *((link + '/', entry) for link, entry
                                                      in state.get('submodules', {}).items())]
    return sorted(found for name, entry in entries if isinstance(entry, dict)
                  for found in (partly_checked(entry, prefix + name) if is_checkout(entry)
                                else [prefix + name if name != './' else prefix or name]))


def refusal(change):
    reason, restorable = change
    way_out = ('restore it and collect again' if restorable else
               'record the result with its gap (`record`, kind `result`), then collect again; acceptance stays refused')
    return f'Collection requires an unchanged worktree for a read-only agent ({reason}); {way_out}'


def worktree_state(worktree):
    """HEAD, a digest of tracked changes against it, a digest of the staged index, a digest of each untracked file the ignore rules leave
    visible (the state of a nested repository, the record of a directory Git cannot open) and the state of each
    submodule, or None outside a readable Git checkout. A snapshot check may start from a dirty tree, so a
    read-only agent is held to the state it was given."""
    # Git's warnings are parsed, so they are read untranslated.
    run = lambda *args: subprocess.run(['git', '-C', worktree, *args], capture_output=True, stdin=subprocess.DEVNULL,
                                       env=dict(os.environ, LC_ALL='C'))
    found = run('rev-parse', '--show-prefix', '--verify', '-q', 'HEAD')
    prefix, _, head = found.stdout.partition(b'\n')
    if found.returncode == 0:
        base = 'HEAD'
    elif run('symbolic-ref', '-q', 'HEAD').returncode == 0:
        # A repository with no commit yet: its tracked changes are those against the empty tree.
        head, base = b'unborn', run('hash-object', '-t', 'tree', '--stdin').stdout.decode().strip()
    else:
        return None
    diff = run('diff', '--no-ext-diff', '--no-textconv', '--no-color', '--binary', base)
    untracked, index = run('ls-files', '--others', '--exclude-standard', '-z'), run('ls-files', '--stage', '-z')
    if diff.returncode or untracked.returncode or index.returncode:
        return None
    names = [os.fsdecode(name) for name in untracked.stdout.split(b'\0') if name]
    # Git lists a nested repository as its directory; its own files are snapshotted by the same rules.
    digests = {name: checkout_or_directory(worktree, name) if name.endswith('/')
               else content_digest(Path(worktree, name)) for name in names}
    # Git warns of an untracked directory it cannot open, named from the top of the checkout, and leaves it out.
    for name in re.findall(rb"^warning: could not open directory '(.*/)': [^'\n]*$", untracked.stderr, re.M):
        if name.startswith(prefix):
            name = os.fsdecode(name[len(prefix):])
            digests[name] = directory_record(Path(worktree, name))
    # A top Git can search but not list hides every untracked file; it is held to its status, as `./`.
    try:
        os.scandir(worktree).close()
    except OSError:
        digests['./'] = directory_record(Path(worktree))
    # A submodule is a gitlink (mode 160000) in the index; its own files are snapshotted by the same rules.
    links = {os.fsdecode(entry.split(b'\t', 1)[1]) for entry in index.stdout.split(b'\0')
             if entry.startswith(b'160000 ')}
    return {'head': head.decode().strip(), 'changes': hashlib.sha256(diff.stdout).hexdigest(),
            'index': hashlib.sha256(index.stdout).hexdigest(),
            'untracked': {name: digest for name, digest in digests.items() if digest is not None},
            'submodules': {link: checkout_or_directory(worktree, link) for link in sorted(links)}}


def checkout_or_directory(worktree, name):
    """The state of a checkout nested at name below worktree, or, where Git cannot read one there (an
    uninitialized submodule) or it is reached through a symlink, the record of its directory."""
    path = Path(worktree, name)
    return own_checkout(worktree, name) and worktree_state(str(path)) or directory_record(path)


def directory_record(path):
    """What can still be read of a directory without listing it: its status, a symlink's own, or why not.
    Adding, removing or renaming an entry in it, or changing its permissions, changes the record."""
    try:
        found = os.lstat(path)
    except OSError as error:
        return {'directory': f'unreadable:{errno.errorcode.get(error.errno, error.errno)}'}
    return {'directory': [found.st_mode, found.st_ino, found.st_nlink, found.st_uid, found.st_gid, found.st_size,
                          found.st_mtime_ns, found.st_ctime_ns]}


def own_checkout(worktree, name):
    """Whether name below worktree is the top of a Git checkout of its own, reached through no symlink in any
    component (so each nested snapshot is a real subdirectory, and the recursion ends): an uninitialized
    submodule or a broken repository is not, and Git would read the checkout around it instead."""
    path = Path(worktree, name)
    found = subprocess.run(['git', '-C', str(path), 'rev-parse', '--show-toplevel'], capture_output=True,
                           stdin=subprocess.DEVNULL)
    return (found.returncode == 0 and path.resolve() == Path(worktree).resolve() / name
            and Path(os.fsdecode(found.stdout.strip())).resolve() == path.resolve())


def content_digest(path):
    """A digest of a file's bytes, or of a symlink's target. What cannot be read, such as a file without
    permission, is held to a marker naming why; a file that vanished since it was listed is None."""
    try:
        data = os.fsencode(os.readlink(path)) if path.is_symlink() else path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as error:
        return f'unreadable:{errno.errorcode.get(error.errno, error.errno)}'
    return hashlib.sha256(data).hexdigest()


def require_returned(saved):
    """Acceptance needs what the job owes: its report sections, and no edits by a read-only agent."""
    result = saved.get('result', {})
    require(not result.get('missing_returns'),
            f'Acceptance requires the job report sections {", ".join(result.get("missing_returns", []))}; '
            'decline it or collect a new attempt')
    require(not result.get('read_only_changes'),
            'Acceptance requires an unchanged worktree for a read-only agent; decline it')
    missing = check_receipts.problems(saved, result.get('head'))
    require(not missing, '; '.join(missing))


def settle(saved, acceptance):
    """Apply the acceptance decision a closure carries for a completed attempt whose job requires one."""
    if not unsettled(saved):
        return
    message = (f'Settle acceptance of the completed {saved["job"]} attempt before closing it: record `accepted`, or pass '
               'acceptance {"decision": "accepted", "commit", "evidence"} or {"decision": "deferred" or '
               '"declined", "reason"}')
    require(isinstance(acceptance, dict), message)
    decision = acceptance.get('decision')
    if decision == 'accepted':
        require_launch_claim(saved)
        require(text(acceptance.get('commit')) and isinstance(acceptance.get('evidence'), list)
                and acceptance['evidence'] and all(text(x) for x in acceptance['evidence']), message)
        require_returned(saved)
        saved['accepted'] = {'commit': acceptance['commit'], 'evidence': acceptance['evidence']}
    else:
        require(decision in ('deferred', 'declined') and text(acceptance.get('reason')), message)
        saved['declined' if decision == 'declined' else 'acceptance_deferred'] = {'reason': acceptance['reason']}


def submitted_at(db, attempt):
    times = [json.loads(row[0])['recorded_at'] for row in db.execute(
        "SELECT payload FROM events WHERE attempt = ? AND kind IN ('submitted', 'wait-started')", (attempt,))]
    return min(times) if times else None


def result_tokens(db, saved, native):
    """The tokens the attempt's worker used, by kind, from its session log while that exists: `native`, or the log its
    startup recorded. They count from when `submit` sent the assignment, and from when an earlier attempt of the same
    session was collected; a native child, which starts with its assignment, counts from its start. None when unknown."""
    native = native or (saved.get('startup_evidence') or {}).get('native')
    if not text(native):
        return None
    earlier = [row['attempt'] for row in attempts(db) if row.get('result') and row['attempt'] != saved['attempt']
               and (row['runtime'], row['native_session']) == (saved['runtime'], saved['native_session'])]
    collected = [json.loads(payload)['recorded_at'] for attempt in earlier for (payload,) in db.execute(
        "SELECT payload FROM events WHERE attempt = ? AND kind = 'result'", (attempt,))]
    sent = [saved['submission_requested']['requested_at']] if saved.get('submission_requested') else []
    return workstream_spend.session_tokens(native, saved['runtime'], max(collected + sent, default=None))


def assigned_list(assignment, name):
    """The items an assignment's `name` input lists, None unless it is exactly one line of its own before
    `ticket context:` holding a one-line bracketed list. The ticket context may quote an issue, and nothing in it
    is the assignment's input."""
    head = re.split(r'^[ \t]*ticket context:', assignment, maxsplit=1, flags=re.M)[0]
    lines = re.findall(rf'^[ \t]*{name}:[ \t]*(.*?)[ \t]*$', head, re.M)
    listed = re.fullmatch(r'\[([^\]]*)\]', lines[0]) if len(lines) == 1 else None
    return list(dict.fromkeys(item.strip() for item in listed.group(1).split(',') if item.strip())) if listed else None


def skills_problems(assignment, ticket):
    """Why an assignment's `skills` input is not one bracketed list, or differs from the skills a local ticket
    declares, naming the ones missing and the ones added; else ''."""
    skills = assigned_list(assignment, 'skills')
    if skills is None:
        return 'skills must be one line of its own, before ticket context, holding a bracketed list'
    path = Path(ticket or '')
    declared = (front_matter.parse(path.read_text(errors='replace')) or {}).get('skills') \
        if path.is_absolute() and path.is_file() else None
    if not isinstance(declared, list):
        return ''
    missing, added = [x for x in declared if x not in skills], [x for x in skills if x not in declared]
    return 'skills differ from the ticket: ' + '; '.join(
        part for part in (missing and f'missing {", ".join(missing)}', added and f'added {", ".join(added)}') if part) \
        if missing or added else ''


def needs_problems(assignment):
    """Why an assignment's `needs` input is not a bracketed list of probe capabilities, else ''."""
    allowed = ', '.join(capability_probe.NEEDS)
    needs = assigned_list(assignment, 'needs')
    if needs is None:
        return f'needs must be one line of its own, before ticket context, holding a bracketed list of {allowed}'
    return '; '.join(f'needs {need!r} is not one of {allowed}' for need in needs if need not in capability_probe.NEEDS)


def assign_test_claims(saved, card):
    """Pin a managed local ticket's canonical criteria to this attempt."""
    if not saved.get('dispatch_assignment') or saved['job'] != 'ticket':
        return
    canonical = dispatch_state.canonical_ticket(card, saved['ticket'])
    if canonical is not None:
        sealed = dispatch_state.frozen(card, saved['attempt'])
        require(sealed, f"{saved['attempt']}: no acceptance freeze was sealed at dispatch; plan the dispatch again")
        require(sealed['base'] == saved['head'],
                f"{saved['attempt']}: the acceptance freeze was sealed at {sealed['base']}, not the assigned base {saved['head']}")
        assigned = check_receipts.criteria(canonical)
        saved['check_receipts'] = dict(assigned, ticket=str(canonical.resolve()), identity=uuid.uuid4().hex,
                                       freeze=sealed)


def unmet_needs(saved, evidence):
    """Why a completed ticket attempt's evidence does not show its ticket's needs available, else None.

    The needs are those the assignment names together with those a local ticket's front matter declares.

    The worker's own probe is a JSON file named in the result evidence; the orchestrator's environment says
    nothing about a sandboxed worker's."""
    job = DEFINITIONS['jobs'][saved['job']]
    if 'ticket' not in job['inputs']:
        return None
    # The needs and ticket registration validated, whatever the assignment file says now.
    declared = set(saved.get('needs') or []) | set(capability_probe.ticket_needs(saved.get('ticket')))
    known = [need for need in capability_probe.NEEDS if need in declared]
    needs = known + sorted(declared - set(known))  # An unknown need is never met.
    reports = []
    for entry in evidence if isinstance(evidence, list) else []:
        try:
            reports.append(json.loads(Path(entry).read_text()))
        except (OSError, ValueError):
            continue
    return capability_probe.unmet(needs, reports, saved['worktree'])


@contextmanager
def registration_retirement_lock(db, registering=False):
    """Share registrations; exclude them during retirement. Process exit releases the lock."""
    with open(state_path(db) + '.lifecycle.lock', 'a') as lock:
        try:
            fcntl.flock(lock, (fcntl.LOCK_SH if registering else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError:
            busy = 'retirement' if registering else 'registration or retirement'
            raise ValueError(f'Worker {busy} is in progress; retry this command once it finishes') from None
        yield


def record(db, data, refuse_changes=False, submitting=False, waiting=30, accept_unclaimed=None):
    """Validate and persist an event, excluding native retirement while registering."""
    if data.get('kind') == 'register':
        with (registration_retirement_lock(db, registering=True),
              open(capacity.registration_lock_path(state_path(db)), 'a') as registration):
            fcntl.flock(registration, fcntl.LOCK_SH)
            return record_event(db, data, refuse_changes, submitting, waiting)
    return record_event(db, data, refuse_changes, submitting, waiting, accept_unclaimed)


def record_event(db, data, refuse_changes=False, submitting=False, waiting=30, accept_unclaimed=None):
    kind, attempt = data.get('kind'), data.get('attempt')
    require(text(attempt), 'Event requires attempt')
    if kind in ('register', 'submitted', 'accepted'):
        run_control.require_active(Path(state_path(db)).parent.parent / 'autopilot.md')
    if kind == 'result':
        require_unchanged_main_checkout(get(db, attempt))
    # A read-only worktree is read before the write lock is taken; the result check and any refusal use that one read.
    now = observed_state(get(db, attempt)) if kind == 'result' and data.get('status') == 'completed' else None
    located = elsewhere = observation = weighed = None
    if kind == 'result' and data.get('status') == 'completed':
        target_for_transport = get(db, attempt)
        result_transport = worker_transport.for_attempt(target_for_transport)
        if result_transport is not None:
            extra_evidence = result_transport.collect_check(target_for_transport)
            if extra_evidence:
                data.setdefault('evidence', []).extend(extra_evidence)
    report_bytes = report_text = resolved_head = None
    settled_rows = {}
    if kind == 'result':
        target_for_result = get(db, attempt)
        report_path = Path(data.get('report') or '')
        if text(data.get('report')) and report_path.is_absolute() and report_path.is_file():
            report_bytes = report_path.read_bytes()
            report_text = decode_text(report_bytes)
        if text(data.get('head')):
            resolved_head = _git_rev_in(data['head'], target_for_result.get('worktree'), target_for_result.get('repo'))
        # Resolve finding instances before taking the write lock so Git subprocesses never hold SQLite's lock.
        settled_input = data.get('findings')
        if (target_for_result.get('findings') and isinstance(settled_input, dict)
                and target_for_result.get('startup_evidence')
                and any(settled_input.get(finding) == 'repaired' for finding in target_for_result['findings'])):
            settled_rows = finding_instances(collected_records(db, worktree=target_for_result['worktree']),
                                             worktree=target_for_result['worktree'])
    if kind == 'result' and data.get('status') == 'completed' and text(data.get('head')):
        findings = check_record(db, get(db, attempt), data, content=report_text)
        judged = check_criteria(db, get(db, attempt), data, content=report_text)
    if kind == 'startup':
        require('observed' not in data and 'evidence' not in data,
                'record startup takes native: the absolute worker session record, not observed or evidence')
        require(text(data.get('native')),
                'record startup requires native: the absolute path of the worker session record')
        # A native record, and a read-only agent's other checkout, are read before the write lock is taken too.
        target = get(db, attempt)
        target_transport = worker_transport.for_attempt(target)
        controls_worktree = True if target_transport is None else target_transport.capabilities.controls_worktree_path
        effort_hint = (target_transport.option_hint(target['execution_snapshot'])
                       if target_transport is not None and target_transport.capabilities.supports_effort_readback
                       else None)
        try:
            observation = native_settings.observe(
                data['native'], target['runtime'], target['native_session'],
                None if (not submitting and target['execution_snapshot'].get('native_dispatch')) or not controls_worktree
                else target['worktree'],
                option_hint=effort_hint)
            located = observation.get('cwd')
        except (OSError, ValueError) as error:
            raise ValueError(f'{error}; record startup with native: the session record of registered worker '
                             f'{target["native_session"]} (OpenCode: opencode session export)') from None
        checkout = (located and target['runtime'] == 'pi' and 'worktree_baseline' in target
                    and checkout_root(located))
        if checkout and checkout != checkout_root(target['worktree']) \
                and checkout not in target.get('checkout_baselines', {}):
            elsewhere = checkout, worktree_state(checkout)
    if kind == 'result' and data.get('status') == 'completed':
        target = get(db, attempt)
        target_transport = worker_transport.for_attempt(target)
        controls_worktree = True if target_transport is None else target_transport.capabilities.controls_worktree_path
        effort_hint = (target_transport.option_hint(target['execution_snapshot'])
                       if target_transport is not None and target_transport.capabilities.supports_effort_readback
                       else None)
        require(target.get('verified'), 'Completion requires verified settings; record startup with native: '
                'the registered worker session record before collecting')
        native = target['startup_evidence']['native']
        require(text(data.get('native')), f'Completion requires native: {native}; collect with that session record '
                '(OpenCode: a fresh opencode session export)')
        require(target['runtime'] == 'opencode' or Path(data['native']).resolve() == Path(native).resolve(),
                f'Completion requires the startup session record; set native: {native}')
        try:
            native_settings.observe(
                data['native'], target['runtime'], target['native_session'],
                None if target['execution_snapshot'].get('native_dispatch') or not controls_worktree
                else target['worktree'],
                option_hint=effort_hint)
        except (OSError, ValueError) as error:
            raise ValueError(f'{error}; collect with native: {native}, the registered worker session record '
                             '(OpenCode: a fresh opencode session export)') from None
        child = target['runtime'] == 'codex' and target['execution_snapshot'].get('native_dispatch')
        owns_record = target_transport is not None and target_transport.capabilities.owns_session_record
        packet_text = ''
        if owns_record:
            packet_path = target.get('packet') or ''
            require(text(packet_path),
                    'Completion requires the registered packet file, which is missing from this attempt; '
                    'restore it and collect again')
            try:
                packet_text = Path(packet_path).read_text(errors='replace')
            except OSError as error:
                reason = error.strerror or str(error)
                raise ValueError(f'Completion requires the registered packet file {packet_path} ({reason}); '
                                 'restore it and collect again') from None
        packet, reply = native_settings.packet_reply(data['native'], target['runtime'], target['native_session'], attempt,
            parents=target.get('sessions', []) if child else None,
            packet=packet_text)
        require(not child or packet, 'Completion requires the Codex child rollout to name a registering host session '
                'as parent_thread_id; start a native child from that host and collect with its native record')
        require(packet, 'Completion requires the assignment packet; send the worker its packet, which starts with '
                f'`assignment: {target["assignment"]}  attempt: {attempt}`, then collect with native: {native}')
        require(reply, f'Completion requires the packet reply; let the worker answer it, then collect with native: {native}')
    # The worker's log is read before the write lock is taken too.
    tokens = result_tokens(db, get(db, attempt), data.get('native')) if kind == 'result' else None
    # Transport placement is checked before the write lock is taken too, so an unresponsive transport holds no lock.
    # The execution is read once, here, so the attempt keeps the route that decided whether to ask.
    placed = execution = reg_transport = None
    if kind == 'register':
        execution = read_object(data['execution']) if text(data.get('execution')) else None
        route = execution or {}
        reg_transport = worker_transport.for_registration(data, route)
        if route.get('host') == 'antigravity':
            require(route.get('executor_type') == 't3' and reg_transport is not None
                    and reg_transport.name == 't3' and data.get('runtime') == 't3',
                    'Antigravity requires a T3 worker registered with runtime t3')
            require(os.environ.get('ANTIGRAVITY_CONVERSATION_ID'), 'Register from the Antigravity conversation')
        session = data.get('native_session')
        if (data.get('runtime') in ('claude', 'codex', 'pi') and text(session) and Path(session).is_absolute()
                and (os.path.isfile(session) or not (
                    data['runtime'] == 'codex' and session.startswith('/root/')
                    or (reg_transport is not None and reg_transport.capabilities.stamps_packet_attempt)))):
            # An existing file is a session record, and stands for the session it names; a Codex child's agent_path
            # (/root/<task>) is no file. Placement checks may inspect the session, so this comes first.
            data['native_session'] = native_settings.session_id(session, data['runtime'])
        if reg_transport is not None:
            placed = reg_transport.verify_placement(data, execution)
    db.execute('BEGIN IMMEDIATE')
    guarded = kind in ('register', 'submitted', 'accepted') or (data.get('acceptance') or {}).get('decision') == 'accepted'
    with db, run_control.active_guard(Path(state_path(db)).parent.parent / 'autopilot.md', guarded):
        if kind == 'register':
            allowed_fields = registered_fields()
            extra = sorted(set(data) - set(allowed_fields))
            require(not extra, f'Registration takes no {", ".join(extra)}: it takes only {", ".join(allowed_fields)}; the '
                               'lifecycle records the rest itself, findings from the packet')
            require(not any(row['attempt'] == attempt for row in attempts(db)), 'Attempt already registered')
            if data.get('runtime') == 'pi' and text(data.get('native')):
                # A Pi child's session record names its session; a pi-subagents run id is not it.
                named = native_settings.session_id(data['native'], 'pi')
                require(data.setdefault('native_session', named) == named,
                        f"native_session {data['native_session']} is not the session {named} the native record names")
            for key in ('assignment', 'repo', 'worktree', 'head', 'worker', 'native_session', 'runtime'):
                require(text(data.get(key)), f'Registration requires {key}')
            require(data['native_session'] not in host_sessions(),
                    'A host session cannot be its own worker; start a fresh worker and register its native_session')
            for key in ('repo', 'worktree'):
                require(Path(data[key]).is_absolute() and Path(data[key]).is_dir(),
                        f'{key} must be an existing absolute directory')
                data[key] = str(Path(data[key]).resolve())
            require(type(data.get('owned')) is bool, 'Registration requires explicit owned boolean')
            require(execution, 'Registration requires execution, the resolved execution file')
            card = Path(state_path(db)).parent.parent / 'autopilot.md'
            dispatch_assignment = dispatch_state.check(card,
                attempt, execution, data.get('packet') or '', data['worktree'], db=db)
            if dispatch_assignment:
                require(dispatch_assignment['assignment'] == data['assignment']
                        and dispatch_assignment['repo'] == data['repo'], 'Registration differs from the dispatch batch')
            if data['runtime'] == 'codex' and execution.get('native_dispatch'):
                task = native_settings.codex_task_name(attempt)
                # The read-only hook resolves a child only by /root/<task>, so no nested path is registered.
                require(data['native_session'] == f'/root/{task}',
                        f'Codex native attempts need a fresh child; spawn with task_name: {task} '
                        f'and register /root/{task} as native_session')
            settings = execution.get('settings')
            controls = {'model', 'effort', *(reg_transport.extra_setting_keys if reg_transport else ())}
            require(isinstance(settings, dict) and not set(settings) - controls
                    and all(text(value) for value in settings.values()), 'Invalid resolved settings')
            require(text(execution.get('agent')) and execution.get('job') in DEFINITIONS['jobs'],
                    'Resolved execution requires its agent and a known job (resolve with --job)')
            job = DEFINITIONS['jobs'][execution['job']]
            require(job['agent'] == execution['agent'], f'Job {execution["job"]} is done by {job["agent"]}')
            plan_of = planned_of(db, execution['job'])
            command = shlex.join(['python3', str(Path(__file__).resolve()), 'plan', '--state', state_path(db),
                                  '--job', execution['job'], '--assignment', data['assignment']])
            require(plan_of is None or data['assignment'] in plan_of,
                    f'{data["assignment"]} is not in the {execution["job"]} plan; add it: `{command}`')
            packet = Path(data.get('packet') or '')
            require(packet.is_absolute() and packet.is_file(),
                    'Registration requires packet: the absolute path of the assignment text sent to the worker')
            packet_text = packet.read_text(errors='replace')
            named = native_settings.has_attempt(packet_text, attempt)
            # Herdr registration stamps `attempt:` onto a packet that lacks it; T3 and native children require
            # the packet to already name its attempt at registration (even when submitted afterwards).
            require(named or (reg_transport is not None and reg_transport.capabilities.stamps_packet_attempt),
                    f'Registration packet lacks its attempt line; add `attempt: {attempt}` to the packet')
            missing = agent_defs.missing_inputs(job, packet_text)
            require(not missing, f'The {execution["job"]} assignment lacks {", ".join(missing)}; write each as '
                                 f'`name: value` (see {job["path"]})')
            if execution['job'] == 'repair':
                data['findings'] = assigned_findings(db, data['assignment'], agent_defs.input_value(
                    job, packet_text, 'findings'))
            if execution['job'] == 'reproduce':
                named = agent_defs.input_value(job, packet_text, 'findings')
                reproduces = list(dict.fromkeys(filter(None, re.split(r'[\s,]+', named))))
                require(reproduces and not any('/' in name or name.isalpha() and not name.isupper() for name in reproduces),
                        'The reproduce assignment\'s findings: takes only finding IDs, such as F-1, separated by commas or '
                        f'spaces; describe them in the lines below it, not in: {named[:120]}')
            problem = 'needs' in job['inputs'] and needs_problems(packet_text)
            require(not problem, f'The {execution["job"]} assignment {problem}')
            needs = assigned_list(packet_text, 'needs') if 'needs' in job['inputs'] else None
            ticket = (agent_defs.input_value(job, packet_text, 'ticket')
                      if 'ticket' in job['inputs'] else None)
            angle = (agent_defs.input_value(job, packet_text, 'angle')
                     if 'angle' in job['inputs'] else None)
            diff_base = None
            if 'diff_base' in job['inputs']:
                named = agent_defs.input_value(job, packet_text, 'diff_base')
                diff_base = _git_rev_in((named.split() or [''])[0].strip('`'), data['worktree'], data['repo'])
                # A worktree Git cannot read is a gap of its own, reported at collection.
                require(diff_base or not _git_rev(data['worktree'], 'HEAD'), f'The {execution["job"]} assignment\'s diff_base is no commit: {named}; write the '
                                   'commit first, as `diff_base: <commit>`')
            problem = 'skills' in job['inputs'] and skills_problems(packet_text, ticket)
            require(not problem, f'The {execution["job"]} assignment {problem}')
            runtime = execution.get('target_runtime') or (execution.get('host') if execution.get('native_dispatch') else None)
            owns_record = reg_transport is not None and reg_transport.capabilities.owns_session_record
            require(runtime is None or runtime == data['runtime']
                    or (owns_record and data['runtime'] == reg_transport.name),
                    'Runtime conflicts with resolved execution')
            closed = closed_sessions(db)
            require((data['runtime'], data['native_session']) not in closed,
                    'Retired conversation requires a fresh native session')
            for previous in attempts(db):
                same_session = (previous['runtime'] == data['runtime']
                                and previous['native_session'] == data['native_session'])
                same_worker = (previous['worker'] == data['worker']
                               and (previous['runtime'], previous['native_session']) not in closed)
                if same_session or same_worker:
                    require(previous['assignment'] == data['assignment']
                            and previous['repo'] == data['repo']
                            and previous['agent'] == execution['agent'],
                            'A new assignment or agent requires a fresh worker and native session')
                    require(previous['job'] not in job['independent_of'],
                            f'A {execution["job"]} job must be independent of {previous["job"]}: '
                            'this worker already did that job, so start a fresh worker')
                    require(previous.get('result') and previous.get('retained')
                            and not watching(previous) and not pending(db, previous['attempt']),
                            'Same-assignment reuse requires collected result, explicit retention and no live wait')
            # The launch's write scope is requested like model and effort: a record without it stays unverified.
            scope = (execution.get('launch') or {}).get('verify', {})
            # A route that is not a native child starts its own process: one that names no target runtime (a
            # complete executor instance) is judged by the runtime it registers as.
            own_process = execution.get('native_dispatch') is False or (
                execution.get('target_runtime') in TOP_LEVEL and not execution.get('native_dispatch'))
            # A transport that does not control launch argv (e.g. T3) relies on its own runtime mode, not launch flags.
            controls_argv = True if reg_transport is None else reg_transport.capabilities.controls_argv
            require(scope or not own_process or data['runtime'] not in TOP_LEVEL or not controls_argv,
                    f'A route to a {data["runtime"]} worker started as its own process requires its launch controls '
                    '(launch.verify); resolve it again with agent_models.py')
            owner = data.pop('local_owner', None)
            if (owner is not None and data['owned'] and execution.get('backend') and own_process
                    and execution.get('executor_type') == 'bash' and reg_transport is None):
                require(isinstance(owner, dict) and owner.keys() == {'pid', 'stamp'}
                        and type(owner['pid']) is int and 1 < owner['pid'] < 2**31 and text(owner['stamp']),
                        'local_owner requires the local worker pid and its start stamp')
                if owner['pid'] != os.getpid() and capacity.owner_alive(owner) is True:
                    data['local_owner'] = owner
            saved = dict(data, agent=execution['agent'], job=execution['job'], execution_snapshot=execution,
                         requested=dict(scope, **settings, runtime=data['runtime']), verified=False)
            if dispatch_assignment:
                saved['dispatch_assignment'] = dispatch_assignment
                saved['research'] = dispatch_state.read(card, dispatch_state.managed(card))['batch']['research'][attempt]
                saved['main_checkout_baseline'] = main_checkout_baseline(saved['repo'])
                claim = dispatch_state.matching_claim(card, attempt, dispatch_assignment, execution)
                if claim:
                    saved['launch_claim'] = claim
                else:
                    event(db, attempt, 'unclaimed-launch', {'assignment': saved['assignment'],
                          'packet_hash': execution['dispatch']['packet_hash']})
            identity = source_identity.snapshot()
            saved['runtime_source'] = {key: identity[key] for key in ('root', 'digest', 'scope')}
            if needs is not None:
                saved['needs'] = needs
            if ticket is not None:
                saved['ticket'] = ticket
                assign_test_claims(saved, card)
            if angle is not None:
                saved['angle'] = angle
            if execution['job'] == 'reproduce':
                saved['reproduces'] = reproduces
            if diff_base:
                saved['diff_base'] = diff_base
            if placed and reg_transport is not None:
                # Each registered transport stores its own verified placement record under its transport name.
                saved[reg_transport.name] = placed
            if DEFINITIONS['agents'][execution['agent']]['writes'] == 'none':
                saved['worktree_baseline'] = worktree_state(data['worktree'])  # Not in the event: it can be large.
            decision = linked_decision(execution)
            if decision:
                saved['decision'] = decision
            sessions = host_sessions()
            require(sessions or os.environ.get('HERDR_PANE_ID'),
                    f'No host session or Herdr pane: the stop hook holds only the session that registered a worker; '
                    f'export {" or ".join(SESSION_VARIABLES)} (the host does), or register from a Herdr pane (HERDR_PANE_ID)')
            if os.environ.get('HERDR_PANE_ID'):
                # The registering host's pane; the yield hooks hold only that host for this worker.
                saved['orchestrator'] = os.environ['HERDR_PANE_ID']
            if sessions:
                # The registering host session, which decides before the pane; a host started inside another's shell
                # also exports the outer one's, so every exported session is kept.
                saved['sessions'] = sessions
            parent = os.environ.get('PI_SUBAGENT_PARENT_SESSION', '').strip()
            if os.environ.get('PI_SUBAGENT_CHILD') == '1' and parent:
                # Inside a pi-subagents child, whatever host registers, Pi logged the child's launches under the
                # parent; this clears them without holding the parent for a host that answers for itself.
                saved['launch_sessions'] = [parent]
            if 'journal' in data:
                require(text(data['journal']) and Path(data['journal']).is_absolute(),
                        'journal must be an absolute decisions journal path')
            require('premise' not in data or text(data['premise']), 'premise must be a sentence')
            if 'repairs' in data:
                require(text(data['repairs']), 'repairs names the attempt whose work this one repairs')
                require(get(db, data['repairs']).get('result'), 'A repaired attempt must be collected first')
                if fixes_in_chain(db, data['repairs']) >= 2:
                    weighed = census(db)
                    require(text(data.get('premise')),
                            'This repair fixes a fix of a fix; it needs premise: the one assumption the earlier '
                            'fixes shared. Weigh it against this census of collected work per route: '
                            + json.dumps(weighed))
            if execution.get('backend'):
                # A local backend's slot is shared by every workstream on this machine.
                require_url = None
                if dispatch_assignment:
                    _, deny_hosts, _ = dispatch_state.routing_context(card)
                    require_url = dispatch_state.destination_check(deny_hosts)
                capacity.acquire(execution['backend'], execution.get('capacity') or {},
                                 state_path(db), attempt, registering=True, require_url=require_url)
            if not named:
                packet.write_bytes(f'attempt: {attempt}\n'.encode() + packet.read_bytes())
        else:
            saved = get(db, attempt)
            if kind == 'accepted' or (data.get('acceptance') or {}).get('decision') == 'accepted':
                dispatch_state.recheck_research(Path(state_path(db)).parent.parent/'autopilot.md', saved)
            require((saved['runtime'], saved['native_session']) not in closed_sessions(db)
                    or kind in ('ruling', 'accepted', 'declined'), 'Native conversation already closed')
            if kind == 'startup':
                observed = observation['observed']
                snapshot = retain_copy(db, (json.dumps(observation, indent=2) + '\n').encode(), '.json')
                data = dict(data, observed=observed, evidence=[snapshot], native_observation=observation)
                aliases = data.get('model_alias_evidence', [])
                require(isinstance(aliases, list) and all(text(x) for x in aliases), 'Invalid alias evidence')
                require(not aliases or text(observed.get('model')) and text(saved['requested'].get('model')),
                        'Alias evidence requires requested and observed model IDs')
                saved['observed'], saved['startup_evidence'] = observed, data
                if located:
                    # A Claude or Codex native child records its orchestrator's directory, so this only warns.
                    saved['observed_cwd'] = str(Path(located).resolve())
                if elsewhere:
                    # A read-only Pi child working in another checkout is held to that one too.
                    saved.setdefault('checkout_baselines', {})[elsewhere[0]] = elsewhere[1]
                saved['verified'] = not mismatched(saved)
            elif kind == 'submitted':
                require(not gaps(db, saved, 'work'), 'Verify runtime settings and resolve design hold before work')
                require(not saved.get('submitted') and not saved.get('result'),
                        'Prompt already submitted; reconcile rather than duplicate it')
                saved['submitted'] = data
            elif kind == 'reconciled':
                monitor = saved.get('monitor', {})
                require(monitor.get('state') == 'finished' or watching(saved)
                        and process_stamp(monitor['pid']) != monitor['stamp'],
                        'Reconcile only a finished or lost monitor; retire a live wait through its owner')
                require(not wait_running(saved), 'Owned wait is still running; confirm teardown before rearming')
                saved['monitor']['state'] = 'reconciled'
            elif kind == 'result':
                require(data.get('status') in ('completed', 'blocked', 'failed', 'cancelled'), 'Invalid result status')
                require(text(data.get('head')) and text(data.get('report')), 'Result requires head and durable report')
                report = Path(data['report'])
                require(report.is_absolute() and report.is_file(), 'Result report must be an existing absolute file')
                require(not watching(saved) and saved.get('monitor', {}).get('state') != 'finished',
                        'Collect or reconcile the wait before the assignment result')
                if data['status'] == 'completed':
                    require(not gaps(db, saved, 'work') and (saved.get('submitted')
                            or saved['execution_snapshot'].get('native_dispatch')),
                            'Completion requires verified settings, accepted prompt and resolved design hold')
                    require(not unmet_needs(saved, data.get('evidence')), unmet_needs(saved, data.get('evidence')))
                    require(saved['job'] != 'ticket'
                            or not readiness_missing(Path(state_path(db)).parent, attempts(db)),
                            'Under --autofix with E2E planned a ticket result waits for a completed readiness attempt: '
                            'launch and register the verifier, collect it, then record this result again '
                            '(dispatch Setup)')
                require(not saved.get('result'), 'Result already collected; use a new attempt for further work')
                require(report_bytes is not None, 'Result report must be an existing absolute file')
                collected, collected_text = report_bytes, report_text
                if saved.get('findings'):
                    require_settled(saved['findings'], data.get('findings'), saved.get('startup_evidence'),
                                    settled_rows, collected_text)
                saved['result'] = dict(data, report_sha256=hashlib.sha256(collected).hexdigest())
                saved['result'].pop('resolved_head', None)
                if resolved_head:
                    saved['result']['resolved_head'] = resolved_head
                saved['result'].pop('criteria', None)  # Only the collected report says what it judged.
                if data['status'] == 'completed':
                    if not saved.get('check_receipts'):
                        assign_test_claims(saved, Path(state_path(db)).parent.parent / 'autopilot.md')
                    if judged:
                        saved['result']['criteria'] = judged
                    if saved.get('dispatch_assignment') and saved['job'] == 'ticket':
                        saved['result'].update(check_receipts=check_receipts.sealed_receipts(data.get('evidence', [])),
                                               checks_collected_ns=time.time_ns())
                verdict = report_verdict(report, collected_text)
                for key, allowed in (('review_status', ('clean', 'findings', 'incomplete')),
                                     ('documentation_status', ('passed', 'findings', 'incomplete'))):
                    if key in verdict:
                        require(verdict[key] in allowed, f'{key}: {verdict[key]}; allowed: {", ".join(allowed)}; '
                                'correct the report and collect again')
                if verdict:
                    saved['result']['verdict'] = verdict
                if data['status'] == 'completed':
                    missing, change = return_check(saved, report, now, content=collected_text)
                    if refuse_changes and change:
                        raise ValueError(refusal(change))
                    saved['result'].update({'missing_returns': missing} if missing else {},
                                           **({'read_only_changes': change[0]} if change else {}))
                saved['result']['report_copy'] = retain_copy(db, collected, '.md')
                if tokens:
                    saved['result']['tokens'] = tokens
                if data['status'] == 'completed' and autofix_on(db):
                    saved['result']['planned'] = finding_record.to_repair(findings)
                    add_findings(db, saved['result']['planned'])
                    if saved['result']['planned']:
                        event(db, attempt, 'plan-findings',
                              {'job': 'repair', 'findings': list(saved['result']['planned']), 'replace': False})
                started = submitted_at(db, attempt)
                if started:
                    saved['result']['metrics'] = {'worker_seconds': round(time.time() - started, 3)}
            elif kind == 'accepted':
                require(saved.get('result', {}).get('status') == 'completed',
                        'Acceptance requires a collected completed result')
                require(not saved.get('accepted'), 'Attempt already accepted')
                require(not saved.get('declined'), 'Attempt was declined; accept a new attempt instead')
                require(text(data.get('commit')), 'Acceptance requires the integrated commit')
                require(report_intact(saved),
                        'The report changed after collection, so the attempt cannot be accepted; record declined, '
                        'or collect a new attempt')
                require_returned(saved)
                audit_unclaimed(db, saved, accept_unclaimed)
                if saved.get('accept_unclaimed'):
                    data = dict(data, accept_unclaimed=saved['accept_unclaimed'])
                saved['accepted'] = data
            elif kind == 'declined':
                require(saved.get('result', {}).get('status') == 'completed',
                        'Declining requires a collected completed result')
                require(not saved.get('accepted'), 'Attempt already accepted')
                require(not saved.get('declined'), 'Attempt already declined')
                require(text(data.get('reason')), 'Declining requires a reason')
                saved['declined'] = data
            elif kind == 'closed':
                require_closable(db, saved, data.get('acceptance'))
                settle(saved, data.get('acceptance'))
                saved['closed'] = data
            elif kind == 'retain':
                require(saved.get('result') and not watching(saved)
                        and all(r['kind'] == 'hold' for r in pending(db, attempt)),
                        'Collect result and acknowledge receipts before retaining or closing')
                require(report_owed(saved, declining(saved, None)),
                        'Retain an intact report before retaining or closing, or decline the attempt')
                require(text(data.get('next_use')) and text(data.get('reason')),
                        'Retention requires reason and next_use for this assignment')
                saved['retained'] = data
            elif kind == 'hold':
                require(text(data.get('reason')) and text(data.get('brief')), 'Hold requires reason and decision brief')
                require(Path(data['brief']).is_absolute(), 'Decision brief path must be absolute')
                risk = data.get('risk', 'possible-breach')
                require(risk in ('within-agreement', 'possible-breach'), 'Invalid agreement risk')
                existing = hold(db, saved['assignment'])
                require(not existing or existing.get('risk') == 'within-agreement' and risk == 'possible-breach',
                        'Design hold already active; possible breaches cannot be downgraded')
                data['risk'] = risk
                db.execute('INSERT OR REPLACE INTO holds VALUES (?, ?)', (saved['assignment'], json.dumps(data)))
            elif kind == 'ruling':
                held = hold(db, saved['assignment'])
                require(held, 'No design hold to resolve')
                require(Path(held['brief']).is_file(), 'Complete the decision brief before recording the ruling')
                for key in ('authority', 'decision', 'criteria'):
                    require(text(data.get(key)), f'Ruling requires {key}')
                human = data['authority'] in ('human', 'user')
                require(human or held.get('risk') == 'within-agreement' and data['authority'] == 'host',
                        'A possible agreement breach requires a human ruling')
                if held.get('canonical_criteria'):
                    require(data.get('source_kind') == 'user-message' if human else
                            data.get('source_kind') in ('host-investigation', 'phase-decision'),
                            'Ruling source must match the actual authority; backend advice is not a human ruling')
                    criteria = Path(data['criteria'])
                    require(criteria.is_absolute() and criteria.is_file()
                            and str(criteria.resolve()) == held['canonical_criteria'],
                            'Update the held canonical criteria before resuming')
                    source = Path(data.get('ruling_source', ''))
                    require(source.is_absolute() and source.is_file() and source.read_text().strip(),
                            'Ruling requires an existing immutable source file')
                    approval = dict(criteria=str(criteria.resolve()), ruling_source=str(source.resolve()),
                                    criteria_sha256=hashlib.sha256(criteria.read_bytes()).hexdigest(),
                                    ruling_source_sha256=hashlib.sha256(source.read_bytes()).hexdigest())
                    data['approval'] = approval
                    db.execute('INSERT OR REPLACE INTO criteria VALUES (?, ?)',
                               (saved['assignment'], json.dumps(approval)))
                db.execute('DELETE FROM holds WHERE assignment = ?', (saved['assignment'],))
            else:
                raise ValueError('Unknown event kind')
            if kind != 'startup':
                require(isinstance(data.get('evidence'), list) and data['evidence']
                        and all(text(x) for x in data['evidence']), 'Event requires evidence references')
        save(db, saved)
        event_id = event(db, attempt, kind, data,
                         pending=kind in ('result', 'hold') or kind == 'startup' and not saved['verified'])
    journal = None
    if kind == 'register':
        journal = annotate(saved, 'action', actor='worker-lifecycle', disposition='accepted',
                           choice=saved.get('decision', {}).get('choice'),
                           reason=f'Registered attempt {attempt} with the recommended route.')
    elif kind == 'startup' and saved['verified']:
        # The decision journal records model settings; the write scope stays with the attempt.
        requested, observed = ({key: value for key, value in found.items() if key not in SCOPE}
                               for found in (saved['requested'], saved['observed']))
        journal = annotate(saved, 'execution', requested=requested, observed=observed,
                           evidence=data['evidence'], revision=saved['head'],
                           **({'model_alias_evidence': data['model_alias_evidence']}
                              if data.get('model_alias_evidence') else {}))
    elif kind == 'result':
        journal = annotate(saved, 'outcome', status=OUTCOMES[data['status']], revision=data['head'],
                           evidence=[data['report'], *data['evidence']], metrics=saved['result'].get('metrics', {}))
        assessed = assess_wake(db, saved, data['report']) if data['status'] == 'completed' else None
        if assessed:
            journal = dict(journal or {}, **assessed)
    repaired = (attribute(db, data['repairs'], 'repair-round', 1, [f'repair attempt {attempt}'])
                if kind == 'register' and 'repairs' in data else None)
    unrecorded = ledger(db, saved, waiting) if kind in ('result', 'accepted', 'declined', 'closed') else None
    if kind in ('result', 'closed') and saved.get('execution_snapshot', {}).get('backend'):
        try:
            capacity.release(state_path(db), attempt, waiting)
        except (OSError, ValueError, sqlite3.Error):
            pass  # A lease of a finished attempt is reclaimed by the next acquisition.
    # A directory held only to what can be read of it is named even when nothing changed.
    partly = now and [*partly_checked(now['worktree'] or {}),
                      *(os.path.join(checkout, name) for checkout, state in now['checkouts'].items()
                        for name in partly_checked(state or {}))]
    return {'event_id': event_id, 'attempt': attempt, 'verified': saved['verified'],
            **({'partly_checked': partly} if partly else {}),
            **({'journal': journal} if journal else {}), **({'repairs': repaired} if repaired else {}),
            **({'census': weighed} if weighed else {}),
            **({'ledger': unrecorded} if unrecorded else {})}


def stop(process):
    # The new process group belongs to this wait command, not the remote worker.
    for signum in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, signum)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=2)
            if signum == signal.SIGKILL:
                break
        except subprocess.TimeoutExpired:
            continue


def interrupted(signum, frame):
    raise KeyboardInterrupt


def notification(value):
    require(isinstance(value, dict), 'Notification requires an object')
    argv, timeout = value.get('argv'), value.get('timeout')
    require(isinstance(argv, list) and argv and all(text(x) and '\0' not in x for x in argv)
            and argv.count('{receipt}') == 1, 'Notification requires literal argv with one {receipt} argument')
    require(type(timeout) in (int, float) and math.isfinite(timeout) and 0 < timeout <= 45,
            'Notification timeout must be in (0, 45] seconds')
    return dict(argv=argv, timeout=timeout)


def linked_wake(saved, notify):
    """Refuse a notify the orchestrator hands over that cannot wake it for this worker's transport."""
    transport = worker_transport.for_attempt(saved)
    if transport is not None and transport.capabilities.supports_remote_env:
        transport.notify_hint(saved, notify)


def escalate(db, state, attempt, request):
    """Pause dependent work before delivering uncertainty to its decision owner."""
    saved = get(db, attempt)
    if 'notify' in request:
        linked_wake(saved, notification(request['notify']))
    risk = request.get('risk')
    require(risk in ('within-agreement', 'possible-breach'), 'Escalation requires explicit agreement risk')
    criteria = Path(request['criteria'])
    require(criteria.is_absolute() and criteria.is_file() and criteria.read_text().strip(),
            'Escalation requires existing canonical criteria')
    notify = request.get('notify', saved.get('monitor', {}).get('notify'))
    result = record(db, dict(request, kind='hold', attempt=attempt, canonical_criteria=str(criteria.resolve()),
                            **({'notify': notify} if notify else {})))
    if notify:
        result['delivery'] = deliver(db, state, result['event_id'], {})
    return dict(result, risk=risk)


def deliver(db, state, event_id, request):
    """Deliver a durable event; transport acceptance never acknowledges its collection."""
    db.execute('BEGIN IMMEDIATE')
    with db:
        row = db.execute('SELECT attempt, kind, payload, acknowledged FROM events WHERE id = ?', (event_id,)).fetchone()
        require(row and row[1] in ('wait-finished', 'hold'), 'Delivery requires a terminal or escalation receipt')
        attempt, kind, payload, acknowledged = row[0], row[1], json.loads(row[2]), row[3]
        previous = payload.get('delivery', {})
        if acknowledged or previous.get('state') == 'sent':
            return previous or {'state': 'acknowledged'}
        if previous:
            require(request.get('retry') is True and isinstance(request.get('evidence'), list)
                    and request['evidence'] and all(text(x) for x in request['evidence']),
                    'Inspect the same parent and supply retry evidence before redelivery')
            require(previous.get('state') != 'sending' or process_stamp(previous['pid']) != previous['stamp'],
                    'Notification delivery is still owned by a live process')
            require(not wait_running({'monitor': {'wait_pid': previous.get('wait_pid')}}),
                    'Owned notification process is still running; reconcile teardown before retry')
        config = notification(request.get('notify', payload.get('notify')))
        saved = get(db, attempt)
        if 'notify' in request:
            linked_wake(saved, config)
        directory = state.parent / (state.name + '.logs')
        directory.mkdir(mode=0o700, exist_ok=True)
        log = directory / (uuid.uuid4().hex + '.notification.log')
        stamp = process_stamp(os.getpid())
        require(stamp, 'Cannot establish notification process identity')
        intent = dict(state='sending', pid=os.getpid(), stamp=stamp, started_at=time.time(), log=str(log),
                      evidence=request.get('evidence', []))
        payload.update(notify=config, delivery=intent)
        db.execute('UPDATE events SET payload = ? WHERE id = ?', (json.dumps(payload), event_id))
    message = dict(event_id=event_id, kind=kind, attempt=attempt, assignment=saved['assignment'],
                   head=saved['head'], state=str(state), recorded_at=payload['recorded_at'],
                   receipt={key: value for key, value in payload.items() if key not in ('notify', 'delivery')},
                   instruction='Inspect this receipt and the native worker; acknowledge after consuming it. A wait is not an accepted assignment result.')
    argv = [json.dumps(message) if arg == '{receipt}' else arg for arg in config['argv']]
    process, code = None, 2
    previous_handler = signal.signal(signal.SIGTERM, interrupted)
    try:
        with log.open('x') as output:
            process = subprocess.Popen(argv, cwd=saved['worktree'], stdout=output,
                                       stderr=subprocess.STDOUT, start_new_session=True)
            with db:
                # Re-read so a concurrent update to this receipt is kept.
                db.execute('BEGIN IMMEDIATE')
                payload = json.loads(db.execute('SELECT payload FROM events WHERE id = ?', (event_id,)).fetchone()[0])
                payload['delivery']['wait_pid'] = process.pid
                intent['wait_pid'] = process.pid
                db.execute('UPDATE events SET payload = ? WHERE id = ?', (json.dumps(payload), event_id))
            code = process.wait(timeout=config['timeout'])
            code = code if code >= 0 else 128 - code
    except subprocess.TimeoutExpired:
        code = 124
    except KeyboardInterrupt:
        code = 130
    except OSError as error:
        with log.open('a') as output:
            output.write(str(error) + '\n')
    finally:
        if process is not None:
            stop(process)
        signal.signal(signal.SIGTERM, previous_handler)
    with db:
        # Preserve an acknowledgement received while the callback was running.
        payload = json.loads(db.execute('SELECT payload FROM events WHERE id = ?', (event_id,)).fetchone()[0])
        payload['delivery'] = dict(intent, state='sent' if code == 0 else 'failed',
                                   exit_code=code, finished_at=time.time())
        db.execute('UPDATE events SET payload = ? WHERE id = ?', (json.dumps(payload), event_id))
    return payload['delivery']


def channel_proven(db, argv):
    """Whether the latest finished delivery through this exact channel reached the parent."""
    deliveries = []
    for (payload,) in db.execute("SELECT payload FROM events WHERE kind IN ('wait-finished', 'hold', 'channel-check')"):
        payload = json.loads(payload)
        delivery = payload.get('delivery', {})
        if payload.get('notify', {}).get('argv') == argv and delivery.get('state') in ('sent', 'failed'):
            deliveries.append((delivery.get('finished_at', 0), delivery['state']))
    return bool(deliveries) and max(deliveries)[1] == 'sent'


def check_channel(db, state, saved, notify):
    """Send one no-op message through a new wake channel; a failing channel is never armed."""
    directory = state.parent / (state.name + '.logs')
    directory.mkdir(mode=0o700, exist_ok=True)
    log = directory / (uuid.uuid4().hex + '.channel.log')
    message = dict(kind='channel-check', attempt=saved['attempt'], assignment=saved['assignment'], state=str(state),
                   instruction='No action needed: this checks the wake channel before a worker wait starts.')
    argv = [json.dumps(message) if arg == '{receipt}' else arg for arg in notify['argv']]
    process, code = None, 2
    previous_handler = signal.signal(signal.SIGTERM, interrupted)
    try:
        with log.open('x') as output:
            process = subprocess.Popen(argv, cwd=saved['worktree'], stdout=output,
                                       stderr=subprocess.STDOUT, start_new_session=True)
            code = process.wait(timeout=notify['timeout'])
            code = code if code >= 0 else 128 - code
    except subprocess.TimeoutExpired:
        code = 124
    except KeyboardInterrupt:
        code = 130
    except OSError as error:
        with log.open('a') as output:
            output.write(str(error) + '\n')
    finally:
        if process is not None:
            stop(process)
        signal.signal(signal.SIGTERM, previous_handler)
    with db:
        event(db, saved['attempt'], 'channel-check',
              dict(notify=notify, delivery=dict(state='sent' if code == 0 else 'failed', exit_code=code, log=str(log),
                                                finished_at=time.time())))
    require(code == 0, f'Wake channel failed its check (exit {code}; log {log}). It must return once the parent '
                       "accepts the message, without waiting for the parent's turn. Fix it before arming this wait.")


def mismatched(saved):
    """The requested controls that the observed native record contradicts, each with both values."""
    observed = saved.get('observed', {})
    aliases = saved.get('startup_evidence', {}).get('model_alias_evidence')
    return [(key, value, observed.get(key)) for key, value in saved['requested'].items()
            if observed.get(key) != value and not (key == 'model' and aliases)]


def wait_preconditions(db, saved, productive):
    differs = '; '.join(f'{key} requested {value}, observed {"none" if seen is None else seen}'
                        for key, value, seen in mismatched(saved)) if 'observed' in saved else ''
    require(saved.get('verified') and not saved.get('result')
            and (saved['runtime'], saved['native_session']) not in closed_sessions(db),
            'Wait requires a verified, unfinished worker'
            + (f': the native record differs from the launch: {differs}' if differs else ''))
    require(saved.get('monitor', {}).get('state') in (None, 'reconciled'),
            'Wait already owned or awaits reconciliation')
    if productive:
        require(not gaps(db, saved, 'work'), 'Resolve runtime settings and design holds before submission')
        require(not saved.get('submission_requested') and not saved.get('submitted'),
                'Submission already requested; reconcile rather than resubmit')
    else:
        # A native child got its assignment with its spawn; a worker started as its own process gets it by submission.
        require(saved.get('submitted') or saved['execution_snapshot'].get('native_dispatch'),
                'Its submission was not confirmed: record `submitted` with evidence the worker accepted it, or record '
                'its result and register a new attempt' if saved.get('submission_requested') else
                'Wait for submitted work: `submit` its assignment, or record `submitted` with evidence the worker '
                'already has it')


def watch(db, state, attempt, request, *, productive=False):
    argv, timeout = request.get('argv'), request.get('timeout')
    require(isinstance(argv, list) and argv and all(text(x) and '\0' not in x for x in argv), 'Wait requires literal argv')
    require(type(timeout) in (int, float) and math.isfinite(timeout) and 0 < timeout <= 3600,
            'Wait timeout must be in (0, 3600] seconds')
    notify = notification(request['notify']) if 'notify' in request else None
    require(notify or timeout <= 60, 'Waits longer than 60 seconds require an automatic parent notification')
    capture = request.get('capture')
    require(capture is None or isinstance(capture, list) and capture
            and all(text(x) and '\0' not in x for x in capture), 'Capture requires literal argv')
    completion = request.get('completion')
    require(completion is None or not productive and isinstance(completion, list) and completion
            and all(text(x) and '\0' not in x for x in completion),
            'Completion requires literal argv on watch, not submit; submit once, then watch with a completion check')
    if notify:
        # Refuse an invalid wait before sending its parent anything.
        saved = get(db, attempt)
        wait_preconditions(db, saved, productive)
        linked_wake(saved, notify)
        if not channel_proven(db, notify['argv']):
            check_channel(db, state, saved, notify)
    token = uuid.uuid4().hex
    directory = state.parent / (state.name + '.logs')
    directory.mkdir(mode=0o700, exist_ok=True)
    log = directory / (token + '.log')
    db.execute('BEGIN IMMEDIATE')
    with db, run_control.active_guard(Path(state).parent.parent / 'autopilot.md', productive):
        saved = get(db, attempt)
        wait_preconditions(db, saved, productive)
        if productive:
            saved['submission_requested'] = dict(argv=argv, requested_at=time.time())
        stamp = process_stamp(os.getpid())
        require(stamp, 'Cannot establish monitor process identity')
        saved['monitor'] = dict(state='running', token=token, pid=os.getpid(), stamp=stamp, log=str(log))
        if notify:
            saved['monitor']['notify'] = notify
        save(db, saved)
        event(db, attempt, 'wait-started', dict(token=token, argv=argv, timeout=timeout,
                                               **({'completion': completion} if completion else {})))
    process, code, reason = None, 2, 'launch-error'
    watch_transport = worker_transport.for_attempt(saved)
    environ = (watch_transport.watch_env(saved)
               if watch_transport is not None and watch_transport.capabilities.supports_remote_env else None)
    previous_handler = signal.signal(signal.SIGTERM, interrupted)
    try:
        deadline = time.monotonic() + timeout
        with log.open('x') as output:
            while True:
                for command in ([argv, completion] if completion else [argv]):
                    # Take the write lock before spawning, so recording the wait's pid never waits behind another writer.
                    with db, run_control.active_guard(Path(state).parent.parent / 'autopilot.md', productive):
                        db.execute('BEGIN IMMEDIATE')
                        if time.monotonic() >= deadline:
                            raise subprocess.TimeoutExpired(command, timeout)
                        code = 2
                        process = subprocess.Popen(command, cwd=saved['worktree'], stdout=output, env=environ,
                                                   stderr=subprocess.STDOUT, start_new_session=True)
                        saved = get(db, attempt)
                        saved['monitor']['wait_pid'] = process.pid
                        save(db, saved)
                    code = process.wait(timeout=max(0, deadline - time.monotonic()))
                    code = code if code >= 0 else 128 - code
                    stop(process)
                    if code:
                        break
                if not completion or command is not completion or code != 1:
                    break
                time.sleep(min(1, max(0, deadline - time.monotonic())))
            reason = 'settled' if code == 0 else 'completion-error' if command is completion else 'wait-error'
    except subprocess.TimeoutExpired:
        if process is not None:
            stop(process)
        code, reason = 124, 'timeout'
    except KeyboardInterrupt:
        if process is not None:
            stop(process)
        code, reason = 130, 'interrupted'
    except (OSError, ValueError) as error:
        with log.open('a') as output:
            output.write(str(error) + '\n')
    finally:
        if process is not None:
            stop(process)
        signal.signal(signal.SIGTERM, previous_handler)
    with db:
        db.execute('BEGIN IMMEDIATE')
        saved = get(db, attempt)
        saved['monitor']['state'] = 'finished'
        if productive and code == 0:
            # The submit argv is activity-gated (Herdr `agent prompt --wait --until working`; a `t3 thread send`, which
            # answers with the run it started), so success proves acceptance.
            saved['submitted'] = dict(argv=argv, evidence=[str(log)], source='submit')
            event(db, attempt, 'submitted', saved['submitted'])
        save(db, saved)
        receipt = dict(token=token, exit_code=code, reason=reason, log=str(log),
                       **({'notify': notify} if notify else {}))
        event_id = event(db, attempt, 'wait-finished', receipt, pending=True)
    delivery = deliver(db, state, event_id, {}) if notify else None
    if notify and capture:
        # After delivery, so classification never delays the host's wake.
        triage(db, state, saved, event_id, capture)
    return dict(receipt, event_id=event_id, **({'delivery': delivery} if delivery else {})), code


def submit(db, state, attempt, request):
    """Verify native settings and arm a durable wait before invoking productive submission once."""
    run_control.require_active(Path(state).parent.parent / 'autopilot.md')
    saved = get(db, attempt)
    dispatch_state.check(Path(state).parent.parent / 'autopilot.md', attempt,
                         saved['execution_snapshot'], saved['packet'],
                         saved['worktree'], db=db, admitted=True)
    attempt_transport = worker_transport.for_attempt(saved)
    argv_transport = worker_transport.for_submit_argv(request.get('argv'))
    if attempt_transport is not None and argv_transport is not None and argv_transport.name != attempt_transport.name:
        raise ValueError(f'A {attempt_transport.name} worker cannot submit through {argv_transport.name} argv')
    transport = attempt_transport or argv_transport
    if transport is not None:
        request = transport.prepare_submit(saved, request)
    else:
        require('observed' not in request and 'evidence' not in request,
                'submit takes native: the absolute worker session record, not observed or evidence')
    record(db, dict(kind='startup', attempt=attempt, native=request.get('native'),
                    model_alias_evidence=request.get('model_alias_evidence', [])), submitting=True)
    return watch(db, state, attempt, request, productive=True)


RELEASED = 'released: not owned by this orchestrator, its {} is left open'  # Its pane, or its T3 thread.


def retire(db, state, attempt, request):
    """End a native conversation while excluding continuation registration."""
    with registration_retirement_lock(db):
        return retire_worker(db, state, attempt, request)


def retire_worker(db, state, attempt, request):
    """End the attempt's native conversation once it is collected through its registered transport, or record
    release for a worker the orchestrator does not own."""
    saved = get(db, attempt)
    closure = closed_sessions(db).get((saved['runtime'], saved['native_session']))
    if closure:
        return {'attempt': attempt, 'closed': True, 'native_closed_by': closure['attempt'],
                'evidence': closure['closed']['evidence']}
    acceptance = request.get('acceptance')
    transport = worker_transport.for_attempt(saved)
    if not saved['owned']:
        require_closable(db, saved, acceptance)
        released = RELEASED.format(transport.resource_noun if transport is not None else 'pane')
        record(db, dict(kind='closed', attempt=attempt, evidence=[released],
                        **({'acceptance': acceptance} if 'acceptance' in request else {})))
        return {'attempt': attempt, 'closed': True, 'evidence': [released]}
    active_transport = transport or worker_transport.get('herdr')
    event_evidence, returned_evidence = active_transport.retire(
        saved, state, request,
        require_closable=lambda: require_closable(db, saved, acceptance),
        recheck_closable=lambda: require_closable(db, get(db, attempt), acceptance),
        script_path=Path(__file__).resolve(),
    )
    record(db, dict(kind='closed', attempt=attempt, evidence=event_evidence,
                    **({'acceptance': acceptance} if 'acceptance' in request else {})))
    return {'attempt': attempt, 'closed': True, 'evidence': returned_evidence}


def require_closable(db, saved, acceptance):
    """Refuse a closure the lifecycle would not record, whoever asks (retire, collect, `record closed`, the reap): each
    attempt of the conversation collected with its report settled and nothing waiting, and this one's acceptance
    settled."""
    if acceptance and acceptance.get('decision') == 'accepted':
        card = Path(state_path(db)).parent.parent / 'autopilot.md'
        run_control.require_active(card)
        dispatch_state.recheck_research(card, saved)
    final_retirement(db, saved, declining(saved, acceptance))
    settle(dict(saved), acceptance)


def require_ended(db, attempt, acceptance):
    """Refuse a hand-recorded closure while the worker's transport shows it present or cannot confirm its absence."""
    saved = get(db, attempt)
    transport = worker_transport.for_attempt(saved)
    if transport is None:
        return
    script, state = shlex.quote(str(Path(__file__).resolve())), shlex.quote(state_path(db))
    retire_cmd = f'`python3 {script} retire --state {state} --attempt {attempt} --input <request>`'
    require((saved['runtime'], saved['native_session']) not in closed_sessions(db), 'Native conversation already closed')
    require_closable(db, saved, acceptance)
    transport.require_ended(saved, retire_cmd)


def card_state(path):
    """The usable State of the run card at `path`, or {} when it cannot be established."""
    try:
        control = run_control.read(path)
        return state_fields(control['card_text'] if control else path.read_text())
    except (OSError, ValueError):
        return {}


def confirmed(state):
    """Whether the card's user confirmed it: `confirmed:` holds a date and the user's words, not blank or `no` (as the
    template's `no | <date> "<the user's words>"` begins)."""
    return not re.match(r'(no\b|$)', state.get('confirmed', ''), re.I)


def card_sessions(state):
    """The host sessions the card names on `session:`."""
    return [part.strip() for part in state.get('session', '').split(',') if part.strip() not in ('', 'unknown')]


def recorded_sessions(data):
    """The host sessions an attempt's registrar exported; none for a row that is not such a record."""
    if not isinstance(data, dict):
        return []
    listed = data.get('sessions') if isinstance(data.get('sessions'), list) else []
    return [value for value in listed if isinstance(value, str)]


def reap(db, state, include=lambda saved: True, budget=REAP_SECONDS):
    """Close, through `record`, each included attempt whose status is already decided: a collected worker whose Herdr
    pane and recorded tab its server confirms gone, or whose pane it shows holding another conversation, one whose T3
    thread T3 reports settled and archived, one whose Orca worker Orca reports released or gone, and a retained native
    subagent (no Herdr placement, no T3 thread, no Orca worker) of a run
    whose card ended (delivered, delivered-local or merged). Returns what it closed, what it left open for want of its transport's confirmation, and
    what the lifecycle refused to close, with its refusal. It spends `budget` seconds in all, on the transports'
    answers; a locked state or an attempt it did not reach is left for the next stop."""
    deadline = time.monotonic() + budget
    card = state.parent.parent / 'autopilot.md'
    terminal = card_state(card).get('terminal')
    closed, left, refused, done, silent = [], [], [], set(closed_sessions(db)), set()
    for saved in attempts(db):
        key = (saved['runtime'], saved['native_session'])
        # Only the conversation's final attempt closes it, and only once collected: its receipts acknowledged and no
        # wait running, which the host settles first. A user's own worker is no cleanup target.
        if not (include(saved) and saved['owned'] and saved.get('result')) or key in done \
                or conversation(db, saved)[1] != saved['attempt']:
            continue
        if watching(saved) or pending(db, saved['attempt']) or wait_running(saved):
            continue
        if time.monotonic() >= deadline:
            left.append({'attempt': saved['attempt'], 'reason': 'out of time for this stop; left for the next'})
            continue
        transport = worker_transport.for_attempt(saved)
        if transport is not None:
            evidence, gone, why = transport.reap_check(saved, deadline, silent)
        elif saved.get('retained') and terminal in ENDED:
            evidence, gone, why = f'{card}: terminal: {terminal}', True, f'its run card ended {terminal}'
        else:
            continue
        if not gone:
            left.append({'attempt': saved['attempt'], 'reason': evidence})
            continue
        # A completed attempt of a job that needs acceptance is closed with it deferred, not decided here.
        acceptance = ({'acceptance': {'decision': 'deferred', 'reason': f'closed by reap: {why}'}}
                      if unsettled(saved) else {})
        # SQLite's own wait for a lock can overshoot the budget, so no closure waits on one.
        db.execute('PRAGMA busy_timeout = 0')
        try:
            record(db, dict(kind='closed', attempt=saved['attempt'], evidence=[evidence], **acceptance), waiting=0)
        except ValueError as error:
            refused.append({'attempt': saved['attempt'], 'reason': str(error)})
            continue
        except sqlite3.OperationalError as error:
            left.append({'attempt': saved['attempt'], 'reason': str(error)})
            continue
        closed.append({'attempt': saved['attempt'], 'evidence': [evidence]})
        done.add(key)
    return {'closed': closed, 'open': left, 'refused': refused}


def collect(db, state, attempt, request):
    """Persist a checked report and collect its receipts with a required final disposition."""
    disposition = request.get('disposition', {})
    require(isinstance(disposition, dict), 'Collection disposition must be an object')
    require(disposition.get('kind') in ('retire', 'retain'), 'Collection requires retirement or explicit retention')
    saved = get(db, attempt)
    # A transport-placed worker retires through its transport's `retire` path rather than paneless disposition evidence.
    transport = worker_transport.for_attempt(saved)
    paneless = (disposition['kind'] == 'retire' and saved['owned'] and transport is None
                and not any(disposition.get(key) for key in ('session', 'pane')))
    if disposition['kind'] == 'retire':
        require(not paneless or isinstance(disposition.get('evidence'), list) and disposition['evidence']
                and all(text(x) for x in disposition['evidence']),
                'A worker with no Herdr pane (a native subagent) retires on disposition evidence: pass evidence '
                'naming how its closure was confirmed')
    else:
        require(text(disposition.get('reason')) and text(disposition.get('next_use'))
                and isinstance(disposition.get('evidence'), list) and disposition['evidence']
                and all(text(x) for x in disposition['evidence']), 'Retention requires reason, next_use and evidence')
    previous = saved.get('result')
    if previous:
        require_unchanged_main_checkout(saved)
        require(all(previous.get(key) == request.get(key) for key in ('status', 'head', 'report'))
                and report_owed(saved), 'Resume collection with the same checked result and, for a completed one, '
                'its intact report')
        result = {'attempt': attempt, 'already_collected': True}
    else:
        result = record(db, dict(request, kind='result', attempt=attempt), refuse_changes=True)
    with db:
        db.execute("UPDATE events SET acknowledged = 1 WHERE attempt = ? AND kind IN ('wait-finished', 'result')", (attempt,))
    if paneless:
        # No pane to close: the closure rests on the evidence the request gives.
        closure = closed_sessions(db).get((saved['runtime'], saved['native_session']))
        if not closure:
            record(db, dict(kind='closed', attempt=attempt, evidence=disposition['evidence'],
                            **({'acceptance': disposition['acceptance']} if 'acceptance' in disposition else {})))
        final = {'attempt': attempt, 'closed': True, 'evidence': disposition['evidence'],
                 **({'native_closed_by': closure['attempt']} if closure else {})}
    elif disposition['kind'] == 'retire':
        final = retire(db, state, attempt, disposition)
    else:
        final = record(db, dict(disposition, attempt=attempt))
    return {'result': result, 'disposition': final}


def status(db, attempt=None):
    if attempt is not None:
        get(db, attempt)
    result = []
    closed = closed_sessions(db)
    for saved in attempts(db):
        if attempt is not None and saved['attempt'] != attempt:
            continue
        attention = []
        closure = closed.get((saved['runtime'], saved['native_session']))
        if not closure:
            if hold(db, saved['assignment']):
                attention.append('design ruling required')
            if not saved['verified']:
                attention.append('verify runtime settings')
            monitor = saved.get('monitor', {})
            if (monitor.get('state') == 'finished' or watching(saved)
                    and process_stamp(monitor['pid']) != monitor['stamp']):
                attention.append('reconcile wait with native worker and report')
            elif saved.get('submitted') and not saved.get('result') and not watching(saved):
                attention.append('arm independent wait or collect native result')
            if saved.get('result') and not saved.get('retained'):
                attention.append('close owned worker or record same-assignment retention')
        if saved.get('acceptance_deferred') and unsettled(saved):
            attention.append('record acceptance or decline')
        if unresolved_launch_claim(saved):
            attention.append('unclaimed-launch')
        if any(row['payload'].get('notify') and row['payload'].get('delivery', {}).get('state') != 'sent'
               for row in pending(db, saved['attempt'])):
            attention.append('inspect parent and recover pending notification')
        summary_keys = ('attempt', 'assignment', 'agent', 'job', 'worker', 'native_session',
                        *worker_transport.names(), 'head', 'requested', 'observed', 'observed_cwd', 'verified',
                        'monitor', 'result', 'accepted', 'declined', 'acceptance_deferred', 'retained', 'closed',
                        'premise', 'findings', 'launch_claim', 'accept_unclaimed')
        summary = {key: saved[key] for key in summary_keys if key in saved}
        if saved.get('observed_cwd') and native_settings.outside(saved['observed_cwd'], saved['worktree'],
                                                                 saved['runtime']):
            summary['warnings'] = [f"the native record puts the worker in {saved['observed_cwd']}, outside its "
                                   f"registered worktree {saved['worktree']}"]
        result.append(dict(summary, attention=attention,
                           **({'native_closed_by': closure['attempt']} if closure else {})))
    active_holds = [dict(json.loads(row[1]), assignment=row[0])
                    for row in db.execute('SELECT assignment, data FROM holds ORDER BY assignment')
                    if attempt is None or row[0] == get(db, attempt)['assignment']]
    missing = yield_gaps(db)
    return {'attempts': result, 'pending': pending(db, attempt), 'holds': active_holds,
            'yield': {'complete': not missing, 'missing': missing}}


def main(*, reap_budget=REAP_SECONDS):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('record', 'watch', 'submit', 'collect', 'retire', 'deliver', 'escalate',
                                           'status', 'ack', 'gate', 'attribute', 'plan', 'reap', 'findings'))
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--input', type=Path, help='absolute lifecycle request JSON')
    parser.add_argument('--attempt')
    parser.add_argument('--event-id', type=int)
    parser.add_argument('--stage', choices=('work', 'accept', 'yield'))
    parser.add_argument('--revision')
    parser.add_argument('--risk', choices=('within-agreement', 'possible-breach'))
    parser.add_argument('--criteria')
    parser.add_argument('--brief')
    parser.add_argument('--reason')
    parser.add_argument('--accept-unclaimed', metavar='REASON', help='record accepted: audit acceptance without a launch claim')
    parser.add_argument('--evidence', action='append', default=[])
    parser.add_argument('--kind', choices=tuple(ATTRIBUTIONS), help='attribute: the quality signal')
    parser.add_argument('--count', type=int, default=1, help='attribute: how many of that signal')
    parser.add_argument('--severity', choices=SEVERITIES, help='attribute: how serious a review-defect is')
    parser.add_argument('--incident-id', help='attribute: stable ID for retries and later feedback links')
    parser.add_argument('--failure-class')
    parser.add_argument('--owner', help='owning contract reference')
    parser.add_argument('--check', help='check that catches this failure class')
    parser.add_argument('--negative-control', help='evidence that a broken variant fails the check')
    parser.add_argument('--job', help='plan: the job whose assignments are planned')
    parser.add_argument('--assignment', action='append', default=[], help='plan: one planned assignment, repeated')
    parser.add_argument('--finding', action='append', default=[],
                        help='plan: one confirmed finding the repair job must repair, repeated')
    parser.add_argument('--replace', action='store_true', help='plan: the assignments or findings are the whole plan')
    parser.add_argument('--session', help='reap: only the attempts this host session registered')
    args = parser.parse_args()
    if args.accept_unclaimed is not None and (args.action != 'record' or not text(args.accept_unclaimed)):
        parser.error('--accept-unclaimed requires record accepted and a nonblank reason')
    try:
        with closing(connect(args.state)) as db, db:
            code = 0
            if args.action in ('record', 'watch', 'submit', 'collect', 'retire', 'deliver', 'escalate'):
                if args.action == 'escalate' and not args.input:
                    data = dict(risk=args.risk, criteria=args.criteria, brief=args.brief,
                                reason=args.reason, evidence=args.evidence)
                else:
                    require(args.input, 'This operation requires --input')
                    data = read_object(args.input)
                if args.action == 'record':
                    require(args.accept_unclaimed is None or data.get('kind') == 'accepted',
                            '--accept-unclaimed requires record accepted and a nonblank reason')
                    if data.get('kind') == 'closed' and text(data.get('attempt')):
                        require_ended(db, data['attempt'], data.get('acceptance'))
                    result = record(db, data, accept_unclaimed=args.accept_unclaimed)
                elif args.action == 'deliver':
                    require(args.event_id is not None, 'Delivery requires --event-id')
                    result = deliver(db, args.state, args.event_id, data)
                    code = int(result.get('state') == 'failed')
                elif args.action == 'escalate':
                    require(text(args.attempt), 'Escalation requires --attempt')
                    result = escalate(db, args.state, args.attempt, data)
                elif args.action in ('collect', 'retire'):
                    require(text(args.attempt), 'Collection/retirement requires --attempt')
                    operation = collect if args.action == 'collect' else retire
                    result = operation(db, args.state, args.attempt, data)
                else:
                    require(text(args.attempt), 'Watch/submit requires --attempt')
                    operation = submit if args.action == 'submit' else watch
                    result, code = operation(db, args.state, args.attempt, data)
            elif args.action == 'status':
                result = status(db, args.attempt)
            elif args.action == 'findings':
                result = finding_totals(db)
            elif args.action == 'reap':
                result = reap(db, args.state, lambda saved: not args.session
                              or args.session in recorded_sessions(saved), budget=reap_budget)
            elif args.action == 'plan':
                require(not (args.assignment and args.finding), 'Plan takes --assignment or --finding, not both')
                # A repair plan replaced with nothing is emptied: repairs the user called off.
                emptied = args.job == 'repair' and args.replace and not args.assignment
                result = (plan_findings(db, args.job, args.finding, args.replace) if args.finding or emptied
                          else plan(db, args.job, args.assignment, args.replace))
            elif args.action == 'attribute':
                require(text(args.attempt) and args.kind, 'Attribution requires --attempt and --kind')
                result = attribute(db, args.attempt, args.kind, args.count, args.evidence, args.incident_id,
                                   {key: getattr(args, key) for key in ('failure_class', 'owner', 'check', 'negative_control')
                                    if getattr(args, key)}, args.severity)
            elif args.action == 'ack':
                require(args.event_id is not None, 'Ack requires --event-id')
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT payload FROM events WHERE id = ?', (args.event_id,)).fetchone()
                require(row, 'Unknown receipt')
                payload = json.loads(row[0])
                payload.setdefault('acknowledged_at', time.time())
                db.execute('UPDATE events SET acknowledged = 1, payload = ? WHERE id = ?',
                           (json.dumps(payload), args.event_id))
                result = {'acknowledged': args.event_id}
            else:
                require(args.stage == 'yield' or text(args.attempt) and args.stage,
                        'Gate requires --stage, and --attempt for work or accept')
                missing = (yield_gaps(db) if args.stage == 'yield'
                           else gaps(db, get(db, args.attempt), args.stage, args.revision))
                result = {'complete': not missing, 'missing': missing}
                code = int(bool(missing))
            print(json.dumps(result, indent=2))
        return code
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError) as error:
        parser.exit(2, f'{error}\n')


if __name__ == '__main__':
    raise SystemExit(main())

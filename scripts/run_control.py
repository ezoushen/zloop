#!/usr/bin/env python3
"""Record supported run-control transitions; legacy cards require explicit adoption."""
import argparse
from contextlib import contextmanager
import datetime
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import front_matter  # noqa: E402
import external_authorization  # noqa: E402
import human_intent  # noqa: E402
import native_settings  # noqa: E402
import pr_safety  # noqa: E402
import pre_grant  # noqa: E402
import state_files  # noqa: E402

ENDED = ('delivered', 'delivered-local', 'merged')
PAUSED = ('waiting-on-user', 'paused-allowance', 'paused-by-user', 'blocked')
TERMINAL_STATES = ENDED + PAUSED
DISPATCH_POLICY = dict(version=1, routing='configured', scheduling='independent-ready',
                       isolation='worktree-per-writer', integration='single-owner', max_live=8)
CARD_NAME = 'autopilot.md'
HANDOFF_NAME = 'handoff.json'
HANDOFF_PATH = re.compile(r'autopilot\.md|alignment\.md|ledger\.md|issues/[^/]+\.md|reports/(?:[^/]+/)*[^/]+')
HANDOFF_TRANSIENT = re.compile(r'[^/]*\.lock|[^/]*-shm|\.[^/]*\.tmp')  # Lock, SQLite shared-memory, write_atomic staging.
CONTROL_NAME = state_files.CONTROL_NAME
NATIVE_RUNTIMES = tuple(native_settings.HOST_SESSIONS)
SESSION_VARIABLES = tuple(native_settings.HOST_SESSIONS.values())


def location(card):
    return Path(card).with_name(CONTROL_NAME)


def cards(repo):
    """Find both managed and legacy cards, including an absent managed projection."""
    projections = repo.glob(f'.scratch/*/{CARD_NAME}')
    records = repo.glob(f'.scratch/*/{CONTROL_NAME}')
    return sorted(set(projections) | {path.with_name(CARD_NAME) for path in records})


def present(card):
    return Path(card).exists() or location(card).exists()


def review_fields(workstream):
    report = workstream / 'reports' / 'spec-review.md'
    return (front_matter.parse(report.read_text()) or {}) if report.is_file() else None


def workstream_branch(workstream, review=None):
    """Return the reviewed branch override or the workstream's default feature branch."""
    if review is None:
        review = review_fields(workstream) or {}
    branch = review.get('workstream_branch')
    return branch if branch not in (None, '', []) else f'feat/{workstream.name}'


def digest(text):
    """Hash UTF-8 text, including any original bytes preserved by surrogateescape."""
    return state_files.digest(text.encode(errors='surrogateescape'))


def sessions(text):
    return [part.strip() for part in state_files.state_fields(text).get('session', '').split(',') if part.strip()]


def fields(text, updates):
    """Replace only State fields, adding a missing field in that section."""
    match = re.search(r'^## State[ \t]*\n.*?(?=^## |\Z)', text, re.M | re.S)
    if not match:
        raise ValueError('Card has no State section')
    section = match[0]
    for key, value in updates.items():
        if '\n' in str(value):
            raise ValueError('State values must fit one line')
        line = f'{key}: {value}'.rstrip()
        if re.search(rf'^{re.escape(key)}:', section, re.M):
            section = re.sub(rf'^{re.escape(key)}:.*$', lambda _: line, section, count=1, flags=re.M)
        else:
            section = section.rstrip() + '\n' + line + '\n'
    return text[:match.start()] + section + text[match.end():]


def canonical(card):
    """Read validated canonical data without treating a diverged view as authoritative."""
    return _canonical(card, diagnostic=False)[0]


def diagnostic_canonical(card):
    """Read canonical data and State fields for attributing holds only, preserving structural checks."""
    return _canonical(card, diagnostic=True)


def _canonical(card, *, diagnostic):
    state = json.loads(location(card).read_text())
    if (not isinstance(state, dict) or state.get('schema') != 1 or not isinstance(state.get('events'), list)
            or not state['events'] or not all(isinstance(event, dict) for event in state['events'])
            or type(state.get('revision')) is not int or state['revision'] < 1
            or type(state.get('allow_resume')) is not bool or not isinstance(state.get('run_id'), str)
            or type(state.get('created_at')) not in (int, float) or not math.isfinite(state['created_at'])):
        raise ValueError('Unreadable managed control record; reconcile it before continuing')
    text = state.get('card_text')
    if not isinstance(text, str):
        raise ValueError('Unreadable canonical card view')
    try:
        fields = state_files.state_fields(text)
        authority_error = None
    except state_files.InvalidAuthority as error:
        fields = state_files.state_fields(text, validate_authority=False, diagnostic=True)
        authority_error = error
    if fields.get('control') != state['run_id']:
        raise ValueError('Unreadable canonical card view')
    if 'pending_view' in state and (not isinstance(state['pending_view'], str)
                                   or not re.fullmatch(r'[0-9a-f]{64}', state['pending_view'])):
        raise ValueError('Unreadable pending card projection')
    if authority_error is not None and not diagnostic:
        raise authority_error
    return state, fields


def observed(card, *, errors='strict'):
    """Read the exact Markdown bytes as UTF-8, or None when the projection is absent."""
    try:
        return Path(card).read_bytes().decode(errors=errors)
    except FileNotFoundError:
        return None


def projects(state, text):
    return (text is None or text == state['card_text']
            or ('pending_view' in state and digest(text) == state['pending_view']))


def read(card):
    """Read the canonical projection without modifying files, refusing unrelated view edits."""
    card = Path(card)
    try:
        state = canonical(card)
    except FileNotFoundError:
        text = card.read_text()
        if state_files.state_fields(text).get('control'):
            raise ValueError('Managed control record is missing; reconcile it before continuing')
        return None
    if not projects(state, observed(card, errors='surrogateescape')):
        state = canonical(card)
        if projects(state, observed(card, errors='surrogateescape')):
            return state
        raise ValueError('Run card and control record diverged; reconcile the saved transition and manual edits')
    return state


def write_control(card, state):
    state_files.write_atomic(location(card), json.dumps(state, indent=2) + '\n', mode=0o600)


def recover(card, state):
    """Finish publishing a known projection while holding the card's lock."""
    text = observed(card, errors='surrogateescape')
    if not projects(state, text):
        raise ValueError('Run card and control record diverged; reconcile the saved transition and manual edits')
    if text != state['card_text']:
        values = state_files.state_fields(state['card_text'])
        if values.get('terminal') in ENDED:
            if problem := local_delivery_problem(card, values, values['terminal'], values.get('evidence')):
                raise ValueError(problem)
        state_files.write_atomic(Path(card), state['card_text'])
    if 'pending_view' in state:
        del state['pending_view']
        write_control(card, state)


def save(card, state, previous):
    """Commit authority first, then publish its view with a recoverable predecessor."""
    if previous != state['card_text']:
        state['pending_view'] = digest(previous)
    write_control(card, state)
    recover(card, state)


def restore_view(card, expected_view, reference, request_id):
    """Explicitly restore the reviewed canonical view, preserving the displaced manual view."""
    card = Path(card)
    if not reference or not request_id:
        raise ValueError('View reconciliation requires its review reference and request ID')
    with state_files.locked(card):
        state = canonical(card)
        text = observed(card, errors='surrogateescape')
        previous = next((e for e in state['events'] if e['id'] == request_id), None)
        if previous and (previous.get('view_hash'), previous.get('reference')) != (expected_view, reference):
            raise ValueError('Reconciliation request ID already names different input')
        current_hash = digest(text) if text is not None else None
        if previous:
            if not projects(state, text) or (text not in (None, state['card_text']) and current_hash != expected_view):
                raise ValueError('Manual view changed; review it again before reconciliation')
            recover(card, state)
            return state
        if text is None or current_hash != expected_view:
            raise ValueError('Manual view changed; review it again before reconciliation')
        state['revision'] += 1
        state['events'].append(dict(id=request_id, actor='host', reference=reference, view_hash=expected_view,
                                    displaced_view=text, at=time.time()))
        save(card, state, text)
        return state


def handoff_revision(card):
    """The workstream's revision: `control:<n>` of a managed run's record, else (a legacy card, which has none)
    `card:<SHA-256 of the card's bytes>`."""
    state = read(card)
    return f"control:{state['revision']}" if state else 'card:' + state_files.digest(Path(card).read_bytes())


def handoff_inventory(card):
    """Digest of each handoff file's exact bytes by workstream-relative path: the card, `ledger.md`, `issues/*.md`
    and every file under `reports/` of any extension (machine state, receipts, the worker database and its WAL), but
    not lock, SQLite shared-memory or atomic-write staging files. The manifest is never listed. A symlink anywhere in
    that scope is refused. Pack while writers are idle."""
    root = Path(card).parent
    if Path(card).name != CARD_NAME:
        raise ValueError(f'Handoff needs the workstream card {CARD_NAME}')

    def raise_listing_error(error):
        raise error

    paths = [CARD_NAME, 'ledger.md', 'alignment.md']
    for directory in ('issues', 'reports'):
        directory_path = root / directory
        try:
            mode = directory_path.lstat().st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(mode):
            raise ValueError(f'Handoff refuses a symlink: {directory}')
        if directory == 'issues':
            paths += [f'issues/{ticket.name}' for ticket in directory_path.iterdir()
                      if ticket.name.endswith('.md')]
            continue
        for folder, names, files in os.walk(directory_path, onerror=raise_listing_error):
            relative = Path(folder).relative_to(root)
            paths += [str(relative / name) for name in files if not HANDOFF_TRANSIENT.fullmatch(name)]
            paths += [str(relative / name) for name in names if (Path(folder) / name).is_symlink()]
    inventory = {}
    for path in sorted(paths):
        if (root / path).is_symlink() or any((root / parent).is_symlink() for parent in Path(path).parents):
            raise ValueError(f'Handoff refuses a symlink: {path}')
        try:
            mode = (root / path).stat().st_mode
        except FileNotFoundError:
            if path in (CARD_NAME, 'ledger.md', 'alignment.md'):
                continue
            raise
        if stat.S_ISREG(mode):
            inventory[path] = state_files.digest((root / path).read_bytes())
    return inventory


def card_fields(card):
    if not present(card):
        return {}
    state = read(card)
    return state_files.state_fields(state['card_text'] if state else card.read_text())


def alignment_required(card):
    return card_fields(card).get('phase') in ('refine','dispatch','pr')


def pack_handoff(card):
    """Write `handoff.json` beside the card, recording the revision and the exact-byte digests, and return it."""
    if alignment_required(card) and not card.with_name('alignment.md').is_file():
        raise ValueError('Restore alignment.md before handoff')
    manifest = dict(schema=1, revision=handoff_revision(card),
                    files=[dict(path=path, sha256=sha) for path, sha in handoff_inventory(card).items()])
    state_files.write_atomic(Path(card).with_name(HANDOFF_NAME), json.dumps(manifest, indent=2) + '\n')
    return manifest


def verify_handoff(card):
    """Compare the workstream with its `handoff.json`: ok only when the revision matches and no file is changed,
    missing or extra. A deleted legacy card is missing and stale (a managed card's revision comes from its control
    record, so a deleted one is only missing). A manifest the handoff schema refuses, or a path outside
    the handoff scope, is an invalid manifest."""
    try:
        manifest = json.loads(Path(card).with_name(HANDOFF_NAME).read_bytes())
        recorded = {entry['path']: entry['sha256'] for entry in manifest['files']}
        valid = (type(manifest['schema']) is int and manifest['schema'] == 1 and isinstance(manifest['revision'], str)
                 and len(recorded) == len(manifest['files'])
                 and all(HANDOFF_PATH.fullmatch(path) and not {'.', '..'} & set(path.split('/'))
                         and not HANDOFF_TRANSIENT.fullmatch(path.rpartition('/')[2])
                         and re.fullmatch('[0-9a-f]{64}', sha) for path, sha in recorded.items()))
        human_intent.validate_schema(manifest, 'handoff')
        if alignment_required(card) and 'alignment.md' not in recorded:
            valid = False
    except (TypeError, KeyError, ValueError):
        valid = False
    if not valid:
        raise ValueError('Invalid handoff manifest')
    actual = handoff_inventory(card)
    try:
        revision = handoff_revision(card)
    except FileNotFoundError:
        revision = None  # A deleted legacy card has no revision; the inventory reports it missing.
    result = dict(stale=manifest['revision'] != revision,
                  changed=sorted(path for path in actual if path in recorded and actual[path] != recorded[path]),
                  missing=sorted(set(recorded) - set(actual)), extra=sorted(set(actual) - set(recorded)))
    return dict(ok=not any(result.values()), **result)


def owed_phase(terminal):
    """The delivery phase a run that ends as `terminal` must meet. A merge settles what its PR listed as unproven."""
    return 'publication' if terminal == 'merged' else 'completion'


def binds_here(values):
    """Whether the card with these State fields binds a session or T3 conversation this shell exports."""
    here = {os.environ.get(variable) for variable in (*SESSION_VARIABLES, 'T3CODE_THREAD_ID')}
    held = {part.strip() for part in values.get('session', '').split(',')} | {values.get('intent-thread')}
    return bool((here & held) - {None, ''})


def timed_problem(values):
    """Why `--timed` cannot resume the run whose State fields these are, or None."""
    if values.get('terminal') != 'paused-allowance':
        return f"--timed: the run is {values.get('terminal') or 'active'}, not paused-allowance"
    if not values.get('timer'):
        return '--timed: the card records no `timer:`'
    if not binds_here(values):
        return '--timed: the card does not bind this session; resume from one it binds'


def unbound_local_end(values):
    """Why this shell cannot end the run locally on its grant, or None. An end already recorded is not judged again, and
    a grant that does not list local delivery leaves it to the confirmation receipt."""
    listed = 'local-delivery' in [action.strip() for action in values.get('grant', '').split(',')]
    if listed and values.get('terminal') != 'delivered-local' and not binds_here(values):
        reopen = ('after `resume --grant` or a typed `autopilot --take-over` there'
                  if values.get('control') else 'after a typed `autopilot --take-over` there')
        return ('a session the card does not bind cannot deliver locally on its grant: deliver from a session it binds '
                f'(if the run has ended, {reopen}), or bind this one with a take-over the owner approves through '
                '`--authorize`')


def local_delivery_problem(card, values, terminal, evidence):
    """Recheck every delivery, including legacy projections without a route probe."""
    if terminal == 'delivered-local' and values.get('delivery') == 'pr-only':
        return 'PR-only delivery requires a pull request'
    if problem := state_files.local_problem(card, values, terminal):
        return problem
    if terminal in ENDED:
        return delivery_problem(card, evidence if terminal == 'delivered-local' else None,
                                completion=owed_phase(terminal) == 'completion')


def delivery_problem(card, evidence=None, *, completion=False):
    args = [sys.executable, '-B', str(Path(__file__).with_name('next_tickets.py')),
            '--repo', str(card.resolve().parents[2]), card.parent.name, '--delivery']
    if completion:
        args.append('--completion')
    if evidence is not None:
        args.append('--local-evidence=' + evidence)
    try:
        subprocess.run(args, check=True, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        failed = ('local delivery verification failed, check --local-evidence' if evidence is not None
                  else 'delivery verification failed')
        return f"{failed}: {'; '.join((getattr(error, 'stderr', None) or str(error)).splitlines())}"


def adopt(card, reference, allow_resume=False):
    """Explicitly adopt a confirmed card; this does not grant new actions or hook trust."""
    card = Path(card)
    if not reference.strip():
        raise ValueError('Adoption requires the confirmation reference')
    with state_files.locked(card):
        if existing := read(card):
            recover(card, existing)
            if 'dispatch_policy' not in existing:
                existing['dispatch_policy'] = dict(DISPATCH_POLICY)
                existing['revision'] += 1
                existing['events'].append(dict(id='dispatch-policy-v1', actor='host',
                    source={'kind': 'confirmation', 'reference': reference}, at=time.time()))
                save(card, existing, existing['card_text'])
            return existing
        before = observed(card)
        if before is None:
            raise FileNotFoundError(card)
        text = before.replace('\r\n', '\n').replace('\r', '\n')
        values = state_files.state_fields(text)
        if re.match(r'no\b|$', values.get('confirmed', ''), re.I):
            raise ValueError('Only a confirmed card can be adopted')
        if problem := local_delivery_problem(card, values, values.get('terminal'), values.get('evidence')):
            raise ValueError(problem)
        if values.get('auto-merge') == 'yes':
            pr_safety.require_merge_authority(values)
            raise human_intent.WaitingOnUser('an older run card cannot supply a verified merge grant')
        now, run = time.time(), uuid.uuid4().hex
        state = dict(schema=1, run_id=run, revision=1, created_at=now, allow_resume=bool(allow_resume),
                     dispatch_policy=dict(DISPATCH_POLICY),
                     card_text=fields(text, {'control': run}),
                     events=[dict(id='adopt', actor='host', source={'kind': 'confirmation', 'reference': reference},
                                  terminal=values.get('terminal', ''), at=now)])
        save(card, state, before)
        return state


# T3 sends a Pi skill the user typed as `$<name>`.
PREFIX = r'(?:[$/]zloop:|/skill:|@|\$)'
TAGGED_COMMAND = re.compile(r'<command-message>zloop:autopilot</command-message>\s*<command-name>/zloop:autopilot'
                            r'</command-name>\s*<command-args>(?P<args>[^<>]*)</command-args>')
# Pi stores a typed skill command as the skill's own text in a block, then what the user typed after its name.
EXPANDED_COMMAND = re.compile(r'<skill name="autopilot" location="[^"\n]*">\n.*?\n</skill>\n\n(?P<args>.*)', re.S)
AGY_REQUEST = re.compile(r'<USER_REQUEST>\n(.*?)\n</USER_REQUEST>'
                         r'(?:\n<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>)?'
                         r'(?:\n<USER_SETTINGS_CHANGE>.*?</USER_SETTINGS_CHANGE>)?', re.S)
# What Claude's record sets on a user row the host wrote itself, beside an `origin` of any kind but a human's, and how
# T3 marks a message it delivered for an agent or a tool: neither is the user typing.
CLAUDE_HOST_ROWS = ('isMeta', 'isCompactSummary', 'sourceToolUseID')
T3_DELIVERED = '[T3 Code: '
AUTOPILOT = re.compile(PREFIX + r'?autopilot(?:\s.*)?', re.S)
PAUSE = re.compile(PREFIX + r'?autopilot\s+--pause')
# What `zloop_wake` in hosts/pi/bootstrap.ts appends to each message it types into the session.
WAKE_MARK = ' [zloop_wake]'
LEVELS = ('low', 'medium', 'high', 'xhigh', 'max')
OPTIONS = r'(?:\s+(?:--auto-merge|--(?:dispatch-|review-)?effort\s+(?:' + '|'.join(LEVELS) + ')))*'
TAKE_OVER = re.compile(r'(?P<prefix>' + PREFIX + r')?autopilot\s+--take-over(?P<options>' + OPTIONS
                       + r')(?P<words>\s+(?!\s|--).*)?', re.S)
START = re.compile(PREFIX + r'autopilot(?P<before>' + OPTIONS + r')\s+(?!\s|--).*?(?P<after>' + OPTIONS + ')', re.S)


def take_over_flags(text):
    """Flags of a typed autopilot command that takes a run over or grants its merge, None for any other text; a
    take-over's level flags are each followed by their level, one of LEVELS. Words
    after a take-over's flags are the user's instructions and need the skill's prefix before the name. A command that
    starts a run carries only `--auto-merge`, typed before or after its goal: the goal's own words are never flags."""
    take_over = TAKE_OVER.fullmatch(text)
    if take_over and (take_over['prefix'] or not take_over['words']):
        return ['--take-over', *take_over['options'].split()]
    start = START.fullmatch(text)
    return ['--auto-merge'] if start and '--auto-merge' in (start['before'] + start['after']).split() else None


def effort_levels(flags):
    """The dispatch and review levels `take_over_flags`' flags set, None for a step they leave alone: a split flag
    overrides `--effort` for its own step."""
    given = {flag: level for flag, level in zip(flags, flags[1:]) if flag.endswith('effort')}
    return tuple(given.get(f'--{step}-effort', given.get('--effort')) for step in ('dispatch', 'review'))


def user_messages(path, runtime, sessions):
    """The rows a host's own conversation record files under the user, newest first: each with its session, row id,
    the reference that locates it, stripped text and time. The record is one of a session among `sessions`; a
    sub-agent's rows and another session's are left out, and so is a row the host flags as not typed by the user,
    such as a hook's feedback, a task notification or a compaction summary. A row of another role is skipped
    unread. Neither is the message an agent launched this session's T3 thread with: T3 does
    not mark it, but gives such a thread an ID that starts with `mcp:`."""
    launched = os.environ.get('T3CODE_THREAD_ID', '').startswith('mcp:')
    oldest = None
    for row in recorded_messages(path, runtime, sessions):
        if oldest:
            yield oldest
        oldest = row
    if oldest and not (launched and oldest['session'] in {os.environ.get(variable) for variable in SESSION_VARIABLES}):
        yield oldest


def antigravity_client():
    """Whether this is an Antigravity session that T3 or another client hosts. The standalone CLI keeps its
    conversations in a directory of its own."""
    home = os.environ.get('ANTIGRAVITY_APP_DATA_DIR')
    hosted = os.environ.get('T3CODE_CLI_PATH') or os.environ.get('T3CODE_THREAD_ID')
    return bool(home and Path(home).name != 'antigravity-cli'
                or hosted and (home or os.environ.get('ANTIGRAVITY_CONVERSATION_ID')))


def reported_pause(reference, values):
    """The pause a client-hosted Antigravity session of this run passes on: its record cannot prove who sent it, and
    stopping needs no proof. Resuming still does. Whichever session can act on the card's grant can report one."""
    if not antigravity_client():
        raise ValueError('User transition needs --native and --runtime')
    if not binds_here(values):
        session = os.environ.get('ANTIGRAVITY_CONVERSATION_ID') or 'ANTIGRAVITY_CONVERSATION_ID is missing'
        raise ValueError(f'the card binds neither this conversation ({session}) nor its T3 thread: pause the run from '
                         'a session it binds')
    if not reference:
        raise ValueError("this session's record cannot prove the user's pause: pass their words as --source, without "
                         '--native and --runtime')
    words = ' '.join(reference.split())  # The card keeps it on one line.
    return {'kind': 'reported', 'words': words, 'reference': f'unproven, reported by the session: {words}'}


def antigravity_messages(path, sessions):
    """Antigravity identifies the conversation by the full transcript's path, not in its JSONL rows. Only the
    standalone CLI's record is proof: another client, such as T3, sends its own and other agents' messages as the
    user's and marks only some of them."""
    session = os.environ.get('ANTIGRAVITY_CONVERSATION_ID')
    home = os.environ.get('ANTIGRAVITY_APP_DATA_DIR')
    if antigravity_client():
        if human_intent.t3_credential():
            raise human_intent.WaitingOnUser(
                "T3 hosts this Antigravity session, so omit --native and --runtime and let T3's own "
                "readback prove the user's decision (or for a pause pass their words as --source)")
        raise human_intent.WaitingOnUser(
            "T3 or another client hosts this Antigravity session, and its record does not say who sent a message, so "
            "none here proves the user's decision: use --authorize, or for a pause pass their "
            "words as --source in place of --native and --runtime")
    if (not home or not session or session not in sessions
            or os.environ.get('ANTIGRAVITY_ROOT_CONVERSATION_ID', session) != session
            or path != Path(home).resolve() / 'brain' / session / '.system_generated/logs/transcript_full.jsonl'):
        raise ValueError('Control source is not the bound Antigravity conversation')
    for line in reversed(path.read_text().split('\n')):
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get('type') != 'USER_INPUT' or row.get('source') != 'USER_EXPLICIT':
            continue
        # An unreadable newer request could supersede an older grant. Do not look past it.
        if row.get('status') != 'DONE' or row.get('truncated_fields'):
            return
        content = row.get('content', '')
        request = AGY_REQUEST.fullmatch(content)
        if not request or content.count('</USER_REQUEST>') != 1:
            return
        stamp = datetime.datetime.fromisoformat(row['created_at'].replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            return
        yield dict(session=session, id=row['step_index'], reference=f"{path}#{row['step_index']}",
                   text=request[1].strip(), at=stamp.timestamp())


def recorded_messages(path, runtime, sessions):
    """`user_messages` by the record alone."""
    path = Path(path).resolve()
    if runtime == 'antigravity':
        yield from antigravity_messages(path, sessions)
        return
    raw = path.read_text()
    document = json.loads(raw) if runtime in ('opencode', 't3') else None
    # A record line ends at a newline only: a message may hold other characters that `splitlines` breaks at.
    rows = document.get('messages', []) if document else [json.loads(line) for line in raw.split('\n') if line.strip()]
    if runtime == 'codex':
        meta = next((r.get('payload', {}) for r in rows if r.get('type') == 'session_meta'), {})
        if isinstance(meta.get('source'), dict):
            raise ValueError("Control source is a sub-agent's record")
        session = meta.get('id')
    elif runtime == 'pi':
        session = next((r.get('id') for r in rows if r.get('type') == 'session'), None)
        by_id = {r.get('id'): r for r in rows}
        active, current = [], rows[-1]
        while current.get('type') != 'session':
            active.append(current)
            parent = current.get('parentId')
            if parent is None:
                break
            current = by_id[parent]
        rows = list(reversed(active))
    elif runtime == 'claude':
        session = next((r.get('sessionId') for r in rows if r.get('sessionId')), None)
    elif runtime == 'opencode':
        session = document.get('info', {}).get('id')
    elif runtime == 't3':
        session = (document.get('thread') or document).get('threadId')
    else:
        raise ValueError('Unsupported native control source')
    if session not in sessions:
        raise ValueError('Control source is not bound to this run')
    for index, row in reversed(list(enumerate(rows))):
        if runtime == 'codex':
            message = row.get('payload', {}) if row.get('type') == 'response_item' else {}
        elif runtime in ('pi', 'claude'):
            message = row.get('message', {})
        else:
            message = row.get('info') or row
        role = row.get('type') if runtime == 'claude' else message.get('role', message.get('type'))
        if role != 'user':
            continue
        parts = message.get('content', row.get('parts', row.get('content', row.get('text', ''))))
        text = parts if isinstance(parts, str) else '\n'.join(p.get('text', '') for p in parts
                   if isinstance(p, dict) and p.get('type') in ('text', 'input_text') and not p.get('synthetic'))
        stamp = row.get('timestamp') or message.get('timestamp') or (message.get('time') or {}).get('created')
        try:
            at = (datetime.datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp() if isinstance(stamp, str)
                  else stamp / 1000 if stamp and stamp > 1e11 else float(stamp or 0))
        except (ValueError, TypeError):
            continue
        if runtime == 'claude' and (row.get('sessionId') != session or row.get('agentId') or row.get('isSidechain')):
            continue
        if runtime == 'opencode' and message.get('sessionID', session) != session:
            continue
        origin = row.get('origin')
        human = not origin or isinstance(origin, dict) and origin.get('kind') == 'human'
        if runtime == 't3' and not human:
            continue
        if runtime == 'claude' and (any(row.get(flag) for flag in CLAUDE_HOST_ROWS) or not human):
            continue
        yield dict(session=session, id=row.get('id'), reference=f'{path}#{row.get("id", index)}', text=text.strip(),
                   at=at)


def user_source(path, runtime, sessions, action, after):
    """Find an explicit control command in a bound native user's active conversation."""
    flag = '--pause' if action == 'pause' else '--take-over'
    for row in user_messages(path, runtime, sessions):
        text, at = row['text'], row['at']
        if at < after or runtime == 'pi' and text.endswith(WAKE_MARK):
            continue  # A timer typed it, not the user: it neither proves nor withdraws a command.
        typed = (TAGGED_COMMAND.fullmatch(text) if runtime == 'claude'
                 else EXPANDED_COMMAND.fullmatch(text) if runtime == 'pi' else None)
        if typed:
            text = f'/zloop:autopilot {typed["args"]}'.strip()
        flags = text.split()[1:]
        if action == 'pause':
            if not PAUSE.fullmatch(text):
                continue
        elif not AUTOPILOT.fullmatch(text):
            continue
        elif (flags := take_over_flags(text)) is None:
            break  # The latest command decides: an earlier take-over does not outlive it.
        key = digest(json.dumps([row['session'], row['id'], text, at]))
        return dict(kind='user', native=str(Path(path).resolve()), runtime=runtime, session=row['session'],
                    command=action, at=at, key=key, reference=row['reference'], flags=flags)
    raise ValueError(f'No recent explicit user command {flag} in the bound native record')


def pause_source(path, runtime, sessions, after):
    """The user's typed pause in the bound native record; a record that cannot be read proves no pause."""
    try:
        return user_source(path, runtime, sessions, 'pause', after)
    except (KeyError, IndexError, TypeError, AttributeError, OverflowError):
        raise ValueError('the native record is unreadable') from None


def typed_words(path, runtime, sessions, words, after):
    """The user's newest message that is exactly `words`, whitespace folded, typed after `after`, in the conversation
    record of a session among `sessions`. A message T3 marks as delivered for an agent or a tool is not the user's,
    wherever the mark stands: a host may record its own text before it."""
    stale = False
    for row in user_messages(path, runtime, sessions):
        if T3_DELIVERED in row['text'] or ' '.join(row['text'].split()) != words:
            continue
        if row['at'] > after:
            key = digest(json.dumps([row['session'], row['id'], words, row['at']]))
            return dict(kind='user', native=str(Path(path).resolve()), runtime=runtime, session=row['session'],
                        at=row['at'], key=key, reference=row['reference'])
        stale = True
    raise ValueError('the user typed those words before the card last changed' if stale
                     else 'no message the user typed in this session is exactly those words')


def user_boundary(state, action):
    """Keep user decisions ordered; a resume must also follow the terminal decision it clears."""
    events = [event for event in state['events'] if event.get('source', {}).get('kind') in ('user', 'authorized')
              or action == 'resume' and event.get('terminal')]
    return max([state['created_at']] + [event.get('source', {}).get('at', event['at']) for event in events])


def used_commands(card):
    """Keys of the typed commands that already changed a managed run of the card's repository."""
    records = []
    for path in Path(card).resolve().parents[2].glob(f'.scratch/*/{CONTROL_NAME}'):
        try:
            records.append(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
    return {key for record in records if isinstance(record, dict) for event in record.get('events', [])
            if isinstance(event, dict) and isinstance(event.get('source'), dict) and (key := event['source'].get('key'))}


def used_t3_turns(card, state=None):
    """(thread, item) pairs of T3 turns that already changed a managed run of the card's repository."""
    records = [state] if isinstance(state, dict) else []
    for path in Path(card).resolve().parents[2].glob(f'.scratch/*/{CONTROL_NAME}'):
        try:
            records.append(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
    turns = set()
    for record in records:
        if not isinstance(record, dict):
            continue
        for event in record.get('events', []):
            origin = event.get('source', {}).get('origin') if isinstance(event, dict) and isinstance(event.get('source'), dict) else None
            if isinstance(origin, dict) and origin.get('thread') and origin.get('item'):
                turns.add((origin['thread'], origin['item']))
    return turns


def typed_take_over(card, state, source, ended, grant_merge):
    """The user's own typed command for this take-over, read from the bound host's native record: the latest autopilot
    command, newer than the run's last user decision and, for an ended run, than the decision that ended it. The
    command that started a run is older than its control record and grants that run's merge while it has not ended."""
    user = [event['source'].get('at', event['at']) for event in state['events']
            if event.get('source', {}).get('kind') in ('user', 'authorized')]
    after = math.nextafter(user_boundary(state, 'resume') if ended else max([0, *user]), math.inf)
    asks = 'autopilot --take-over' + (' --auto-merge' if grant_merge else '')
    try:
        proof = user_source(source['native'], source['runtime'], sessions(state['card_text']), 'resume', after)
    except human_intent.WaitingOnUser:
        raise
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError) as error:
        detail = str(error) if type(error) is ValueError else 'the native record is unreadable'
        raise human_intent.WaitingOnUser(f'{detail}. The user types `{asks}` in a session this run binds; pass that '
                                         "session's record as --native with its --runtime") from None
    flags = proof['flags']
    if '--take-over' not in flags and (ended or not grant_merge or proof['at'] > state['created_at']):
        raise human_intent.WaitingOnUser(f'the latest typed command does not take this run over; the user types `{asks}`')
    if grant_merge and '--auto-merge' not in flags:
        raise human_intent.WaitingOnUser('the latest typed command carries no `--auto-merge`, so the merge stays with '
                                         f'the user; for a grant the user types `{asks}`')
    if proof['key'] in used_commands(card):
        raise human_intent.WaitingOnUser(f'that typed command already changed a run; the user types `{asks}` again')
    return proof


def t3_take_over(card, state, values, ended, grant_merge):
    """The user's own typed command for this take-over, proven directly from the bound T3 conversation's active turn
    when this session holds T3's credential and supplies no native record."""
    user = [event['source'].get('at', event['at']) for event in state['events']
            if event.get('source', {}).get('kind') in ('user', 'authorized')]
    after = user_boundary(state, 'resume') if ended else max([0, *user])
    asks = 'autopilot --take-over' + (' --auto-merge' if grant_merge else '')
    matched = {}

    def is_command(text):
        flags = take_over_flags(text.strip())
        if not flags or ('--take-over' not in flags and (ended or not grant_merge)):
            return False
        if grant_merge and '--auto-merge' not in flags:
            return False
        matched['flags'] = flags
        return True

    origin = human_intent.human_turn(values.get('intent-thread'), is_command, after=after)
    if '--take-over' not in matched['flags'] and origin['at'] > state['created_at']:
        raise human_intent.WaitingOnUser(f'the latest typed command does not take this run over; the user types `{asks}`')
    key = digest(json.dumps([origin['thread'], origin['item']]))
    if (key in used_commands(card) or any(e.get('source', {}).get('key') == key for e in state['events'])
            or (origin['thread'], origin['item']) in used_t3_turns(card, state)):
        raise human_intent.WaitingOnUser(f'that typed command already changed a run; the user types `{asks}` again')
    return dict(kind='user', command='resume', session=origin['thread'], at=origin['at'], key=key,
                reference=origin['item'], flags=matched['flags'], origin=origin, card=str(card.resolve()))


def transition(card, terminal, source, reason, expected, request_id, updates=None, *, merge_base=None, merge_pr=None,
               authorize=False, message=None, levels=(None, None)):
    """Commit a transition at the expected revision. Native requests are idempotent; external
    authorizations are single-use. `levels` are a take-over's dispatch and review levels, None keeping the card's: a
    typed take-over refuses any that differ from its command's, and an authorized one names them in its request."""
    if terminal not in ('', *TERMINAL_STATES) or not reason.strip() or not request_id:
        raise ValueError('Transition requires a known state, reason and request ID')
    card = Path(card)
    request = dict(terminal=terminal, source=source, reason=reason, updates=updates or {})
    grant_merge = not terminal and (merge_base is not None or merge_pr is not None)
    if authorize:
        card = card.resolve()
        if terminal or source.get('kind') != 'authorized':
            raise ValueError('external authorization can only authorize take-over here')
    if grant_merge:
        request['merge_target'] = {'base': merge_base, 'pr': merge_pr}
    if any(levels):
        request['levels'] = list(levels)
    if set(updates or {}) - {'timer', 'resume', 'phase'}:
        raise ValueError('Control updates cannot change grants, criteria or bound sessions')
    with state_files.locked(card):
        state = read(card)
        if state is None:
            raise ValueError('Legacy card: adopt its confirmed state explicitly first')
        if not authorize:
            recover(card, state)
        previous = next((e for e in state['events'] if e['id'] == request_id), None)
        if previous:
            if authorize:
                raise human_intent.WaitingOnUser('authorized take-over request ID was already used')
            if previous.get('request') != request:
                raise ValueError('Transition request ID was already used for different input')
            return state
        if state['revision'] != expected:
            raise human_intent.WaitingOnUser('Control revision changed; inspect the current run before retrying')
        values = state_files.state_fields(state['card_text'])
        old = values.get('terminal', '')
        provider_sessions = []
        if old == 'paused-by-user' and terminal not in ('', 'paused-by-user'):
            raise ValueError('Run is paused-by-user; a new user resume is required')
        if terminal == 'paused-allowance' and old not in ('', 'paused-allowance'):
            raise ValueError(f'Run is {old}; only an active or allowance-paused run pauses for allowance')
        if terminal == 'merged':
            if problem := state_files.local_problem(card, values, terminal):
                raise ValueError(problem)
            grant = require_grant(card, state, values)
            submission = used_merge_grant(state, grant)
            pr_safety.require_merge_state(pr_safety.read_merge_state(submission), 'merged')
            state['merge_submission'] = dict(submission, outcome='merged')
        if terminal in ENDED:
            evidence = f'{source.get("reference")}: {reason}'
            if problem := local_delivery_problem(card, values, terminal, evidence):
                raise ValueError(problem)
        if terminal == '' and source.get('kind') == 'timer':
            if grant_merge:
                raise human_intent.WaitingOnUser('an allowance wake cannot authorize a merge grant')
            proof = timer_source(source['queue'], source['key'])
            event = proof['wake']
            if (source != proof or not state['allow_resume'] or old != 'paused-allowance'
                    or event['request']['run_id'] != state['run_id']
                    or event['request']['control_revision'] != state['revision']):
                raise ValueError('Wake no longer owns this allowance pause')
        elif terminal == '':
            timed = source.get('kind') == 'timed'
            if timed:
                if grant_merge:
                    raise human_intent.WaitingOnUser('an allowance wake cannot authorize a merge grant')
                if problem := timed_problem(values):
                    raise human_intent.WaitingOnUser(problem)
            on_grant = source.get('kind') == 'grant'
            if (on_grant and old != 'paused-by-user' or timed) and 'merge_submission' in state and old != 'merged':
                raise human_intent.WaitingOnUser(
                    'the merge submitted on this run is not reconciled: read the PR on GitHub and record a merged '
                    'one with `end --terminal merged`; otherwise the user types `autopilot --take-over`')
            if on_grant:
                if old == 'paused-by-user':
                    raise human_intent.WaitingOnUser('the user paused this run: only their own `autopilot --take-over` '
                                                     'resumes it')
                if grant_merge:
                    raise ValueError('a merge under the grant records no target: submit it with merge')
                if not binds_here(values):
                    raise human_intent.WaitingOnUser('a session the card does not bind cannot take the run over; take '
                                                     'it over from one it binds')
                if refusal := pre_grant.covers(card, state['card_text'], 'take-over'):
                    raise human_intent.WaitingOnUser(f'{refusal}; the user types `autopilot --take-over`')
            elif not (authorize or timed) and (source.get('kind') != 'user' or source.get('command') != 'resume'):
                raise human_intent.WaitingOnUser("take-over requires the bound user's typed autopilot command")
            if updates:
                raise ValueError('Take-over retains the bound session, phase and pending instructions')
            target = None
            if grant_merge:
                pr_safety.require_merge_authority(values)
                if (not authorize and values.get('confirmed-by', '').startswith(('relayed(', 'authorized('))
                        and not human_intent.t3_credential()):
                    raise human_intent.WaitingOnUser(
                        "a relay brought this card's confirmation, and this session's record cannot tell the user's words from the "
                        "relay's: ask for the merge with --authorize, then pass the user's own message as --message")
                target = pr_safety.requested_target(merge_base, merge_pr, workstream_branch(card.parent))
            bound = sessions(state['card_text'])
            provider_sessions = list(dict.fromkeys(session for variable in SESSION_VARIABLES
                                                   if (session := os.environ.get(variable)) and session not in bound
                                                   and re.fullmatch(r'[\w.-]+', session)))
            if on_grant:
                source = dict(kind='grant', reference='grant:' + values['grant-binding'], card=str(card.resolve()))
            elif timed:
                source = dict(kind='timed', reference='timer:' + values['timer'], card=str(card.resolve()))
            elif authorize:
                # Headless non-grant calls with no exported session or thread stay allowed; granted runs and any shell
                # exporting a thread or malformed host ID must bind a host session before spending an owner approval.
                exported = any(os.environ.get(variable) for variable in (*SESSION_VARIABLES, 'T3CODE_THREAD_ID'))
                if (exported or pre_grant.declared(values)) and not binds_here(values) and not provider_sessions:
                    raise ValueError(
                        f'no host session ID is exported here ({", ".join(SESSION_VARIABLES)}): run '
                        'resume --authorize from the shell of the host session that runs this autopilot')
                if target is not None:
                    target = pr_safety.verify_target(target)[0]  # Before the owner's decision is spent on it.
                asked = dict(target, merge=True) if target else {}
                asked.update(dispatch_effort=levels[0], review_effort=levels[1])
                proof = external_authorization.authorized(
                    card, 'take-over', f'rev-{expected:04d}', run=state['run_id'], message=message, target=asked)
                source = dict(kind='authorized', reference=external_authorization.source(proof), card=str(card))
                recover(card, state)
            elif not source.get('native') and not source.get('runtime') and human_intent.t3_credential():
                source = t3_take_over(card, state, values, bool(old), grant_merge)
                if any(levels) and effort_levels(source['flags']) != levels:
                    raise human_intent.WaitingOnUser("the level flags passed here are not the typed command's")
            else:
                proof = typed_take_over(card, state, source, bool(old), grant_merge)
                if any(levels) and effort_levels(proof['flags']) != levels:
                    raise human_intent.WaitingOnUser("the level flags passed here are not the typed command's")
                origin = human_intent.human_turn(values.get('intent-thread'),
                                                 lambda text: take_over_flags(text.strip()) == proof['flags'])
                if origin and (origin['thread'], origin['item']) in used_t3_turns(card, state):
                    asks = 'autopilot --take-over' + (' --auto-merge' if grant_merge else '')
                    raise human_intent.WaitingOnUser(
                        f'that typed command already changed a run; the user types `{asks}` again')
                source = dict(proof, origin=origin or 'unverified', card=str(card.resolve()))
            if target is not None:
                grant = target if authorize else pr_safety.verify_target(target)[0]
                source['merge_target'] = grant
                state['merge_grant'] = dict(grant, authorization=request_id)
        elif terminal == 'paused-by-user' and source.get('kind') == 'reported':
            if source != reported_pause(source.get('words'), values):
                raise ValueError('Transition requires the bound user command')
            if old == 'merged':
                raise ValueError('an unproven pause cannot replace the recorded merge. The run has ended; a '
                                 'grant on the card could still reopen it, so do not resume it until the user asks')
        elif terminal == 'paused-by-user':
            if source.get('kind') != 'user' or source.get('command') != 'pause':
                raise ValueError('Transition requires the bound user command')
            proof = pause_source(source['native'], source['runtime'], sessions(state['card_text']),
                                 math.nextafter(user_boundary(state, 'pause'), math.inf))
            if proof != source or any(e.get('source', {}).get('key') == source['key'] for e in state['events']):
                raise ValueError('User command source changed or was already consumed')
        elif source.get('kind') != 'host' or not source.get('reference'):
            raise ValueError('Host transition requires its evidence reference')
        changes = dict(updates or {}, terminal=terminal, evidence=f'{source["reference"]}: {reason}')
        if provider_sessions:
            changes['session'] = ', '.join([*bound, *provider_sessions])
        if not terminal:
            state.pop('merge_submission', None)
            if not grant_merge:
                state.pop('merge_grant', None)
            changes['auto-merge'] = 'yes' if grant_merge else 'no'
            history = values.get('history', '')
            ended = f'{old} {datetime.date.today().isoformat()}' if old else ''
            changes['history'] = '; '.join(filter(None, [history, ended]))
            changes['timer'] = ''
            applied = levels if source['kind'] in ('grant', 'authorized') else effort_levels(source.get('flags', ()))
            changes.update({key: level for key, level in zip(('dispatch-effort', 'review-effort'), applied) if level})
        before = state['card_text']
        state['card_text'] = fields(before, changes)
        if provider_sessions:
            state['card_text'] = fields(state['card_text'], pre_grant.rebound(card, before, state['card_text']))
        state['revision'] += 1
        state['events'].append(dict(id=request_id, actor=source['kind'], source=source,
                                    terminal=terminal, previous=old, reason=reason, at=time.time(), request=request))
        save(card, state, before)
        return state


def owner_decision(card, state, action, words, shown, *, authorize=False, message=None):
    """The owner's decision on `words`: their typed T3 turn, or with `authorize` or `message` one that
    `external_authorization` proves for `action`. `shown` is what the approval card says it decides."""
    if not authorize and message is None:
        return owner_turn(card, state, words)
    message = external_authorization.read_message(message) if message is not None else None
    proof = external_authorization.authorized(card, action, f"rev-{state['revision']:04d}", run=state['run_id'],
                                              target={'choice': shown[:80], 'sha256': digest(words)}, message=message)
    return dict(kind='authorized', key=proof['statement'], proof=external_authorization.source(proof),
                reference=message['messageId'] if message else proof['request'])


def owner_turn(card, state, words):
    thread = state_files.state_fields(state['card_text']).get('intent-thread')
    origin = human_intent.human_turn(thread, lambda text: text.strip() == words,
                                    after=user_boundary(state, 'resume'))
    if not origin:
        raise ValueError('Need a verified owner turn')
    key = digest(json.dumps([thread, origin['item']]))
    if (key in used_commands(card) or any(e.get('source', {}).get('key') == key for e in state['events'])
            or (thread, origin['item']) in used_t3_turns(card, state)):
        raise ValueError('Owner turn already consumed')
    return dict(kind='user', origin=origin, key=key, reference=origin['item'])


def authorize_allowance(card, identity, **proven):
    """Record the owner's allowance; `proven` is `owner_decision`'s `authorize` or `message`."""
    import research_pack
    path = card.parent/'ledger.md'
    with state_files.locked(card), state_files.locked(path):
        state = read(card)
        row = research_pack.ledger(path.read_text())[identity]
        if not state or row['kind'] != 'decision' or row['source']['actor'] != 'user':
            raise ValueError('Need a managed owner decision')
        proof = owner_decision(card, state, 'allowance', row['choice'], row['choice'], **proven)
        if proof['kind'] == 'user' and proof['reference'] != row['source']['reference']:
            raise ValueError('Wrong allowance source')
        state['revision'] += 1
        state['events'].append(dict(id=identity, allowance=row, source=proof, at=time.time()))
        write_control(card, state)


def approved_allowance(card, row):
    if not card.is_file():
        return False
    state = read(card)
    if not state:
        return False
    thread = state_files.state_fields(state['card_text']).get('intent-thread')
    for event in state['events']:
        source = event.get('source', {})
        origin = source.get('origin')
        if (event.get('allowance') == row and source.get('kind') == 'authorized' and source.get('key')):
            return True
        if (event.get('allowance') == row and isinstance(origin, dict) and thread
                and origin.get('thread') == thread and origin.get('origin') in human_intent.ORIGINS
                and origin.get('item') == row['source']['reference'] and source.get('kind') == 'user'
                and source.get('key') == digest(json.dumps([thread, origin['item']]))):
            return True
    return False


def authorize_recovery(card, identity, native=None, runtime=None, **proven):
    """Record only the owner's exact recovery command, or their decision on it proven as `owner_decision` takes it."""
    import research_pack as pack

    with state_files.locked(card), state_files.locked(card.parent / 'ledger.md'):
        state = read(card)
        row = pack.ledger((card.parent / 'ledger.md').read_text())[identity]
        if not state or row['kind'] != 'override' or row['source']['actor'] != 'user':
            raise ValueError('Need an owner recovery request')
        grant = dict(row, run_id=state['run_id'], revision=state['revision']+1, status='approved')
        grant.pop('id')
        words = 'recover-evidence ' + pack.canonical(grant).decode()
        if not proven:
            typed_words(native, runtime, sessions(state['card_text']), words, user_boundary(state, 'resume'))
        proof = owner_decision(card, state, 'recover-evidence', words, row['probe'], **proven)
        state['revision'] += 1
        state['events'].append(dict(id=row['authorization_id'], source=proof, at=time.time(), recovery=grant))
        write_control(card, state)


def research_head(root):
    if root.parent.name == '.scratch':
        repo = root.parent.parent
        branch = workstream_branch(root)
        result = subprocess.run(['git','-C',str(repo),'show-ref','--heads'],capture_output=True)
        if not result.returncode:
            refs = dict(line.split()[::-1] for line in result.stdout.splitlines())
            target = refs.get(os.fsencode(f'refs/heads/{branch}')) or refs.get(b'refs/heads/main')
            if target:
                return target.decode()
    else:
        result = subprocess.run(['git','-C',str(root),'rev-parse','--verify','HEAD^{commit}'],
                                capture_output=True, text=True)
        if not result.returncode:
            return result.stdout.strip()
    raise ValueError('No Git target, next probe: restore the research checkout')


def native_dependencies(root, *, snapshot=None, pre_cut=False):
    card = root/'autopilot.md'
    board = card_fields(card).get('board', 'local')
    if board == 'local':
        return None
    import research_pack
    if snapshot is None:
        snapshot = research_pack.parse(os.environ.get('ZLOOP_NATIVE_BOARD', '{}'))
    if not isinstance(snapshot, dict):
        raise ValueError('Expected a refreshed tracker snapshot')
    tickets = snapshot.get('tickets')
    if (snapshot.get('board') != board or not isinstance(tickets, dict) or (not tickets and not pre_cut)
            or not all(name.strip() and isinstance(deps, list) and all(isinstance(d, str) and d in tickets for d in deps)
                       for name,deps in tickets.items())):
        raise ValueError('Refresh the named tracker and supply ZLOOP_NATIVE_BOARD with native IDs and predecessors')
    return tickets


def research(root, selected=(), *, tickets=None, cutting=None, head=None, visited=(), planning=False, phase=None):
    import research_pack as pack

    if root in visited:
        raise ValueError(f'{root.name}: cyclic research dependency, check predecessor IDs')
    if tickets is None:
        tickets = native_dependencies(root, pre_cut=phase == 'refine')
    local = tickets is None
    if local:
        tickets = {}
        for path in (root/'issues').glob('*.md'):
            fm = front_matter.parse(path.read_text()) or {}
            if not front_matter.ticket_candidate(fm):
                continue
            name = fm.get('ticket')
            if not name or name in tickets or not isinstance(fm.get('blocked_by'), list):
                raise ValueError(f'Check ticket identity and dependencies at {path}')
            tickets[name] = fm['blocked_by']
    current = research_head(root)
    manifest = root/HANDOFF_NAME
    if manifest.exists() and alignment_required(root/CARD_NAME):
        recorded = json.loads(manifest.read_bytes())['files']
        pins = [f['sha256'] for f in recorded if f['path'] == 'alignment.md']
        if pins != [state_files.digest((root/'alignment.md').read_bytes())]:
            raise ValueError('Restore alignment.md from the trusted handoff or repack the changed mapping')
    if head and head != current:
        raise ValueError('Research target changed, reopen the affected decisions')
    head = current
    if phase == 'refine' and not tickets:
        if not local and any(entry['tickets'] for entry in pack.alignment((root/'alignment.md').read_text()).values()):
            raise ValueError('Refresh missing tracker tickets or reconcile alignment')
        result = pack.check(root, head)
        if any(o['state'] == 'ready' for o in result['outcomes']):
            return result
    if cutting is not None or planning:
        for entry in pack.alignment((root/'alignment.md').read_text()).values():
            for name in entry['tickets']:
                tickets.setdefault(name, [])
        if cutting is not None:
            tickets[selected[0]] = cutting
    if phase == 'pr':
        selected = list(tickets)
        result = pack.check(root, head)
        blocked = [o for o in result['outcomes'] if o['state'] != 'ready']
        if blocked:
            raise ValueError(f'{blocked}: resolve blocking premises before pr')
    if not selected and tickets:
        errors = []
        for name in tickets:
            try:
                return research(root, [name], tickets=None if local else tickets, head=head)
            except ValueError as error:
                errors.append(str(error))
        raise ValueError('\n'.join(dict.fromkeys(errors)))
    external = {}
    pending = list(selected)
    seen = set()
    while local and pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        for dep in tickets.get(name, []):
            if dep in tickets:
                pending.append(dep)
            elif re.fullmatch(r'[a-z0-9-]+/[0-9]+', dep) and dep.split('/')[0] != root.name:
                external[dep] = research(root.parent/dep.split('/')[0], [dep], visited=(*visited,root),
                                         planning=planning or cutting is not None)
                tickets[name] = [d for d in tickets[name] if d != dep]
    return dict(pack.bind(root, head, tickets, selected), external=external)


def reserve_recovery(card, identity, head, scope, probe):
    """Spend the owner event before returning permission for the exact probe."""
    import research_pack as pack

    path = card.parent / 'ledger.md'
    with state_files.locked(card), state_files.locked(path):
        state = read(card)
        if not state:
            raise ValueError('Recovery needs managed control')
        rows = pack.ledger(path.read_text())
        row = rows.get(identity, {})
        if row.get('kind') != 'override' or row['source']['actor'] != 'user':
            raise ValueError('Recovery needs an owner override')
        auth = row['authorization_id']
        spent = state.setdefault('recovery_uses', {})
        if auth in spent:
            use = spent[auth]
            if use['id'] not in rows:
                pack.append(path, use, locked=True)
            raise ValueError('Recovery already reserved')
        events = [event.get('recovery') for event in state['events'] if event.get('id') == auth
                  and event.get('source', {}).get('key')
                  and (event['source'].get('kind') == 'authorized' or event['source'].get('kind') == 'user'
                       and event['source'].get('origin', {}).get('origin') in human_intent.ORIGINS
                       and event['source']['origin'].get('item'))]
        expected = dict(row, run_id=state['run_id'], revision=state['revision'], status='approved')
        expected.pop('id')
        expiry = datetime.datetime.fromisoformat(row['expires_at'].replace('Z','+00:00'))
        if (events != [expected] or row['head'] != head or sorted(scope) != sorted(row['scope'])
                or row['probe'] != probe or expiry.timestamp() <= time.time()
                or sum(r.get('authorization_id') == auth for r in rows.values()) != 1):
            raise ValueError('Recovery lacks a unique current owner grant')
        if research_head(card.parent) != head:
            raise ValueError('Recovery target changed, request a fresh grant')
        use = dict(id='Use'+str(uuid.uuid4().int), kind='use', source=row['source'],
                   authorization_id=auth, override_id=identity, scope=scope, evidence_ids=[])
        spent[auth] = use
        state['revision'] += 1
        write_control(card, state)
        pack.append(path, use, locked=True)
        return probe


def require_grant(card, state, values):
    """Load a grant only from the matching authorization in this run's event history, or the owner's pre-authorization
    a submission already used while it covered the merge."""
    pr_safety.require_merge_authority(values)
    grant = state.get('merge_grant')
    if isinstance(grant, dict) and grant.get('authorization') == 'pre-grant':
        at = datetime.datetime.fromtimestamp(grant.get('at', 0), datetime.timezone.utc)
        if reason := pre_grant.covers(card, state['card_text'], 'merge', scope=(grant['repo'], grant['base']), at=at):
            raise human_intent.WaitingOnUser(f'{reason}; obtain a new merge grant for this managed run: the user types '
                                             '`autopilot --take-over --auto-merge`')
        return grant
    if values.get('auto-merge') != 'yes' or not isinstance(grant, dict):
        raise human_intent.WaitingOnUser('obtain a new merge grant for this managed run: the user types '
                                         '`autopilot --take-over --auto-merge`')
    event = next((event for event in state['events'] if event['id'] == grant.get('authorization')), {})
    source = event.get('source', {})
    checked = source.get('merge_target')
    typed = (source.get('kind') == 'user' and source.get('command') == 'resume' and source.get('key')
             and '--auto-merge' in source.get('flags', ()))
    if (not (typed or source.get('kind') == 'authorized') or source.get('card') != str(Path(card).resolve())
            or not isinstance(checked, dict)
            or grant != dict(checked, authorization=event['id'])):
        raise human_intent.WaitingOnUser('obtain a new merge grant for this managed run: the user types '
                                         '`autopilot --take-over --auto-merge`')
    return grant


def used_merge_grant(state, grant):
    """Resolve an already consumed target for read-only reconciliation."""
    submission = state.get('merge_submission')
    scope = {key: grant[key] for key in ('repo', 'base', 'authorization')}
    if not isinstance(submission, dict):
        raise human_intent.WaitingOnUser('Merged state requires submission through the verified merge grant')
    if set(submission) == {'pr', 'head', 'method'}:
        submission = dict(submission, **scope)
    if (any(submission.get(key) != value for key, value in scope.items())
            or type(submission.get('pr')) is not int or submission['pr'] < 1
            or grant['pr'] not in (None, submission['pr'])
            or not isinstance(submission.get('head'), str) or not pr_safety.REVIEWED_HEAD.fullmatch(submission['head'])
            or submission.get('method') not in pr_safety.MERGE_METHODS):
        raise human_intent.WaitingOnUser('the recorded submission does not match the verified merge grant')
    return submission


def pre_granted(card, state, pr):
    """The merge target the owner's pre-authorization covers: this run's own PR, at the granted repository and base,
    while the grant lists the merge and has not expired."""
    ask = 'obtain a new merge grant for this managed run: the user types `autopilot --take-over --auto-merge`'
    values = pre_grant.fields_of(state['card_text'])
    if not pre_grant.declared(values):
        raise human_intent.WaitingOnUser(ask)
    ask = '; ' + ask
    if not binds_here(values):
        raise human_intent.WaitingOnUser('a session the card does not bind cannot merge on its grant' + ask)
    if any(event.get('source', {}).get('authorization') == 'pre-grant' for event in state['events']):
        raise human_intent.WaitingOnUser('the grant already covered one merge submission' + ask)
    if reason := pre_grant.covers(card, state['card_text'], 'merge'):
        raise human_intent.WaitingOnUser(reason + ask)
    target = pr_safety.requested_target(pr=pr, workstream=workstream_branch(Path(card).parent))
    return still_granted(card, state, dict(target, authorization='pre-grant'))


def still_granted(card, state, grant):
    """The pre-granted merge target stamped with the time the owner's grant was found to cover it: now."""
    at = pre_grant.now()
    if reason := pre_grant.covers(card, state['card_text'], 'merge', scope=(grant['repo'], grant['base']), at=at):
        raise human_intent.WaitingOnUser(f'{reason}; obtain a new merge grant for this managed run: the user types '
                                         '`autopilot --take-over --auto-merge`')
    return dict(grant, at=at.timestamp())


def merge(card, expected, pr, head, method):
    """Consume the matching grant under the control lock before submitting once."""
    with state_files.locked(card):
        state = read(card)
        if not state or state['revision'] != expected:
            raise human_intent.WaitingOnUser('inspect the current managed revision before submitting a merge')
        values = state_files.state_fields(state['card_text'])
        if values.get('phase') != 'pr' or values.get('terminal') not in ('', 'delivered'):
            raise human_intent.WaitingOnUser('the current delivery run lacks an active merge grant')
        if 'merge_submission' in state:
            raise human_intent.WaitingOnUser('the verified merge grant was already consumed')
        recorded = values.get('auto-merge') == 'yes' and isinstance(state.get('merge_grant'), dict)
        pr_safety.require_merge_authority(values)
        grant = require_grant(card, state, values) if recorded else pre_granted(card, state, pr)
        target = pr_safety.merge_target(pr, head, method, grant)
        opened = pr_safety.require_passing(target)
        listed = False  # The owner pre-authorized the merge before the PR listed what is unproven.
        if recorded:
            source = next(event for event in state['events'] if event['id'] == grant['authorization'])['source']
            # Whether its user could see the PR's list of what is unproven. GitHub gives only the second the PR opened
            # in; a decision from the authorization service follows its request, which names the PR only once open.
            listed = opened and source['at'] >= opened + 1 if 'at' in source else grant['pr'] is not None
        # A user who saw the PR's list of what is unproven waives only the unproven criteria.
        if problem := delivery_problem(card, completion=not listed):
            raise ValueError(problem)
        if head != review_fields(card.parent).get('review_head'):
            raise ValueError(f'PR head {head} is not the reviewed head; review and prove it before merging')
        recover(card, state)
        if not recorded:  # The checks above take time: a grant that ended during them submits nothing.
            grant = still_granted(card, state, grant)
        submission = dict(target, authorization=grant['authorization'], outcome='pending')
        state['merge_submission'] = submission
        if not recorded:
            state['merge_grant'] = grant
        state['revision'] += 1
        state['events'].append(dict(id=uuid.uuid4().hex, actor='host', at=time.time(), source={
            'kind': 'merge-submission', **({} if recorded else {'authorization': 'pre-grant'})}))
        write_control(card, state)
        pr_safety.submit_merge(target)
        observed = pr_safety.read_merge_state(target)
        submission['outcome'] = {'merged': 'merged', 'mismatch': 'mismatch'}.get(observed, 'uncertain')
        write_control(card, state)
        if observed == 'open':
            raise human_intent.WaitingOnUser('GitHub did not merge the pull request; read why before a new grant')
        pr_safety.require_merge_state(observed, 'merged')
        return json.dumps(submission) + '\n'


def require_active(card):
    """Managed paused, ended or unknown runs cannot start/accept productive work."""
    card = Path(card)
    if not present(card):
        return
    state = read(card)
    if state and (terminal := state_files.state_fields(state['card_text']).get('terminal')):
        raise ValueError(f'Run is {terminal}; an authorized resume is required')


@contextmanager
def active_guard(card, enabled=True):
    """Serialize a supported admission/acceptance commit against a control transition."""
    card = Path(card)
    if enabled and present(card):
        with state_files.locked(card):
            require_active(card)
            yield
    else:
        yield


def timer_source(queue, event_id):
    """Read a due, preflighted wake; notification alone cannot grant work or merging."""
    queue = Path(queue).resolve()
    document = json.loads(queue.read_text())
    wake = document['wakes'][event_id]
    checked = wake.get('preflight', {})
    if (document.get('schema') != 1 or wake.get('state') not in ('sending', 'sent', 'uncertain')
            or wake['request']['due'] > time.time() or checked.get('ready') is not True
            or checked.get('allowance') != 'eligible' or checked.get('approval') != 'clear'):
        raise ValueError('Wake is not due, preflighted and in delivery')
    return dict(kind='timer', queue=str(queue), reference=f'{queue}#{event_id}', key=event_id,
                wake={'event_id': event_id, 'request': {k: v for k, v in wake['request'].items() if k != 'config'}})


def phase(card, text, expected):
    """Record a validated phase view without changing grants or user control."""
    card = Path(card)
    with state_files.locked(card):
        state = read(card)
        if not state or state['revision'] != expected:
            raise ValueError('Control revision changed')
        require_active(card)
        previous = state['card_text']
        before, after = state_files.state_fields(previous), state_files.state_fields(text)
        target = {'phase': after.get('phase', '')}
        if text != previous and fields(previous, target) != text:
            raise ValueError('Phase update changed fields beyond its phase')
        if target['phase'] in ('refine', 'dispatch', 'pr'):
            research(card.parent, phase=target["phase"])
        if target['phase'] == 'pr' and (problem := delivery_problem(card)):
            raise ValueError(problem)
        recover(card, state)
        if text == previous:
            return state
        state['card_text'] = text
        state['revision'] += 1
        state['events'].append(dict(id=uuid.uuid4().hex, actor='host', source={'kind': 'phase'},
                                    previous=before.get('phase'), phase=after.get('phase'), at=time.time()))
        save(card, state, previous)
        return state


def record_field(card, key, value):
    """Record a field and the publish route, keeping failed local probes blocked; a managed card gets a
    revision and an event, and an ended or paused run refuses it (`require_active`)."""
    card = Path(card)

    def recorded(text):
        updates = {key: value}
        if key == 'publish-probe':
            if value.startswith('ok '):
                if value.endswith(' local'):
                    updates['publish-route'] = 'local'
                elif state_files.state_fields(text).get('publish-route') in ('local', 'pending-local'):
                    updates['publish-route'] = 'github'
            elif card.with_name('local-confirmation.json').is_file():
                updates['publish-route'] = 'pending-local'
        return fields(text, updates)

    with state_files.locked(card):
        state = read(card)
        if state is None:
            state_files.write_atomic(card, recorded(card.read_text()))
            return None
        require_active(card)
        recover(card, state)
        previous = state['card_text']
        state['card_text'] = recorded(previous)
        state['revision'] += 1
        state['events'].append(dict(id=uuid.uuid4().hex, actor='host', source={'kind': 'state', 'field': key},
                                    at=time.time()))
        save(card, state, previous)
        return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['adopt', 'status', 'pause', 'resume', 'end', 'restore-view', 'merge', 'pack', 'verify'])
    parser.add_argument('card', type=Path)
    parser.add_argument('--source', help="confirmation or host evidence reference; pause: the user's request, only "
                        'where T3 or another client hosts Antigravity')
    parser.add_argument('--allow-resume', action='store_true', help='record an existing unattended-resume grant')
    parser.add_argument('--native', type=Path)
    parser.add_argument('--runtime', choices=(*NATIVE_RUNTIMES, 't3'))
    parser.add_argument('--expect', type=int)
    parser.add_argument('--request-id')
    parser.add_argument('--reason')
    parser.add_argument('--terminal', choices=TERMINAL_STATES)
    parser.add_argument('--wake', type=Path)
    parser.add_argument('--event-id')
    parser.add_argument('--timer', help='end: the `timer:` value, the resume time and its handle')
    parser.add_argument('--resume', help='end: the `resume:` value')
    parser.add_argument('--timed', action='store_true',
                        help='resume: what a resume timer runs, only on a `paused-allowance` card with `timer:` set')
    parser.add_argument('--authorize', action='store_true',
                        help="resume: wait on the external authorization service's decision")
    parser.add_argument('--grant', action='store_true',
                        help="resume: take the run over on the owner's pre-authorization, with no typed command")
    parser.add_argument('--message', type=Path, help="resume: the owner's relayed message that answers the request "
                        '--authorize opened, a JSON file of its messageId, replyTo and text')
    parser.add_argument('--effort', choices=LEVELS, help='resume: set both steps to this level')
    parser.add_argument('--dispatch-effort', choices=LEVELS, help="resume: set the dispatch's verification level")
    parser.add_argument('--review-effort', choices=LEVELS, help="resume: set the review's level")
    target = parser.add_mutually_exclusive_group()
    target.add_argument('--merge-base', help='explicit base of a planned auto-merge PR')
    target.add_argument('--merge-pr', type=int, help='open PR for an auto-merge request')
    parser.add_argument('--head', help='reviewed PR head commit')
    parser.add_argument('--method', choices=pr_safety.MERGE_METHODS)
    parser.add_argument('--expect-view', help='reviewed SHA-256 of a diverged view; restore-view only')
    args = parser.parse_args()
    args.authorize = args.authorize or args.message is not None
    try:
        if args.authorize:
            if args.command != 'resume' or args.native or args.runtime or args.wake:
                parser.error('--authorize and --message are only supported by resume without --native, --runtime or --wake')
            args.card = args.card.resolve()
        updates = {key: value for key, value in (('timer', args.timer), ('resume', args.resume)) if value is not None}
        if updates and args.command != 'end':
            parser.error('--timer and --resume are only supported by end')
        if args.timed and (args.command != 'resume' or args.authorize or args.grant or args.native or args.runtime
                           or args.wake or args.merge_base is not None or args.merge_pr is not None):
            parser.error('--timed is only supported by resume, without --authorize, --message, --grant, --native, '
                         '--runtime, --wake, --merge-base or --merge-pr')
        if args.grant and (args.command != 'resume' or args.authorize or args.native or args.runtime or args.wake):
            parser.error('--grant is only supported by resume, without --authorize, --message, --native, --runtime or --wake')
        levels = (args.dispatch_effort or args.effort, args.review_effort or args.effort)
        if any(levels) and (args.command != 'resume' or args.timed or args.wake):
            parser.error('level options are only supported by resume, without --timed or --wake')
        if args.command == 'merge':
            print(merge(args.card, args.expect, args.merge_pr, args.head, args.method), end='')
            return
        if args.command == 'pack':
            print(json.dumps(pack_handoff(args.card), indent=2))
            return
        if args.command == 'verify':
            result = verify_handoff(args.card)
            print(json.dumps(result, indent=2))
            sys.exit(0 if result['ok'] else 1)
        if args.command == 'adopt':
            if args.merge_base is not None or args.merge_pr is not None:
                raise human_intent.WaitingOnUser('adoption cannot record a verified merge grant; use managed take-over')
            state = adopt(args.card, args.source or '', args.allow_resume)
        elif args.command == 'status':
            state = read(args.card)
        elif args.command == 'restore-view':
            state = restore_view(args.card, args.expect_view, args.source, args.request_id)
        else:
            state = read(args.card)
            if not state:
                raise ValueError('Explicit adoption required')
            source = {'kind': 'host', 'reference': args.source}
            if args.authorize:
                source = {'kind': 'authorized'}
            elif args.command == 'resume' and args.grant:
                source = {'kind': 'grant'}
            elif args.command == 'resume' and args.timed:
                source = {'kind': 'timed'}
            elif args.command == 'resume' and args.wake:
                source = timer_source(args.wake, args.event_id)
            elif args.command == 'resume':
                source = {'kind': 'user', 'command': 'resume', 'runtime': args.runtime,
                          'native': args.native and str(args.native.resolve())}
            elif args.command == 'pause':
                source = (pause_source(args.native, args.runtime, sessions(state['card_text']), state['created_at'])
                          if args.native and args.runtime
                          else reported_pause(args.source, state_files.state_fields(state['card_text'])))
            terminal = {'pause': 'paused-by-user', 'resume': ''}.get(args.command, args.terminal)
            state = transition(args.card, terminal, source, args.reason or '', args.expect, args.request_id, updates,
                               merge_base=args.merge_base, merge_pr=args.merge_pr,
                               authorize=args.authorize, levels=levels,
                               message=external_authorization.read_message(args.message) if args.message else None)
        result = {'managed': state is not None}
        if state:
            result.update({key: state[key] for key in ('run_id', 'revision', 'allow_resume')})
            result['dispatch_policy'] = state.get('dispatch_policy')
            result['terminal'] = state_files.state_fields(state['card_text']).get('terminal', '')
            result['last_event'] = {key: state['events'][-1].get(key) for key in ('id', 'actor', 'at')}
        print(json.dumps(result, indent=2))
    except human_intent.WaitingOnUser as error:
        parser.exit(2, f'waiting-on-user: {error}\n')
    except (OSError, ValueError, KeyError) as error:
        parser.exit(2, f'{error}\n')


if __name__ == '__main__':
    main()

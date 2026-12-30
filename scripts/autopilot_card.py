#!/usr/bin/env python3
"""Confirm an autopilot run card, set its phase or take it over: `autopilot_card.py confirm <card> --words "<the user's
words>"`, `autopilot_card.py phase <card> <align|refine|dispatch|pr>`, or `autopilot_card.py take-over <card>
[--effort <level>] [--dispatch-effort <level>] [--review-effort <level>]`. `autopilot_card.py intent-probe` takes no
card: it prints how this session proves a human decision, or why it cannot, before anything is asked.

Where the session holds T3's credential, a human confirmation is the text the gate asks the user to send in T3, and a
legacy take-over is the `autopilot --take-over` a person typed in the T3 app to start the current turn, after the card's
last change. Elsewhere the proof is the session's own conversation record, passed as `--native <record> --runtime
<host>`: the user's message equal to the words, or their typed `autopilot --take-over`, newer than the card's last
change.

`take-over --timed` is what a resume timer runs: it needs no command, grant or approval, only a `paused-allowance` card
with `timer:` set and a session or T3 conversation the card binds. Every take-over clears `timer:`.

A phase needs no one's approval, so it takes neither `--authorize` nor `--message`. A paused or ended run takes none
until a take-over.

A card whose State lists `grant:`, `grant-scope:` and `grant-until:` is pre-authorized by the owner's own confirmation,
which writes `grant-binding:` over the run, the goal, criteria, stop condition, granted actions, pause list,
confirmation, mode, board, delivery, bound sessions and grant lines (see `pre_grant.py`). While that grant has not
expired and those are unchanged, `confirm` with no `--words` and a `take-over` it lists need no proof from a session or
T3 conversation the card binds, except the take-over of a run the user paused; otherwise they ask as below. `--words`,
`--native`, `--authorize` and `--message` bring an answer of the owner's, so `confirm` proves and records that one.
`confirm` refuses grant lines that
list deploy or publish, expire already, or come with a by-rule, assume or unproven relayed confirmation.

A phase of dispatch or pr needs the tickets of the board the card names on `board:`: a tracker's URL holds its own; a
`local` board needs ticket files that pass `next_tickets.py --check`.

A confirmation records its human, relayed, externally authorized or by-rule source and the words on `confirmed:`.
Direct and assume cards default to `by rule`. Local delivery requires the owner's own response: typed, so direct runs
use `--confirmed-by human` for that route, or proven with `--authorize`, where `--message` gives the relayed message that
answers. A card that chooses `delivery: local` refuses any other confirmation source, and a confirmation from the
session's own record unless the T3 conversation the card names hosts that session, and keeps its bytes. An assume card confirmed by rule is refused words without
`--assume`, and a direct card words with it; an assume card is written `delivery: pr-only` and takes no merge grant. `session:` records routing IDs for the panel and stop hold.
`intent-thread:` records the T3 conversation for later human decisions. A direct card whose local board holds more
than two tickets is refused its dispatch: it takes the full path, and a `mode: full` card still confirmed `by rule` is
refused dispatch and pr until `confirm --words` records the user's words.

Only the card's `## State` section changes. Human confirmation for a full or direct local board without a PR-only
restriction also saves `local-confirmation.json` beside the card; one read from the session's own record saves it
only when the T3 conversation the card names hosts that session. Legacy control clears `auto-merge:`. Managed control records merge grants. An ended run moves
its `terminal:` state and date to `history:` and clears `terminal:`. A card that has not ended keeps its history. `phase:` is left as
recorded: a run that ends keeps the phase it stopped in.

`dispatch-effort:` and `review-effort:` keep the levels the card confirmed unless a level flag is given: `--effort`
sets both, and a split flag overrides it for its own step. A card without either line, or with a level outside
`low|medium|high|xhigh|max`, is refused. Where the typed command is the proof, the level flags passed must give the
levels that command's flags give.
"""
import argparse
import datetime
import json
import math
import os
import re
import shlex
import subprocess
import sys
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import front_matter  # noqa: E402
import external_authorization  # noqa: E402
import human_intent  # noqa: E402
import state_files  # noqa: E402
import plugin_lag  # noqa: E402
import pre_grant  # noqa: E402
import run_control  # noqa: E402
import run_criteria  # noqa: E402
from worker_lifecycle import SESSION_VARIABLES, card_sessions, host_sessions, state_fields  # noqa: E402

LEVELS = run_control.LEVELS
# The lines of the run card format's State, every one written before the user confirms the card.
STATE_LINES = ('confirmed', 'session', 'auto-merge', 'mode', 'board', 'dispatch-effort', 'review-effort', 'phase', 'terminal',
               'history', 'evidence', 'timer', 'resume')
RUN_CARD = Path(__file__).resolve().parents[1] / 'skills' / 'autopilot' / 'run-card.md'
PHASES = ('align', 'refine', 'dispatch', 'pr')
TICKETS = Path(__file__).resolve().parent / 'next_tickets.py'
PUBLISH_PROBE = Path(__file__).resolve().parent / 'publish_probe.py'
MODES = ('full', 'direct', 'assume')
BY_RULE = ('direct', 'assume')  # Default when no explicit source is supplied.
DIRECT_TICKETS = 2  # A direct run finishes at most this many tickets; more is the full path.
NO_HOST_SESSION = f'no host session ID is exported here ({", ".join(SESSION_VARIABLES)})'
NO_RECORD = ('this session holds no T3 credential, so its own conversation record is the proof: pass it as --native with '
             'its --runtime')
# What can go wrong reading a record or T3's answer that is not of the expected shape.
UNREADABLE = (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError)
# What passes each action from the session's own record; `intent-probe` reports the confirmation's before anything is
# asked, beside the form T3's read-back takes.
NATIVE_ASKS = {
    'confirmation': "the user types the confirmation as a message in this session after the card's last change (a "
                    "question tool's answer is not one); pass that message as --words and this session's own "
                    'conversation record as --native with its --runtime',
    'take-over': "the user types `autopilot --take-over` in this session after the card's last change; pass this "
                 "session's own conversation record as --native with its --runtime"}
T3_ASK = ('the gate prints two lines; the user sends them as one new message in this T3 conversation, and a question '
          "tool's answer cannot pass")


def field(text, key):
    """The value of the State's `key:` line, '' for a blank or `<placeholder>` value; exits when the card has no such line."""
    fields = state_fields(text)
    if key not in fields:
        sys.exit(f'the card has no `{key}:` line')
    return fields[key]


def set_field(text, key, value):
    return re.sub(rf'^{re.escape(key)}:.*$', lambda _: f'{key}: {value}'.rstrip(), text, count=1, flags=re.M)


def level(text, key):
    """The card's `key:` level; exits when the line is blank, a placeholder or outside LEVELS."""
    value = field(text, key)
    if value not in LEVELS:
        sys.exit(f'the card\'s `{key}:` line is not one of {", ".join(LEVELS)}: {value!r}')
    return value


def state_section(text):
    """The card's `## State` section, as a match; exits when the card has none."""
    state = re.search(r'^## State[ \t]*\n.*?(?=^## |\Z)', text, re.M | re.S)
    if not state:
        sys.exit('the card has no `## State` section')
    return state


def tracker_url(board):
    """Whether `board` names a tracker by its web address: http or https, a host, and nothing that splits it."""
    try:
        address = urlsplit(board)
        address.port  # Raises on a port that is no number in range.
    except ValueError:
        return False
    return (address.scheme in ('http', 'https') and bool(re.fullmatch(r'[a-z0-9.-]+', address.hostname or ''))
            and not re.search(r'\s', board))


def ticket_files(issues):
    """The files of a local board that are tickets as the board reads them: a front matter with a `ticket:` key, whose
    value the board's own check judges, or with a ticket's other keys, or a file it cannot read, both of which that check
    names."""
    def ticket(path):
        try:
            fields = front_matter.parse(path.read_text()) or {}
        except (OSError, ValueError):  # Unreadable, or not text: the board refuses it, so it is one.
            return True
        return front_matter.ticket_candidate(fields)
    return [path for path in issues.glob('*.md') if ticket(path)]


def board_problem(card, state):
    """Why the run of `card` cannot work its board yet, or None: a full card confirmed by rule is not yet the user's; a
    tracker's URL holds its own tickets; a `local` board needs ticket files that pass the board's check, at most
    DIRECT_TICKETS of them on a direct card."""
    if state_fields(state).get('mode') == 'full' and re.match(r'\S+ by rule "', field(state, 'confirmed')):
        return (f"the full card of {card.parent.name} was confirmed by rule, not by the user: have the user confirm it, "
                "then record it with `confirm --words` and the user's words")
    board = field(state, 'board')
    if tracker_url(board):
        return None
    if board != 'local':
        return f"the card's `board:` is neither `local` nor a tracker's URL: {board!r}"
    slug, repo = card.parent.name, card.resolve().parents[2]
    tickets = ticket_files(card.parent / 'issues')
    if state_fields(state).get('mode') == 'direct' and len(tickets) > DIRECT_TICKETS:
        return (f'the direct card of {slug} has {len(tickets)} tickets, above {DIRECT_TICKETS}: take the full path, '
                'set `mode: full` and have the user confirm the card')
    if not tickets:
        new = shlex.join(['python3', str(TICKETS), '--repo', str(repo), slug, '--new', '<title>'])
        return f'the local board of {slug} has no tickets: write each with `{new}`, then set the phase'
    check = subprocess.run([sys.executable, str(TICKETS), '--repo', str(repo), slug, '--check'],
                           capture_output=True, text=True, timeout=60)
    if check.returncode:
        return f'the local board of {slug} fails its check: {(check.stderr or check.stdout).strip()}'
    return None


def publish_problem(card, fields):
    """Refuse a missing or failed probe or a local result that no longer fits the card and checkout."""
    if fields.get('publish-probe', '').split(' ')[0] == 'ok':
        return state_files.local_problem(card, fields)
    probe = shlex.join(['python3', str(PUBLISH_PROBE), str(card)])
    return (f'the publish probe of {card.parent.name} is missing or failed: run `{probe}` and fix what it reports, '
            'then set the phase')


def lag_problem(card):
    """Why the run of `card` cannot enter dispatch or pr yet, or None: the plugin root lags `origin/main` of the
    repository holding the card's `.scratch/<slug>/` folder, so its hooks are older than that repository's rules."""
    lag = plugin_lag.lagging(card.resolve().parents[2])
    return f'{lag} Then set the phase.' if lag else None


def phase(card, text, value):
    """The card's text with `phase:` set to `value`; exits naming the problem when dispatch or pr has a board it cannot
    work (`board_problem`), a plugin root behind the repository's main (`lag_problem`) or no passing publish probe
    (`publish_problem`)."""
    state = state_section(text)
    problem = value in ('dispatch', 'pr') and (board_problem(card, state[0]) or lag_problem(card)
                                               or publish_problem(card, state_fields(state[0])))
    if problem:
        sys.exit(problem)
    if value in ('refine', 'dispatch', 'pr'):
        try:
            run_control.research(card.parent, phase=value)
        except (OSError, ValueError) as error:
            sys.exit(str(error))
    if value in ('dispatch', 'pr'):
        try:
            run_criteria.required(card.parent)
        except (OSError, ValueError) as error:
            sys.exit(str(error))
    if value == 'pr' and (problem := run_control.delivery_problem(card)):
        sys.exit(problem)
    lines = state[0]
    if not re.search(r'^phase:', lines, re.M):  # A State that lost its line gets one.
        kept = lines.rstrip('\n')
        lines = kept + '\nphase:' + lines[len(kept):]
    return text[:state.start()] + set_field(lines, 'phase', value) + text[state.end():]


def crew_problem(card):
    """Why the brief beside `card` does not start from the project's crew profile, or None: once `.scratch/crew.md`
    exists, the brief's `## Crew` section names it."""
    profile, brief = card.parent.parent / 'crew.md', card.parent / 'alignment.md'
    if not profile.is_file():
        return None
    text = brief.read_text() if brief.is_file() else ''
    section = text.split('\n## Crew', 1)[1].split('\n## ', 1)[0] if '\n## Crew' in text else ''
    if 'crew.md' in section:
        return None
    return (f"{brief}'s `## Crew` section does not name {profile}: take the rows of the areas it covers from it and "
            "write its `From` line (align's Crew template), then confirm")


# What `confirm` writes on `confirmed:`, its only writer: the date, ` by rule` without a recorded source, and the words
# on one line.
CONFIRMED = re.compile(r'\d{4}-\d\d-\d\d(?: by rule)? "\S+(?: \S+)*"')


def confirmed_problem(card, fields):
    """Why the `confirmed:` of `card`, whose State reads as `fields`, is not a value `confirm` writes, or None."""
    if CONFIRMED.fullmatch(fields.get('confirmed', '')):
        return None
    command = shlex.join(['python3', str(Path(__file__).resolve()), 'confirm', str(card)])
    return (f"the `confirmed:` line of {card.parent.name} was not written by `confirm`: run "
            f'`{command} --words "<the words the user typed>"`, or, when `confirm` refuses because the user has not '
            'confirmed this card, set `confirmed: no` and ask the user')


def confirm(card, text, words, sessions, today, confirmed_by=None):
    """Record the confirmation words, supplied provenance and active host sessions in State."""
    state = state_section(text)
    missing = [key for key in STATE_LINES if not re.search(rf'^{re.escape(key)}:', state[0], re.M)]
    if missing:
        sys.exit(f"the card's State lacks {', '.join(missing)}: write each line of the run card's State ({RUN_CARD}), "
                 'then confirm')
    mode = field(state[0], 'mode')
    if mode not in MODES:
        sys.exit(f'the card\'s `mode:` line is not one of {", ".join(MODES)}: {mode!r}')
    words = ' '.join((words or '').split())  # On one line, so no word can become a State line.
    if not words:
        sys.exit("confirm takes --words: the user's words that confirmed this card")
    flagged = '--assume' in words.split()
    if mode == 'assume' and confirmed_by is None and not flagged:
        sys.exit('an assume card is confirmed with the command the user typed, `--assume` included: when the user did '
                 'not type the flag, set `mode: direct` for one or two tickets or `mode: full` and run the interview')
    if mode == 'direct' and confirmed_by is None and flagged:
        sys.exit('the user typed `--assume`: set `mode: assume`, then confirm')
    problem = crew_problem(card)
    if problem:
        sys.exit(problem)
    by_rule = ' by rule' if mode in BY_RULE and confirmed_by is None else ''
    lines = set_field(set_field(state[0], 'confirmed', f'{today}{by_rule} "{words}"'), 'session', ', '.join(sessions))
    if confirmed_by is not None:
        state_files.validate_confirmation_source(confirmed_by)
        if 'confirmed-by' in state_fields(lines):
            lines = set_field(lines, 'confirmed-by', confirmed_by)
        else:
            lines = re.sub(r'^confirmed:.*$', lambda match: f'{match[0]}\nconfirmed-by: {confirmed_by}',
                           lines, count=1, flags=re.M)
    return text[:state.start()] + lines + text[state.end():]


def grant_problem(values, unproven, text):
    """Exit naming why the grant lines of a card whose State reads as `values` cannot be confirmed: they do not parse,
    duplicate a bound section, have already expired, or the confirmation is not the owner's own word (`unproven`)."""
    try:
        until = pre_grant.parse(values)[2]
        for name in pre_grant.SECTIONS:
            pre_grant.section(text, name)
    except ValueError as error:
        sys.exit(str(error))
    if until <= pre_grant.now():
        sys.exit(f'`grant-until:` {values["grant-until"]} has passed: set a later expiry, then confirm')
    if unproven:
        sys.exit("a pre-authorization needs the owner's own confirmation, typed or proven with --authorize: by-rule, "
                 'assume and unproven relayed confirmations grant nothing; remove the grant lines or take the full path')


def grant_target(values):
    """What the owner's approval card names beside the confirmation: the actions it grants, their scope and expiry, or
    None for a card that grants nothing."""
    if not pre_grant.declared(values):
        return None
    return {'grant': values['grant'], 'grant_scope': values['grant-scope'], 'grant_until': values['grant-until']}


def reconfirm(text, sessions):
    """The card's text re-confirmed inside its grant: the owner's recorded confirmation and binding stand, and the
    host sessions are those exported here. It writes no local-delivery receipt: only the owner's own proof does."""
    state = state_section(text)
    return text[:state.start()] + set_field(state[0], 'session', ', '.join(sessions)) + text[state.end():]


def take_over(text, dispatch_effort, review_effort, today, sessions):
    """The card's text after a take-over by the host sessions exported here; only the lines of its `## State` section
    change."""
    state = state_section(text)
    taken = take_over_state(state[0], dispatch_effort, review_effort, today)
    return text[:state.start()] + set_field(taken, 'session', ', '.join(sessions)) + text[state.end():]


def take_over_state(text, dispatch_effort, review_effort, today):
    ended, history = field(text, 'terminal'), field(text, 'history')
    field(text, 'session')
    field(text, 'auto-merge')
    dispatch, review = level(text, 'dispatch-effort'), level(text, 'review-effort')
    dispatch, review = dispatch_effort or dispatch, review_effort or review
    if ended:
        text = set_field(set_field(text, 'terminal', ''), 'history', '; '.join(filter(None, [history, f'{ended} {today}'])))
    text = set_field(set_field(text, 'auto-merge', 'no'), 'dispatch-effort', dispatch)
    text = set_field(text, 'timer', '')
    return set_field(text, 'review-effort', review)


def read_view(card, exact):
    if not exact:
        return card.read_text(), None
    view = card.read_bytes()
    return view.decode().replace('\r\n', '\n').replace('\r', '\n'), view


def native_record(args, sessions):
    """The conversation record passed as this session's own, with its host; refused where the shell exports no host
    session to tie it to, or no record was passed."""
    if not sessions:
        raise ValueError(NO_HOST_SESSION)
    if args.native is None or args.runtime is None:
        raise ValueError(NO_RECORD)
    return args.native, args.runtime


def native_proof(args, action, values, thread, sessions, find):
    """The user's own message for `action`, found by `find` in this session's own conversation record, where the
    session holds no T3 credential: a message newer than the card's last change. A card that names sessions or a T3
    conversation is decided only from one of them."""
    held = {*card_sessions(values), values.get('intent-thread')} - {None, ''}
    try:
        native, runtime = native_record(args, sessions)
        if held and not held & {*sessions, thread}:
            raise ValueError('neither this session nor its T3 conversation is one the card binds; confirm a fresh '
                             'run card here')
        return find(native, runtime, sessions, args.card.stat().st_mtime)
    except human_intent.WaitingOnUser:
        raise
    except UNREADABLE as error:
        detail = str(error) if type(error) is ValueError else "the session's record is unreadable"
        raise human_intent.WaitingOnUser(f'human intent for {action}: {detail}. To pass, {NATIVE_ASKS[action]}') from None


def intent_probe(args):
    """How this session proves a human decision, printed as JSON before anything is asked: `t3` where it holds T3's
    credential and can read its conversation now, `native` where its own conversation record is readable, with the
    form the ask takes; otherwise no proof and the reason, exiting 1. Changes nothing."""
    sessions, thread = host_sessions(), os.environ.get('T3CODE_THREAD_ID')
    try:
        if human_intent.t3_credential():
            proof, ask = 't3', T3_ASK
            if not thread:
                raise ValueError("this session holds T3's credential, but no T3 conversation hosts it "
                                 '(T3CODE_THREAD_ID is unset)')
            try:
                human_intent.current_item(thread)
            except human_intent.NoMatchingItem:
                pass  # T3 answered: the turn holds no confirmation yet, as at the start of a run.
        else:
            proof, ask = 'native', NATIVE_ASKS['confirmation']
            next(run_control.user_messages(*native_record(args, sessions), sessions), None)
    except UNREADABLE as error:
        reason = (str(error) if type(error) in (ValueError, human_intent.WaitingOnUser)
                  else "this session's record or T3's answer is unreadable")
        print(json.dumps({'proof': None, 'reason': reason}, indent=2))
        sys.exit(1)
    print(json.dumps({'proof': proof, 'ask': ask}, indent=2))


def take_over_command(levels, native, runtime, sessions, changed):
    """The take-over the user typed in this session after the card last changed: its latest autopilot command, whose
    level flags give `levels`."""
    proof = run_control.user_source(native, runtime, sessions, 'resume', math.nextafter(changed, math.inf))
    if '--take-over' not in proof['flags']:
        raise ValueError('the latest typed autopilot command does not take a run over')
    if run_control.effort_levels(proof['flags']) != levels:
        raise ValueError("the level flags passed here are not the typed command's")
    return proof


def typed_take_over(levels, text):
    """Whether `text` is an autopilot command the user typed to take a run over, whose level flags give `levels`."""
    flags = run_control.take_over_flags(text.strip()) or ()
    return '--take-over' in flags and run_control.effort_levels(flags) == levels


def advance(card, value):
    with state_files.locked(card):
        managed = run_control.read(card)
        if managed is None:
            text = card.read_text()
            if terminal := field(state_section(text)[0], 'terminal'):
                sys.exit(f'Run is {terminal}; an authorized resume is required')
            state_files.write_atomic(card, phase(card, text, value))
        else:
            proposed = phase(card, managed['card_text'], value)
    if managed is not None:
        run_control.phase(card, proposed, managed['revision'])
    if value in ('dispatch', 'pr'):
        run_criteria.save(card)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=['confirm', 'phase', 'take-over', 'intent-probe'])
    parser.add_argument('card', type=Path, nargs='?', help='the run card; intent-probe takes none')
    parser.add_argument('phase', nargs='?', choices=PHASES, help='phase: the phase the run enters')
    parser.add_argument('--words', help="confirm: the user's words that confirmed the card")
    provenance = parser.add_mutually_exclusive_group()
    provenance.add_argument('--confirmed-by', help='confirm: human or relayed(agent)')
    provenance.add_argument('--authorize', action='store_true',
                            help="wait on the external authorization service's decision for this action")
    parser.add_argument('--message', type=Path, help="the owner's relayed message that answers the request --authorize "
                        'opened: a JSON file of its messageId, replyTo and text')
    parser.add_argument('--native', type=Path,
                        help="this session's own conversation record, the proof where it holds no T3 credential")
    parser.add_argument('--runtime', choices=run_control.NATIVE_RUNTIMES, help='the host that wrote --native')
    parser.add_argument('--timed', action='store_true',
                        help='take-over: what a resume timer runs, only on a `paused-allowance` card with `timer:` set')
    parser.add_argument('--auto-merge', action='store_true', help='merge authorization requires managed control')
    target = parser.add_mutually_exclusive_group()
    target.add_argument('--merge-base', help='explicit base of a planned auto-merge PR')
    target.add_argument('--merge-pr', type=int, help='open PR for an auto-merge request')
    parser.add_argument('--effort', choices=LEVELS, help='set both steps to this level')
    parser.add_argument('--dispatch-effort', choices=LEVELS, help="set the dispatch's verification level")
    parser.add_argument('--review-effort', choices=LEVELS, help="set the review's level")
    args = parser.parse_args()
    if args.confirmed_by is not None and args.command != 'confirm':
        parser.error('--confirmed-by is only supported by confirm')
    if args.command == 'intent-probe':
        if args.card is not None:
            parser.error('intent-probe takes no run card')
        intent_probe(args)
        return
    if args.card is None:
        parser.error(f'{args.command} takes the run card')
    if args.timed and (args.command != 'take-over' or args.auto_merge or args.authorize or args.message or args.native
                       or args.runtime or args.effort or args.dispatch_effort or args.review_effort
                       or args.merge_base is not None or args.merge_pr is not None):
        parser.error('--timed takes no other flag and only goes with take-over')
    if args.message and args.confirmed_by is not None:
        parser.error('--message is its own proof: leave --confirmed-by out')
    args.authorize = args.authorize or args.message is not None
    if args.authorize:
        if args.command == 'phase':
            parser.error('a phase needs no authorization: leave --authorize and --message out')
        args.card = args.card.resolve()
    today = datetime.date.today().isoformat()
    try:
        message = external_authorization.read_message(args.message) if args.message else None
        if args.command == 'phase':
            if not args.phase:
                parser.error(f'phase takes one of {", ".join(PHASES)}')
            advance(args.card, args.phase)
            return
        with state_files.locked(args.card):
            if run_control.read(args.card):
                parser.error('Managed run: use run_control.py for pause or resume and grant verification')
            original, view = read_view(args.card, args.authorize)
            values = state_fields(original)
            source = args.confirmed_by or values.get('confirmed-by')
            if source is not None:
                state_files.validate_confirmation_source(source)
            if args.confirmed_by and args.confirmed_by.startswith('authorized('):
                raise human_intent.WaitingOnUser('externally authorized confirmation requires --authorize')
            relayed = not args.authorize and source is not None and source.startswith('relayed(')
            if args.auto_merge or args.merge_pr is not None or args.merge_base is not None:
                if relayed:
                    raise human_intent.WaitingOnUser('relayed confirmation cannot authorize auto-merge')
                raise human_intent.WaitingOnUser('automated merge authority requires a managed run and the grant its control record holds')
            thread = os.environ.get('T3CODE_THREAD_ID')
            bound_thread = values.get('intent-thread')
            provider_sessions = host_sessions()
            if args.command == 'take-over':
                provider_sessions = [session for session in provider_sessions if card_sessions({'session': session})]
                if thread and not args.authorize and not provider_sessions:
                    sys.exit(f'no host session ID is exported here ({", ".join(SESSION_VARIABLES)}): take over from the '
                             'shell of the host session that runs this autopilot')
            sessions = provider_sessions.copy()
            if thread and thread not in sessions:
                sessions.append(thread)
            if any(session.splitlines() != [session] for session in sessions):
                raise ValueError('Host session IDs must fit one line')
            consumed = (values.get('confirmation-item'), values.get('take-over-item'))
            held = {*card_sessions(values), values.get('intent-thread')} - {None, ''}
            bound = bool(held & {*provider_sessions, thread})  # The grant passes only where the card is decided.
            answered = (args.authorize or args.words is not None or args.native is not None
                        or args.confirmed_by is not None)  # The owner's word to check, or a claim about it.
            if (args.command == 'confirm' and not answered and bound
                    and pre_grant.covers(args.card, original, 'confirm') is None):
                proposed = reconfirm(original, sessions)
                proposed = run_control.fields(proposed, pre_grant.rebound(args.card, original, proposed))
            elif args.command == 'confirm':
                by_rule = values.get('mode') in BY_RULE and source is None and not args.authorize
                if values.get('delivery') == 'local' and (by_rule or relayed or values.get('mode') == 'assume'):
                    sys.exit("delivery: local needs the owner's own confirmation, typed or proven with --authorize; "
                             'by-rule and assume confirmations and an unproven relay deliver pr-only')
                if pre_grant.declared(values):
                    grant_problem(values, by_rule or relayed or values.get('mode') == 'assume', original)
                initial = re.match(r'no\b|$', values.get('confirmed', ''), re.I)
                candidate_thread = bound_thread or (thread if initial else None)
                # A proven message is quoted as sent; the approval card approves on one reply, `核准`.
                words = message['text'] if message else args.words or ('核准' if args.authorize else None)
                proposed = confirm(args.card, original, words, sessions, today,
                                   source if by_rule or relayed else 'human')
                if not args.authorize and (by_rule or relayed) and not sessions:
                    sys.exit(f'no host session ID is exported here ({", ".join(SESSION_VARIABLES)}): confirm from the '
                             'shell of the host session that runs this autopilot')
                if relayed or values.get('mode') == 'assume':
                    proposed = run_control.fields(proposed, {'delivery': 'pr-only'})
                if args.authorize:
                    proof = external_authorization.authorized(args.card, 'confirm', state_files.digest(view),
                                                              run=args.card.parent.name, message=message,
                                                              target=grant_target(values))
                    proposed = run_control.fields(proposed, {'confirmed-by': external_authorization.source(proof)})
                    item, challenge, hosted = external_authorization.source(proof), proof['statement'], True
                elif not (relayed or by_rule):
                    words = ' '.join(args.words.split())
                    if human_intent.t3_credential():
                        proof = human_intent.verify(args.card, original, 'confirmation', words, candidate_thread,
                                                    provider_sessions=provider_sessions, consumed=consumed)
                        item, challenge, candidate_thread = proof['item'], proof['challenge'], proof['thread']
                        hosted = True
                    else:
                        hosted = bool(candidate_thread) and candidate_thread == thread
                        if values.get('delivery') == 'local' and not hosted:
                            sys.exit('delivery: local binds its receipt to the T3 conversation hosting the session, and '
                                     'the card names none that hosts this one: confirm from a session that '
                                     'conversation hosts, or deliver by PR')
                        proof = native_proof(
                            args, 'confirmation', values, thread, provider_sessions,
                            lambda native, runtime, sessions, changed:
                            run_control.typed_words(native, runtime, sessions, words, changed))
                        item, challenge = 'native:' + proof['key'], proof['key']
                if not (relayed or by_rule):
                    proposed = run_control.fields(proposed, {'confirmation-item': item})
                    if (hosted and (candidate_thread or args.authorize) and values.get('board') == 'local'
                            and values.get('delivery', '') in ('', 'local') and values.get('mode') in ('full', 'direct')):
                        decision = dict(state_fields(proposed), **{'intent-thread': candidate_thread or ''})
                        receipt = {'binding': state_files.confirmation_binding(args.card, decision),
                                   'challenge': challenge}
                        state_files.write_atomic(args.card.with_name('local-confirmation.json'),
                                                 json.dumps(receipt), mode=0o600)
                if candidate_thread:
                    proposed = run_control.fields(proposed, {'intent-thread': candidate_thread})
                proposed = run_control.fields(proposed, {'auto-merge': 'no'})
                if pre_grant.declared(values):  # `grant_problem` left only the owner's own word here.
                    proposed = run_control.fields(proposed, {'grant-binding': pre_grant.binding(args.card, proposed)})
            else:
                levels = (args.dispatch_effort or args.effort, args.review_effort or args.effort)
                proposed = take_over(original, *levels, today, sessions)
                proposed = run_control.fields(proposed, pre_grant.rebound(args.card, original, proposed))
                if args.timed:  # The card's own timer is the authority: no grant, command or approval.
                    if problem := run_control.timed_problem(values):
                        raise human_intent.WaitingOnUser(problem)
                    state_files.write_atomic(args.card, proposed)
                    return
                target = {'dispatch_effort': levels[0], 'review_effort': levels[1]}
                if (not args.authorize and bound and values.get('terminal') != 'paused-by-user'
                        and pre_grant.covers(args.card, original, 'take-over') is None):
                    item = 'grant:' + values['grant-binding']
                elif args.authorize:
                    proof = external_authorization.authorized(args.card, 'take-over', state_files.digest(view),
                                                              run=args.card.parent.name, target=target, message=message)
                    item = external_authorization.source(proof)
                elif human_intent.t3_credential():
                    item = human_intent.human_turn(bound_thread, partial(typed_take_over, levels),
                                                   args.card.stat().st_mtime)['item']
                else:
                    proof = native_proof(args, 'take-over', values, thread, provider_sessions,
                                         partial(take_over_command, levels))
                    item = 'native:' + proof['key']
                proposed = run_control.fields(proposed, {'take-over-item': item})
            state_files.write_atomic(args.card, proposed)
    except human_intent.WaitingOnUser as error:
        parser.exit(2, f'waiting-on-user: {error}\n')



if __name__ == '__main__':
    try:
        main()
    except ValueError as error:
        sys.exit(str(error))

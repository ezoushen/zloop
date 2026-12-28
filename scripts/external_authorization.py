#!/usr/bin/env python3
"""Ask an independent authorization service whether the owner approved a pending gate action.

`external_authorization.py requests <card> --check` validates and prints the request record beside the card; it exits
0 for a valid record and 1 for an invalid one.

A gate opens one request for its exact scope (action, run, card, revision, target) and waits, naming the request id.
On a later run it asks for that request's decision with the scope it is about to change: only an `approved` decision
from an account-only origin advances, once per request and once per statement. A `consumed` decision is a replay.
`pending` keeps waiting. The final decisions `expired`, `revoked` and `invalidated` stop the gate.
A replay, `mismatch` and `rejected` refuse it; each is recorded as the request's status, and the next run opens a new request.
The tool error `unknown_request` at `decision` marks the request `void`: the service no longer knows it, and the next run opens a new request with the
same fields. An unavailable service, a timeout or an unreadable answer changes nothing, so the next run retries the
same request. Any other refused call (HTTP 401, `invalid_arguments`, `card_too_long`, `unknown_request` at `open`) and
a scope outside the service's field rules also change nothing; the latter sends nothing. `authorizer_transport.py`
carries the calls.

`open` also carries `ask`, the question the owner reads on the approval card: what is asked, then the run card's goal.
It is shown only, so neither the record nor `decision` holds it. A service from before `ask` refuses it with
`invalid_arguments`, and the gate stays blocked until that service is upgraded.

The owner can also answer in their own words: any message they sent, relayed by any bot or tool. The relay gives its
`messageId`, `replyTo` (empty for none) and exact `text`, and the gate itself asks the service whether the owner's
account sent it. It must be newer than the request, which stays open to a message after the approval card expires, name
the run when another run of the checkout was or may have been waiting too, and not have authorized anything before, by
the requests of this checkout and the account's state folder. The receipt proves
the account, not a person's presence or what the words mean: the agent judges the words, and the record keeps them.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parent))
import authorizer_transport  # noqa: E402
import human_intent  # noqa: E402
import state_files  # noqa: E402


MAX_TTL = 3600
ORIGIN = 'account-only'
REQUEST = re.compile(r'[0-9a-f]{32}')
STATEMENT = re.compile(r'[0-9a-f]{64}')
TARGET_KEY = re.compile(r'[A-Za-z0-9_-]{1,64}')
STOP = ('expired', 'revoked', 'invalidated')
WAITING = ('pending', 'expired', 'void', 'rejected')  # Statuses a relayed message can still answer.
BY_MESSAGE = ('any message the owner sent after the request opened also answers it, even once the card expires: read it, and '
              'if it says yes pass it as --message <file> in place of --authorize')
MESSAGE_ID = re.compile(r'[a-zA-Z0-9_-]{1,192}')
ASK_LENGTH = 160
HIDDEN = ('Cc', 'Cf', 'Cs', 'Zl', 'Zp')  # Characters the service refuses: they could forge or reorder a card line.
QUESTIONS = {'confirm': '要讓 zloop 開始執行這個任務嗎？', 'take-over': '要讓 zloop 接手並繼續這個任務嗎？',
             'allowance': '要同意放寬這個任務的量測標準嗎？', 'recover-evidence': '要讓 zloop 執行這個補救動作嗎？'}
MERGE_QUESTION = '要讓 zloop 接手並繼續這個任務，完成後自動合併嗎？'
REFUSE = {'consumed': 'replayed', 'mismatch': 'mismatch', 'rejected': 'rejected'}  # Decision: recorded status.
Unavailable = authorizer_transport.Unavailable


def client():
    """The service's `open(fields, ttl)`, whose fields also hold `ask`, and `decision(request, fields)`."""
    return authorizer_transport.Service()


def record_path(card):
    return Path(card).resolve().with_name('authorizations.json')


def read_requests(path):
    """Read the request record, refusing malformed or unreadable state."""
    try:
        try:
            record = json.loads(path.read_bytes(), object_pairs_hook=human_intent.unique_object)
        except FileNotFoundError:
            return {'schema': 1, 'requests': {}}
        human_intent.validate_schema(record, 'authorization-requests')
        for entry in record['requests'].values():
            issued, expires = entry['issued_at'], entry['expires_at']
            if type(issued) is not int or type(expires) is not int or not issued < expires <= issued + MAX_TTL:
                raise ValueError('invalid authorization lifetime')
    except (OSError, ValueError, ImportError, RecursionError):
        raise ValueError('invalid authorization request record') from None
    return record


def source(proof):
    """Format a consumed decision for a card or control event."""
    return 'authorized({request}:{statement}:account-only:human-presence-unproved)'.format(**proof)


def ask(operation, *args):
    """Call the service, turning a transport failure into Unavailable; a Refused call passes through."""
    try:
        answer = operation(*args)
    except (Unavailable, OSError, ValueError, TypeError, KeyError) as error:
        raise Unavailable(str(error) or type(error).__name__) from None
    if not isinstance(answer, dict):
        raise Unavailable('malformed answer')
    return answer


def opened(answer, now):
    """The open answer's (id, issued_at, expires_at, notified): issued by now, live, and lasting at most MAX_TTL from
    issue, so it never outlasts now + MAX_TTL."""
    request, issued, expires = answer.get('id'), answer.get('issued_at'), answer.get('expires_at')
    if (not isinstance(request, str) or not REQUEST.fullmatch(request) or type(issued) is not int
            or type(expires) is not int or not issued < expires <= issued + MAX_TTL or expires <= now
            or issued > now
            or type(answer.get('reused')) is not bool or type(answer.get('notified')) is not bool):
        raise Unavailable('malformed open answer')
    try:
        for value in (issued, expires):
            datetime.fromtimestamp(value, timezone.utc)
    except (ValueError, OverflowError, OSError):
        raise Unavailable('malformed open answer') from None
    return request, issued, expires, answer['notified']


def decided(answer, request):
    kind = answer.get('decision')
    if answer.get('request') != request or kind not in ('approved', 'pending', *STOP, *REFUSE):
        raise Unavailable('malformed decision answer')
    statement = answer.get('statement')
    if kind in ('approved', 'consumed') and (not isinstance(statement, str) or not STATEMENT.fullmatch(statement)
                                             or not {'origin', 'human_presence_proved'} <= set(answer)):
        raise Unavailable('malformed decision answer')
    return kind, statement


def text(value):
    return (isinstance(value, str) and 1 <= len(value) <= 256
            and not any(unicodedata.category(character) in HIDDEN for character in value))


def scope(fields):
    """Refuse fields outside the service's rules: strings of 1-256 characters without HIDDEN ones, and a
    target that is null, such a string, or a flat object of 1-8 keys with string, integer or boolean values."""
    target = fields['target']
    valid = (all(text(fields[key]) for key in ('zloop_run', 'action', 'card', 'revision'))
             and (target is None or text(target)
                  or (isinstance(target, dict) and 1 <= len(target) <= 8
                      and all(TARGET_KEY.fullmatch(key) for key in target)
                      and all(text(value) or type(value) in (int, bool) for value in target.values()))))
    if not valid:
        raise human_intent.WaitingOnUser('the authorization scope breaks the service\'s field rules; nothing was sent '
                                         'and the gate stays blocked')


def question(card, action, target):
    """The approval card's question in one line: what is asked, then the goal the run card states, cut to ASK_LENGTH.
    A managed run may have lost its card file, which only leaves the goal out."""
    asked = QUESTIONS.get(action, f'要准許 zloop 執行「{action}」嗎？')
    if action == 'take-over' and isinstance(target, dict) and target.get('merge') is True:
        asked = MERGE_QUESTION
    try:
        body = card.read_text(encoding='utf-8')
    except FileNotFoundError:
        body = ''
    section = re.split(r'^## Goal[ \t]*$', body, maxsplit=1, flags=re.M)[1:]
    goal = re.split(r'^#+ ', section[0], maxsplit=1, flags=re.M)[0].strip() if section else ''
    if goal:
        asked += '目標：' + re.split(r'\n[ \t]*\n', goal, maxsplit=1)[0]
    asked = ' '.join(''.join(' ' if unicodedata.category(character) in ('Cc', 'Zl', 'Zp') else character
                             for character in asked if unicodedata.category(character) != 'Cf').split())
    return asked if len(asked) <= ASK_LENGTH else asked[:ASK_LENGTH - 1] + '…'


def read_message(path):
    """The relayed message in the JSON file at `path`: exactly `messageId`, `replyTo` and `text`."""
    try:
        message = json.loads(Path(path).read_bytes(), object_pairs_hook=human_intent.unique_object)
        if (set(message) == {'messageId', 'replyTo', 'text'} and all(isinstance(value, str) for value in message.values())
                and MESSAGE_ID.fullmatch(message['messageId']) and message['text'].strip()
                and (not message['replyTo'] or MESSAGE_ID.fullmatch(message['replyTo']))):
            return message
    except (OSError, ValueError, TypeError, RecursionError):
        pass
    raise human_intent.WaitingOnUser(f'{path} must be a JSON object of exactly the relayed message\'s messageId, replyTo '
                                     '(empty for none) and text')


def sent_at(message, service, now):
    """When the owner's account sent `message`, by the service's own receipt."""
    try:
        receipt = ask(service.observe, message)
    except authorizer_transport.Refused as error:
        reason = {'DENIED': 'there is no receipt that the owner\'s account sent exactly this message',
                  'invalid_arguments': 'the authorization service does not give zloop\'s role the verify_observation '
                                       'tool; its operator adds it'}.get(error.code)
        if reason is None:
            raise
        raise human_intent.WaitingOnUser(f'message {message["messageId"]}: {reason}') from None
    created, expires = receipt.get('created'), receipt.get('expires')
    if (receipt.get('observed') is not True or receipt.get('origin') != ORIGIN
            or any(receipt.get(key) != message[key] for key in ('messageId', 'replyTo'))
            or type(created) is not int or type(expires) is not int or not created <= now < expires):
        raise Unavailable('malformed receipt')
    return created


def spent_folder():
    """Where this account keeps one file per message already used, whichever checkout or repository used it."""
    state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state').expanduser()
    if not state.is_absolute():
        raise ValueError('XDG_STATE_HOME must be an absolute directory')
    return state / 'zloop' / 'spent-messages'


def waited(path, entry, sent):
    """Whether the unanswered `entry` of the request record `path` was still waiting at `sent`: its card is as it was
    when asked, or changed later, when it may have moved on before too. An unreadable card counts as waiting."""
    card, control = path.with_name('autopilot.md'), path.with_name(state_files.CONTROL_NAME)
    try:
        current = control if control.exists() else card
        if current.stat().st_mtime >= sent:
            return True
        revision = (f"rev-{json.loads(control.read_bytes())['revision']:04d}" if current == control
                    else state_files.digest(card.read_bytes()))
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError):
        return True
    return entry['fields']['revision'] == revision


def answer_with(message, card, fields, record, service, now):
    """The request in `record` that the owner's relayed `message` answers, consumed; the caller saves the record."""
    asked = [entry for entry in record['requests'].values() if entry['fields'] == fields and entry['status'] in WAITING]
    if not asked:
        raise human_intent.WaitingOnUser('no request is waiting for this exact action and card revision; run the same '
                                         'command with --authorize first, and relay a message the owner sends after it')
    request, entry = next((request, entry) for request, entry in record['requests'].items() if entry is asked[-1])
    if any(other['status'] in WAITING and other['fields'] != fields and other['issued_at'] > entry['issued_at']
           for other in record['requests'].values()):
        raise human_intent.WaitingOnUser('a later request on this card is the one that waits; ask for this action again')
    created = sent_at(message, service, now)
    if created <= min(other['issued_at'] for other in asked):
        raise human_intent.WaitingOnUser(f'message {message["messageId"]} was sent before this action was asked for')
    statement = hashlib.sha256(message['messageId'].encode()).hexdigest()
    records = {path: read_requests(path) for path in card.parents[1].glob('*/authorizations.json')}
    name = card.parent.name
    others = sorted({path.parent.name for path, each in records.items() if path != record_path(card)
                     for other in each['requests'].values() if other['issued_at'] < created
                     and (other['status'] == 'consumed' and other['consumed_at'] > created
                          or other['status'] in WAITING and waited(path, other, created))})
    if others and not re.search(rf'(?<![A-Za-z0-9_-]){re.escape(name)}(?![A-Za-z0-9_-])', message['text']):
        raise human_intent.WaitingOnUser(f'{", ".join(others)} was waiting too when message {message["messageId"]} was '
                                         f'sent, so the message must name the run it means: {name}')
    already = human_intent.WaitingOnUser(f'message {message["messageId"]} already authorized another action')
    if any(other['statement'] == statement for each in records.values() for other in each['requests'].values()):
        raise already
    spent = spent_folder()
    spent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        with open(spent / statement, 'x') as marker:  # Exclusive creation: of two runs at once, one gets the message.
            marker.write(f'{request} {card}\n')
    except FileExistsError:
        raise already from None
    entry.update(status='consumed', statement=statement, origin=ORIGIN, human_presence_proved=False,
                 consumed_at=int(now), message=message)
    return {'request': request, 'statement': statement, 'origin': ORIGIN, 'human_presence_proved': False}


def authorized(card, action, revision, *, run, target=None, message=None, service=None):
    """Return the consumed approval for this exact scope, or raise WaitingOnUser naming the pending request. `message`
    is the owner's relayed message that answers it, as `read_message` returns it."""
    card = Path(card).resolve()
    if isinstance(target, dict):
        target = {key: value for key, value in target.items() if value is not None} or None
    fields = {'zloop_run': run, 'action': action, 'card': str(card), 'revision': revision, 'target': target}
    scope(fields)
    service = service or client()
    path = record_path(card)
    try:
        with state_files.locked(path):
            record = read_requests(path)
            requests = record['requests']

            def save():
                state_files.write_atomic(path, json.dumps(record, indent=2) + '\n', mode=0o600)

            def record_open(answer):
                request, issued, expires, notified = answer
                if request in requests:
                    raise human_intent.WaitingOnUser(f'authorization request {request} was already used')
                requests[request] = {'fields': fields, 'issued_at': issued, 'expires_at': expires,
                                     'status': 'pending', 'notified': notified, 'statement': None, 'origin': None,
                                     'human_presence_proved': None, 'consumed_at': None}
                save()
                until = datetime.fromtimestamp(expires, timezone.utc).isoformat(timespec='seconds')
                raise human_intent.WaitingOnUser(f'authorization request {request} for {action} on {card} waits for the '
                                                 f"owner's decision until {until}; run the same command again once it is decided; "
                                                 f'{BY_MESSAGE}')

            if message is not None:
                proof = answer_with(message, card, fields, record, service, time.time())
                save()
                return proof

            pending = next(((request, entry) for request, entry in requests.items()
                            if entry['status'] == 'pending' and entry['fields'] == fields), None)
            if pending:
                request, entry = pending
                if time.time() < entry['expires_at'] and not entry['notified']:
                    # Opening the same fields again retries the owner's notification.
                    answer = opened(ask(service.open, dict(fields, ask=question(card, action, target)), MAX_TTL), time.time())
                    if answer[0] != request:
                        entry['status'] = 'expired'
                        record_open(answer)
                    entry.update(issued_at=answer[1], expires_at=answer[2], notified=answer[3])
                    save()
                if time.time() < entry['expires_at']:
                    try:
                        answer = ask(service.decision, request, fields)
                    except authorizer_transport.Refused as error:
                        if error.code != 'unknown_request':
                            raise
                        entry['status'] = 'void'
                        save()
                        raise human_intent.WaitingOnUser(
                            f'authorization request {request} is void: the authorization service does not know it '
                            '(unknown_request); the gate stays blocked; run the same command to open a new request '
                            'for the same fields') from None
                    kind, statement = decided(answer, request)
                    if kind == 'pending':
                        raise human_intent.WaitingOnUser(f'authorization request {request} is still pending; {BY_MESSAGE}')
                    if kind in STOP:
                        entry['status'] = kind
                        save()
                        raise human_intent.WaitingOnUser(f'authorization request {request} was {kind}; the gate is '
                                                         'blocked; run the same command to open a new request'
                                                         + (f'; {BY_MESSAGE}' if kind == 'expired' else ''))
                    if kind in REFUSE:
                        entry['status'] = REFUSE[kind]
                        save()
                        reason = {'consumed': 'was already consumed (a replay)', 'mismatch': 'does not match this '
                                  'scope (mismatch)', 'rejected': 'was rejected'}[kind]
                        raise human_intent.WaitingOnUser(f'authorization request {request} {reason}; refused; run '
                                                         'the same command to open a new request')
                    if answer.get('origin') != ORIGIN or answer.get('human_presence_proved') is not False:
                        raise human_intent.WaitingOnUser(f'the approval of authorization request {request} is not '
                                                         'account-only')
                    now = time.time()
                    if now < entry['issued_at']:
                        raise human_intent.WaitingOnUser(f'authorization request {request} was issued after now; '
                                                         'the gate stays blocked')
                    if now < entry['expires_at']:
                        if any(other['statement'] == statement for other in requests.values()):
                            raise human_intent.WaitingOnUser(f'statement {statement} already authorized another '
                                                             'request')
                        entry.update(status='consumed', statement=statement, origin=ORIGIN,
                                     human_presence_proved=False, consumed_at=int(now))
                        save()
                        return {'request': request, 'statement': statement, 'origin': ORIGIN,
                                'human_presence_proved': False}
                entry['status'] = 'expired'
                save()
                raise human_intent.WaitingOnUser(f'authorization request {request} expired. Run the same command '
                                                 f'to open a new request; {BY_MESSAGE}')
            record_open(opened(ask(service.open, dict(fields, ask=question(card, action, target)), MAX_TTL), time.time()))
    except Unavailable as error:
        raise human_intent.WaitingOnUser(f'authorization service unavailable ({error}); the gate stays blocked') from None
    except authorizer_transport.Refused as error:
        raise human_intent.WaitingOnUser(f'{error}; the gate stays blocked') from None
    except (OSError, ValueError) as error:
        raise human_intent.WaitingOnUser(str(error)) from None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    verbs = parser.add_subparsers(dest='command', required=True)
    requests = verbs.add_parser('requests', help='check and print the authorization request record of a run card')
    requests.add_argument('card', type=Path)
    requests.add_argument('--check', action='store_true', required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(read_requests(record_path(args.card)), indent=2))
    except ValueError as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()

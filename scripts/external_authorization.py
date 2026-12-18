#!/usr/bin/env python3
"""Ask an independent authorization service whether the owner approved a pending gate action.

`external_authorization.py requests <card> --check` validates and prints the request record beside the card; it exits
0 for a valid record and 1 for an invalid one.

A gate opens one request for its exact scope (action, run, card, revision, target) and waits, naming the request id.
On a later run it asks for that request's decision with the scope it is about to change: only an `approved` decision
from an account-only origin advances, once per request and once per statement. A `consumed` decision advances the
same way only as this client's own approval whose answer was lost: the request is still pending here and has not
advanced the gate, its statement is recorded here for no request, the local clock is before its `expires_at`, and the
origin is account-only without proved human presence; any other `consumed` is a replay. `pending` keeps waiting. The
final decisions `expired`, `revoked` and `invalidated` stop the gate, and a replay, `mismatch` and `rejected` refuse
it; each is recorded as the request's status, and the next run opens a new request. The tool error `unknown_request`
at `decision` marks the request `void`: the service no longer knows it, and the next run opens a new request with the
same fields. An unavailable service, a timeout or an unreadable answer changes nothing, so the next run retries the
same request. Any other refused call (HTTP 401, `invalid_arguments`, `card_too_long`, `unknown_request` at `open`) and
a scope outside the service's field rules also change nothing; the latter sends nothing. `authorizer_transport.py`
carries the calls.
"""
import argparse
from datetime import datetime, timezone
import json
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
REFUSE = {'consumed': 'replayed', 'mismatch': 'mismatch', 'rejected': 'rejected'}  # Decision: recorded status.
Unavailable = authorizer_transport.Unavailable


def client():
    """The service's `open(fields, ttl)` and `decision(request, fields)`."""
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


def lost_approval(entry, answer, requests, now):
    """Whether a `consumed` answer is this client's own approval whose `approved` answer never arrived."""
    return (entry['status'] == 'pending' and entry['statement'] is None and entry['consumed_at'] is None
            and all(other['statement'] != answer['statement'] for other in requests.values())
            and now < entry['expires_at']
            and answer['origin'] == ORIGIN and answer['human_presence_proved'] is False)


def text(value):
    return (isinstance(value, str) and 1 <= len(value) <= 256
            and not any(unicodedata.category(character) == 'Cc' for character in value))


def scope(fields):
    """Refuse fields outside the service's rules: strings of 1-256 characters without control characters, and a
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


def authorized(card, action, revision, *, run, target=None, service=None):
    """Return the consumed approval for this exact scope, or raise WaitingOnUser naming the pending request."""
    if action not in human_intent.ATTESTED_ACTIONS:
        raise human_intent.WaitingOnUser('external authorization is disabled for this action')
    card = Path(card).resolve()
    if isinstance(target, dict):
        target = {key: value for key, value in target.items() if value is not None} or None
    fields = {'zloop_run': run, 'action': action, 'card': str(card), 'revision': revision, 'target': target}
    scope(fields)
    service = service or client()
    path = record_path(card)
    note = ''
    try:
        with state_files.locked(path):
            record = read_requests(path)
            requests = record['requests']

            def save():
                state_files.write_atomic(path, json.dumps(record, indent=2) + '\n', mode=0o600)

            def record_open(answer=None):
                answer = answer or opened(ask(service.open, fields, MAX_TTL), time.time())
                request, issued, expires, notified = answer
                if request in requests:
                    raise human_intent.WaitingOnUser(f'authorization request {request} was already used')
                requests[request] = {'fields': fields, 'issued_at': issued, 'expires_at': expires,
                                     'status': 'pending', 'notified': notified, 'statement': None, 'origin': None,
                                     'human_presence_proved': None, 'consumed_at': None}
                save()
                return request, expires

            pending = next(((request, entry) for request, entry in requests.items()
                            if entry['status'] == 'pending' and entry['fields'] == fields), None)
            replacement = None
            if pending:
                request, entry = pending
                if time.time() < entry['expires_at'] and not entry['notified']:
                    # Opening the same fields again retries the owner's notification.
                    answer = opened(ask(service.open, fields, MAX_TTL), time.time())
                    if answer[0] != request:
                        replacement = answer  # The service makes a new request only once the old one expired.
                    else:
                        entry.update(issued_at=answer[1], expires_at=answer[2], notified=answer[3])
                        save()
                if replacement is None and time.time() < entry['expires_at']:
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
                        raise human_intent.WaitingOnUser(f'authorization request {request} is still pending')
                    if kind in STOP:
                        entry['status'] = kind
                        save()
                        raise human_intent.WaitingOnUser(f'authorization request {request} was {kind}; the gate is '
                                                         'blocked; run the same command to open a new request')
                    if kind in REFUSE and not (kind == 'consumed'
                                               and lost_approval(entry, answer, requests, time.time())):
                        entry['status'] = REFUSE[kind]
                        save()
                        reason = {'consumed': 'was already consumed (a replay)', 'mismatch': 'does not match this '
                                  'scope (mismatch)', 'rejected': 'was rejected'}[kind]
                        raise human_intent.WaitingOnUser(f'authorization request {request} {reason}; refused; run '
                                                         'the same command to open a new request')
                    if answer.get('origin') != ORIGIN or answer.get('human_presence_proved') is not False:
                        raise human_intent.WaitingOnUser(f'the approval of authorization request {request} is not '
                                                         'account-only')
                    if time.time() < entry['issued_at']:
                        raise human_intent.WaitingOnUser(f'authorization request {request} was issued after now; '
                                                         'the gate stays blocked')
                    if time.time() < entry['expires_at']:
                        if any(other['statement'] == statement for other in requests.values()):
                            raise human_intent.WaitingOnUser(f'statement {statement} already authorized another '
                                                             'request')
                        entry.update(status='consumed', statement=statement, origin=ORIGIN,
                                     human_presence_proved=False, consumed_at=int(time.time()))
                        save()
                        return {'request': request, 'statement': statement, 'origin': ORIGIN,
                                'human_presence_proved': False}
                entry['status'] = 'expired'
                save()
                note = f'authorization request {request} expired. '
            request, expires = record_open(replacement)
    except Unavailable as error:
        raise human_intent.WaitingOnUser(f'authorization service unavailable ({error}); the gate stays blocked') from None
    except authorizer_transport.Refused as error:
        raise human_intent.WaitingOnUser(f'{error}; the gate stays blocked') from None
    except (OSError, ValueError) as error:
        raise human_intent.WaitingOnUser(str(error)) from None
    until = datetime.fromtimestamp(expires, timezone.utc).isoformat(timespec='seconds')
    raise human_intent.WaitingOnUser(f'{note}authorization request {request} for {action} on {card} waits for the '
                                     f"owner's decision until {until}; run the same command again once it is decided")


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

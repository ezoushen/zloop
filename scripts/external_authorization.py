#!/usr/bin/env python3
"""Ask an independent authorization service whether the owner approved a pending gate action.

`external_authorization.py requests <card> --check` validates and prints the request record beside the card; it exits
0 for a valid record and 1 for an invalid one.

A gate opens one request for its exact scope (action, run, card, revision, target) and waits, naming the request id.
On a later run it asks for that request's decision with the scope it is about to change: only an `approved` decision
from an account-only origin advances, once per request and once per statement. A pending, rejected, expired, replayed
or unreadable answer leaves the gate waiting. The service's wire interface is not pinned yet, so no transport ships and
the default client reports the service unavailable.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import human_intent  # noqa: E402
import state_files  # noqa: E402


MAX_TTL = 3600
ORIGIN = 'account-only'
IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}')


class Unavailable(Exception):
    """The authorization service gave no usable answer."""


class Client:
    """The two operations of the authorization contract. A transport implements both; until the service's wire
    interface is confirmed none ships, so this client answers neither."""

    def open(self, fields, ttl):
        """Register a request for `fields`, valid for at most `ttl` seconds: {'id', 'issued_at', 'expires_at'}."""
        raise Unavailable('no authorization service transport is configured')

    def decision(self, request, fields):
        """The decision on `request` for the current `fields`:
        {'decision': approved|pending|rejected, 'statement', 'origin', 'human_presence_proved'}."""
        raise Unavailable('no authorization service transport is configured')


def client():
    return Client()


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
    """Call the service, turning a transport failure into Unavailable."""
    try:
        answer = operation(*args)
    except (Unavailable, OSError, ValueError, TypeError, KeyError) as error:
        raise Unavailable(str(error) or type(error).__name__) from None
    if not isinstance(answer, dict):
        raise Unavailable('malformed answer')
    return answer


def opened(answer, now):
    request, issued, expires = answer.get('id'), answer.get('issued_at'), answer.get('expires_at')
    if (not isinstance(request, str) or not IDENTIFIER.fullmatch(request) or type(issued) is not int
            or type(expires) is not int or not issued < expires <= issued + MAX_TTL or expires <= now):
        raise Unavailable('malformed open answer')
    return request, issued, expires


def decided(answer):
    kind = answer.get('decision')
    if kind not in ('approved', 'pending', 'rejected'):
        raise Unavailable('malformed decision answer')
    statement = answer.get('statement')
    if kind == 'approved' and (not isinstance(statement, str) or not IDENTIFIER.fullmatch(statement)):
        raise Unavailable('malformed decision answer')
    return kind, statement


def authorized(card, action, revision, *, run, target=None, service=None):
    """Return the consumed approval for this exact scope, or raise WaitingOnUser naming the pending request."""
    if action not in human_intent.ATTESTED_ACTIONS:
        raise human_intent.WaitingOnUser('external authorization is disabled for this action')
    card = Path(card).resolve()
    fields = {'action': action, 'zloop_run': run, 'card': str(card), 'revision': revision, 'target': target}
    service = service or client()
    path = record_path(card)
    note = ''
    try:
        with state_files.locked(path):
            record = read_requests(path)
            requests = record['requests']

            def save():
                state_files.write_atomic(path, json.dumps(record, indent=2) + '\n', mode=0o600)

            pending = next(((request, entry) for request, entry in requests.items()
                            if entry['status'] == 'pending' and entry['fields'] == fields), None)
            if pending:
                request, entry = pending
                if time.time() < entry['expires_at']:
                    answer = ask(service.decision, request, fields)
                    kind, statement = decided(answer)
                    if kind == 'pending':
                        raise human_intent.WaitingOnUser(f'authorization request {request} is still pending')
                    if kind == 'rejected':
                        entry['status'] = 'rejected'
                        save()
                        raise human_intent.WaitingOnUser(f'authorization request {request} was rejected; run the '
                                                         'same command to open a new request')
                    if answer.get('origin') != ORIGIN or answer.get('human_presence_proved') is not False:
                        raise human_intent.WaitingOnUser(f'the approval of authorization request {request} is not '
                                                         'account-only')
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
            request, issued, expires = opened(ask(service.open, fields, MAX_TTL), time.time())
            if request in requests:
                raise human_intent.WaitingOnUser(f'authorization request {request} was already used')
            requests[request] = {'fields': fields, 'issued_at': issued, 'expires_at': expires, 'status': 'pending',
                                 'statement': None, 'origin': None, 'human_presence_proved': None,
                                 'consumed_at': None}
            save()
    except Unavailable as error:
        raise human_intent.WaitingOnUser(f'authorization service unavailable ({error}); the gate stays blocked') from None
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

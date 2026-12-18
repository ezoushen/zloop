"""Read and bind the active T3 user item for a pending control authorization."""
import argparse
from contextlib import ExitStack
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import time
from urllib.parse import urlsplit

import state_files


FRESH_SECONDS = 300
ATTESTED_ACTIONS = ('confirm', 'phase-advance', 'take-over')
IRREVERSIBLE_ACTIONS = ('merge', 'deploy', 'production-change')
SIGNED_FIELDS = ('provider', 'card', 'action', 'scope_sha256', 'issued_at', 'expires_at', 'nonce', 'chat_message_id')
ORIGINS = ('web', 'mobile')
PAGE_LIMIT = 100
MAX_PAGES = 20
ROOT = Path(__file__).resolve().parents[1]
# A deployment that keeps its pin outside the checkout points this at an external registry;
# an empty value falls through to the shipped file, never to the working directory.
PROVIDER_REGISTRY = Path(os.environ.get('ZLOOP_ATTESTATION_REGISTRY')
                         or ROOT / 'runtime' / 'resources' / 'attestation-providers.md')


class WaitingOnUser(ValueError):
    """The pending action lacks verified user authority."""


class NoMatchingItem(ValueError):
    """T3 was read and the active turn holds no fresh matching human response: the user can still send one."""


def refusal(error):
    """The reason a T3 read refused, when it gave one; any other failure is an unreadable or incomplete answer."""
    return (str(error) if type(error) in (ValueError, NoMatchingItem)
            else 'the T3 provenance read is unavailable or incomplete')


def canonical_hash(value):
    """Hash the exact action scope with canonical JSON encoding."""
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def canonical_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def attestation_scope_hash(card, action, revision):
    return canonical_hash({'card': card, 'action': action, 'revision': revision})


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate JSON key')
    return result


def validate_schema(value, name):
    from jsonschema import Draft202012Validator

    schema = json.loads((ROOT / 'schemas' / f'{name}.schema.json').read_text())
    if not Draft202012Validator(schema).is_valid(value):
        raise ValueError(f'invalid {name}')


def attestation_providers():
    """Load pins from the installed registry, independent of the card's worktree and proof."""
    try:
        blocks = re.findall(r'^\x60\x60\x60json\n(.*?)^\x60\x60\x60$', PROVIDER_REGISTRY.read_text(), re.M | re.S)
        if len(blocks) != 1:
            raise ValueError('expected one registry block')
        providers = json.loads(blocks[0], object_pairs_hook=unique_object)
        validate_schema(providers, 'attestation-providers')
    except (OSError, ValueError, ImportError, RecursionError):
        raise WaitingOnUser('invalid attestation provider registry') from None
    return {provider: bytes.fromhex(pin) for provider, pin in providers.items()}


def verify_signature(key, signature, payload):
    """Verify the signed fields in order against a pinned raw public key."""
    try:
        from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        raise WaitingOnUser('attestation signature verification unavailable') from None
    message = '|'.join(str(payload[field]) for field in SIGNED_FIELDS).encode('utf-8')
    try:
        Ed25519PublicKey.from_public_bytes(key).verify(signature, message)
    except InvalidSignature:
        raise WaitingOnUser('attestation signature verification failed') from None
    except UnsupportedAlgorithm:
        raise WaitingOnUser('attestation signature verification unavailable') from None


def ledger_path(card):
    return card.resolve().with_name('attestations.json')


def read_attestations(path):
    """Read consumed nonces, refusing malformed or unreadable state."""
    try:
        try:
            ledger = json.loads(path.read_bytes(), object_pairs_hook=unique_object)
        except FileNotFoundError:
            return {'schema': 2, 'nonces': {}}
        validate_schema(ledger, 'attestation-ledger')
        if type(ledger['schema']) is not int:
            raise ValueError('invalid attestation-ledger')
    except (OSError, ValueError, ImportError, RecursionError):
        raise ValueError('invalid attestation replay ledger') from None
    if ledger['schema'] == 1:
        return {'schema': 2, 'nonces': dict.fromkeys(ledger['nonces'])}
    return ledger


def consume_attestation(card, payload, action, revision):
    path = ledger_path(card)
    try:
        with state_files.locked(path):
            ledger = read_attestations(path)
            nonces = ledger['nonces']
            if payload['nonce'] in set(nonces):
                raise ValueError('attestation nonce already consumed')
            now = time.time()
            if now >= payload['expires_at']:
                raise ValueError('attestation expired')
            if now < payload['issued_at']:
                raise ValueError('attestation not yet valid')
            card_id = str(card.resolve())
            scope = attestation_scope_hash(card_id, action, revision)
            if (payload['card'], payload['action'], payload['scope_sha256']) != (card_id, action, scope):
                raise ValueError('attestation scope does not match the requested action and card revision')
            nonces[payload['nonce']] = {field: payload[field] for field in ('provider', 'action', 'chat_message_id')}
            state_files.write_atomic(path, json.dumps(ledger, indent=2) + '\n', mode=0o600)
    except (OSError, ValueError) as error:
        raise WaitingOnUser(str(error)) from None


def attested(path, card, action, revision):
    """Verify the signed scope and consume its nonce before the caller records the action."""
    try:
        payload = json.loads(path.read_bytes(), object_pairs_hook=unique_object)
        validate_schema(payload, 'attestation')
        if any(type(payload[field]) is not int for field in ('issued_at', 'expires_at')):
            raise ValueError('invalid attestation')
        for field in ('card', 'chat_message_id'):
            payload[field].encode('utf-8')
        signature = bytes.fromhex(payload.pop('signature'))
    except (OSError, ValueError, ImportError, RecursionError):
        raise WaitingOnUser('invalid attestation object or unavailable schema validation') from None
    if action in IRREVERSIBLE_ACTIONS or payload['action'] in IRREVERSIBLE_ACTIONS:
        raise WaitingOnUser('attestation cannot authorize an irreversible action')
    if action not in ATTESTED_ACTIONS:
        raise WaitingOnUser('attestation scope is disabled')
    key = attestation_providers().get(payload['provider'])
    if key is None:
        raise WaitingOnUser('unregistered attestation provider')
    verify_signature(key, signature, payload)
    consume_attestation(card, payload, action, revision)
    return payload


def attestation_source(proof):
    """Format a verified attestation for a card or control event."""
    return 'attested({provider}:{action}:{scope_sha256}:{issued_at}:{nonce})'.format(**proof)


def runtime_record():
    """Read the runtime through owned directories anchored at the OS account home."""
    uid = os.getuid()
    home = Path(pwd.getpwuid(uid).pw_dir)
    if not home.is_absolute():
        raise ValueError('the OS account home is unavailable')
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with ExitStack() as stack:
        parent = None
        for path in (home, '.t3', 'userdata'):
            parent = os.open(path, flags | os.O_DIRECTORY, dir_fd=parent)
            stack.callback(os.close, parent)
            info = os.fstat(parent)
            if info.st_uid != uid or info.st_mode & 0o022:
                raise ValueError('the local T3 runtime directory is not trusted')
        with os.fdopen(os.open('server-runtime.json', flags, dir_fd=parent)) as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
                raise ValueError('the local T3 runtime file is not trusted')
            raw = handle.read(8193)
            if len(raw) > 8192:
                raise ValueError('the local T3 runtime record is too large')
    return json.loads(raw)


def listener_owned_by(pid, address, port):
    """Identify the process listening on this loopback port, including wildcard bindings."""
    try:
        result = subprocess.run(['/usr/sbin/lsof', '-nP', f'-iTCP:{port}', '-sTCP:LISTEN', '-Fpn'],
                                capture_output=True, text=True, check=True, timeout=2, env={'LC_ALL': 'C'})
    except (OSError, subprocess.SubprocessError):
        return False
    owner, owners = None, set()
    for line in result.stdout.splitlines():
        if line.startswith('p'):
            owner = line[1:]
        elif line in (f'n*:{port}', f'n{address}:{port}', f'n[{address}]:{port}'):
            owners.add(owner)
    return owners == {str(pid)}


def local_runtime():
    """Verify the OS account's loopback runtime and its listening process."""
    runtime = runtime_record()
    origin, pid, port = runtime['origin'], runtime['pid'], runtime['port']
    parsed = urlsplit(origin)
    if (type(pid) is not int or pid < 1 or type(port) is not int or not 0 < port <= 65535
            or parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', '::1')
            or parsed.port != port or parsed.username is not None or parsed.password is not None
            or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
        raise ValueError('the T3 runtime endpoint is not loopback')
    if not listener_owned_by(pid, parsed.hostname, port):
        raise ValueError('the local T3 listener does not belong to the T3 runtime')
    return origin.rstrip('/')


def t3_credential():
    """Whether this session holds T3's credential, which lets it read who sent a message in its T3 conversation."""
    return bool(os.environ.get('T3_MCP_BEARER_TOKEN'))


def local_mcp():
    """Give the host's local MCP endpoint and inherited credential, or refuse the transport."""
    token = os.environ.get('T3_MCP_BEARER_TOKEN')
    if not token:
        raise ValueError('the local T3 read credential is unavailable')
    endpoint = local_runtime() + '/mcp'
    if os.environ.get('T3_MCP_URL') != endpoint:
        raise ValueError('the MCP endpoint does not match the local T3 runtime')
    return endpoint, token


def current_item(thread):
    """Get the only user item for the active T3 turn of the bound thread."""
    import t3_mcp

    endpoint, token = local_mcp()
    args = {'threadId': thread, 'limit': PAGE_LIMIT, 'view': 'messages'}
    snapshot = candidate = None
    seen = set()
    deadline = time.monotonic() + 12
    for _ in range(MAX_PAGES):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        code, answer = t3_mcp.call(endpoint, token, 't3_thread_read', args, min(4, remaining / 3), local=True)
        if code:
            raise ValueError('the local T3 thread read failed')
        owner = answer['thread']
        run = owner['activeRunId']
        if owner['threadId'] != thread or owner['archived'] is not False or not isinstance(run, str) or not run:
            raise ValueError('the T3 read did not identify the bound active run')
        runs = [entry for entry in answer['recentRuns'] if entry.get('runId') == run]
        if len(runs) != 1 or type(owner['itemCount']) is not int:
            raise ValueError('the T3 read did not identify the bound active run')
        identity = (run, runs[0]['requestedAt'], owner['itemCount'])
        if snapshot is not None and snapshot != identity:
            raise ValueError('the active T3 thread changed during pagination')
        snapshot = identity

        before = args.get('beforePosition')
        items = answer['items']
        more, cursor = answer['hasMore'], answer.get('earlierPosition')
        if (not isinstance(items, list) or len(items) > PAGE_LIMIT or type(more) is not bool
                or not items and (more or before is not None)):
            raise ValueError('the T3 pagination is incomplete')
        positions = set()
        for item in items:
            position, item_id = item['position'], item['itemId']
            if (type(position) is not int or position < 0 or position in positions
                    or before is not None and position >= before or not isinstance(item_id, str)
                    or not item_id or item_id in seen):
                raise ValueError('the T3 pagination repeated or skipped its cursor')
            positions.add(position)
            seen.add(item_id)
            if item['runId'] == run and item['type'] == 'user_message':
                if candidate is not None or item.get('sourceThreadId') != thread:
                    raise NoMatchingItem('the current T3 user item is absent or ambiguous')
                candidate = item
        if not more:
            if candidate is None:
                raise NoMatchingItem('the current T3 user item is absent or ambiguous')
            return runs[0], candidate
        if type(cursor) is not int or cursor != min(positions):
            raise ValueError('the T3 pagination cursor did not match the oldest item')
        args['beforePosition'] = cursor
    raise ValueError('the T3 pagination did not complete within its read limit')


def human_turn(bound_thread, is_command):
    """Where this session holds T3's credential, attest that a person started the bound thread's active turn from the
    T3 app with the command `is_command` recognises, so a relayed or agent-sent one changes nothing there; None where
    the session holds none."""
    if not t3_credential():
        return None
    if not bound_thread:
        raise WaitingOnUser('the typed command could not be traced to a person in T3: no current T3 thread is bound '
                            'to this card. To authorize this action, confirm a fresh run card in T3.')
    thread = os.environ.get('T3CODE_THREAD_ID')
    try:
        if thread != bound_thread:
            raise ValueError('no current T3 thread is bound to this card')
        run, item = current_item(thread)
        item_id = item['itemId']
        if (not isinstance(item_id, str) or not item_id or item['createdBy'] != 'user'
                or item['creationSource'] not in ORIGINS or item['visibility'] != 'local'
                or not is_command(item['text'])):
            raise ValueError('a person did not start the current T3 turn from the T3 app with that command')
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as error:
        raise WaitingOnUser(f'the typed command could not be traced to a person in T3 ({refusal(error)}). The user '
                            'types it in the bound T3 conversation') from None
    return {'thread': thread, 'run': run['runId'], 'item': item_id, 'origin': item['creationSource']}


def verify(card, text, action, words, bound_thread, *, target=None, provider_sessions=(), consumed=()):
    """Attest a fresh exact response for this card state and action, or request scoped human input."""
    if not bound_thread:
        remedy = 'To authorize this action, confirm a fresh run card in T3.'
        raise WaitingOnUser(f'human intent for {action}: no current T3 thread is bound to this card. {remedy}')
    thread = os.environ.get('T3CODE_THREAD_ID')
    scope = {'card': str(card.resolve()), 'view': canonical_hash(text), 'action': action,
             'thread': bound_thread, 'target': target}
    if provider_sessions:
        scope['provider_sessions'] = provider_sessions
    challenge = canonical_hash(scope)
    expected = f'{words}\nzloop-intent: {challenge}'
    accepted = [expected]
    if (action == 'take-over' and words == 'autopilot --take-over'
            and os.environ.get('PI_SESSION_ID') in provider_sessions):
        accepted.extend(['/zloop:' + expected, '$' + expected])
    try:
        if not thread or thread != bound_thread:
            raise ValueError('no current T3 thread is bound to this card')
        run, item = current_item(thread)
        requested = datetime.fromisoformat(run['requestedAt'])
        at = requested.timestamp()
        now = time.time()
        item_id = item['itemId']
        if (requested.tzinfo is None or not isinstance(item.get('messageId'), str) or not item['messageId']
                or item.get('textTruncated') is not False or not isinstance(item_id, str) or not item_id or item_id in consumed
                or item['createdBy'] != 'user' or item['creationSource'] not in ORIGINS
                or item['visibility'] != 'local' or item['text'] not in accepted
                or not now - FRESH_SECONDS < at <= now):
            raise NoMatchingItem('the current T3 item is not a fresh matching human response')
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as error:
        destination = f' for {json.dumps(target, sort_keys=True)}' if target else ''
        if provider_sessions:
            destination += f' with provider sessions {json.dumps(provider_sessions)}'
        request = f'human intent for {action} on {card.resolve()}{destination}'
        if isinstance(error, NoMatchingItem):
            raise WaitingOnUser(f'{request} could not be verified ({error}). Ask the bound T3 user to send '
                                f'exactly:\n{expected}') from None
        raise WaitingOnUser(f'{request} cannot be verified from this session ({refusal(error)}). No message the user '
                            'sends can pass until that is fixed') from None
    return {'thread': thread, 'run': run['runId'], 'item': item_id, 'origin': item['creationSource'], 'at': at,
            'scope': scope, 'challenge': challenge}


def main():
    parser = argparse.ArgumentParser(description='Check attestation state.')
    verbs = parser.add_subparsers(dest='command', required=True)
    ledger = verbs.add_parser('attestations', help='check and print the consumed nonces for a run card')
    ledger.add_argument('card', type=Path)
    providers = verbs.add_parser('providers', help='check and list registered attestation providers')
    for verb in (ledger, providers):
        verb.add_argument('--check', action='store_true', required=True)
    args = parser.parse_args()
    try:
        result = (read_attestations(ledger_path(args.card)) if args.command == 'attestations'
                  else sorted(attestation_providers()))
        print(json.dumps(result, indent=2))
    except ValueError as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()

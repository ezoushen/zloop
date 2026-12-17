"""Atomic writes and locked updates for the state files the stop hooks read.

write_atomic(path, text) replaces a file whole: an interrupted write leaves the old content, never an empty or partial
file. The new text goes to a temporary file in the same directory, then renames over the target.

`with locked(path):` holds an exclusive lock on a sibling `<name>.lock` file, so a read-modify-write of path by
concurrent commands runs one at a time and none loses another's update. The directory must exist.
"""
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile


CONTROL_NAME = 'autopilot-control.json'
ATTESTED_SOURCE = re.compile(r'attested\([a-z0-9][a-z0-9_-]{0,63}:(?:confirm|phase-advance|take-over):'
                             r'[0-9a-f]{64}:[1-9][0-9]{0,9}:[0-9a-f]{32}\)')


def digest(data):
    """Hash exact file bytes."""
    return hashlib.sha256(data).hexdigest()


def validate_confirmation_source(value):
    """Validate the recorded direct, relayed or attested provenance format."""
    if isinstance(value, str) and value.startswith('attested('):
        if not ATTESTED_SOURCE.fullmatch(value):
            raise ValueError('Invalid confirmed-by: expected attested(provider:scope:sha:ts:nonce)')
    elif value != 'human' and not re.fullmatch(r'relayed\([^()\s]+(?: +[^()\s]+)*\)', value):
        raise ValueError('Invalid confirmed-by: expected human or relayed(agent)')


def state_fields(text, *, validate_authority=True):
    """Read State lines, validating authority fields unless diagnosing the rejected view."""
    heading = re.search(r'^## State[ \t]*$', text, re.M)
    fields = {}
    for line in re.split(r'^## ', text[heading.end():], maxsplit=1, flags=re.M)[0].splitlines() if heading else []:
        key, colon, value = line.partition(':')
        if colon and re.fullmatch(r'[a-z-]+', key):
            value = value.strip()
            if validate_authority and key in ('confirmed-by', 'delivery'):
                if key in fields:
                    raise ValueError(f'Duplicate {key} in card State')
                if key == 'confirmed-by':
                    validate_confirmation_source(value)
                elif value != 'pr-only':
                    raise ValueError('Invalid delivery: expected pr-only')
            fields.setdefault(key, '' if value.startswith('<') else value)
    return fields


def local_checkout(card):
    """Match the local board’s main checkout requirement, then require a commit and no remotes."""
    repo = Path(card).resolve().parents[2]

    def git(*args):
        return subprocess.run(['git', *args], cwd=repo, check=True, capture_output=True, text=True, timeout=5).stdout

    try:
        return (git('rev-parse', '--show-toplevel') == f'{repo}\n'
                and git('rev-parse', '--path-format=absolute', '--git-common-dir') == f'{repo}/.git\n'
                and bool(git('rev-parse', '--verify', 'HEAD^{commit}').strip()) and not git('remote'))
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def confirmation_binding(card, fields):
    """Bind the local intent receipt to the card and the human decision that confirm verified."""
    keys = ('confirmed', 'confirmed-by', 'confirmation-item', 'intent-thread', 'mode', 'board', 'delivery')
    return {'card': str(Path(card).resolve()), **{key: fields.get(key, '') for key in keys}}


def local_eligible(card, fields):
    """Recheck the verified decision without requiring the original T3 turn to still be active."""
    confirmed = fields.get('confirmed', '')
    if (not fields.get('confirmation-item') or not fields.get('intent-thread')
            or not re.fullmatch(r'\d{4}-\d\d-\d\d "\S+(?: \S+)*"', confirmed)
            or fields.get('mode') not in ('full', 'direct') or fields.get('board') != 'local'
            or fields.get('delivery') or fields.get('confirmed-by') != 'human'):
        return False
    try:
        datetime.date.fromisoformat(confirmed[:10])
        receipt = json.loads(Path(card).with_name('local-confirmation.json').read_text())
    except (OSError, ValueError):
        return False
    return (isinstance(receipt, dict) and receipt.get('binding') == confirmation_binding(card, fields)
            and bool(re.fullmatch('[a-f0-9]{64}', str(receipt.get('challenge')))) and local_checkout(card))


def local_probe(fields, card):
    """The route survives a damaged result or failed reprobe until a successful GitHub probe."""
    probe = fields.get('publish-probe', '')
    if fields.get('publish-route') in ('pending-local', 'local'):
        return True
    if re.fullmatch(r'ok \S+ [\w.-]+/[\w.-]+', probe):
        return False
    return (Path(card).with_name('local-confirmation.json').is_file()
            or (probe.startswith('ok') and bool(re.search(r'\slocal', probe, re.I))))


def local_problem(card, fields, terminal=''):
    """Recheck a local probe at each use, leaving older deliveries and GitHub probes alone."""
    probe = fields.get('publish-probe', '')
    if not local_probe(fields, card):
        return None
    if not probe and not terminal and not fields.get('publish-route'):
        return None  # An active card can be adopted before probing.
    if fields.get('publish-route') != 'local':
        return 'local publish probe has not passed'
    try:
        stamp = datetime.datetime.strptime(probe, 'ok %Y-%m-%dT%H:%M:%SZ local')
    except ValueError:
        return 'malformed local publish probe'
    if stamp.strftime('ok %Y-%m-%dT%H:%M:%SZ local') != probe or not local_eligible(card, fields):
        return 'local publish probe no longer valid for this card or checkout'
    if terminal in ('delivered', 'merged'):
        return 'local publish probe requires delivered-local'


def write_atomic(path, text, mode=None):
    path = Path(path)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.name}.', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode if mode is not None else path.stat().st_mode & 0o777 if path.exists() else 0o644)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


@contextlib.contextmanager
def locked(path):
    path = Path(path)
    with open(path.with_name(path.name + '.lock'), 'a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


BINDING = 'orchestrator.json'


def read_binding(path):
    """The validated orchestrator binding, or None, and its raw text for attributing a malformed file."""
    try:
        raw = path.read_text(errors='replace')
    except OSError:
        return None, ''
    try:
        binding = json.loads(raw)
        if (isinstance(binding, dict) and (binding.get('pane') is None or isinstance(binding['pane'], str))
                and isinstance(binding.get('sessions'), list)
                and all(isinstance(known, str) for known in binding['sessions'])):
            return binding, raw
    except ValueError:
        pass
    return None, raw


def binding_owner(binding):
    """Who holds the workstream: the lease's owner, else (a binding from before leases) its first host session, else
    its Herdr pane."""
    return binding.get('owner') or (binding['sessions'][0] if binding['sessions'] else f"pane:{binding.get('pane')}")


def held_by(binding, sessions, pane):
    """Whether the session (its host session IDs and Herdr pane) is the binding's holder: a shared host session
    decides, else the pane when either side records no session."""
    if binding['sessions'] and sessions:
        return bool(set(binding['sessions']) & set(sessions))
    return bool(pane) and binding.get('pane') == pane

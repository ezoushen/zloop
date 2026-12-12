"""Atomic writes and locked updates for the state files the stop hooks read.

write_atomic(path, text) replaces a file whole: an interrupted write leaves the old content, never an empty or partial
file. The new text goes to a temporary file in the same directory, then renames over the target.

`with locked(path):` holds an exclusive lock on a sibling `<name>.lock` file, so a read-modify-write of path by
concurrent commands runs one at a time and none loses another's update. The directory must exist.
"""
import contextlib
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import tempfile


CONTROL_NAME = 'autopilot-control.json'
ATTESTED_SOURCE = re.compile(r'attested\([a-z0-9][a-z0-9_-]{0,63}:(?:confirm|phase|take-over|merge|production):'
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

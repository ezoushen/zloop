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
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))  # Hooks load this file by path.
import pre_grant  # noqa: E402


CONTROL_NAME = 'autopilot-control.json'
AUTHORIZED_SOURCE = re.compile(r'authorized\([A-Za-z0-9][A-Za-z0-9._-]{0,127}:[A-Za-z0-9][A-Za-z0-9._-]{0,127}'
                               r':account-only:human-presence-unproved\)')


def digest(data):
    """Hash exact file bytes."""
    return hashlib.sha256(data).hexdigest()


class InvalidAuthority(ValueError):
    """A card State authority field is malformed or duplicated."""


def validate_confirmation_source(value):
    """Validate the recorded direct, relayed or externally authorized provenance format."""
    if isinstance(value, str) and value.startswith('authorized('):
        if not AUTHORIZED_SOURCE.fullmatch(value):
            raise InvalidAuthority('Invalid confirmed-by: expected authorized(request:statement:account-only:'
                                   'human-presence-unproved)')
    elif value != 'human' and not re.fullmatch(r'relayed\([^()\s]+(?: +[^()\s]+)*\)', value):
        raise InvalidAuthority('Invalid confirmed-by: expected human or relayed(agent)')


def state_fields(text, *, validate_authority=True, diagnostic=False):
    """Read State lines, validating authority fields unless diagnosing the rejected view."""
    heading = re.search(r'^## State[ \t]*$', text, re.M)
    fields = {}
    authority = {'confirmed-by': [], 'delivery': [], **{key: [] for key in (*pre_grant.LINES, 'grant-binding')}}
    for line in re.split(r'^## ', text[heading.end():], maxsplit=1, flags=re.M)[0].splitlines() if heading else []:
        key, colon, value = line.partition(':')
        if colon and re.fullmatch(r'[a-z-]+', key):
            value = value.strip()
            if key in authority:
                authority[key].append(value)
            fields.setdefault(key, '' if value.startswith('<') else value)
    if validate_authority:
        for key, values in authority.items():
            if not values:
                continue
            if len(values) > 1:
                raise InvalidAuthority(f'Duplicate {key} in card State')
            value = values[0]
            if key == 'confirmed-by':
                validate_confirmation_source(value)
            elif key == 'delivery' and value not in ('pr-only', 'local'):
                raise InvalidAuthority('Invalid delivery: expected pr-only or local')
    elif diagnostic and 'local' in authority['delivery']:
        fields['delivery'] = 'local'
    return fields


def card_git(card, *args):
    """Run a read-only Git query in the repository holding the card's `.scratch/<slug>/` folder."""
    return subprocess.run(['git', *args], cwd=Path(card).resolve().parents[2], check=True, capture_output=True,
                          text=True, timeout=5).stdout


def local_checkout(card):
    """Match the local board’s main checkout requirement, then require a commit."""
    repo = Path(card).resolve().parents[2]

    def git(*args):
        return subprocess.run(['git', *args], cwd=repo, check=True, capture_output=True, text=True, timeout=5).stdout

    try:
        return (git('rev-parse', '--show-toplevel', '--path-format=absolute', '--git-common-dir')
                == f'{repo}\n{repo}/.git\n'
                and bool(git('rev-parse', '--verify', 'HEAD^{commit}').strip()))
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def remote_free(card):
    """Whether the card's repository has no remotes, which only the automatic local route requires."""
    try:
        return not card_git(card, 'remote')
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def confirmation_binding(card, fields):
    """Bind the local intent receipt to the card and the human decision that confirm verified."""
    keys = ('confirmed', 'confirmed-by', 'confirmation-item', 'intent-thread', 'mode', 'board', 'delivery')
    grant = {key: fields.get(key, '') for key in pre_grant.LINES} if pre_grant.declared(fields) else {}
    return {'card': str(Path(card).resolve()), **{key: fields.get(key, '') for key in keys}, **grant}


def receipt_binding(card):
    """The `binding` dict of `local-confirmation.json`, or None when absent or unreadable."""
    try:
        binding = json.loads(Path(card).with_name('local-confirmation.json').read_text()).get('binding')
    except (OSError, ValueError, AttributeError):
        return None
    return binding if isinstance(binding, dict) else None


def local_grant_problem(card, fields):
    """Why the card's grant no longer covers local delivery, or None: no grant (with no grant lines in the receipt), a
    grant that does not list local delivery and matches the receipt, or a local-delivery grant that covers it. Adding,
    changing or deleting grant lines after confirmation — or a receipt written before grant lines were bound — refuses
    local delivery. The delivery check (`--local-evidence`) judges it now, before the end is recorded; an ended
    delivery is judged at its passing publish probe, so it stays delivered once the grant expires."""
    binding = receipt_binding(card)
    if binding is not None:
        saved = {key: binding[key] for key in pre_grant.LINES if key in binding}
        if saved and {key: fields.get(key, '') for key in pre_grant.LINES} != saved:
            return "the card's grant lines changed since the owner confirmed it"
        if not saved and pre_grant.declared(fields):
            return ("the local confirmation receipt does not bind the card's grant lines "
                    '(added after confirmation or written before grant lines were bound)')
    if not pre_grant.declared(fields):
        return None
    try:
        at = None
        if fields.get('terminal') == 'delivered-local':
            at = datetime.datetime.strptime(fields.get('publish-probe', ''), 'ok %Y-%m-%dT%H:%M:%SZ local').replace(
                tzinfo=datetime.timezone.utc)
        if 'local-delivery' not in pre_grant.parse(fields)[0]:
            return None
        return pre_grant.covers(card, Path(card).read_text(), 'local-delivery', scope=('local',), at=at)
    except (OSError, ValueError) as error:
        return f'the grant cannot be read: {error}'


def local_grant_refusal(card, fields):
    """The refusal for a local delivery its grant no longer covers, naming the owner's next step, or None."""
    if problem := local_grant_problem(card, fields):
        # Renewal comes before adoption, so past its grant only a fresh card the owner confirms delivers locally.
        return (f'{problem}: local delivery needs a fresh card the owner confirms, or a renewed `grant-until:` '
                'confirmed again before adoption')
    return None


def local_eligible(card, fields):
    """Recheck the verified decision without requiring the original T3 turn to still be active."""
    confirmed = fields.get('confirmed', '')
    source = fields.get('confirmed-by', '')
    proven = bool(AUTHORIZED_SOURCE.fullmatch(source))  # The owner's decision, whichever conversation carried it.
    if (not fields.get('confirmation-item') or not (proven or source == 'human' and fields.get('intent-thread'))
            or not re.fullmatch(r'\d{4}-\d\d-\d\d "\S+(?: \S+)*"', confirmed)
            or fields.get('mode') not in ('full', 'direct') or fields.get('board') != 'local'
            or fields.get('delivery', '') not in ('', 'local')):
        return False
    try:
        datetime.date.fromisoformat(confirmed[:10])
        receipt = json.loads(Path(card).with_name('local-confirmation.json').read_text())
    except (OSError, ValueError):
        return False
    if local_grant_problem(card, fields):
        return False
    return (isinstance(receipt, dict) and receipt.get('binding') == confirmation_binding(card, fields)
            and bool(re.fullmatch('[a-f0-9]{64}', str(receipt.get('challenge')))) and local_checkout(card)
            and (fields.get('delivery') == 'local' or remote_free(card)))


def local_probe(fields, card):
    """An explicit local choice wins; an inferred route survives until a successful GitHub probe."""
    probe = fields.get('publish-probe', '')
    if fields.get('delivery') == 'local' or fields.get('publish-route') in ('pending-local', 'local'):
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
    if stamp.strftime('ok %Y-%m-%dT%H:%M:%SZ local') == probe and (refusal := local_grant_refusal(card, fields)):
        return refusal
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


def is_lease(binding):
    """Whether an orchestrator binding is a lease (schemas/orchestrator.schema.json): it names its owner and an integer
    revision. A binding without them is not whole, and nothing reads an owner or a revision from it."""
    owner, revision = binding.get('owner'), binding.get('revision')
    return isinstance(owner, str) and bool(owner.strip()) and type(revision) is int and revision >= 1


def held_by(lease, sessions, pane):
    """Match the lease's owner. Inherited sessions only associate readers with the lease."""
    return lease['owner'] == (sessions[0] if sessions else f'pane:{pane}')


def validate_blockers(document):
    """Refuse a blocker record that cannot be consumed under the board schema."""
    from jsonschema import Draft202012Validator

    schema = Path(__file__).resolve().parents[1] / 'schemas/blockers.schema.json'
    problem = next(Draft202012Validator(json.loads(schema.read_text())).iter_errors(document), None)
    if problem:
        raise ValueError(problem.message)


def full_gate_command(repo):
    """Return the operator's full-gate argv from repository-local Git configuration."""
    setting = subprocess.run(['git', '-C', str(repo), 'config', '--local', '--get', 'zloop.fullGate'],
                             capture_output=True, text=True)
    if setting.returncode == 1:
        return None
    setting.check_returncode()
    command = json.loads(setting.stdout)
    if (not isinstance(command, list) or not command or not all(isinstance(arg, str) and '\0' not in arg
                                                                for arg in command) or not command[0]):
        raise ValueError('zloop.fullGate must be a JSON argv array with a nonempty executable')
    return command


def full_gate_records(repo):
    """Keep the runner's records in Git's common directory, outside the checkout and its reports."""
    common = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', '--path-format=absolute',
                                      '--git-common-dir'], text=True).rstrip('\n')
    return Path(common) / 'zloop-gate-receipts'

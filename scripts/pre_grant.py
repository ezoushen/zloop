"""The owner's pre-authorization on a run card: which actions their one confirmation grants, where, and until when.

The card's State names it in three lines the owner sees before confirming: `grant:` lists actions from GRANTABLE (one
merge at most, which `run_control.merge` enforces),
`grant-scope:` is `<owner/repo> <base>` for a merge or `local` for local delivery, and `grant-until:` is a UTC time,
`YYYY-MM-DDTHH:MM:SSZ`. When the owner's own word confirms the card, `confirm` writes `grant-binding:`, the digest of
what they confirmed: the goal, the criteria, the granted actions, the confirmation and the three lines. `covers` says
whether an action may proceed on the grant, or why it asks the owner as it would without one. Deploy and publish are
never covered: they are asked per action at the exact head.
"""
import datetime
import hashlib
import json
import re

GRANTABLE = ('confirm', 'take-over', 'local-delivery', 'merge')
PER_ACTION = ('deploy', 'publish')
LINES = ('grant', 'grant-scope', 'grant-until')
SECTIONS = ('Goal', 'Acceptance criteria', 'Granted actions')
CONFIRMATION = ('confirmed', 'confirmed-by', 'confirmation-item')
UNTIL = '%Y-%m-%dT%H:%M:%SZ'


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def fields_of(text):
    """The State's `key: value` lines, the first of each key."""
    heading = re.search(r'^## State[ \t]*$', text, re.M)
    fields = {}
    for line in re.split(r'^## ', text[heading.end():], maxsplit=1, flags=re.M)[0].splitlines() if heading else []:
        key, colon, value = line.partition(':')
        if colon and re.fullmatch(r'[a-z-]+', key):
            value = value.strip()
            fields.setdefault(key, '' if value.startswith('<') else value)  # A draft's placeholder grants nothing.
    return fields


def section(text, name):
    match = re.search(rf'^## {re.escape(name)}[ \t]*\n(.*?)(?=^## |\Z)', text, re.M | re.S)
    return match[1].strip() if match else ''


def declared(fields):
    """Whether the card carries any grant line."""
    return any(fields.get(key) for key in LINES)


def parse(fields):
    """The grant as (actions, scope, until); raises ValueError naming what is wrong with its lines."""
    actions = tuple(action.strip() for action in fields.get('grant', '').split(',') if action.strip())
    if not actions:
        raise ValueError('`grant:` lists no action')
    for action in actions:
        if action in PER_ACTION:
            raise ValueError(f'`grant:` lists {action}, which cannot be pre-granted: deploy and publish are asked per '
                             'action at the exact head')
        if action not in GRANTABLE:
            raise ValueError(f'`grant:` lists {action!r}; it grants only {", ".join(GRANTABLE)}')
    scope = tuple(fields.get('grant-scope', '').split())
    if scope != ('local',) and not (len(scope) == 2 and re.fullmatch(r'[\w.-]+/[\w.-]+', scope[0])):
        raise ValueError('`grant-scope:` is `<owner/repo> <base>` or `local`')
    if 'merge' in actions and scope == ('local',):
        raise ValueError('a merge needs `grant-scope: <owner/repo> <base>`')
    if 'local-delivery' in actions and scope != ('local',):
        raise ValueError('local delivery needs `grant-scope: local`')
    try:
        until = datetime.datetime.strptime(fields.get('grant-until', ''), UNTIL).replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        raise ValueError(f'`grant-until:` is a UTC time as {UNTIL}') from None
    if len(scope) == 2:
        scope = (scope[0].casefold(), scope[1])
    return actions, scope, until


def binding(text):
    """The digest of what the owner confirms: the goal, criteria, granted actions, confirmation and grant lines."""
    fields = fields_of(text)
    signed = [section(text, name) for name in SECTIONS] + [fields.get(key, '') for key in CONFIRMATION + LINES]
    return hashlib.sha256(json.dumps(signed, ensure_ascii=False).encode()).hexdigest()


def covers(text, action, *, scope=None, at=None):
    """None when the grant on the card `text` covers `action` (at `scope`, at time `at`, default now); otherwise why
    the action asks the owner as it would without a grant."""
    if action in PER_ACTION:
        return f'{action} is asked per action at the exact head; no grant covers it'
    fields = fields_of(text)
    if not declared(fields):
        return 'the card carries no pre-authorization'
    try:
        actions, granted, until = parse(fields)
    except ValueError as error:
        return str(error)
    if fields.get('grant-binding') != binding(text):
        return "the owner's confirmation does not cover this card as it now reads"
    if action not in actions:
        return f'the grant does not list {action}'
    if (at or now()) >= until:
        return f'the grant expired at {until.strftime(UNTIL)}'
    if scope is not None and (scope[0].casefold(), *scope[1:]) != granted:
        return f'{" ".join(scope)} is outside the grant\'s scope, {" ".join(granted)}'
    return None

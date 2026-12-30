"""The owner's pre-authorization on a run card: which actions their one confirmation grants, where, and until when.

The card's State names it in three lines the owner sees before confirming: `grant:` lists actions from GRANTABLE (one
merge at most, which `run_control.merge` enforces),
`grant-scope:` is `<owner/repo> <base>` for a merge or `local` for local delivery, and `grant-until:` is a UTC time,
`YYYY-MM-DDTHH:MM:SSZ`. When the owner's own word confirms the card, `confirm` writes `grant-binding:`, the digest of
what they confirmed: the run (the card's `.scratch/<slug>` folder, so a copy to another run grants nothing), SECTIONS, the confirmation,
the ROUTE lines and the three grant lines. `covers` says whether an action may proceed on the grant, or why it asks the
owner as it would without one; a local delivery the grant lists is refused instead. Deploy and publish are never
covered: they are asked per action at the exact head.
"""
import datetime
import hashlib
import json
from pathlib import Path
import re

GRANTABLE = ('confirm', 'take-over', 'local-delivery', 'merge')
PER_ACTION = ('deploy', 'publish')
LINES = ('grant', 'grant-scope', 'grant-until')
SECTIONS = ('Goal', 'Acceptance criteria', 'Granted actions', 'Pause list')
CONFIRMATION = ('confirmed', 'confirmed-by', 'confirmation-item')
ROUTE = ('mode', 'board', 'delivery', 'session', 'intent-thread')  # How the run delivers, and whose sessions act on it.
UNTIL = '%Y-%m-%dT%H:%M:%SZ'


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def fields_of(text):
    """The State's lines, as `state_files` reads them; a draft's `<placeholder>` reads as empty and grants nothing."""
    import state_files  # Here, not at the top: state_files imports this module.
    return state_files.state_fields(text, validate_authority=False)


def _opens_fence(match):
    return bool(match) and not (match.group(1)[0] == '`' and '`' in match.group(2))


def section(text, name):
    words = r'[ \t]+'.join(re.escape(word) for word in name.split())
    heading = re.compile(rf'^ {{0,3}}##[ \t]+{words}(?:[ \t]+#+)?[ \t]*$', re.I)
    fenced, count, in_fence, body, collecting = None, 0, False, [], False
    for raw in re.findall(r'[^\n]*\n|[^\n]+', text):
        line = raw.rstrip('\r\n')
        fence = re.match(r' {0,3}(`{3,}|~{3,})(.*)$', line)
        list_fence = None if fence else re.match(r' {0,3}(?:[-*+]|\d{1,9}[.)])[ \t]+(`{3,}|~{3,})(.*)$', line)
        if fenced is None:
            if _opens_fence(list_fence):
                raise ValueError('Code fence opened on a list-item line is not supported in card')
            if _opens_fence(fence):
                fenced = fence.group(1)
                if collecting:
                    body.append(line)
            else:
                if collecting and line.startswith('## '):
                    collecting = False
                if heading.fullmatch(line):
                    count += 1
                    collecting = count == 1
                elif collecting:
                    body.append(line)
        else:
            if collecting:
                body.append(line)
            if heading.fullmatch(line):
                in_fence = True
            if fence and fence.group(1)[0] == fenced[0]:
                if len(fence.group(1)) >= len(fenced) and not fence.group(2).strip():
                    fenced = None
                elif fence.group(2).strip() and _opens_fence(fence):
                    raise ValueError('Nested or mispaired code fence in card')
            elif _opens_fence(list_fence) and list_fence.group(1)[0] == fenced[0]:
                raise ValueError('Nested or mispaired code fence in card')
    if fenced is not None:
        raise ValueError('Unclosed code fence in card')
    if count > 1:
        raise ValueError(f'Duplicate ## {name} section in card')
    if count == 0 and in_fence:
        raise ValueError(f'## {name} section appears only inside a code fence')
    return '\n'.join(body).strip()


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


def slug(card):
    """The run a card belongs to: its `.scratch/<slug>` folder."""
    return Path(card).resolve().parent.name


def binding(card, text):
    """The digest of what the owner confirms on `card`, whose text is `text`."""
    fields = fields_of(text)
    signed = [slug(card), *(section(text, name) for name in SECTIONS),
              *(fields.get(key, '') for key in CONFIRMATION + ROUTE + LINES)]
    return hashlib.sha256(json.dumps(signed, ensure_ascii=False).encode()).hexdigest()


def rebound(card, before, after):
    """The binding line for `after`, a take-over or re-confirmation of `before` that changed its sessions, or {}: a
    binding that did not hold on `before` is not renewed."""
    recorded = fields_of(before).get('grant-binding')
    if not recorded:
        return {}
    try:
        if recorded != binding(card, before):
            return {}
    except ValueError:
        return {}
    return {'grant-binding': binding(card, after)}


def covers(card, text, action, *, scope=None, at=None):
    """None when the grant on `card`, whose text is `text`, covers `action` (at `scope`, at time `at`, default now);
    otherwise why the action asks the owner as it would without a grant."""
    if action in PER_ACTION:
        return f'{action} is asked per action at the exact head; no grant covers it'
    fields = fields_of(text)
    if not declared(fields):
        return 'the card carries no pre-authorization'
    try:
        actions, granted, until = parse(fields)
        expected = binding(card, text)
    except ValueError as error:
        return str(error)
    if fields.get('grant-binding') != expected:
        return "the owner's confirmation does not cover this card as it now reads"
    if action not in actions:
        return f'the grant does not list {action}'
    if (at or now()) >= until:
        return f'the grant expired at {until.strftime(UNTIL)}'
    if scope is not None and (scope[0].casefold(), *scope[1:]) != granted:
        return f'{" ".join(scope)} is outside the grant\'s scope, {" ".join(granted)}'
    return None

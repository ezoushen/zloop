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
SECTIONS = ('Goal', 'Acceptance criteria', 'Stop condition', 'Granted actions', 'Pause list')
CONFIRMATION = ('confirmed', 'confirmed-by', 'confirmation-item')
ROUTE = ('mode', 'board', 'delivery', 'session', 'intent-thread')  # How the run delivers, and whose sessions act on it.
UNTIL = '%Y-%m-%dT%H:%M:%SZ'


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def fields_of(text):
    """The State's lines, as `state_files` reads them; a draft's `<placeholder>` reads as empty and grants nothing."""
    import state_files  # Here, not at the top: state_files imports this module.
    return state_files.state_fields(text, validate_authority=False)


FENCE = re.compile(r'^(?P<indent> {0,3})(?P<marks>`{3,}|~{3,})(?P<info>.*)$')
LIST_FENCE = re.compile(r'^[ \t]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)+(?P<marks>`{3,}|~{3,})(?P<info>.*)$')
HTML_TYPE1_START = re.compile(r'^(?P<indent> {0,3})<(?:pre|script|style|textarea)(?:[ \t>]|$)', re.I)
HTML_TYPE1_END = re.compile(r'</(?:pre|script|style|textarea)>', re.I)
HTML_TYPE6_START = re.compile(
    r'^(?P<indent> {0,3})</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|'
    r'details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h1|h2|h3|h4|h5|h6|head|'
    r'header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|'
    r'summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul)(?:[ \t>]|/>|$)',
    re.I,
)
HTML_TYPE7_START = re.compile(
    r'^(?P<indent> {0,3})(?:<[A-Za-z][A-Za-z0-9-]*(?:[ \t]+[A-Za-z_:][A-Za-z0-9_.:-]*'
    r'(?:[ \t]*=[ \t]*(?:[^\s"\'=<>`]+|\'[^\']*\'|"[^"]*"))?)*[ \t]*/?>|</[A-Za-z][A-Za-z0-9-]*[ \t]*>)[ \t]*$'
)
HTML_SIMPLE_BLOCKS = (
    ('type2', re.compile(r'^(?P<indent> {0,3})<!--'), '-->'),
    ('type3', re.compile(r'^(?P<indent> {0,3})<\?'), '?>'),
    ('type4', re.compile(r'^(?P<indent> {0,3})<![A-Za-z]'), '>'),
    ('type5', re.compile(r'^(?P<indent> {0,3})<!\[CDATA\['), ']]>'),
)
HTML_NESTED_OPENER = re.compile(
    r'<(?:pre|script|style|textarea)(?:[ \t/>]|$)|<!--|<\?|<![A-Za-z]|<!\[CDATA\[',
    re.I,
)


def _opens_fence(match):
    return bool(match) and not (match.group('marks')[0] == '`' and '`' in match.group('info'))


def _indent(line):
    col = 0
    for ch in line:
        if ch == ' ':
            col += 1
        elif ch == '\t':
            col += 4 - (col % 4)
        else:
            break
    return col


def _html_block(line):
    """CommonMark HTML block opener as (kind, indent, closed_on_same_line), or None."""
    if match := HTML_TYPE1_START.match(line):
        return 'type1', len(match.group('indent')), bool(HTML_TYPE1_END.search(line))
    for kind, pattern, closer in HTML_SIMPLE_BLOCKS:
        if match := pattern.match(line):
            return kind, len(match.group('indent')), closer in line
    if match := HTML_TYPE6_START.match(line):
        return 'type6', len(match.group('indent')), False
    if match := HTML_TYPE7_START.match(line):
        return 'type7', len(match.group('indent')), False
    return None


def _closes_html(kind, line):
    if kind == 'type1':
        return bool(HTML_TYPE1_END.search(line))
    for block_kind, _, closer in HTML_SIMPLE_BLOCKS:
        if kind == block_kind:
            return closer in line
    return False


def _heading_pattern(name):
    words = r'[ \t]+'.join(re.escape(word) for word in name.split())
    return re.compile(rf'^ {{0,3}}##[ \t]+{words}(?:[ \t]+#+)?[ \t]*$', re.I)


BOUND_HEADINGS = tuple((section_name, _heading_pattern(section_name)) for section_name in SECTIONS)


def section(text, name):
    """Body of bound `## <name>` section in `text`, trimmed, or empty when absent.

    Tracks CommonMark fenced code blocks and type 1-7 HTML blocks so non-bound `## ` lines inside
    them do not cut a bound section short, and refuses duplicate bound headings, bound headings
    inside a code fence or HTML block, unclosed code fences or type 1-5 HTML blocks, code fences
    opened on list-item lines, dedented indented fences or HTML blocks, code fences inside type-7
    HTML blocks, and nested type 1-5 HTML openers inside type-6/type-7 HTML blocks.

    An opener on the same line after a type 1-5 HTML block closes does not start a new block.
    Other accepted raw HTML includes inline HTML, raw HTML on list or blockquote lines, unclosed
    tag attributes, non-type-1-5 tags, HTML5 bogus comments, and tag-name separators outside
    space, tab, `/`, and `>` such as form feed. Unsanitized HTML rendering of cards is out of scope.

    Inline placeholders such as `<slug>` need no backticks. A standalone `<slug>` opens a type-7
    HTML block subject to the checks above.
    """
    heading = _heading_pattern(name)
    fenced, html_block = None, None
    count, in_fence, in_html = 0, False, False
    fenced_bound, html_bound = None, None
    bad_indented_fence, bad_indented_html, nested_block_in_html = False, False, False
    body, collecting = [], False
    for raw in re.findall(r'[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+', text):
        line = raw.rstrip('\r\n')
        fence = FENCE.match(line)
        if fenced is not None:
            marks, fence_indent = fenced
            if collecting:
                body.append(line)
            if fence_indent > 0 and line.strip(' \t') and _indent(line) < fence_indent:
                bad_indented_fence = True
            if heading.fullmatch(line):
                in_fence = True
            elif fenced_bound is None:
                fenced_bound = next((bound for bound, pattern in BOUND_HEADINGS if pattern.fullmatch(line)), None)
            if (fence and fence.group('marks')[0] == marks[0] and len(fence.group('marks')) >= len(marks)
                    and not fence.group('info').strip(' \t')):
                fenced = None
        elif html_block is not None:
            kind, html_indent = html_block
            if collecting:
                body.append(line)
            if kind in ('type6', 'type7') and not line.strip(' \t'):
                html_block = None
            else:
                if html_indent > 0 and line.strip(' \t') and _indent(line) < html_indent:
                    bad_indented_html = True
                if heading.fullmatch(line):
                    in_html = True
                elif html_bound is None:
                    html_bound = next((bound for bound, pattern in BOUND_HEADINGS if pattern.fullmatch(line)), None)
                if kind == 'type7' and (_opens_fence(fence) or _opens_fence(LIST_FENCE.match(line))):
                    nested_block_in_html = True
                if kind in ('type6', 'type7') and HTML_NESTED_OPENER.search(line):
                    nested_block_in_html = True
                if kind not in ('type6', 'type7') and _closes_html(kind, line):
                    html_block = None
        else:
            if not fence and _opens_fence(LIST_FENCE.match(line)):
                raise ValueError('Code fence opened on a list-item line is not supported in card')
            if _opens_fence(fence):
                fenced = (fence.group('marks'), len(fence.group('indent')))
                if collecting:
                    body.append(line)
            elif opened := _html_block(line):
                if collecting:
                    body.append(line)
                if opened[0] in ('type6', 'type7') and HTML_NESTED_OPENER.search(line):
                    nested_block_in_html = True
                if not opened[2]:
                    html_block = (opened[0], opened[1])
            else:
                if collecting and line.startswith('## '):
                    collecting = False
                if heading.fullmatch(line):
                    count += 1
                    collecting = count == 1
                elif collecting:
                    body.append(line)
    if nested_block_in_html:
        raise ValueError('Code fence or nested HTML block inside an HTML block is not supported in card')
    if fenced is not None:
        raise ValueError('Unclosed code fence in card')
    if html_block is not None and html_block[0] not in ('type6', 'type7'):
        raise ValueError('Unclosed HTML block in card')
    if count > 1:
        raise ValueError(f'Duplicate ## {name} section in card')
    if in_fence:
        raise ValueError(f'## {name} section appears inside a code fence')
    if in_html:
        raise ValueError(f'## {name} section appears inside an HTML block')
    if bad_indented_fence:
        if fenced_bound is not None:
            raise ValueError(f'## {fenced_bound} section appears inside a code fence')
        raise ValueError('Indented code fence with less-indented content or closer is not supported in card')
    if bad_indented_html:
        if html_bound is not None:
            raise ValueError(f'## {html_bound} section appears inside an HTML block')
        raise ValueError('Indented HTML block with less-indented content is not supported in card')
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

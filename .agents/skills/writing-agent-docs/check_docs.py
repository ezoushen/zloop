#!/usr/bin/env python3
"""Find smells in agent-facing Markdown: docs too big for one read, broken links and
anchors, orphans, stale names, words the glossary avoids, skill frontmatter outside
the published format and marked rules without one linked owner.

usage: check_docs.py [--root DIR] [--config FILE] [--changed BASE] [--json]

Exit 0: no errors; 1: errors found; 2: invalid input (bad config, base or repository).
Warnings are smells to judge. --changed limits per-file rules to files changed since
BASE (plus untracked files) and flags positional references on added lines; links,
anchors, orphans, code paths and rule markers stay repo-wide, because a move breaks other files.
"""
import argparse
from bisect import bisect_right
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from architecture import Architecture, check_imports  # noqa: E402

INLINE_LINK = re.compile(r'!?\[((?:[^\[\]]|\[[^\]]*\])*)\]\(\s*(<[^>]*>|(?:[^()\s]|\([^()\s]*\))+)'
                         r'(?:\s+(?:"[^"]*"|\'[^\']*\'|\([^)]*\)))?\s*\)')
REFERENCE = re.compile(r'^\s{0,3}\[(?!\^)([^\]]+)\]:\s*(<[^>]*>|[^\s<>]*[./#:][^\s<>]*)'
                       r'(?:\s+(?:"[^"]*"|\'[^\']*\'|\([^)]*\)))?\s*$')
TITLE = re.compile(r'\s+(?:"([^"]*)"|\'([^\']*)\'|\(([^)]*)\))\s*\)?\s*$')  # the end of a link or definition
RELATIVE_DOC = re.compile(r'(?<![\w/.-])((?:\.\./)+[\w./-]*?\.md)\b')  # ../x.md named in text
FENCE = re.compile(r'\s*(?:>\s*)*(`{3,}|~{3,})(.*)$')
ATX = re.compile(r'\s{0,3}(#{1,6})\s+(.*?)(?:\s+#+)?\s*$')
SETEXT = re.compile(r'\s{0,3}(=+|-+)\s*$')
MONTHS = 'January|February|March|April|May|June|July|August|September|October|November|December'
DATED = re.compile(rf'\b(?:(?:{MONTHS})\s+(?:\d{{1,2}},\s*)?20\d\d|as of\s+20\d\d|20\d\d-[01]\d-[0-3]\d)\b', re.I)
BACKSLASH = re.compile(r'\b[\w.-]+\\[\w.-]+\.\w+\b')
POSITIONAL = re.compile(r'\b(?:above|below)\b', re.I)
POSITIONAL_REFERENCE = re.compile(r'\b(?:the|this|these|those|see|as)\b[^.;:]{0,40}?\b(?:above|below)\b', re.I)
MD_NAME = re.compile(r'(?<![\w/.-])([\w.-]+(?:/[\w.-]+)*\.md)\b')
PERSON = re.compile(r"^(?:I|I'm|I'll|We|We'll|You|You'll)\b")
RULE_MARKER = re.compile(r'\s*<!--\s*(rule|rule-ref):\s*([a-z][a-z0-9-]*\.[a-z0-9]+(?:-[a-z0-9]+)*)'
                         r'(?:\s*=\s*(.*?))?\s*-->\s*$')
LIST_ITEM = re.compile(r'\s*(?:>\s*)*(?:[-*+]|\d+\.)\s')
RETARGET = 'retarget it to the file and heading that hold the text'
RULE_TEXT_MIN = 40  # plain characters; a shorter owned rule reads like a common phrase, so copies are not sought


class Finding(dict):
    def __init__(self, path, line, severity, code, message):
        super().__init__(path=path, line=line, severity=severity, code=code, message=message)


class InputError(Exception):
    pass


def expand(root, patterns, exclude=()):
    patterns = [patterns] if isinstance(patterns, str) else patterns
    skipped = {path for pattern in exclude for path in root.glob(pattern)}
    return sorted({path for pattern in patterns for path in root.glob(pattern) if path.is_file()} - skipped)


def strip_code(line):
    return re.sub(r'(`+)(?:(?!\1).)+?\1', '', line)


def prose(path, front=False):
    """(line number, text) for lines outside frontmatter and fenced code (backtick or tilde); with `front`,
    the frontmatter lines too, without their `---` delimiters."""
    lines = path.read_text().splitlines()
    start = 0
    if len(lines) > 1 and lines[0] == '---' and re.match(r'[\w-]+:', lines[1]) and '---' in lines[1:]:
        start = lines.index('---', 1) + 1
        if front:
            yield from enumerate(lines[1:start - 1], 2)
    fence = None
    for number, line in enumerate(lines[start:], start + 1):
        match = FENCE.match(line)
        if fence is None and match:
            fence = match.group(1)
        elif fence is not None:
            if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) and not match.group(2).strip():
                fence = None
        else:
            yield number, line


def avoided_words(glossaries):
    """[(phrase, term, glossary)] for each `_Avoid_` phrase of the entries of the glossaries, which are one
    vocabulary split by context. A phrase that is also another entry's term, in any of them, is skipped, since the
    vocabulary uses that word for another concept and a match could not tell the senses apart; list a longer
    phrase ("effort branch") to avoid one sense of it."""
    entries = [(term, body, glossary) for glossary in glossaries for term, body in
               re.findall(r'^\*\*([^*\n]+)\*\*:\n(.*?)(?=^\*\*|^#|\Z)', glossary.read_text(), re.M | re.S)]
    terms = {term.casefold() for term, _, _ in entries}
    avoided = []
    for term, body, glossary in entries:
        for line in re.findall(r'^_Avoid_:(.*)$', body, re.M):
            phrases = [phrase.strip() for phrase in line.split(',')]
            avoided += [(phrase, term, glossary) for phrase in phrases
                        if phrase and phrase.casefold() != 'none' and phrase.casefold() not in terms]
    return avoided


def read_text(line):
    """The part of a line a person reads: code spans, link targets and definition targets are replaced by a
    break, a link or definition keeps its label and its title, which is text, apart from each other."""
    def keep(match):
        title = TITLE.search(match.group(0))
        return match.group(1) + '\0' + ''.join(title.groups(default='')) if title else match.group(1)
    line = re.sub(r'(`+)(?:(?!\1).)+?\1', '\0', line)
    return keep(match) if (match := REFERENCE.match(line)) else INLINE_LINK.sub(keep, line)


def avoided_findings(path, rel, glossaries, avoided):
    """Findings for each avoided phrase in a doc's prose. Matching is by whole phrase, ignoring case, with
    an optional plural, across a line wrap or a hyphen. Inline code, fenced code and the targets of inline
    links and reference definitions quote a phrase without using it; a link's title is text, and frontmatter
    values count as prose; a glossary's own `_Avoid_` lines are its definitions. A phrase
    used twice on a line is one finding for that line."""
    if not avoided:
        return []
    text, starts, previous = '', [], None
    for number, line in prose(path, front=True):
        if not line.strip() or path in glossaries and line.startswith('_Avoid_:'):
            continue
        line = read_text(line)
        text += '\n' if previous == number - 1 else '\0'  # a gap in the lines breaks a phrase
        starts.append((len(text), number))
        text += line
        previous = number
    offsets = [offset for offset, _ in starts]
    findings, reported = [], set()
    for phrase, term, glossary in avoided:
        pattern = r'(?<!\w)' + r'(?:\s+|-)'.join(map(re.escape, phrase.split())) + r'(?:e?s)?(?!\w)'
        for match in re.finditer(pattern, text, re.I):
            number = starts[bisect_right(offsets, match.start()) - 1][1]
            if (phrase, number) in reported:
                continue
            reported.add((phrase, number))
            findings.append(Finding(rel(path), number, 'error', 'avoided-word',
                                    f'"{phrase}" is an _Avoid_ word in {rel(glossary)}; write {term}'))
    return findings


def links(text):
    """(label, target) for inline links and reference definitions in one line of prose."""
    text = strip_code(text)
    found = [(label, target) for label, target in INLINE_LINK.findall(text)]
    if match := REFERENCE.match(text):
        found.append((match.group(1), match.group(2)))
    return [(label, target.strip('<>')) for label, target in found]


def link_target(path, link):
    """(resolved file, anchor) a link in the doc at path points to, the doc itself for a bare anchor; None for a
    URL scheme such as https: or mailto:."""
    if re.match(r'[a-z][\w+.-]*:', link, re.I):
        return None
    target, _, anchor = link.partition('#')
    target = unquote(target.split('?', 1)[0])
    return ((path.parent / target).resolve() if target else path.resolve()), unquote(anchor)


def slug(heading):
    """GitHub's anchor for a heading: rendered text, lowercased, punctuation dropped."""
    text = re.sub(r'!?\[([^\]]*)\]\([^)]*\)', r'\1', heading).replace('`', '')
    text = re.sub(r'(\*{1,3})(\S(?:.*?\S)?)\1', r'\2', text)
    text = re.sub(r'(?<!\w)(_{1,3})(\S(?:.*?\S)?)\1(?!\w)', r'\2', text)
    return re.sub(r'[^\w\- ]', '', text.strip().lower()).replace(' ', '-')


def outline(path, cache={}):
    """Anchors (duplicates numbered as GitHub does) and level-2 (title, anchor) sections."""
    if path not in cache:
        slugs, sections, seen, paragraph = [], [], {}, []
        for number, line in prose(path):
            heading = None
            if paragraph and paragraph[-1][0] != number - 1:
                paragraph = []
            if match := ATX.match(line):
                heading = (len(match.group(1)), match.group(2))
            elif (match := SETEXT.match(line)) and paragraph:
                heading = (1 if match.group(1)[0] == '=' else 2, ' '.join(text.strip() for _, text in paragraph))
            if heading:
                base = slug(heading[1])
                slugs.append(base if base not in seen else f'{base}-{seen[base]}')
                seen[base] = seen.get(base, 0) + 1
                if heading[0] == 2:
                    sections.append((heading[1].strip(), slugs[-1]))
                paragraph = []
            elif not line.strip() or re.match(r'\s*([-*+>|]|\d+\.)(\s|$)', line):
                paragraph = []
            else:
                paragraph.append((number, line))
        cache[path] = slugs, sections
    return cache[path]


def frontmatter(text):
    """Top-level scalar fields of YAML frontmatter, including > and | block scalars."""
    if not text.startswith('---\n') or '\n---' not in text[4:]:
        return None, text
    head, body = text[4:].split('\n---', 1)
    fields, lines = {}, head.splitlines()
    for index, line in enumerate(lines):
        if not (match := re.match(r'([\w-]+):\s*(.*)', line)):
            continue
        value = match.group(2).strip()
        if not value or value[:1] in ('>', '|'):
            block = []
            for following in lines[index + 1:]:
                if following.strip() and not following[:1].isspace():
                    break
                block.append(following.strip())
            value = ('\n' if value[:1] == '|' else ' ').join(block).strip()
        fields[match.group(1)] = value.strip('"\'')
    return fields, body.split('\n', 1)[1] if '\n' in body else ''


def exists_exactly(path):
    """Exists with the same letter case in every component, as on a case-sensitive filesystem."""
    if not path.exists():
        return False
    current = Path(path.anchor)
    for part in path.parts[1:]:
        if part not in os.listdir(current):
            return False
        current = current / part
    return True


def git(root, *args):
    result = subprocess.run(['git', '-c', 'core.quotepath=off', '-C', str(root), *args], capture_output=True,
                            text=True, errors='replace')  # diffs carry file content in any encoding
    if result.returncode:
        raise InputError(f'git {" ".join(args)}: {result.stderr.strip()}')
    return result.stdout


def changed_files(root, base):
    """{path: added line numbers} for files changed since base, untracked files included."""
    top = Path(git(root, 'rev-parse', '--show-toplevel').strip()).resolve()
    git(root, 'rev-parse', '--verify', '--quiet', f'{base}^{{commit}}')
    names = set(filter(None, git(root, 'diff', '--name-only', '-z', '-M', base, '--').split('\0')))
    untracked = set(filter(None, git(root, 'ls-files', '--others', '--exclude-standard', '-z', '--full-name').split('\0')))
    added, current, previous = {}, None, ''
    diff = git(root, 'diff', '-U0', '-M', '--no-color', '--src-prefix=a/', '--dst-prefix=b/', base, '--')
    for line in diff.splitlines():
        header, previous = previous.startswith('--- ') and line.startswith('+++ '), line
        if header:
            name = line[4:].rstrip('\t')
            current = None if name == '/dev/null' else added.setdefault(top / name[2:], set())
        elif match := re.match(r'@@ -\S+ \+(\d+)', line):
            number = int(match.group(1))
        elif line.startswith('+') and current is not None:
            current.add(number)
            number += 1
    result = {}
    for name in names | untracked:
        path = (top / name).resolve()
        if path.suffix == '.md' and path.is_file() and path.is_relative_to(root):
            result[path] = set(range(1, len(path.read_text().splitlines()) + 1)) if name in untracked \
                else added.get(top / name, set())
    return result


def tracked_names(root):
    try:
        names = git(root, 'ls-files', '-z', '--cached', '--others', '--exclude-standard').split('\0')
        return {Path(name).name for name in names if name.endswith('.md')}
    except (InputError, FileNotFoundError):
        return {path.name for path in root.rglob('*.md') if '.git' not in path.parts}


def first_read(root, architecture, rel):
    """Findings for each skill whose first reads (bootstrap, the largest host session, the
    skill and the docs its `First read:` paragraph links) are over the budget, or that has no such
    line; recorded debt may only shrink."""
    settings = architecture.data.get('first_read')
    findings = []
    for skill in expand(root, settings['skills']) if settings else []:
        sessions = expand(root, settings['host_session'])
        reads = {skill, *expand(root, settings['bootstrap'])}
        reads.update(sorted(sessions, key=lambda path: path.stat().st_size)[-1:])
        declared = []
        for _, line in prose(skill):
            if declared and not line.strip():
                break
            if declared or line.startswith('First read:'):
                declared.append(line)
        if not declared:
            findings.append(Finding(rel(skill), 1, 'error', 'first-read-line',
                                    'no `First read:` line declaring the docs this skill reads first; '
                                    'add a paragraph starting `First read:` that links them'))
            continue
        declared_docs = []
        for _, link in links(' '.join(declared)):
            target = (skill.parent / unquote(link.split('#')[0].split('?')[0])).resolve()
            if link.split('#')[0] and not re.match(r'[a-z][\w+.-]*:', link, re.I) and target.suffix == '.md' and target.is_file():
                reads.add(target)
                declared_docs.append(target)
        findings.extend(entry_doc(root, architecture, rel, skill, declared_docs))
        total, limit = sum(path.stat().st_size for path in reads), settings['budget']
        recorded = architecture.debt.get('first_read', {}).get(rel(skill))
        if total <= limit and recorded is not None:
            findings.append(Finding(rel(skill), 1, 'warning', 'stale-debt', 'within the first-read budget now; remove its recorded size'))
        elif total > limit and recorded is not None and total <= recorded:
            if total < recorded:
                findings.append(Finding(rel(skill), 1, 'warning', 'debt',
                                        f'first reads total {total} bytes, over {limit}; lower the recorded size to {total}'))
        elif total > limit:
            findings.append(Finding(rel(skill), 1, 'error', 'first-read',
                                    f'first reads total {total} bytes, over {limit}: bootstrap, host session, this skill '
                                    'and the docs its `First read:` paragraph links; move detail out of those docs or the bootstrap'))
    return findings


def entry_doc(root, architecture, rel, skill, declared):
    """A finding when a skill is not its own module holding its procedure in SKILL.md: a skill mapped
    into another module, or one whose `First read:` paragraph links a doc named after it, wraps a doc."""
    if not architecture.data.get('entry_doc'):
        return []
    fields = frontmatter(skill.read_text())[0] or {}
    name = fields.get('name') or skill.parent.name
    folder = rel(skill).rsplit('/', 1)[0] + '/'
    module = architecture.module(rel(skill))
    if module != name:
        return [Finding(rel(skill), 1, 'error', 'entry-doc',
                        f'map {folder} as its own module named {name} holding its procedure; it is in {module}')]
    if any(path.name == f'{name}.md' for path in declared):
        return [Finding(rel(skill), 1, 'error', 'entry-doc',
                        f'its `First read:` paragraph links {name}.md; move that procedure into this SKILL.md')]
    return []


def host_shape(root, architecture):
    """Findings for each host folder that does not hold exactly its session and worker parts."""
    settings = architecture.data.get('host_shape')
    findings = []
    base = root / settings['root'] if settings else None
    for folder in sorted(base.iterdir()) if base and base.is_dir() else []:
        if folder.is_dir() and folder.name not in settings.get('exempt', []):
            names = sorted(path.name for path in folder.rglob('*.md'))
            if names != sorted(settings['files']):
                findings.append(Finding(f'{settings["root"]}/{folder.name}', 1, 'error', 'host-shape',
                                        f'holds {", ".join(names) or "no docs"}; a host holds exactly '
                                        f'{", ".join(settings["files"])}; move other text to the runtime doc that owns it'))
    return findings


def blocks(path):
    """The paragraphs and list items of a doc's prose, each a list of (line number, text). A blank line or a gap
    left by fenced code ends one, a list item starts one, and a heading or a rule marker is a block of its own."""
    found, block = [], []
    for number, line in prose(path):
        if block and (not line.strip() or block[-1][0] != number - 1 or ATX.match(line) or LIST_ITEM.match(line)
                      or RULE_MARKER.match(line) or RULE_MARKER.match(block[-1][1]) or ATX.match(block[-1][1])):
            found.append(block)
            block = []
        if line.strip():
            block.append((number, line))
    return found + [block] if block else found


def marked_blocks(path):
    """(block, markers) for each paragraph or list item of a doc, with the rule markers stacked on the lines
    before it, each (kind, id, value, line) and the value None when the marker carries none. Markers at the end of
    the doc mark an empty block."""
    found, pending = [], []
    for block in blocks(path):
        if match := RULE_MARKER.match(block[0][1]):
            pending.append((match.group(1), match.group(2), match.group(3), block[0][0]))
        else:
            found.append((block, pending))
            pending = []
    return found + [([], pending)] if pending else found


def plain(block):
    """A block's text as copies of it are compared, with (offset, line number) where each line starts in it: what a
    person reads, casefolded, without quote, list or heading markers or emphasis, its whitespace collapsed."""
    text, starts = '', []
    for index, (number, line) in enumerate(block):
        line = re.sub(r'^\s*(?:>\s*)*', '', read_text(line))
        if index == 0:
            line = re.sub(r'^(?:[-*+]|\d+\.|#{1,6})\s+', '', line)
        if line := ' '.join(re.sub(r'[*_~]', '', line).casefold().split()):
            text += ' ' if text else ''
            starts.append((len(text), number))
            text += line
    return text, starts


def sentences(text):
    """The sentences of a `plain` text that are RULE_TEXT_MIN characters or more, without their closing punctuation."""
    return [part for part in (part.rstrip('.!?') for part in re.split(r'(?<=[.!?])\s+', text))
            if len(part) >= RULE_TEXT_MIN]


def rule_findings(docs, rel):
    """Findings for rules that do not have one owner: an ID owned twice, at each owner, and a reference to an
    ID nobody owns. A reference to an ID with one owner must carry no value or the owner's value, and its block
    must link the owner's file; another doc's block that copies a sentence of the owned text, compared as `plain`
    text of at least RULE_TEXT_MIN characters, needs a reference to it."""
    findings, owners, references = [], {}, []
    marked = {path: marked_blocks(path) for path in docs}
    for path, items in marked.items():
        for block, markers in items:
            for kind, rule, value, number in markers:
                if kind == 'rule':
                    owners.setdefault(rule, []).append((path, number, value, block))
                else:
                    references.append((path, rule, value, number, block))
    for rule, places in owners.items():
        for path, number, _, _ in places if len(places) > 1 else []:
            others = ', '.join(f'{rel(p)}:{n}' for p, n, _, _ in places if (p, n) != (path, number))
            findings.append(Finding(rel(path), number, 'error', 'rule-duplicate',
                                    f'{rule} is also owned at {others}; keep one owner and mark the others rule-ref'))
    for path, rule, value, number, block in references:
        if rule not in owners:
            findings.append(Finding(rel(path), number, 'error', 'rule-unowned',
                                    f'no doc owns {rule}; correct the ID, or mark its owner with rule: {rule}'))
        elif len(owners[rule]) == 1:
            owner, line, owned, _ = owners[rule][0]
            if value is not None and value != owned:
                findings.append(Finding(rel(path), number, 'error', 'rule-conflict',
                                        f'{rule} = {value} here, but its owner {rel(owner)}:{line} says '
                                        f'{owned if owned is not None else "no value"}; '
                                        "restate the owner's value, or change the owner"))
            targets = {link_target(path, link) for _, text in block for _, link in links(text)} - {None}
            if owner.resolve() not in {target for target, _ in targets}:
                findings.append(Finding(rel(path), number, 'error', 'rule-unlinked',
                                        f'link {rel(owner)}, the owner of {rule}, in the paragraph this marks'))
    owned = [(rule, *places[0][:2], text) for rule, places in owners.items() if len(places) == 1
             for text in sentences(plain(places[0][3])[0])]
    texts = {path: [(plain(block), {r for k, r, _, _ in markers if k == 'rule-ref'}) for block, markers in items]
             for path, items in marked.items()} if owned else {}
    for rule, owner, line, text in owned:
        for path, items in texts.items():
            for (body, starts), refs in items if path != owner else []:
                if rule not in refs and (at := body.find(text)) >= 0:
                    number = starts[bisect_right([offset for offset, _ in starts], at) - 1][1]
                    findings.append(Finding(rel(path), number, 'error', 'rule-restated',
                                            f'copies {rule}, owned at {rel(owner)}:{line}; mark it rule-ref: {rule} '
                                            'and link the owner, or reword it'))
    return findings


def check(root, config, changed=None, architecture=None):
    findings = []
    rel = lambda path: str(path.relative_to(root))
    docs = expand(root, config['docs'])
    linking = sorted(set(expand(root, config['linking'])) | set(docs))
    skills = expand(root, config['skill_files'])
    entry = set(expand(root, config.get('entry_points', [])))
    in_scope = (lambda path: True) if changed is None else (lambda path: path in changed)
    glossaries = [root / name for name in config.get('glossary', [])]
    for glossary in glossaries:
        if not glossary.is_file():
            raise InputError(f'glossary {rel(glossary)} does not exist')
    avoided = avoided_words(glossaries)
    basenames = tracked_names(root) | set(config.get('known_names', []))

    # Size in every checked doc, since agents read people's docs too; contents and per-line smells in agent docs.
    for path in linking:
        if not in_scope(path):
            continue
        size, limit = path.stat().st_size, config['max_bytes']
        debt = config.get('debt', {}).get(rel(path), {})
        if size > limit and size <= debt.get('bytes', 0):
            lower = f'; lower the recorded size to {size}' if size < debt['bytes'] else ''
            findings.append(Finding(rel(path), 1, 'warning', 'debt',
                                    f'{size} bytes, over {limit}; recorded debt may shrink, not grow{lower}'))
        elif size > limit:
            findings.append(Finding(rel(path), 1, 'error', 'size',
                                    f'{size} bytes, over {limit}: split it by reader so it fits one read'))
        elif 'bytes' in debt:
            findings.append(Finding(rel(path), 1, 'warning', 'stale-debt', 'within budget now; remove its recorded size'))
        if path not in docs:
            continue
        lines = path.read_text().splitlines()
        _, sections = outline(path)
        if (len(lines) <= 100 or len(sections) < 3) and debt.get('contents'):
            findings.append(Finding(rel(path), 1, 'warning', 'stale-debt', 'no contents list needed; remove its recorded debt'))
        elif len(lines) > 100 and len(sections) >= 3:
            listed = []
            if 'Contents:' in lines[:30]:
                for line in lines[lines.index('Contents:') + 1:]:
                    if not (match := re.match(r'- \[(.+)\]\(#([^)]+)\)$', line)):
                        break
                    listed.append(match.groups())
            if listed == sections and debt.get('contents'):
                findings.append(Finding(rel(path), 1, 'warning', 'stale-debt', 'contents list present; remove its recorded debt'))
            elif listed != sections and debt.get('contents'):
                findings.append(Finding(rel(path), 1, 'warning', 'debt', 'recorded debt: contents list missing or stale; add or update the list when you touch the doc'))
            elif listed != sections:
                findings.append(Finding(rel(path), 1, 'error', 'contents',
                                        'a long multi-section doc starts with "Contents:" listing every ## section in order'))
        findings.extend(avoided_findings(path, rel, glossaries, avoided))
        for number, line in prose(path):
            text = strip_code(line)
            if DATED.search(text):
                findings.append(Finding(rel(path), number, 'warning', 'dated',
                                        'time-bound wording goes stale; state the current behaviour'))
            if BACKSLASH.search(text):
                findings.append(Finding(rel(path), number, 'warning', 'backslash', 'use forward slashes in paths'))
            plain = '' if REFERENCE.match(text) else INLINE_LINK.sub(lambda m: m.group(1), text)
            for name in MD_NAME.findall(plain):
                if '/' in name:
                    exists = (path.parent / name).exists() or (root / name).exists()
                else:
                    exists = name in basenames
                if not exists:
                    findings.append(Finding(rel(path), number, 'warning', 'stale-name',
                                            f'{name} names no file in this repository; link the doc that holds it, '
                                        'or list a generic name in known_names'))
            label_points_away = any(POSITIONAL.search(label) and target.split('#')[0]
                                    for label, target in links(line) if '://' not in target)
            added_reference = changed is not None and number in changed[path] and POSITIONAL_REFERENCE.search(text)
            if label_points_away or added_reference:
                findings.append(Finding(rel(path), number, 'warning', 'positional',
                                        '`above`/`below` breaks when text moves; link or name the target'))

    for name in config.get('debt', {}):
        if root / name not in linking and (changed is None or not (root / name).exists()):
            findings.append(Finding(name, 1, 'warning', 'stale-debt', 'not a checked doc in this repository; remove its recorded debt'))

    # Skill frontmatter.
    total = 0
    for path in skills:
        fields, body = frontmatter(path.read_text())
        name, description = (fields or {}).get('name', ''), (fields or {}).get('description', '')
        total += len(description)
        if not in_scope(path):
            continue
        problems = []
        if not re.fullmatch(r'[a-z0-9-]{1,64}', name) or re.search(r'anthropic|claude', name):
            problems.append('name is 1-64 lowercase letters, digits or hyphens, without "anthropic" or "claude"')
        if not description or len(description) > 1024 or re.search(r'<[^>]+>', description):
            problems.append('description is 1-1024 characters without XML tags')
        if problems:
            findings.append(Finding(rel(path), 1, 'error', 'frontmatter', '; '.join(problems)))
        elif PERSON.match(description):
            findings.append(Finding(rel(path), 1, 'warning', 'person',
                                    'write the description in the third person: what it does and when to use it'))
        if len(body.splitlines()) > 500:
            findings.append(Finding(rel(path), 1, 'error', 'skill-lines',
                                    'SKILL.md body over 500 lines; move detail into linked files'))
    if total > config['description_budget'] and skills and (changed is None or any(map(in_scope, skills))):
        findings.append(Finding(rel(skills[-1]), 1, 'warning', 'description-budget',
                                f'skill descriptions total {total} characters, over the local budget of '
                                f'{config["description_budget"]}; hosts shorten descriptions to fit their skill list'))

    # Links and anchors, repo-wide; collect what each doc reaches.
    reached, edges, anchored = set(), [], {}
    for path in linking:
        for number, line in prose(path):
            for _, link in links(line):
                if not (found := link_target(path, link)):
                    continue  # URL schemes: https:, mailto: and the like.
                resolved, anchor = found
                if not exists_exactly(resolved):
                    findings.append(Finding(rel(path), number, 'error', 'link',
                                            f'{link} does not exist; {RETARGET}'))
                    continue
                if resolved != path.resolve():
                    reached.add(resolved)
                    edges.append((rel(path), number, rel(resolved)))
                    if anchor:
                        anchored.setdefault((rel(resolved), anchor), set()).add(rel(path))
                if anchor and resolved.suffix == '.md' and anchor not in outline(resolved)[0]:
                    findings.append(Finding(rel(path), number, 'error', 'anchor',
                                            f'{link}: no such heading; {RETARGET}'))

    # Doc paths named in text: a dependency like a link, wherever the doc names it.
    pattern = re.compile(config['code_doc_pattern'])
    for path in linking:
        for number, line in enumerate(path.read_text().splitlines(), 1):
            named = [root / doc for doc in pattern.findall(line)]
            named += [(path.parent / doc).resolve() for doc in RELATIVE_DOC.findall(line)]
            for target in named:
                if not (exists_exactly(target) and target.is_file()) or target.resolve() == path.resolve():
                    continue
                try:
                    doc = target.resolve().relative_to(root).as_posix()
                except ValueError:
                    continue
                reached.add(target.resolve())
                owner = architecture.module(doc) if architecture else None
                if owner and architecture.modules[owner].get('unlinked'):
                    continue  # injected by path, so naming it is how a doc reaches it
                edges.append((rel(path), number, doc))

    # Doc paths named in code.
    named = []
    for path in expand(root, config.get('code', []), config.get('exclude', [])):
        for number, line in enumerate(path.read_text(errors='replace').splitlines(), 1):  # any source encoding
            for doc in pattern.findall(line):
                if exists_exactly(root / doc) and (root / doc).is_file():
                    reached.add((root / doc).resolve())
                    named.append((rel(path), number, doc))
                else:
                    findings.append(Finding(rel(path), number, 'error', 'code-path',
                                            f'{doc} does not exist; update the path in the code'))

    findings.extend(rule_findings(docs, rel))
    for path in docs:
        if path not in entry and path.resolve() not in reached:
            findings.append(Finding(rel(path), 1, 'error', 'orphan', 'no doc or code links it, so no agent reaches it; '
                                    'link it where a reader needs it, or delete it'))
    if architecture:
        for path in docs:
            if architecture.module(rel(path)) is None:
                findings.append(Finding(rel(path), 1, 'error', 'unmapped',
                                        'no module in the architecture file owns this doc; '
                                        'add its path to the module that owns it'))
        for src, number, doc in sorted(set(edges)):
            if doc.endswith('.md') and architecture.module(src) and architecture.module(doc) is None:
                findings.append(Finding(src, number, 'error', 'unowned',
                                        f'{src} -> {doc}: agents read what an agent doc links; move it into a module'))
        debt = architecture.debt
        for found in architecture.assess(sorted(set(edges)), 'docs', 'direction', debt.get('links', []), debt.get('cycles', [])):
            findings.append(Finding(*found))
        for src, number, doc in named:
            src_module, dst_module = architecture.module(src, 'code'), architecture.module(doc)
            if src_module and dst_module and not architecture.modules[dst_module].get('unlinked'):
                if reason := architecture.reason(src, src_module, doc, dst_module):
                    findings.append(Finding(src, number, 'error', 'direction', f'{src} -> {doc}: {reason}'))
        for found in check_imports(root, architecture):
            findings.append(Finding(*found))
        limit = architecture.data.get('shared_section_links', 3)
        for (target, anchor), sources in sorted(anchored.items()):
            owner = architecture.module(target)
            if owner is None:
                continue
            sections = outline(root / target)[1]
            title = next((slug(m.group(2)) for _, line in prose(root / target) if (m := ATX.match(line)) and m.group(1) == '#'), None)
            if anchor == title or [a for _, a in sections] == [anchor]:
                continue  # the link already names the whole file
            isolated = architecture.modules[owner].get('isolated')
            outside = {src for src in sources if (m := architecture.module(src)) is not None and (m != owner or isolated)}
            if len(outside) >= limit:
                findings.append(Finding(target, 1, 'error', 'shared-section',
                                        f'#{anchor} is linked from {len(outside)} files in other modules; '
                                        'make it its own file, or link the whole file'))
        findings.extend(first_read(root, architecture, rel))
        findings.extend(host_shape(root, architecture))
    return sorted(findings, key=lambda f: (f['path'], f['line'], f['code'], f['message']))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', type=Path)
    parser.add_argument('--config', type=Path, default=Path(__file__).with_name('config.json'))
    parser.add_argument('--changed', metavar='BASE')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    try:
        root = (args.root or Path(git(Path.cwd(), 'rev-parse', '--show-toplevel').strip())).resolve()
        config = json.loads(args.config.read_text())
        architecture = Architecture.load(args.config.parent / config['architecture']) if config.get('architecture') else None
        changed = changed_files(root, args.changed) if args.changed else None
    except (InputError, OSError, ValueError) as error:
        print(f'check_docs.py: {error}', file=sys.stderr)
        return 2
    try:
        findings = check(root, config, changed, architecture)
    except InputError as error:
        print(f'check_docs.py: {error}', file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(findings, indent=1))
    else:
        for f in findings:
            print(f"{f['path']}:{f['line']}: {f['severity']} {f['code']}: {f['message']}")
        errors = sum(f['severity'] == 'error' for f in findings)
        print(f'{errors} errors, {len(findings) - errors} warnings')
    return 1 if any(f['severity'] == 'error' for f in findings) else 0


if __name__ == '__main__':
    sys.exit(main())

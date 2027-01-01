"""The record a review report ends with: one JSON row per candidate under its last `## Findings` heading.

read(report) returns the rows; check(rows, schema, commit, lines) refuses, naming the row, what a script cannot trust;
distinct(rows, others, lines) keeps an ID to one finding; follow(rows, earlier, clean, settled, number) holds a later
round to the rounds before it; to_repair(rows) names those a repair may take; unresolved(rows) names CONFIRMED rows that
block a clean status; still_open(records) names those no later round settled; verdict_rows(report) reads a reproduce
job's verdicts, which check_verdicts(rows, assigned) holds to its assignment and with_dispositions(records) places; left_out(row, report) names the instances a repair's report leaves out.
"""
import json
from pathlib import Path
import posixpath
import re

HEADING = '## Findings'
MIN_ANCHOR_TEXT = 4  # Minimum trimmed characters for an anchor quote, unless quoting the entire trimmed line.


SETTLED = ('fixed', 'dismissed')  # The dispositions that close a finding.
NEW_APPROACH_ROUND = 4  # The first round that names what the earlier ones shared and looks another way.
UNRESOLVED = ('comment', 'question', 'blocked')  # CONFIRMED dispositions that keep a report from clean.


def closed(row):
    return row['verdict'] == 'FALSE-POSITIVE' or row['disposition'] in SETTLED


def settles(row):
    """Whether a row ends a finding once confirmed: as `closed`, but not as dismissed for want of proof, or as a
    follow-up."""
    return (row['verdict'] == 'FALSE-POSITIVE' or row.get('disposition') in ('fixed', 'follow-up')
            or row['verdict'] == 'CONFIRMED' and row.get('disposition') == 'dismissed')


def to_repair(rows):
    return [row['id'] for row in rows if row['verdict'] == 'CONFIRMED' and row['disposition'] == 'comment']


def unresolved(rows):
    return [row['id'] for row in rows if row['verdict'] == 'CONFIRMED' and row['disposition'] in UNRESOLVED]


def still_open(records, confirmed=(), held=None):
    """The IDs that a row of `records`, rounds in order, or `confirmed` calls confirmed and whose latest row does not
    settle them: losing the evidence later settles nothing, nor does a round whose commit the branch no longer has,
    False in `held`, which answers for each record."""
    latest = standing(records, held)
    known = {row['id'] for record in records for row in record if row['verdict'] == 'CONFIRMED'} | set(confirmed)
    return [name for name in dict.fromkeys(row['id'] for record in records for row in record)
            if name in known and not (name in latest and settles(latest[name]))]


def standing(records, held=None):
    """Each finding's latest row that still counts: one that settles it does so only where `held` has its commit."""
    return {row['id']: row for record, here in zip(records, held or [True] * len(records)) for row in record
            if here or not settles(row)}


def verdict_rows(report):
    """The verdicts in the block of `<ID>: <verdict>` lines that ends a reproduce job's report, as rows without a
    disposition; a line above that block is the worker's own."""
    rows = []
    for line in reversed(report.splitlines()):
        plain = re.sub(r'^\s*[-+] |[*`]', '', line).strip().strip('_')
        found = re.match(r'([^\s,:]+): (CONFIRMED|FALSE-POSITIVE|UNVERIFIED)\b', plain)
        if found:
            rows.insert(0, dict(id=found[1], verdict=found[2]))
        elif plain:
            break
    return rows


def check_verdicts(rows, assigned):
    """Refuse a reproduce report's rows unless they give each assigned finding one verdict, and no other."""
    given = [row['id'] for row in rows]
    problems = [f'{what} {", ".join(names)}' for what, names in (
        ('no verdict for', [name for name in assigned if name not in given]),
        ('two verdicts for', [name for name in dict.fromkeys(given) if given.count(name) > 1]),
        ('a verdict for the unassigned', [name for name in given if name not in assigned])) if names]
    require(not problems, 'the block of `<ID>: <verdict>` lines that ends the report (CONFIRMED, FALSE-POSITIVE or '
                          f'UNVERIFIED, one line per assigned finding) gives {"; ".join(problems)}')


def with_dispositions(records, held=None):
    """`records`, rounds in order, with a disposition for each reproduce verdict: that of the finding's last row where it
    was made a follow-up or an accepted exception, or where the verdict proves nothing new and leaves that row as it was;
    else open. `held` is as in `still_open`."""
    latest, filled = {}, []
    for record, here in zip(records, held or [True] * len(records)):
        rows = []
        for row in record:
            last = latest.get(row['id'])
            if 'disposition' not in row:
                keep = last and (row['verdict'] == 'UNVERIFIED' or last['disposition'] == 'follow-up'
                                 or last['disposition'] == 'dismissed' and last['verdict'] == 'CONFIRMED')
                row = dict(row, disposition=last['disposition'] if keep else 'comment',
                           verdict=last['verdict'] if last and row['verdict'] == 'UNVERIFIED' else row['verdict'])
            if here or not settles(row):
                latest[row['id']] = row
            rows.append(row)
        filled.append(rows)
    return filled


def outside_fences(report):
    """Each line of a report with whether it stands outside every fenced block, where alone a heading is one."""
    fenced = None
    for line in report.splitlines():
        fence = re.match(r' {0,3}(`{3,}|~{3,})(.*)$', line)
        if fenced is None and fence and not (fence.group(1)[0] == '`' and '`' in fence.group(2)):
            fenced = fence.group(1)
        elif fenced is None:
            yield line, True
            continue
        # Only a bare run of the same character, at least as long, closes a fence.
        elif fence and fence.group(1)[0] == fenced[0] and len(fence.group(1)) >= len(fenced) \
                and not fence.group(2).strip():
            fenced = None
        yield line, False


def left_out(row, report):
    """The row's instances that the last fixed round of a repair's report doesn't name outside code fences, each as the
    row writes it."""
    last, within = [], False
    for line, outside in outside_fences(report):
        if outside and line.startswith('## '):
            within = bool(re.match(r'## Fixed round\b', line))
            last = [] if within else last
        if within and outside:
            last.append(line)
    named = '\n'.join(last)
    return [place for place in row['instances'] if not re.search(rf'(?<![\w./-]){re.escape(place)}(?!\d)', named)]


def canonical_path(path):
    """A clean repository-relative POSIX path, or None when `path` is empty, padded, absolute, escapes or uses `\\`."""
    if not path or path != path.strip() or '\\' in path or '\n' in path or '\r' in path:
        return None
    clean = posixpath.normpath(path)
    if clean in ('.', '..') or clean.startswith(('/', '../')):
        return None
    return clean


def same_finding(row, other):
    """Whether two rounds' rows share class and anchor: the file and the quoted text, since repairs move lines."""
    text, quoted = row['anchor']['text'].strip(), other['anchor']['text'].strip()
    file, other_file = (canonical_path(item['anchor']['file']) or item['anchor']['file'] for item in (row, other))
    return row['class'] == other['class'] and file == other_file and (text in quoted or quoted in text)


def require(value, message):
    if not value:
        raise ValueError(message)


def intact(row):
    """Whether an archived row still has the fields later rounds and delivery read, each of its type."""
    def text(value):
        return isinstance(value, str) and bool(value.strip())

    anchor, places = row.get('anchor'), row.get('instances')
    return (all(text(row.get(key)) for key in ('id', 'class', 'trace'))
            and row.get('verdict') in ('CONFIRMED', 'FALSE-POSITIVE', 'UNVERIFIED')
            and row.get('disposition') in (*SETTLED, *UNRESOLVED, 'follow-up')
            and isinstance(anchor, dict) and type(anchor.get('line')) is int and anchor['line'] > 0
            and all(text(anchor.get(key)) for key in ('file', 'text'))
            and isinstance(places, list) and all(map(text, places)))


def read(report, *, strict=True):
    """The rows of a report's text, in order. With `strict` (the default, for a report being collected), an indented
    row under an earlier heading is also refused; with `strict=False` (for archived reports), only column-0 rows under
    an earlier heading are refused, and a row without the fields later rounds read: `check` passed it once, so the copy
    is damaged."""
    parts = re.split(rf'(?m)^{HEADING}[ \t]*$', report)
    require(len(parts) > 1, f'the report has no `{HEADING}` section: end it with one JSON row per candidate')
    earlier_row = (lambda line: line.lstrip().startswith('{')) if strict else (lambda line: line.startswith('{'))
    require(not any(earlier_row(line) for part in parts[1:-1] for line in part.splitlines()),
            f'rows stand under an earlier `{HEADING}`: keep one such section, the last')
    rows = []
    for number, line in enumerate(parts[-1].strip().splitlines(), 1):
        if not line.strip() or re.fullmatch(r'```\w*\s*', line):
            continue
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        require(isinstance(row, dict), f'line {number} under `{HEADING}` is not a JSON object: {line[:80]}')
        require(strict or intact(row), f'line {number} under `{HEADING}` lacks what a collected row has: {line[:80]}')
        rows.append(row)
    return rows


def check(rows, schema, commit, lines):
    """Refuse rows that break the schema file, an ID or an anchor and class used twice, and an anchor that is not at
    commit. `lines(file)` gives a file's lines there, or None."""
    try:
        from jsonschema import Draft202012Validator
    except ImportError as error:
        raise ValueError("a finding record needs jsonschema: run this with the plugin's .venv/bin/python") from error
    validator = Draft202012Validator(json.loads(Path(schema).read_text()))
    places, sources = {}, {}
    for number, row in enumerate(rows, 1):
        name = row.get('id') or f'row {number}'
        error = next(validator.iter_errors(row), None)
        require(error is None, error and ': '.join([str(name), *map(str, error.absolute_path), error.message[:200]]))
        require(all(name != other['id'] for other in rows[:number - 1]), f'{name}: the ID is used twice')
        file, line, text = (row['anchor'][key] for key in ('file', 'line', 'text'))
        norm = canonical_path(file)
        require(norm == file, f'{name}: anchor file {file!r} must be a canonical repository-relative path'
                + (f' (write {norm})' if norm else ''))
        for place in row['instances']:
            inst_file = place.rpartition(':')[0]
            inst_norm = canonical_path(inst_file)
            require(inst_norm == inst_file, f'{name}: instance {place!r} must use a canonical repository-relative path'
                    + (f' (write {inst_norm}:{place.rpartition(":")[2]})' if inst_norm else ''))
        first = places.setdefault((file, line, row['class']), name)
        require(first == name, f'{name}: {first} has the same anchor and class; list the place once')
        if file not in sources:
            sources[file] = lines(file)
        require(sources[file] is not None, f'{name}: no {file} at {commit}')
        quoted = text.strip()
        found = [place for place, content in enumerate(sources[file], 1) if quoted in content]
        require(line in found, f'{name}: {file}:{line} at {commit} does not hold "{text}"'
                + (f'; line {found[0]} does' if found else ''))
        require(len(quoted) >= MIN_ANCHOR_TEXT or quoted == sources[file][line - 1].strip(),
                f'{name}: anchor text "{text}" is too short; quote at least {MIN_ANCHOR_TEXT} characters '
                f'(or the full line) from {file}:{line}')


def distinct(rows, others, lines):
    """Refuse a row whose ID another report of the state gave to another finding. `others` holds (row, whether that
    report read the same commit[, whether that report was declined]) tuples. One finding keeps its class, and its place
    at one commit; at another commit it keeps its file while `lines` still finds that file there, since a repair may
    move the code."""
    for row in rows:
        for entry in others:
            other, same_commit, declined = entry if len(entry) == 3 else (*entry, False)
            if row['id'] != other['id']:
                continue
            place, first = row['anchor'], other['anchor']
            place_file = canonical_path(place['file']) or place['file']
            first_file = canonical_path(first['file']) or first['file']
            same_place = (place['line'] == first['line'] or not same_commit) and (
                place_file == first_file or not same_commit and lines(first_file) is None)
            note = ' (even though that report was declined)' if declined else ''
            require(row['class'] == other['class'] and same_place,
                    f'{row["id"]}: another report gives this ID to "{other["class"]}" at {first["file"]}:{first["line"]}'
                    f'{note}; keep that class and file if this is the same finding, else give it an ID of its own')


def follow(rows, earlier, clean=False, settled=(), number=1, held=None):
    """Refuse an open row without a cause once `earlier`, the earlier rounds' rows in order, holds a round, one without
    the earlier rounds' common cause or an approach in round `number` NEW_APPROACH_ROUND or later, one
    that brings a closed finding back under another ID or with a trace already used in an earlier round (comparing
    trace text only, not whether it proves the claim), and (when `clean`) a later clean round that omits an earlier
    unresolved CONFIRMED finding not already settled at the same commit. What a round settled at a commit the branch no
    longer has (`held`, as in `still_open`) is open again."""
    latest, seen_traces = standing(earlier, held), {}
    for record in earlier:
        for old in record:
            seen_traces.setdefault(old['id'], set()).add(old['trace'].strip())
    unsettled = still_open(earlier, held=held)
    listed = {row['id'] for row in rows}  # Closed or not, these stand at places of their own in this report.
    if clean and earlier:
        left = [name for name in unsettled if name not in settled]
        omitted = [name for name in left if name not in listed]
        require(not omitted, 'review_status is clean, but earlier open CONFIRMED findings are left out: '
                             + ', '.join(omitted) + '; report each as fixed, dismissed or follow-up')
        unproven = [row['id'] for row in rows if row['id'] in left and row['verdict'] == 'UNVERIFIED' and not settles(row)]
        require(not unproven, 'review_status is clean, but findings an earlier round confirmed are only called unproven: '
                              + ', '.join(unproven) + '; disprove each, or report it as fixed, follow-up or, as an '
                              'accepted exception, dismissed and CONFIRMED')
    for row in rows:
        name, last = row['id'], latest.get(row['id'])
        if not earlier or closed(row):
            continue
        require(row.get('cause'), f'{name}: an open finding after round 1 needs its cause')
        for field in ('common_cause', 'approach') if number >= NEW_APPROACH_ROUND else ():
            require(row.get(field), f'{name}: an open finding in round {number} needs its {field}')
        if last is None:
            other = next((old['id'] for old in latest.values() if closed(old) and old['id'] not in unsettled
                          and old['id'] not in listed and same_finding(row, old)), None)
            require(other is None, f'{name}: this is {other}, closed in an earlier round; report it as {other} with '
                                   f'new evidence, or, for another place, list {other} at its own')
        elif closed(last) and name not in unsettled:  # Dismissing a confirmed one as unproven closed nothing.
            require(row['trace'].strip() not in seen_traces[name],
                    f'{name}: closed in an earlier round; its trace must give the new evidence')

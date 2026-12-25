"""The record a review report ends with: one JSON row per candidate under its last `## Findings` heading.

read(report) returns the rows; check(rows, schema, commit, lines) refuses, naming the row, what a script cannot trust;
distinct(rows, others, lines) keeps an ID to one finding; follow(rows, earlier) holds a later round to the rounds
before it; to_repair(rows) names those a repair may take; left_out(row, report) names the instances a repair's report
leaves out.
"""
import json
from pathlib import Path
import re

HEADING = '## Findings'


SETTLED = ('fixed', 'dismissed')  # The dispositions that close a finding.


def closed(row):
    return row['verdict'] == 'FALSE-POSITIVE' or row['disposition'] in SETTLED


def to_repair(rows):
    return [row['id'] for row in rows if row['verdict'] == 'CONFIRMED' and row['disposition'] == 'comment']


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


def same_finding(row, other):
    """Whether two rounds' rows share class and anchor: the file and the quoted text, since repairs move lines."""
    text, quoted = row['anchor']['text'].strip(), other['anchor']['text'].strip()
    return (row['class'] == other['class'] and row['anchor']['file'] == other['anchor']['file']
            and (text in quoted or quoted in text))


def require(value, message):
    if not value:
        raise ValueError(message)


def read(report):
    """The rows of a report's text, in order."""
    parts = re.split(rf'(?m)^{HEADING}[ \t]*$', report)
    require(len(parts) > 1, f'the report has no `{HEADING}` section: end it with one JSON row per candidate')
    require(not any(line.startswith('{') for part in parts[1:-1] for line in part.splitlines()),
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
        first = places.setdefault((file, line, row['class']), name)
        require(first == name, f'{name}: {first} has the same anchor and class; list the place once')
        if file not in sources:
            sources[file] = lines(file)
        require(sources[file] is not None, f'{name}: no {file} at {commit}')
        found = [place for place, content in enumerate(sources[file], 1) if text.strip() in content]
        require(line in found, f'{name}: {file}:{line} at {commit} does not hold "{text}"'
                + (f'; line {found[0]} does' if found else ''))


def distinct(rows, others, lines):
    """Refuse a row whose ID another report of the state gave to another finding. `others` holds (row, whether that
    report read the same commit) pairs. One finding keeps its class, and its place at one commit; at another commit it
    keeps its file while `lines` still finds that file there, since a repair may move the code."""
    for row in rows:
        for other, same_commit in others:
            if row['id'] != other['id']:
                continue
            place, first = row['anchor'], other['anchor']
            same_place = (place['line'] == first['line'] or not same_commit) and (
                place['file'] == first['file'] or not same_commit and lines(first['file']) is None)
            require(row['class'] == other['class'] and same_place,
                    f'{row["id"]}: another report gives this ID to "{other["class"]}" at {first["file"]}:{first["line"]}; '
                    'keep that class and file if this is the same finding, else give it an ID of its own')


def follow(rows, earlier):
    """Refuse an open row without a cause once `earlier`, the earlier rounds' rows in order, holds a round, and one
    that brings a closed finding back under another ID or with the trace it was closed on."""
    latest = {row['id']: row for record in earlier for row in record}
    listed = {row['id'] for row in rows}  # Closed or not, these stand at places of their own in this report.
    for row in rows:
        name, last = row['id'], latest.get(row['id'])
        if not earlier or closed(row):
            continue
        require(row.get('cause'), f'{name}: an open finding after round 1 needs its cause')
        if last is None:
            other = next((old['id'] for old in latest.values() if closed(old) and old['id'] not in listed
                          and same_finding(row, old)), None)
            require(other is None, f'{name}: this is {other}, closed in an earlier round; report it as {other} with '
                                   f'new evidence, or, for another place, list {other} at its own')
        elif closed(last):
            require(row['trace'] != last['trace'],
                    f'{name}: closed in an earlier round; its trace must give the new evidence')

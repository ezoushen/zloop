"""What an autopilot run must prove, and what its reviewers and verifiers say of it.

save(card) keeps the card's `## Acceptance criteria` in `reports/criteria.json` when building starts, and adds what the
card gained since whenever a judgment is collected; required(root) returns the saved criteria, then those not saved yet,
so an edit can add one but never remove a saved one. A criterion's number is its place in that list. A review or E2E
report judges criteria in JSON rows under `## Criteria`: rows(report) reads them and resolve(...) refuses what a script
cannot trust, giving each its criterion's text, which later edits leave alone. standing(attempts, head) is what the
attempts at one commit say, where the last collected wins, and unproven(root, attempts, head) names what that leaves
unsettled.
"""
import json
from pathlib import Path
import re

import acceptance_freeze
import finding_record
import state_files

HEADING = '## Criteria'
UNPROVEN = '## Not proven yet'  # The section of a pull request's text that lists them, one item each.
OBSERVERS = ('code', 'agent', 'user')
# `ci`: only the pull request's checks can prove it. `dropped`: the owner withdrew it.
RESULTS = ('proven', 'unproven', 'ci', 'dropped')
WAITS = "waits for the pull request's checks"
UNCHECKED = 'no check of the pull request ran: have a reviewer or verifier judge it'
# Jobs whose worker did not write what it judges, each with the field of its report that names the commit it judged.
JUDGES = {'diff-review': 'review_head', 'e2e-gate': 'e2e_head'}


def require(value, message):
    if not value:
        raise ValueError(message)


def read(card):
    """The card's criteria, each as one line of text with its Verify line; refuses the first a script cannot read."""
    section = acceptance_freeze.acceptance_section(card.read_text()) or ''
    items = acceptance_freeze.acceptance_items(section)
    require(items, f'{card} has no `## Acceptance criteria` items: write each as a `- [ ]` item with its '
                   '`Verify (code|agent|user):` line')
    require('Verify (' not in section[:section.index(items[0])], f'{card}: text before the first `- [ ]` item has a '
            '`Verify` line: write each criterion as a `- [ ]` item')
    found = []
    for number, item in enumerate(items, 1):
        verify = re.findall(r'^\s*Verify \(([^)\n]*)\):[ \t]*(.*)$', item, re.M)
        require(verify, f'{card} criterion {number}: no `Verify (code|agent|user):` line')
        for observer, check in verify:
            require(observer in OBSERVERS, f'{card} criterion {number}: unknown observer {observer!r}; use one of '
                                           f'{", ".join(OBSERVERS)}')
            require(check.strip(), f'{card} criterion {number}: its `Verify ({observer}):` line is blank')
        text = ' '.join(item.split())
        if text in found:
            raise ValueError(f'{card} criterion {number} repeats criterion {found.index(text) + 1}')
        found.append(text)
    return found


def title(text):
    return text.split(' Verify (', 1)[0]


def saved(root):
    path = root / 'reports/criteria.json'
    return json.loads(path.read_text()) if path.is_file() else []


def save(card):
    """Keep the card's criteria, adding any it gained since an earlier save."""
    texts = required(card.parent)
    path = card.parent / 'reports/criteria.json'
    if texts != saved(card.parent):
        path.parent.mkdir(exist_ok=True)
        state_files.write_atomic(path, json.dumps(texts, indent=1, ensure_ascii=False) + '\n')


def required(root):
    """Every criterion the run at `root` must prove, in the order its rows number them."""
    first = saved(root)
    return first + [text for text in read(root / 'autopilot.md') if text not in first]


def rows(report):
    """The JSON rows of the report's last `## Criteria` section; its other lines are the reviewer's own."""
    found, within, number = [], False, 0
    for line, outside in finding_record.outside_fences(report):
        if outside and line.startswith('## '):
            within = line.rstrip() == HEADING
            found, number = ([], 0) if within else (found, number)
        elif within:
            number += 1
            if line.startswith('{'):
                try:
                    found.append(json.loads(line))
                except ValueError:
                    raise ValueError(f'line {number} under `{HEADING}` is not a JSON object: {line[:80]}') from None
    return found


def exists(name, places):
    """Whether evidence `name`, a path that may end in `:<line>`, is a file at one of `places` or absolute."""
    return any((place / path).is_file() for place in places for path in (name, re.sub(r':\d+$', '', name)))


def resolve(rows, root, worktree):
    """The judgments of a report's `rows` by criterion text; refuses a row a script cannot check. Evidence is a file of
    the run at `root` or of the reviewed `worktree`."""
    texts, judged = required(root), {}
    for row in rows:
        number, result, evidence = row.get('criterion'), row.get('result'), row.get('evidence', [])
        name = f'criterion {number}'
        unknown = sorted(set(row) - {'criterion', 'result', 'evidence', 'note'})
        require(not unknown, f'{name}: unknown field {", ".join(unknown)}')
        require(type(number) is int and 1 <= number <= len(texts), f'{name}: the run has criteria 1 to {len(texts)}')
        require(texts[number - 1] not in judged, f'{name} is judged twice')
        require(result in RESULTS, f'{name}: result {result!r} is not one of {", ".join(RESULTS)}')
        require(isinstance(evidence, list) and all(isinstance(item, str) and item for item in evidence),
                f'{name}: evidence is a list of file paths')
        require(result != 'proven' or evidence, f'{name}: proven needs the evidence files that show it')
        missing = [item for item in evidence if not exists(item, (root, Path(worktree)))]
        require(not missing, f'{name}: no evidence file {", ".join(missing)}')
        note = row.get('note') or ''
        require(isinstance(note, str) and (note.strip() or result not in ('unproven', 'dropped')),
                f'{name}: {result} needs a note: what is missing, or where the owner withdrew it')
        judged[texts[number - 1]] = dict(result=result, evidence=evidence, note=note)
    return judged


def standing(attempts, head):
    """Each criterion's judgment by the reviewers and verifiers collected at commit `head`; the last wins. A declined
    report still counts: else declining one that says `unproven` would bring back an older `proven`."""
    collected = [saved['result']['criteria'] for saved in attempts
                 if saved.get('job') in JUDGES and saved.get('result', {}).get('criteria')
                 and saved['result']['head'] == head]
    return {text: judgment for record in sorted(collected, key=lambda record: record['at'])
            for text, judgment in record['judged'].items()}


def record_checks(root, url, head, names):
    """Save that no check of the pull request at `url` is failing or pending at commit `head` and that `names` passed."""
    record = dict(url=url, head=head, checks=names)
    state_files.write_atomic(root / 'reports/checks.json', json.dumps(record, indent=1) + '\n')


def checks(root, head):
    """The names record_checks saved for commit `head`; None when it saved nothing there."""
    path = root / 'reports/checks.json'
    record = json.loads(path.read_text()) if path.is_file() else None
    return record['checks'] if record and record['head'] == head else None


def unproven(root, attempts, head):
    """Each criterion that nothing settles at commit `head`, as (number, title, why)."""
    judged, passed, left = standing(attempts, head), checks(root, head), []
    for number, text in enumerate(required(root), 1):
        found = judged.get(text, {'result': None})
        if found['result'] is None:
            why = f'no reviewer or verifier judged it at {head}'
        elif found['result'] == 'unproven':
            why = found['note']
        elif found['result'] == 'ci' and not passed:
            why = WAITS if passed is None else UNCHECKED
        else:
            continue
        left.append((number, title(text), why))
    return left

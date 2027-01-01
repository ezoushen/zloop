#!/usr/bin/env python3
"""The record a review report ends with: what collection refuses, and what it hands to the repair plan."""
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from lifecycle_case import WorkerLifecycleCase
import support
import worker_lifecycle

SOURCE = 'def load(path):\n    data = open(path).read()\n    return data\n'


def row(finding='F-1', **fields):
    return dict({'id': finding, 'axis': 'spec', 'scope': 'load is new in this change', 'priority': 'correctness first',
                 'verdict': 'CONFIRMED', 'trace': 'open() is never closed', 'disposition': 'comment',
                 'class': 'leaked handle', 'anchor': {'file': 'src/load.py', 'line': 2, 'text': 'open(path).read()'},
                 'instances': [], 'search': 'git grep -n "open("'}, **fields)


class FindingRecord(WorkerLifecycleCase):
    def setUp(self):
        super().setUp()
        self.checkout = self.root / 'checkout'
        (self.checkout / 'src').mkdir(parents=True)
        self.git(self.checkout, 'init', '-q')
        self.first = self.commit(SOURCE)
        self.execution.write_text(json.dumps({'host': 'claude', 'native_dispatch': True, 'agent': 'reviewer',
                                             'job': 'diff-review', 'settings': {'model': 'sonnet', 'effort': 'high'}}))

    def commit(self, source):
        (self.checkout / 'src/load.py').write_text(source)
        self.git(self.checkout, 'add', '-A')
        self.git(self.checkout, 'commit', '-q', '-m', 'change')
        return self.git(self.checkout, 'rev-parse', 'HEAD')

    def review(self, attempt, *rows, head='', code=0, text=None, front='', angle='all', worktree=None):
        """Register, run and collect one review whose report ends with rows, or with text; the refusal when code is 2."""
        name = attempt.replace('/', '-')
        if not (self.root / f'{name}.jsonl').exists():
            packet = self.packet(attempt).rename(self.root / f'{name}.txt')
            packet.write_text(packet.read_text().replace('/fixture/angle', angle))
            self.register(attempt, attempt, session=f'native-{name}', worker=f'pane-{name}',
                          worktree=str(worktree or self.checkout), packet=str(packet))
            self.ready(attempt)
        report = self.root / f'{name}.md'
        report.write_text(front + '## Coverage\n\nAll.\n\n## Review round 1\n\nRead.\n'
                          + ('\n## Findings\n' + ''.join(json.dumps(item) + '\n' for item in rows) if text is None else text))
        return self.completed(attempt, code=code, status='completed', head=self.first if head == '' else head,
                              report=str(report), evidence=['read'])

    def test_collection_refuses_a_record_a_script_cannot_read_or_place(self):
        anchor = row()['anchor']
        unscoped = {key: value for key, value in row().items() if key != 'scope'}
        for name, rows, problem in (
                ('field missing', [unscoped], "F-1: 'scope' is a required property"),
                ('verdict unknown', [row(verdict='LIKELY')], "F-1: verdict: 'LIKELY' is not one of"),
                ('file absent', [row(anchor=dict(anchor, file='src/gone.py'))], f'F-1: no src/gone.py at {self.first}'),
                ('line past the end', [row(anchor=dict(anchor, line=9))],
                 f'F-1: src/load.py:9 at {self.first} does not hold "open(path).read()"; line 2 does'),
                ('text absent', [row(anchor=dict(anchor, text='close()'))],
                 f'F-1: src/load.py:2 at {self.first} does not hold "close()"'),
                ('same anchor and class', [row(), row('F-2')], 'F-2: F-1 has the same anchor and class'),
                ('same ID', [row(), row(**{'class': 'other'})], 'F-1: the ID is used twice')):
            with self.subTest(name):
                self.assertIn(problem, self.review('review/1', *rows, code=2))
        for name, text, problem in (('no section', '', 'the report has no `## Findings` section'),
                                    ('prose after the rows', '\n## Findings\n' + json.dumps(row()) + '\nDone.\n',
                                     'line 2 under `## Findings` is not a JSON object: Done.'),
                                    ('non-object JSON row', '\n## Findings\n[1, 2]\n',
                                     'line 1 under `## Findings` is not a JSON object: [1, 2]'),
                                    ('a row on its fence', '\n## Findings\n```json ' + json.dumps(row()) + '\n```\n',
                                     'line 1 under `## Findings` is not a JSON object: ```json {'),
                                    ('rows above a second heading', '\n## Findings\n' + json.dumps(row())
                                     + '\n\n## Findings\n', 'rows stand under an earlier `## Findings`'),
                                    ('indented row above a second heading', '\n## Findings\n  ' + json.dumps(row())
                                     + '\n\n## Findings\n', 'rows stand under an earlier `## Findings`')):
            with self.subTest(name):
                self.assertIn(problem, self.review('review/1', text=text, code=2))
        # The same worker's corrected report is collected; another class at the same line is another finding.
        self.review('review/1', row(), row('F-2', **{'class': 'wrong encoding'}))
        # Rows inside a fenced JSON block under `## Findings` are accepted.
        self.review('review/1-fenced', text='\n## Findings\n```json\n' + json.dumps(row()) + '\n```\n')
        self.review('review/2')  # A review without candidates ends with the empty section.

    def test_from_the_fourth_round_an_open_finding_names_the_common_cause_and_the_approach(self):
        # Rule: a fourth round looks another way instead of repeating the request; several readers of a commit are one.
        self.review('review/1', front='---\nreview_status: incomplete\n---\n')
        self.review('review/1b', front='---\nreview_status: incomplete\n---\n')
        for number in (2, 3, 4, 5):
            head = self.commit('import os\n' * number + SOURCE)
            found = row(f'F-{number}', cause='missed', anchor=dict(row()['anchor'], line=number + 2), **{'class': f'c{number}'})
            new = dict(common_cause='each repair fixed one caller', approach='list every caller first')
            if number >= 4:
                for field in new:
                    partial = {key: value for key, value in new.items() if key != field}
                    self.assertIn(f'F-{number}: an open finding in round {number} needs its {field}',
                                  self.review(f'review/{number}', dict(found, **partial), head=head, code=2))
                # A closed finding needs neither.
                self.review(f'review/{number}-closed', dict(found, disposition='fixed'), head=head)
                found.update(new)
            self.review(f'review/{number}', found, head=head)

    def test_a_later_round_names_causes_and_brings_a_closed_finding_back_only_as_itself(self):
        closed = row('F-2', verdict='FALSE-POSITIVE', disposition='dismissed', trace='the caller closes it',
                     anchor={'file': 'src/load.py', 'line': 1, 'text': 'def load(path)'})
        self.review('review/1', row(), closed)
        # A second reader of the same commit is not a later round, so it may disagree without knowing the first.
        self.review('review/1b', dict(closed, id='G-1', verdict='CONFIRMED', disposition='comment'))
        # Same class and text in a different file is a separate finding, not the closed one.
        (self.checkout / 'src/save.py').write_text('import os\n' + SOURCE)
        second = self.commit('import os\n' + SOURCE)
        moved = {'file': 'src/load.py', 'line': 2, 'text': 'def load(path):'}
        fixed = row(disposition='fixed', anchor=dict(row()['anchor'], line=3))
        back = dict(closed, verdict='CONFIRMED', disposition='comment', cause='new-evidence', anchor=moved)
        for name, item, problem in (
                ('open without a cause', row('F-3', anchor=dict(moved, line=1, text='import os')),
                 'F-3: an open finding after round 1 needs its cause'),
                ('closed under a new ID', dict(back, id='F-3', trace='the caller leaks it too'),
                 'F-3: this is F-2, closed in an earlier round; report it as F-2 with new evidence'),
                ('closed under a new ID with shorter quote',
                 dict(back, id='F-3', trace='the caller leaks it too',
                      anchor={'file': 'src/load.py', 'line': 2, 'text': 'def load'}),
                 'F-3: this is F-2, closed in an earlier round; report it as F-2 with new evidence'),
                ('closed with the old evidence', back,
                 'F-2: closed in an earlier round; its trace must give the new evidence')):
            with self.subTest(name):
                self.assertIn(problem, self.review('review/2', fixed, item, head=second, code=2))
        other_file = dict(back, id='F-4', anchor={'file': 'src/save.py', 'line': 2, 'text': 'def load(path)'})
        # Same class and text in another file is accepted under its own ID even while F-2 stays closed and unlisted.
        self.review('review/2a', fixed, other_file, head=second)
        # What stays closed needs no cause.
        self.review('review/2', fixed, dict(back, trace='the caller leaks it too'), head=second)

    def test_a_result_without_its_commit_is_refused_as_that_not_as_a_bad_record(self):
        self.assertIn('Result requires head and durable report', self.review('review/1', row(), head=None, code=2))

    def test_confirmed_rows_become_the_repair_plan_only_when_repairs_are_authorized(self):
        rows = [row(), row('F-2', verdict='UNVERIFIED', **{'class': 'b'}), row('F-3', disposition='fixed', **{'class': 'c'}),
                row('F-4', disposition='follow-up', **{'class': 'd'}), row('F-5', disposition='blocked', **{'class': 'e'}),
                row('F-6', disposition='question', **{'class': 'f'})]
        self.review('review/1', *rows)
        self.assertEqual(self.cli('findings')['planned'], 0)
        for report in ('spec-review.md', 'review.md'):  # A workstream's report, and a standalone review's.
            with self.subTest(report):
                path = self.root / report
                path.write_text('---\nautofix: true\n---\n')
                self.review(f'{path.stem}-on/1', *rows)
                path.unlink()
                self.assertEqual(self.cli('findings')['unassigned'], ['F-1'])
                self.cli('plan', '--job', 'repair', '--replace')

    def hold(self, attempt, finding, worktree=None):
        """Register and start one repair attempt that holds finding (one ID or space-separated IDs)."""
        reviewer = self.execution.read_text()
        self.execution.write_text(json.dumps({'host': 'claude', 'native_dispatch': True, 'agent': 'builder',
                                             'job': 'repair', 'settings': {'model': 'sonnet', 'effort': 'high'}}))
        name = attempt.replace('/', '-')
        packet = support.assignment_file(self.root, 'repair', attempt=attempt).rename(self.root / f'{name}.txt')
        packet.write_text(packet.read_text().replace('findings: /fixture/findings', f'findings: {finding}'))
        extra = {'worktree': str(worktree)} if worktree else {}
        self.register(attempt, attempt.split('/')[0], session=f'native-{name}', worker=f'pane-{name}',
                      packet=str(packet), **extra)
        self.execution.write_text(reviewer)
        self.assertEqual(self.cli('findings')['pending'], finding.split())
        self.ready(attempt)

    def settle(self, attempt, finding, fixed='Repaired', value='repaired', code=0, head='head-1'):
        """Collect attempt settling finding (one ID or a {finding: value} dict), its report ending in a fixed round."""
        report = self.root / f"{attempt.replace('/', '-')}.md"
        report.write_text(f'## Fixed round 1\n\n{fixed}\n')
        settled = finding if isinstance(finding, dict) else {finding: value}
        return self.completed(attempt, code=code, status='completed', head=head, report=str(report),
                              evidence=['checks'], findings=settled)

    def repair(self, attempt, finding, head='head-1'):
        """Register one repair attempt that holds finding, and collect it as repaired."""
        self.hold(attempt, finding)
        self.settle(attempt, finding, head=head)
        self.assertEqual(self.cli('findings')['counts']['repaired'], 1)

    def test_a_finding_is_repaired_only_when_its_repair_accounts_for_every_instance(self):
        (self.root / 'spec-review.md').write_text('---\nautofix: true\n---\n')
        self.review('review/1', row(instances=['src/load.py:3', 'src/save.py:1']))
        # A later round read more of the class: its row is the one a repair answers.
        self.review('review/2', row(cause='same-class', instances=['src/load.py:3', 'src/save.py:14']),
                    head=self.commit(SOURCE + '\n'))
        self.hold('fix/1', 'F-1')
        left = "F-1 is repaired, but the report's last `## Fixed round` leaves out "
        for name, fixed, missing in (
                ('no place named', 'Repaired', 'src/load.py:3, src/save.py:14'),
                ('one left out', 'src/load.py:3 closes it', 'src/save.py:14'),
                ('another line that starts alike', 'src/load.py:3 and src/save.py:140 close it', 'src/save.py:14'),
                ('another file that ends alike', 'src/load.py:3 and old/src/save.py:14 close it', 'src/save.py:14'),
                ('named only in an earlier round', 'src/load.py:3, src/save.py:14\n\n## Fixed round 2\n\nRepaired',
                 'src/load.py:3, src/save.py:14'),
                ('named only in pasted search output',
                 'src/load.py:3 closes it\n\n```\n$ git grep -n "open("\nsrc/save.py:14:    open(path)\n```', 'src/save.py:14'),
                ('named only under a similar heading',
                 'src/load.py:3 closes it\n\n## Fixed roundup\n\nsrc/save.py:14', 'src/save.py:14'),
                ('named only in a later section', 'src/load.py:3\n\n## Follow-ups\n\nsrc/save.py:14', 'src/save.py:14')):
            with self.subTest(name):
                self.assertIn(left + missing + ':', self.settle('fix/1', 'F-1', fixed, code=2))
        self.settle('fix/1', 'F-1', '- `src/load.py:3`: closed.\n- `src/save.py:14`: closed.')
        self.assertEqual(self.cli('findings')['counts']['repaired'], 1)

    def test_a_heading_quoted_in_a_fence_starts_no_section_of_a_fixed_round(self):
        (self.root / 'spec-review.md').write_text('---\nautofix: true\n---\n')
        closed = '- `src/load.py:3`: closed.'
        for number, (name, fixed) in enumerate((
                ('another section, quoted before the instances', f'```markdown\n## Return\n```\n\n{closed}'),
                ('a fixed round, quoted after them', f'{closed}\n\n~~~~\n~~~\n## Fixed round 2\n~~~~\n'),
                ('mismatched fence character does not close', f'{closed}\n\n```\n~~~\n## Fixed round 2\n```\n'),
                ('fence line with info string does not close', f'{closed}\n\n```\n```python\n## Fixed round 2\n```\n'),
                ('inline backticks are not a fence opening', f'```code```\n\n{closed}')), 1):
            with self.subTest(name):
                finding = f'F-{number}'
                self.review(f'review/{number}', row(id=finding, instances=['src/load.py:3'], **{'class': name}))
                self.hold(f'fix/{number}', finding)
                self.settle(f'fix/{number}', finding, fixed)
                self.assertEqual(self.cli('findings')['counts']['repaired'], number)

    def test_a_finding_left_open_or_runtime_bug_owes_no_instance(self):
        (self.root / 'spec-review.md').write_text('---\nautofix: true\n---\n')
        self.review('review/1', row('F-1', instances=['src/load.py:3'], **{'class': 'a'}),
                    row('F-2', instances=['src/save.py:1'], **{'class': 'b'}),
                    row('F-3', instances=['src/more.py:9'], **{'class': 'c'}))
        self.hold('fix/1', 'F-1 F-2 F-3')
        # Even when one finding is settled repaired (loading review rows), open and runtime-bug owe no instances.
        self.settle('fix/1', {'F-1': 'repaired', 'F-2': 'open', 'F-3': 'runtime-bug'}, 'src/load.py:3 closed')
        self.assertEqual(self.cli('findings')['counts']['repaired'], 1)
        self.assertEqual(self.cli('findings')['open'], ['F-2'])
        self.assertEqual(self.cli('findings')['runtime-bug'], ['F-3'])

    def test_a_second_reader_of_the_same_commit_cannot_erase_instances(self):
        (self.root / 'spec-review.md').write_text('---\nautofix: true\n---\n')
        self.review('review/1', row('F-1', instances=['src/load.py:3', 'src/save.py:1']))
        # A second reader of the same commit adds more places; a third closing it with empty instances erases none.
        self.review('review/1b', row('F-1', instances=['src/extra.py:9']))
        self.review('review/1c', row('F-1', disposition='fixed', instances=[]))
        # A declined reader's extra instances do not enter the required set.
        self.review('review/1d', row('F-1', instances=['src/declined.py:7']))
        self.record('declined', 'review/1d', reason='wrong scope', evidence=['checked'])
        self.hold('fix/1', 'F-1')
        refused = self.settle('fix/1', 'F-1', 'Repaired', code=2)
        self.assertIn("F-1 is repaired, but the report's last `## Fixed round` leaves out "
                      'src/load.py:3, src/save.py:1, src/extra.py:9:', refused)
        self.settle('fix/1', 'F-1', 'src/load.py:3, src/save.py:1, src/extra.py:9')
        self.assertEqual(self.cli('findings')['counts']['repaired'], 1)
        # A slow reader of an older commit collected after a newer commit's review does not replace the newer instances.
        second = self.commit('import os\n' + SOURCE)
        moved = dict(row()['anchor'], line=3)
        self.review('review/2', row('F-2', cause='missed', anchor=moved, instances=['src/load.py:4', 'src/save.py:9'],
                                    **{'class': 'b'}), head=second)
        self.review('review/1e', row('F-2', instances=['src/load.py:3'], **{'class': 'b'}), head=self.first)
        self.hold('fix/2', 'F-2')
        refused_stale = self.settle('fix/2', 'F-2', 'src/load.py:3 closed', code=2)
        self.assertIn('leaves out src/load.py:4, src/save.py:9:', refused_stale)
        self.settle('fix/2', 'F-2', 'src/load.py:4, src/save.py:9 closed')
        self.assertEqual(self.cli('findings')['counts']['repaired'], 2)

    def test_one_repair_settling_two_findings_names_every_refused_finding(self):
        (self.root / 'spec-review.md').write_text('---\nautofix: true\n---\n')
        self.review('review/1', row('F-1', instances=['src/load.py:3'], **{'class': 'a'}),
                    row('F-2', instances=['src/save.py:14'], **{'class': 'b'}))
        self.hold('fix/1', 'F-1 F-2')
        refused = self.settle('fix/1', {'F-1': 'repaired', 'F-2': 'repaired'}, 'Repaired', code=2)
        self.assertIn("F-1 is repaired, but the report's last `## Fixed round` leaves out src/load.py:3", refused)
        self.assertIn("F-2 is repaired, but the report's last `## Fixed round` leaves out src/save.py:14", refused)
        # Places hidden inside a fence after a mismatched closer or info-string line still count as left out.
        fenced = '```\n~~~\nsrc/load.py:3\n```python\nsrc/save.py:14\n```\n'
        refused_fenced = self.settle('fix/1', {'F-1': 'repaired', 'F-2': 'repaired'}, fenced, code=2)
        self.assertIn('src/load.py:3', refused_fenced)
        self.assertIn('src/save.py:14', refused_fenced)
        self.settle('fix/1', {'F-1': 'repaired', 'F-2': 'repaired'}, 'src/load.py:3 and src/save.py:14')
        self.assertEqual(self.cli('findings')['counts']['repaired'], 2)

    def test_settling_as_open_or_runtime_bug_ignores_missing_archived_report_copy(self):
        (self.root / 'spec-review.md').write_text('---\nautofix: true\n---\n')
        self.review('review/1', row('F-1', instances=['src/load.py:3'], **{'class': 'a'}),
                    row('F-2', instances=['src/save.py:1'], **{'class': 'b'}))
        copy_path = Path(self.cli('status', '--attempt', 'review/1')['attempts'][0]['result']['report_copy'])
        copy_path.unlink()
        self.hold('fix/1', 'F-1 F-2')
        self.settle('fix/1', {'F-1': 'open', 'F-2': 'runtime-bug'}, 'Archived copy gone')
        self.assertEqual(self.cli('findings')['open'], ['F-1'])
        self.assertEqual(self.cli('findings')['runtime-bug'], ['F-2'])

    def test_collection_refuses_weak_rows(self):
        anchor = row()['anchor']
        for name, item, problem in (
                ('false positive with comment', row(verdict='FALSE-POSITIVE', disposition='comment'),
                 "'dismissed' was expected"),
                ('false positive with fixed', row(verdict='FALSE-POSITIVE', disposition='fixed'),
                 "'dismissed' was expected"),
                ('one-character anchor quote', row(anchor=dict(anchor, text='d')), 'too short'),
                ('three-character partial anchor quote', row(anchor=dict(anchor, text='ope')), 'too short'),
                ('padded one-character anchor quote', row(anchor=dict(anchor, text='   (   ')), 'too short'),
                ('non-canonical dot-slash file', row(anchor=dict(anchor, file='./src/load.py')),
                 'canonical repository-relative path'),
                ('non-canonical double-slash file', row(anchor=dict(anchor, file='src//load.py')),
                 'canonical repository-relative path'),
                ('non-canonical instance path', row(instances=['./src/load.py:2']),
                 'canonical repository-relative path'),
                ('escaping instance path', row(instances=['../load.py:2']),
                 'canonical repository-relative path'),
                ('backslash instance path', row(instances=['src\\load.py:2']),
                 'canonical repository-relative path'),
                ('absolute instance path', row(instances=['/src/load.py:2']),
                 'canonical repository-relative path'),
                ('id ending in newline', row(finding='F-1\n'), 'F-1'),
                ('anchor text ending in newline', row(anchor=dict(anchor, text='open(path).read()\n')), 'anchor: text'),
                ('instance ending in newline', row(instances=['src/load.py:2\n']), 'instances')):
            with self.subTest(name):
                self.assertIn(problem, self.review('review/1', item, code=2))
        # A short line quoted in full is still accepted.
        short_head = self.commit('x=1\n')
        self.review('review/short', row(anchor={'file': 'src/load.py', 'line': 1, 'text': 'x=1'}), head=short_head)

    def test_a_third_round_cannot_reopen_a_closed_finding_with_a_first_round_trace(self):
        self.review('review/1', row('F-1', trace='open() is never closed'))
        second = self.commit('import os\n' + SOURCE)
        moved = dict(row()['anchor'], line=3)
        self.review('review/2', row('F-1', verdict='FALSE-POSITIVE', disposition='dismissed',
                                    trace='the caller closes it', anchor=moved), head=second)
        third = self.commit('import sys\nimport os\n' + SOURCE)
        moved3 = dict(row()['anchor'], line=4)
        for name, trace in (('first-round trace', 'open() is never closed'),
                            ('first-round trace with padding', ' open() is never closed '),
                            ('second-round trace', 'the caller closes it')):
            with self.subTest(name):
                self.assertIn('F-1: closed in an earlier round; its trace must give the new evidence',
                              self.review('review/3', row('F-1', cause='new-evidence', trace=trace, anchor=moved3),
                                          head=third, code=2))
        self.review('review/3', row('F-1', cause='new-evidence', trace='error path skips caller close', anchor=moved3),
                    head=third)

    def test_a_short_sha_of_the_same_commit_is_not_a_later_round(self):
        (self.root / 'spec-review.md').write_text('---\nautofix: true\n---\n')
        closed = row('F-2', verdict='FALSE-POSITIVE', disposition='dismissed', trace='the caller closes it',
                     anchor={'file': 'src/load.py', 'line': 1, 'text': 'def load(path)'})
        self.review('review/1', row('F-1', instances=['src/load.py:3']), closed)
        short = self.first[:7]
        # Another reader naming the same commit by its short SHA is not a later round.
        self.review('review/1b', dict(closed, id='G-1', verdict='CONFIRMED', disposition='comment'), head=short)
        # Distinct still enforces same-commit line equality across full and short SHAs.
        other = {'file': 'src/load.py', 'line': 3, 'text': 'return data'}
        self.assertIn('F-1: another report gives this ID',
                      self.review('review/1c', row('F-1', anchor=other), head=short, code=2))
        # Empty instances under the short SHA do not erase the full SHA's instances either.
        self.review('review/1c', row('F-1', disposition='fixed', instances=[]), head=short)
        self.hold('fix/1', 'F-1')
        self.assertIn('leaves out src/load.py:3', self.settle('fix/1', 'F-1', 'Repaired', code=2))

    def test_collection_checks_and_stores_the_same_report_bytes(self):
        run = self.root / '.scratch/run'
        (run / 'reports').mkdir(parents=True)
        (run / 'autopilot.md').write_text('# run\n')
        self.state = run / 'reports/workers.sqlite'
        packet = self.packet('review/1').rename(self.root / 'review-1.txt')
        self.register('review/1', 'review/1', session='native-review-1', worker='pane-review-1',
                      worktree=str(self.checkout), packet=str(packet))
        self.ready('review/1')
        report = self.root / 'review-1.md'
        original = ('---\nreview_status: clean\n---\n## Coverage\n\nAll.\n\n## Review round 1\n\nRead.\n\n'
                    '## Findings\n' + json.dumps(row(disposition='fixed')) + '\n')
        report.write_text(original)
        payload = dict(kind='result', attempt='review/1', status='completed', head=self.first, report=str(report),
                       evidence=['read'], **self.completion_evidence('review/1'))
        real_follow = worker_lifecycle.finding_record.follow

        def tamper_mid_collect(*args, **kwargs):
            report.write_text('---\nreview_status: findings\n---\nNo headings.\n\n## Criteria\n{not json\n\n'
                              '## Findings\nTAMPERED AFTER CHECK\n')
            return real_follow(*args, **kwargs)

        with sqlite3.connect(self.state) as db, \
                patch.object(worker_lifecycle.finding_record, 'follow', side_effect=tamper_mid_collect):
            worker_lifecycle.record(db, payload)
        db.close()
        stored = self.cli('status', '--attempt', 'review/1')['attempts'][0]['result']
        self.assertEqual(Path(stored['report_copy']).read_text(), original)
        self.assertEqual(stored['verdict']['review_status'], 'clean')
        self.assertNotIn('missing_returns', stored)
        # Reports with CRLF and lone-CR line endings are accepted and retain their exact raw bytes.
        for number, ending in ((2, '\r\n'), (3, '\r')):
            with self.subTest(ending=repr(ending)):
                attempt = f'review/{number}'
                packet_n = self.packet(attempt).rename(self.root / f'review-{number}.txt')
                packet_n.write_text(packet_n.read_text().replace('/fixture/angle', 'all'))
                self.register(attempt, attempt, session=f'native-review-{number}', worker=f'pane-review-{number}',
                              worktree=str(self.checkout), packet=str(packet_n))
                self.ready(attempt)
                encoded_report = self.root / f'review-{number}.md'
                raw_bytes = original.replace('\n', ending).encode()
                encoded_report.write_bytes(raw_bytes)
                self.completed(attempt, status='completed', head=self.first, report=str(encoded_report),
                               evidence=['read'])
                stored_n = self.cli('status', '--attempt', attempt)['attempts'][0]['result']
                self.assertEqual(Path(stored_n['report_copy']).read_bytes(), raw_bytes)
                self.assertEqual(stored_n['verdict']['review_status'], 'clean')

    def test_a_declined_review_neither_reopens_a_repaired_finding_nor_frees_its_id(self):
        (self.root / 'spec-review.md').write_text('---\nautofix: true\n---\n')
        self.review('review/1', row('F-1'))
        self.repair('fix/1', 'F-1')
        second = self.commit('import os\n' + SOURCE)
        moved = dict(row()['anchor'], line=3)
        self.review('review/2', row('F-1', cause='incomplete-repair', anchor=moved), head=second)
        self.assertEqual(self.cli('findings')['unassigned'], ['F-1'])
        self.record('declined', 'review/2', reason='stale branch', evidence=['checked'])
        self.assertEqual(self.cli('findings')['counts']['repaired'], 1)
        self.assertEqual(self.cli('findings')['unassigned'], [])
        # Declining a review whose finding is held does not let another review reuse its ID for a different class.
        third = self.commit('import sys\nimport os\n' + SOURCE)
        moved3 = dict(row()['anchor'], line=4)
        self.review('review/3', row('F-2', cause='missed', anchor=moved3, **{'class': 'leaked handle'}), head=third)
        self.hold('fix/2', 'F-2')
        self.record('declined', 'review/3', reason='wrong scope', evidence=['checked'])
        self.assertIn('(even though that report was declined)',
                      self.review('review/4', row('F-2', cause='missed', anchor=moved3, **{'class': 'wrong encoding'}),
                                  head=third, code=2))
        self.review('review/4', row('F-3', cause='missed', anchor=moved3, **{'class': 'wrong encoding'}), head=third)
        self.settle('fix/2', 'F-2')
        self.assertEqual(self.cli('findings')['unassigned'], ['F-3'])
        # A missing archived copy of a declined review does not block subsequent reviews.
        declined_copy = Path(self.cli('status', '--attempt', 'review/3')['attempts'][0]['result']['report_copy'])
        declined_copy.unlink()
        self.review('review/5', row('F-3', cause='missed', anchor=moved3, **{'class': 'wrong encoding'}), head=third)

    def test_reopening_follows_reviewed_commits_rather_than_collection_order(self):
        (self.root / 'spec-review.md').write_text('---\nautofix: true\n---\n')
        self.review('review/1', row('F-1', **{'class': 'a'}), row('F-2', **{'class': 'b'}),
                    row('F-3', **{'class': 'c'}), row('F-4', **{'class': 'd'}))
        second = self.commit('import os\n' + SOURCE)
        # Fix F-1 at commit `second`; a slow second reader of `self.first` collected afterward must not reopen it.
        self.repair('fix/1', 'F-1', head=second)
        self.review('review/1b', row('F-1', **{'class': 'a'}), head=self.first)
        self.assertEqual(self.cli('findings')['counts']['repaired'], 1)
        self.assertEqual(self.cli('findings')['unassigned'], ['F-2', 'F-3', 'F-4'])
        # Fix F-2 at commit `third`, but review/2 on `third` is collected before fix/2 settles: F-2 must stay unassigned.
        self.hold('fix/2', 'F-2')
        third = self.commit('import sys\nimport os\n' + SOURCE)
        moved3 = dict(row()['anchor'], line=4)
        self.review('review/2', row('F-2', cause='incomplete-repair', anchor=moved3, **{'class': 'b'}), head=third)
        self.settle('fix/2', 'F-2', head=third)
        self.assertEqual(self.cli('findings')['unassigned'], ['F-2', 'F-3', 'F-4'])
        # Fix F-3 at `third`, while review/3 of a strict descendant `fourth` is collected before fix/3 settles.
        self.hold('fix/3', 'F-3')
        fourth = self.commit('import math\nimport sys\nimport os\n' + SOURCE)
        moved4 = dict(row()['anchor'], line=5)
        self.review('review/3', row('F-3', cause='incomplete-repair', anchor=moved4, **{'class': 'c'}), head=fourth)
        self.settle('fix/3', 'F-3', head=third)
        self.assertEqual(self.cli('findings')['unassigned'], ['F-2', 'F-3', 'F-4'])
        # A subsequent repair at a later commit `fifth` settles F-2 and F-3 as repaired.
        fifth = self.commit('import json\nimport math\nimport sys\nimport os\n' + SOURCE)
        self.hold('fix/4', 'F-2 F-3')
        self.settle('fix/4', {'F-2': 'repaired', 'F-3': 'repaired'}, head=fifth)
        self.assertEqual(self.cli('findings')['counts']['repaired'], 3)
        # Non-repaired settlements (open, runtime-bug) follow collection order, not commit equality at the same head.
        self.hold('fix/5', 'F-4')
        self.review('review/1c', row('F-4', **{'class': 'd'}), head=self.first)
        self.settle('fix/5', 'F-4', value='runtime-bug', head=self.first)
        self.assertEqual(self.cli('findings')['runtime-bug'], ['F-4'])
        self.assertEqual(self.cli('findings')['unassigned'], [])

    def test_a_confirmed_row_collected_after_a_repair_makes_its_finding_outstanding_again(self):
        (self.root / 'spec-review.md').write_text('---\nautofix: true\n---\n')
        self.review('review/1', row())
        self.repair('fix/1', 'F-1')
        again = row(cause='incomplete-repair', trace='the error path still leaks it', anchor=dict(row()['anchor'], line=3))
        self.review('review/2', again, head=self.commit('import os\n' + SOURCE))
        self.assertEqual(self.cli('findings')['unassigned'], ['F-1'])
        self.assertIn('No repair assignment holds 1 of the 1 planned repair findings (F-1)',
                      '; '.join(self.cli('status')['yield']['missing']))
        self.repair('fix/2', 'F-1')  # The repair that follows holds it again and settles it.

    def test_one_id_names_one_finding_across_the_reports_of_a_state(self):
        self.review('review/1', row())
        other = {'file': 'src/load.py', 'line': 3, 'text': 'return data'}
        taken = 'F-1: another report gives this ID to "leaked handle" at src/load.py:2'
        for name, item in (('another class', row(**{'class': 'wrong encoding'})), ('another line', row(anchor=other))):
            with self.subTest(f'two readers of one commit, {name}'):
                self.assertIn(taken, self.review('security/1', item, code=2))
        self.review('security/1', row(), row('security-F-1', **{'class': 'wrong encoding'}))
        (self.checkout / 'src/save.py').write_text(SOURCE)
        second = self.commit('import os\n' + SOURCE)
        moved = dict(row()['anchor'], file='src/save.py')
        for name, item in (('another class', row(cause='missed', anchor=dict(row()['anchor'], line=3), **{'class': 'b'})),
                           ('another file', row(cause='missed', anchor=moved))):
            with self.subTest(f'a later round, {name}'):
                self.assertIn(taken, self.review('review/2', item, head=second, code=2))
        # A repair may move the finding's code: then its old file is gone.
        self.git(self.checkout, 'rm', '-q', 'src/load.py')
        self.git(self.checkout, 'commit', '-q', '-m', 'move')
        self.review('review/2', row(cause='incomplete-repair', anchor=moved), head=self.git(self.checkout, 'rev-parse', 'HEAD'))

    def test_a_report_with_findings_needs_an_open_row(self):
        findings = '---\nreview_status: findings\n---\n'
        for name, rows, code in (('none', '', 2), ('only a closed one', json.dumps(row(disposition='fixed')) + '\n', 2),
                                 ('an open one', json.dumps(row()) + '\n', 0)):
            with self.subTest(name):
                answer = self.review('review/1', text='\n## Findings\n' + rows, front=findings, code=code)
                if code:
                    self.assertIn('review_status is findings, but no row under `## Findings` is open', answer)

    def test_a_clean_report_leaves_no_unresolved_confirmed_row(self):
        clean = '---\nreview_status: clean\n---\n'
        follow_up = row('F-2', disposition='follow-up', **{'class': 'b'})
        # An accepted exception keeps CONFIRMED and names its source in the trace.
        exception = row('F-3', disposition='dismissed', trace='the owner accepts the leak: ledger U2', **{'class': 'c'})
        question = row('F-5', disposition='question', **{'class': 'e'})
        blocked = row('F-6', disposition='blocked', **{'class': 'f'})
        unverified = row('F-7', verdict='UNVERIFIED', **{'class': 'g'})
        refused = self.review('review/1', row(), follow_up, exception, row('F-4', **{'class': 'd'}), question, blocked,
                              unverified, front=clean, code=2)
        self.assertIn('review_status is clean, but `## Findings` holds unresolved CONFIRMED rows '
                      '(comment, question or blocked): F-1, F-4, F-5, F-6', refused)
        for name, item in (('question', question), ('blocked', blocked)):
            with self.subTest(name):
                self.assertIn(item['id'], self.review('review/1', item, front=clean, code=2))
        self.review('review/1', row(), front='---\nreview_status: findings\n---\n')
        # Another reader of the same commit answers for its own rows, not for the first one's open finding.
        self.review('review/1b', follow_up, exception, unverified, front=clean)
        # The later round that settles the finding is clean.
        moved = dict(row()['anchor'], line=3)
        self.review('review/2', row(disposition='fixed', anchor=moved), dict(follow_up, anchor=moved, cause='missed'),
                    dict(exception, anchor=moved), front=clean, head=self.commit('import os\n' + SOURCE))

    def test_a_later_clean_round_cannot_omit_an_earlier_open_confirmed_finding(self):
        clean = '---\nreview_status: clean\n---\n'
        findings = '---\nreview_status: findings\n---\n'
        self.review('review/1',
                    row('F-1', disposition='comment', **{'class': 'a'}),
                    row('F-2', disposition='question', **{'class': 'b'}),
                    row('F-3', disposition='blocked', **{'class': 'c'}),
                    row('F-4', disposition='follow-up', **{'class': 'd'}),
                    row('F-5', verdict='FALSE-POSITIVE', disposition='dismissed', **{'class': 'e'}),
                    row('F-6', verdict='UNVERIFIED', disposition='comment', **{'class': 'f'}),
                    front=findings)
        # Another reader of the same commit is not a later round.
        self.review('review/1b', front=clean)
        second = self.commit('import os\n' + SOURCE)
        moved = dict(row()['anchor'], line=3)
        # Omitting earlier open CONFIRMED findings (comment, question, blocked) is refused under clean.
        refused = self.review('review/2', row('F-1', disposition='fixed', anchor=moved, **{'class': 'a'}),
                              front=clean, head=second, code=2)
        self.assertIn('review_status is clean, but earlier open CONFIRMED findings are left out: F-2, F-3', refused)
        # Calling them unproven settles none either; a candidate nobody confirmed may still be dismissed so.
        refused = self.review('review/2', *(row(name, verdict='UNVERIFIED', disposition=disposition, cause='missed', anchor=moved,
                                                **{'class': kind}) for name, disposition, kind in (
            ('F-1', 'dismissed', 'a'), ('F-2', 'comment', 'b'), ('F-3', 'fixed', 'c'), ('F-6', 'dismissed', 'f'))),
                              front=clean, head=second, code=2)
        self.assertIn('findings an earlier round confirmed are only called unproven: F-1, F-2; disprove each', refused)
        # A non-clean later round may focus on a new finding without repeating earlier ones.
        self.review('review/2-findings', row('F-7', cause='missed', anchor=moved, **{'class': 'g'}),
                    front=findings, head=second)
        # An open row at this commit does not count as settled, and a declined closure does not either.
        self.review('review/2-open-f1', row('F-1', cause='incomplete-repair', anchor=moved, **{'class': 'a'}),
                    front=findings, head=second)
        self.assertIn('earlier open CONFIRMED findings are left out: F-1, F-2, F-3',
                      self.review('review/2-still-open', front=clean, head=second, code=2))
        # Nor does a reader of this commit who only calls it unproven.
        self.review('review/2-unproven-f1', row('F-1', verdict='UNVERIFIED', cause='missed', anchor=moved, **{'class': 'a'}),
                    front=findings, head=second)
        self.assertIn('earlier open CONFIRMED findings are left out: F-1, F-2, F-3',
                      self.review('review/2-after-unproven', front=clean, head=second, code=2))
        self.review('review/2-declined-fix',
                    row('F-1', disposition='fixed', anchor=moved, **{'class': 'a'}),
                    row('F-2', disposition='dismissed', anchor=moved, **{'class': 'b'}),
                    row('F-3', disposition='fixed', anchor=moved, **{'class': 'c'}),
                    front=clean, head=second)
        self.record('declined', 'review/2-declined-fix', reason='wrong scope', evidence=['checked'])
        self.assertIn('earlier open CONFIRMED findings are left out: F-1, F-2, F-3',
                      self.review('review/2-after-decline', front=clean, head=second, code=2))
        # Settling all earlier open CONFIRMED findings (leaving out follow-up, FALSE-POSITIVE and UNVERIFIED) is clean.
        self.review('review/2-clean',
                    row('F-1', disposition='fixed', anchor=moved, **{'class': 'a'}),
                    row('F-2', disposition='dismissed', anchor=moved, **{'class': 'b'}),
                    row('F-3', disposition='follow-up', cause='changed-scope', anchor=moved, **{'class': 'c'}),
                    row('F-7', disposition='fixed', anchor=moved, **{'class': 'g'}),
                    front=clean, head=second)
        # A fresh clean final pass or sibling angle at the same commit sees findings already settled at that commit.
        self.review('review/2-final', front=clean, head=second)
        # A later sibling at the same commit reopening F-1 undoes that local settlement for subsequent clean passes.
        self.review('review/2-reopen',
                    row('F-1', cause='new-evidence', trace='still fails on timeout', anchor=moved, **{'class': 'a'}),
                    front=findings, head=second)
        self.assertIn('earlier open CONFIRMED findings are left out: F-1',
                      self.review('review/2-after-reopen', front=clean, head=second, code=2))
        # A slow reader of commit A collected after commit B neither hides B's open F-1 nor overrides B's fixed F-2.
        self.review('review/1-slow-dismiss',
                    row('F-1', verdict='FALSE-POSITIVE', disposition='dismissed', **{'class': 'a'}),
                    row('F-2', disposition='comment', **{'class': 'b'}),
                    front=findings, head=self.first)
        third = self.commit('import sys\nimport os\n' + SOURCE)
        moved3_f1 = dict(row()['anchor'], line=4)
        self.assertIn('earlier open CONFIRMED findings are left out: F-1',
                      self.review('review/3-omit-f1', front=clean, head=third, code=2))
        # Closing F-1 at commit C succeeds even though the slow reader at commit A still reported F-2 open.
        self.review('review/3', row('F-1', disposition='fixed', anchor=moved3_f1, **{'class': 'a'}),
                    front=clean, head=third)
        # A slow clean reader of an earlier commit is not held to findings introduced at a descendant commit.
        moved3 = dict(row()['anchor'], line=1, text='import sys')
        self.review('review/3-new', row('F-9', cause='introduced', anchor=moved3, **{'class': 'h'}),
                    front=findings, head=third)
        self.review('review/1c', front=clean, head=self.first)

    def test_angle_reviewers_do_not_deadlock_on_other_angles_open_findings(self):
        clean = '---\nreview_status: clean\n---\n'
        findings = '---\nreview_status: findings\n---\n'
        self.review('security/1', row('security-F-1', **{'class': 'a'}), front=findings, angle='security')
        self.review('testability/1', row('testability-F-1', **{'class': 'b'}), front=findings, angle='testability')
        second = self.commit('import os\n' + SOURCE)
        moved = dict(row()['anchor'], line=3)
        # An angle with no finding reports clean immediately; each angle closes its own finding without waiting on others.
        self.review('spec/2', front=clean, head=second, angle='spec')
        self.review('security/2', row('security-F-1', disposition='fixed', anchor=moved, **{'class': 'a'}),
                    front=clean, head=second, angle='security')
        # A whole-range sweep or All review still refuses while another angle's finding remains open.
        for name, angle in (('sweep', 'sweep'), ('backticked All', '`All`')):
            with self.subTest(name):
                self.assertIn('earlier open CONFIRMED findings are left out: testability-F-1',
                              self.review(f'{name.replace(" ", "-")}/2', front=clean, head=second, angle=angle, code=2))
        self.review('testability/2', row('testability-F-1', disposition='fixed', anchor=moved, **{'class': 'b'}),
                    front=clean, head=second, angle='testability')
        # Once all angles settled their findings at commit B, the clean sweep passes.
        self.review('sweep/2', front=clean, head=second, angle='sweep')

    def test_archived_reports_with_legacy_formatting_do_not_block_later_reviews(self):
        closed = row('F-2', verdict='FALSE-POSITIVE', disposition='dismissed', trace='the caller closes it')
        self.review('review/1', closed)
        # Simulate a legacy archived copy with an indented `{` under an earlier heading and a `./` anchor path.
        copy_path = Path(self.cli('status', '--attempt', 'review/1')['attempts'][0]['result']['report_copy'])
        legacy_row = dict(closed, anchor=dict(closed['anchor'], file='./src/load.py'))
        copy_path.write_text('## Coverage\n\nAll.\n\n## Review round 1\n\nRead.\n\n## Findings\n  {"stale": 1}\n\n'
                             '## Findings\n' + json.dumps(legacy_row) + '\n')
        second = self.commit('import os\n' + SOURCE)
        moved = dict(closed['anchor'], line=3)
        # Reading the archived report succeeds, and same_finding still matches legacy `./src/load.py` against `src/load.py`.
        self.assertIn('F-3: this is F-2, closed in an earlier round',
                      self.review('review/2', row('F-3', cause='new-evidence', trace='new proof', anchor=moved),
                                  head=second, code=2))
        self.review('review/2', row('F-2', cause='new-evidence', trace='new proof', anchor=moved), head=second)

    def test_symbolic_head_is_pinned_at_collection_and_fallback_worktree_resolves_commits(self):
        self.review('review/1', row('F-1'), head='HEAD')
        stored = self.cli('status', '--attempt', 'review/1')['attempts'][0]['result']
        self.assertEqual(stored['resolved_head'], self.first)
        # Advancing HEAD does not make review/1 look like the new commit.
        second = self.commit('import os\n' + SOURCE)
        moved = dict(row()['anchor'], line=3)
        self.assertIn('F-2: an open finding after round 1 needs its cause',
                      self.review('review/2', row('F-2', anchor=moved, **{'class': 'b'}), head='HEAD', code=2))
        self.review('review/2', row('F-2', cause='missed', anchor=moved, **{'class': 'b'}), head='HEAD')
        self.assertEqual(self.cli('status', '--attempt', 'review/2')['attempts'][0]['result']['resolved_head'], second)
        # When an older attempt's own worktree is gone and it has no resolved_head, fallback directories still resolve it.
        wt = self.root / 'temp-wt'
        self.git(self.checkout, 'worktree', 'add', '-q', '--detach', str(wt), self.first)
        self.review('review/wt', row('F-3', **{'class': 'c'}), head=self.first[:7], worktree=wt)
        self.git(self.checkout, 'worktree', 'remove', '--force', str(wt))
        with sqlite3.connect(self.state) as db:
            saved = worker_lifecycle.get(db, 'review/wt')
            saved['result'].pop('resolved_head', None)
            worker_lifecycle.save(db, saved)
        db.close()
        # review/wt at self.first[:7] must still match self.first via fallback worktree self.checkout.
        self.assertIn('F-3: another report gives this ID',
                      self.review('review/1b', row('F-3', anchor={'file': 'src/load.py', 'line': 3, 'text': 'return data'},
                                                   **{'class': 'c'}), head=self.first, code=2))

    def test_finding_instances_runs_before_the_sqlite_write_transaction(self):
        (self.root / 'spec-review.md').write_text('---\nautofix: true\n---\n')
        self.review('review/1', row('F-1', instances=['src/load.py:3']))
        self.hold('fix/1', 'F-1')
        report = self.root / 'fix-1.md'
        report.write_text('## Fixed round 1\n\nsrc/load.py:3 closed\n')
        payload = dict(kind='result', attempt='fix/1', status='completed', head='head-1', report=str(report),
                       evidence=['checks'], findings={'F-1': 'repaired'}, **self.completion_evidence('fix/1'))
        in_tx = []
        real_instances = worker_lifecycle.finding_instances

        with sqlite3.connect(self.state) as db:
            def spy(*args, **kwargs):
                in_tx.append(db.in_transaction)
                return real_instances(*args, **kwargs)

            with patch.object(worker_lifecycle, 'finding_instances', side_effect=spy):
                worker_lifecycle.record(db, payload)
        db.close()
        self.assertEqual(in_tx, [False])

    def test_a_new_place_is_not_a_closed_finding_that_the_report_still_lists(self):
        closed = row('F-2', verdict='FALSE-POSITIVE', disposition='dismissed', trace='the caller closes it')
        self.review('review/1', closed)
        second = self.commit(SOURCE + SOURCE)
        new = row('F-3', cause='missed', anchor=dict(row()['anchor'], line=5))
        self.assertIn('F-3: this is F-2, closed in an earlier round; report it as F-2 with new evidence, or, for another '
                      'place, list F-2 at its own', self.review('review/2', new, head=second, code=2))
        self.review('review/2', closed, new, head=second)

    def test_a_declined_review_binds_no_later_round(self):
        self.review('review/1', row(verdict='FALSE-POSITIVE', disposition='dismissed', trace='the caller closes it'))
        self.record('declined', 'review/1', reason='read the wrong scope', evidence=['checked'])
        self.review('review/2', row('F-9', cause='missed', anchor=dict(row()['anchor'], line=3)),
                    head=self.commit('import os\n' + SOURCE))

    def test_deleting_a_review_packet_after_registration_preserves_its_angle(self):
        clean = '---\nreview_status: clean\n---\n'
        findings = '---\nreview_status: findings\n---\n'
        self.review('review/1', row('F-1'), front=findings)
        second = self.commit('import os\n' + SOURCE)
        moved = dict(row()['anchor'], line=3)
        for attempt, angle in (('security/2', 'security'), ('review/2', 'all')):
            name = attempt.replace('/', '-')
            packet = self.packet(attempt).rename(self.root / f'{name}.txt')
            packet.write_text(packet.read_text().replace('/fixture/angle', angle))
            self.register(attempt, attempt, session=f'native-{name}', worker=f'pane-{name}',
                          worktree=str(self.checkout), packet=str(packet))
            self.ready(attempt)
            packet.unlink()
        # A single-angle review whose packet was deleted still collects cleanly without repeating other angles' findings.
        self.review('security/2', front=clean, head=second)
        # A whole-range review whose packet was deleted still refuses omitting F-1, and collects cleanly once F-1 is fixed.
        self.assertIn('earlier open CONFIRMED findings are left out: F-1',
                      self.review('review/2', front=clean, head=second, code=2))
        self.review('review/2', row('F-1', disposition='fixed', anchor=moved), front=clean, head=second)

    def test_a_clean_review_without_a_saved_angle_is_refused_rather_than_skipping_whole_range_checks(self):
        clean = '---\nreview_status: clean\n---\n'
        findings = '---\nreview_status: findings\n---\n'
        self.review('review/1', row('F-1'), front=findings)
        second = self.commit('import os\n' + SOURCE)
        packet = self.packet('review/2').rename(self.root / 'review-2.txt')
        packet.write_text(packet.read_text().replace('/fixture/angle', 'all'))
        self.register('review/2', 'review/2', session='native-review-2', worker='pane-review-2',
                      worktree=str(self.checkout), packet=str(packet))
        self.ready('review/2')
        with sqlite3.connect(self.state) as db:
            saved = worker_lifecycle.get(db, 'review/2')
            saved.pop('angle', None)
            worker_lifecycle.save(db, saved)
        db.close()
        refused = self.review('review/2', front=clean, head=second, code=2)
        self.assertIn('review/2', refused)
        self.assertIn('no saved angle', refused)
        self.assertNotIn('correct the record in', refused)
        # Cancelling the attempt as instructed succeeds without hitting whole-range checks.
        report = self.root / 'review-2.md'
        self.completed('review/2', status='cancelled', head=second, report=str(report), evidence=['cancelled'])

    def test_a_rebased_or_amended_round_in_one_state_still_carries_earlier_open_findings(self):
        clean = '---\nreview_status: clean\n---\n'
        findings = '---\nreview_status: findings\n---\n'
        self.git(self.checkout, 'checkout', '-q', '-b', 'round-1')
        round1 = self.commit('import os\n' + SOURCE)
        moved = dict(row()['anchor'], line=3)
        self.review('review/1', row('F-1', anchor=moved), front=findings, head=round1)
        # An amended or rebased commit shares the base without descending from round 1; one state file tracks one branch.
        self.git(self.checkout, 'checkout', '-q', '-b', 'round-2', self.first)
        round2 = self.commit('import sys\n' + SOURCE)
        self.assertIn('earlier open CONFIRMED findings are left out: F-1',
                      self.review('review/2', front=clean, head=round2, code=2))
        self.review('review/2', row('F-1', disposition='fixed', anchor=moved), front=clean, head=round2)

    def test_what_a_dropped_round_settled_is_open_in_the_next_one(self):
        clean, findings = (f'---\nreview_status: {status}\n---\n' for status in ('clean', 'findings'))
        self.review('review/1', row('F-1'), front=findings, head=self.first)
        moved = dict(row()['anchor'], line=3)
        self.git(self.checkout, 'checkout', '-q', '-b', 'dropped')
        self.review('review/2', row('F-1', disposition='fixed', anchor=moved), front=clean,
                    head=self.commit('import os\n' + SOURCE))
        self.git(self.checkout, 'checkout', '-q', '-b', 'kept', self.first)
        kept = self.commit('import sys\n' + SOURCE)
        self.assertIn('earlier open CONFIRMED findings are left out: F-1',
                      self.review('review/3', front=clean, head=kept, code=2))
        # It was never closed here, so it needs no new evidence.
        self.review('review/3', row('F-1', cause='incomplete-repair', anchor=moved), front=findings, head=kept)

    def test_a_confirmed_finding_dismissed_as_unproven_needs_no_new_evidence(self):
        # Rule: that dismissal closed nothing, whether its commit is still in the branch or not.
        findings = '---\nreview_status: findings\n---\n'
        moved = dict(row()['anchor'], line=3)
        self.review('review/1', row('F-1'), front=findings, head=self.first)
        self.git(self.checkout, 'checkout', '-q', '-b', 'dropped')
        dropped = self.commit('import os\n' + SOURCE)
        self.review('review/2', row('F-1', verdict='UNVERIFIED', disposition='dismissed', anchor=moved), head=dropped)
        again = row('F-1', cause='missed', anchor=moved)
        self.review('review/3', dict(again, anchor=dict(moved, line=4)), front=findings,
                    head=self.commit('import re\nimport os\n' + SOURCE))
        self.git(self.checkout, 'checkout', '-q', '-b', 'kept', self.first)
        self.review('review/4', dict(again, common_cause='unread callers', approach='read each caller'), front=findings, head=self.commit('import sys\n' + SOURCE))

    def test_a_confirmed_finding_dismissed_as_unproven_is_not_called_closed_under_a_new_id(self):
        findings = '---\nreview_status: findings\n---\n'
        moved = dict(row()['anchor'], line=3)
        other = {'file': 'src/load.py', 'line': 1, 'text': 'def load(path)'}
        self.review('review/1', row('F-1'),
                    row('F-3', verdict='UNVERIFIED', disposition='dismissed', anchor=other, **{'class': 'other'}),
                    front=findings, head=self.first)
        second = self.commit('import os\n' + SOURCE)
        self.review('review/2', row('F-1', verdict='UNVERIFIED', disposition='dismissed', anchor=moved), head=second)
        third = self.commit('import re\nimport os\n' + SOURCE)
        moved3 = dict(moved, line=4)
        # F-1 was never closed, so another ID at its anchor is not refused as a closed finding.
        self.review('review/3', row('F-2', cause='missed', anchor=moved3), front=findings, head=third)
        # A never-confirmed candidate dismissed as unproven is still closed.
        self.assertIn('F-4: this is F-3, closed in an earlier round',
                      self.review('review/3b', row('F-4', cause='missed', anchor=dict(other, line=3), **{'class': 'other'}),
                                  front=findings, head=third, code=2))

    def test_reopening_uses_pinned_resolved_head_after_branch_advances(self):
        (self.root / 'spec-review.md').write_text('---\nautofix: true\n---\n')
        # Pin review/1 at self.first via symbolic HEAD.
        self.review('review/1', row('F-1', **{'class': 'a'}), row('F-2', **{'class': 'b'}), head='HEAD')
        second = self.commit('import os\n' + SOURCE)
        # Repair F-1 at explicit commit `second`, and F-2 via symbolic HEAD (pinned to `second`).
        self.repair('fix/1', 'F-1', head=second)
        self.hold('fix/2', 'F-2', worktree=self.checkout)
        self.settle('fix/2', 'F-2', head='HEAD')
        self.assertEqual(self.cli('findings')['counts']['repaired'], 2)
        # Reopen F-2 at `third`, then advance HEAD to `fourth` past both `second` and `third`.
        third = self.commit('import sys\nimport os\n' + SOURCE)
        moved3 = dict(row()['anchor'], line=4)
        self.review('review/2', row('F-2', cause='incomplete-repair', anchor=moved3, **{'class': 'b'}), head=third)
        self.commit('import math\nimport sys\nimport os\n' + SOURCE)
        # Advancing HEAD must neither reopen F-1 (review/1 stays at self.first) nor hide F-2's reopening (fix/2 stays at second).
        totals = self.cli('findings')
        self.assertEqual(totals['counts']['repaired'], 1)
        self.assertEqual(totals['unassigned'], ['F-2'])

    def test_symbolic_head_without_resolved_head_does_not_fall_back_to_another_worktree(self):
        clean = '---\nreview_status: clean\n---\n'
        findings = '---\nreview_status: findings\n---\n'
        wt = self.root / 'gone-wt'
        self.git(self.checkout, 'worktree', 'add', '-q', '--detach', str(wt), self.first)
        self.review('review/wt', row('F-1'), front=findings, head='HEAD', worktree=wt)
        second = self.commit('import os\n' + SOURCE)
        moved = dict(row()['anchor'], line=3)
        self.git(self.checkout, 'worktree', 'remove', '--force', str(wt))
        with sqlite3.connect(self.state) as db:
            saved = worker_lifecycle.get(db, 'review/wt')
            saved['result'].pop('resolved_head', None)
            worker_lifecycle.save(db, saved)
        db.close()
        # Fallback directories resolve only hex SHAs, so review/wt's HEAD does not become self.checkout's `second`.
        self.assertIn('earlier open CONFIRMED findings are left out: F-1',
                      self.review('review/2', front=clean, head=second, code=2))
        self.assertIn('F-2: an open finding after round 1 needs its cause',
                      self.review('review/2', row('F-2', anchor=moved, **{'class': 'b'}), head=second, code=2))
        self.review('review/2', row('F-1', disposition='fixed', anchor=moved), front=clean, head=second)

    def test_caller_supplied_resolved_head_is_dropped(self):
        (self.root / 'spec-review.md').write_text('---\nautofix: true\n---\n')
        self.review('review/1', row('F-1'))
        self.hold('fix/1', 'F-1')
        report = self.root / 'fix-1.md'
        report.write_text('## Fixed round 1\n\nRepaired\n')
        self.completed('fix/1', status='completed', head='head-1', resolved_head='FORGED',
                       report=str(report), evidence=['checks'], findings={'F-1': 'repaired'})
        stored = self.cli('status', '--attempt', 'fix/1')['attempts'][0]['result']
        self.assertNotIn('resolved_head', stored)
        # An unresolvable review result with caller-supplied resolved_head also drops it.
        packet = self.packet('review/2').rename(self.root / 'review-2.txt')
        packet.write_text(packet.read_text().replace('/fixture/angle', 'all'))
        self.register('review/2', 'review/2', session='native-review-2', worker='pane-review-2',
                      worktree=str(self.checkout), packet=str(packet))
        self.ready('review/2')
        review_report = self.root / 'review-2.md'
        review_report.write_text('## Coverage\n\nAll.\n\n## Review round 1\n\nRead.\n\n## Findings\n')
        self.completed('review/2', status='completed', head='not-a-commit', resolved_head='FORGED',
                       report=str(review_report), evidence=['read'])
        self.assertNotIn('resolved_head', self.cli('status', '--attempt', 'review/2')['attempts'][0]['result'])


if __name__ == '__main__':
    unittest.main()

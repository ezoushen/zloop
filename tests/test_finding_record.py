#!/usr/bin/env python3
"""The record a review report ends with: what collection refuses, and what it hands to the repair plan."""
import json
import unittest

from lifecycle_case import WorkerLifecycleCase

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

    def review(self, attempt, *rows, head='', code=0, text=None):
        """Register, run and collect one review whose report ends with rows, or with text; the refusal when code is 2."""
        name = attempt.replace('/', '-')
        if not (self.root / f'{name}.jsonl').exists():
            packet = self.packet(attempt).rename(self.root / f'{name}.txt')
            self.register(attempt, attempt, session=f'native-{name}', worker=f'pane-{name}', worktree=str(self.checkout),
                          packet=str(packet))
            self.ready(attempt)
        report = self.root / f'{name}.md'
        report.write_text('## Coverage\n\nAll.\n\n## Review round 1\n\nRead.\n'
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
                                     'line 2 under `## Findings` is not a JSON object: Done.')):
            with self.subTest(name):
                self.assertIn(problem, self.review('review/1', text=text, code=2))
        # The same worker's corrected report is collected; another class at the same line is another finding.
        self.review('review/1', row(), row('F-2', **{'class': 'wrong encoding'}))
        self.review('review/2')  # A review without candidates ends with the empty section.

    def test_a_later_round_names_causes_and_brings_a_closed_finding_back_only_as_itself(self):
        closed = row('F-2', verdict='FALSE-POSITIVE', disposition='dismissed', trace='the caller closes it',
                     anchor={'file': 'src/load.py', 'line': 1, 'text': 'def load(path)'})
        self.review('review/1', row(), closed)
        # A second reader of the same commit is not a later round, so it may disagree without knowing the first.
        self.review('review/1b', dict(closed, id='G-1', verdict='CONFIRMED', disposition='comment'))
        second = self.commit('import os\n' + SOURCE)
        moved = {'file': 'src/load.py', 'line': 2, 'text': 'def load(path):'}
        fixed = row(disposition='fixed', anchor=dict(row()['anchor'], line=3))
        back = dict(closed, verdict='CONFIRMED', disposition='comment', cause='new-evidence', anchor=moved)
        for name, item, problem in (
                ('open without a cause', row('F-3', anchor=dict(moved, line=1, text='import os')),
                 'F-3: an open finding after round 1 needs its cause'),
                ('closed under a new ID', dict(back, id='F-3', trace='the caller leaks it too'),
                 'F-3: this is F-2, closed in an earlier round; report it as F-2 with new evidence'),
                ('closed with the old evidence', back,
                 'F-2: closed in an earlier round; its trace must give the new evidence')):
            with self.subTest(name):
                self.assertIn(problem, self.review('review/2', fixed, item, head=second, code=2))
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


if __name__ == '__main__':
    unittest.main()

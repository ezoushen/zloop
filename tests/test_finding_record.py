#!/usr/bin/env python3
"""The record a review report ends with: what collection refuses, and what it hands to the repair plan."""
import json
import unittest

from lifecycle_case import WorkerLifecycleCase
import support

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

    def review(self, attempt, *rows, head='', code=0, text=None, front=''):
        """Register, run and collect one review whose report ends with rows, or with text; the refusal when code is 2."""
        name = attempt.replace('/', '-')
        if not (self.root / f'{name}.jsonl').exists():
            packet = self.packet(attempt).rename(self.root / f'{name}.txt')
            self.register(attempt, attempt, session=f'native-{name}', worker=f'pane-{name}', worktree=str(self.checkout),
                          packet=str(packet))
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
                                    ('a row on its fence', '\n## Findings\n```json ' + json.dumps(row()) + '\n```\n',
                                     'line 1 under `## Findings` is not a JSON object: ```json {'),
                                    ('rows above a second heading', '\n## Findings\n' + json.dumps(row())
                                     + '\n\n## Findings\n', 'rows stand under an earlier `## Findings`')):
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

    def hold(self, attempt, finding):
        """Register and start one repair attempt that holds finding."""
        reviewer = self.execution.read_text()
        self.execution.write_text(json.dumps({'host': 'claude', 'native_dispatch': True, 'agent': 'builder',
                                             'job': 'repair', 'settings': {'model': 'sonnet', 'effort': 'high'}}))
        name = attempt.replace('/', '-')
        packet = support.assignment_file(self.root, 'repair', attempt=attempt).rename(self.root / f'{name}.txt')
        packet.write_text(packet.read_text().replace('findings: /fixture/findings', f'findings: {finding}'))
        self.register(attempt, attempt.split('/')[0], session=f'native-{name}', worker=f'pane-{name}', packet=str(packet))
        self.execution.write_text(reviewer)
        self.assertEqual(self.cli('findings')['pending'], [finding])
        self.ready(attempt)

    def settle(self, attempt, finding, fixed='Repaired', value='repaired', code=0):
        """Collect attempt with finding settled as value, its report ending in a fixed round that says fixed."""
        report = self.root / f"{attempt.replace('/', '-')}.md"
        report.write_text(f'## Fixed round 1\n\n{fixed}\n')
        return self.completed(attempt, code=code, status='completed', head='head-1', report=str(report),
                              evidence=['checks'], findings={finding: value})

    def repair(self, attempt, finding):
        """Register one repair attempt that holds finding, and collect it as repaired."""
        self.hold(attempt, finding)
        self.settle(attempt, finding)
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
                ('a fixed round, quoted after them', f'{closed}\n\n~~~~\n~~~\n## Fixed round 2\n~~~~\n')), 1):
            with self.subTest(name):
                finding = f'F-{number}'
                self.review(f'review/{number}', row(id=finding, instances=['src/load.py:3'], **{'class': name}))
                self.hold(f'fix/{number}', finding)
                self.settle(f'fix/{number}', finding, fixed)
                self.assertEqual(self.cli('findings')['counts']['repaired'], number)

    def test_a_finding_left_open_owes_no_instance(self):
        (self.root / 'spec-review.md').write_text('---\nautofix: true\n---\n')
        self.review('review/1', row(instances=['src/load.py:3']))
        self.hold('fix/1', 'F-1')
        self.settle('fix/1', 'F-1', 'One place needs a wider change', value='open')
        self.assertEqual(self.cli('findings')['open'], ['F-1'])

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

    def test_a_clean_report_leaves_no_confirmed_comment_row(self):
        clean = '---\nreview_status: clean\n---\n'
        follow_up = row('F-2', disposition='follow-up', **{'class': 'b'})
        # An accepted exception keeps CONFIRMED and names its source in the trace.
        exception = row('F-3', disposition='dismissed', trace='the owner accepts the leak: ledger U2', **{'class': 'c'})
        refused = self.review('review/1', row(), follow_up, exception, row('F-4', **{'class': 'd'}), front=clean, code=2)
        self.assertIn('review_status is clean, but `## Findings` holds CONFIRMED rows with the disposition comment: F-1, F-4',
                      refused)
        self.review('review/1', row(), front='---\nreview_status: findings\n---\n')
        # Another reader of the same commit answers for its own rows, not for the first one's open finding.
        self.review('review/1b', follow_up, exception, front=clean)
        # The later round that settles the finding is clean.
        moved = dict(row()['anchor'], line=3)
        self.review('review/2', row(disposition='fixed', anchor=moved), dict(follow_up, anchor=moved, cause='missed'),
                    dict(exception, anchor=moved), front=clean, head=self.commit('import os\n' + SOURCE))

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


if __name__ == '__main__':
    unittest.main()

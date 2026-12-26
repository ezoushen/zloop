#!/usr/bin/env python3
"""A run's criteria: saved when building starts, judged by its reviewers and verifiers, and proven before it ends."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from lifecycle_case import WorkerLifecycleCase
import support
import run_control
import run_criteria
import worker_lifecycle

LOADS = 'Given a file, when it opens, then its title shows.\n      Verify (code): `run the title test`'
SAVES = 'Given an edit, when it is saved, then a restart keeps it.\n      Verify (agent): restart and read it'
REVIEWED = 'Given the PR, when CI runs, then it passes.\n      Verify (code): `gh pr checks`'


def card_text(*criteria, phase='refine'):
    body = ''.join(f'- [ ] {criterion}\n' for criterion in criteria)
    return (f'# run\n\n## Goal\nShip it.\n\n## Acceptance criteria\n{body}\n## State\nconfirmed: 2026-11-06 "go"\n'
            f'session: host-1\nauto-merge: no\nmode: direct\nboard: local\nphase: {phase}\npublish-probe: ok\n'
            'terminal:\nhistory:\nevidence:\n')


class Saved(unittest.TestCase):
    """Building starts from criteria a script can read, and the saved copy is what the run must prove."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='zloop-criteria-')
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(self.repo)], check=True)
        self.card = self.repo / '.scratch/run/autopilot.md'
        self.card.parent.mkdir(parents=True)
        support.ticket_file(self.repo, 'run/01', touches='')
        support.research_fixture(self.card.parent, ['run/01'])
        self.saved = self.card.parent / 'reports/criteria.json'

    def dispatch(self, *criteria, code=0, before=''):
        self.card.write_text(card_text(*criteria).replace('## Acceptance criteria\n', f'## Acceptance criteria\n{before}'))
        result = support.run_cli(support.script('autopilot_card.py'), 'phase', str(self.card), 'dispatch')
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stderr.strip()

    def listed(self):
        """What the reviewer is told to judge: the numbered criteria."""
        result = support.run_cli(support.script('next_tickets.py'), '--repo', str(self.repo), 'run', '--criteria')
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def test_an_edit_after_building_starts_can_add_a_criterion_but_not_remove_or_change_one(self):
        self.dispatch(LOADS, SAVES)
        self.card.write_text(card_text(LOADS, REVIEWED))
        titles = [line.split(' | ')[0] for line in self.listed()]
        self.assertEqual(titles, ['1. Given a file, when it opens, then its title shows.',
                                  '2. Given an edit, when it is saved, then a restart keeps it.',
                                  '3. Given the PR, when CI runs, then it passes.'])
        # Entering the phase again, as after a pause, keeps the first copy.
        self.dispatch(LOADS)
        self.assertEqual([line.split(' | ')[0] for line in self.listed()], titles[:2])

    def test_building_does_not_start_from_criteria_a_script_cannot_read(self):
        for criteria, reason in [
                ((), 'has no `## Acceptance criteria` items'),
                ((LOADS, 'Given no check, then nobody knows.'), 'criterion 2: no `Verify (code|agent|user):` line'),
                (('Given a check.\n      Verify (robot): look',), "criterion 1: unknown observer 'robot'"),
                (('Given a check.\n      Verify (agent):',), 'criterion 1: its `Verify (agent):` line is blank'),
                ((LOADS + '\n      Verify (robot): look',), "criterion 1: unknown observer 'robot'"),
                ((LOADS, SAVES, LOADS), 'criterion 3 repeats criterion 1')]:
            with self.subTest(reason=reason):
                self.assertIn(reason, self.dispatch(*criteria, code=1))
                self.assertFalse(self.saved.exists())
                self.assertIn('\nphase: refine\n', self.card.read_text())
        # A plain item ahead of the first checkbox would otherwise vanish.
        self.assertIn('text before the first `- [ ]` item has a `Verify` line',
                      self.dispatch(LOADS, code=1, before=f'- {SAVES}\n'))

    def test_building_that_was_not_allowed_to_start_saves_no_criteria(self):
        self.card.write_text(card_text(LOADS))
        run_control.adopt(self.card, 'fixture')
        run_control.transition(self.card, 'blocked', {'kind': 'host', 'reference': 'fixture'}, 'waiting', 1, 'stop')
        refused = support.run_cli(support.script('autopilot_card.py'), 'phase', str(self.card), 'dispatch')
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Run is blocked', refused.stderr)
        self.assertFalse(self.saved.exists())


def judged(number, result='proven', **fields):
    return dict({'criterion': number, 'result': result}, **fields)


class Judged(WorkerLifecycleCase):
    """Collection takes a report's word on a criterion only in rows a script can check."""

    def setUp(self):
        super().setUp()
        self.run = self.root / '.scratch/run'
        (self.run / 'reports').mkdir(parents=True)
        self.state = self.run / 'reports/workers.sqlite'
        (self.run / 'autopilot.md').write_text(card_text(LOADS, SAVES))
        run_criteria.save(self.run / 'autopilot.md')
        (self.run / 'reports/title.log').write_text('PASS title\n')
        (self.root / 'NOTES.md').write_text('kept after a restart\n')

    def report(self, attempt, *rows, job='diff-review', status='clean', head='head-1', code=0, angle='all', text=None,
               says=None, e2e=None, **fields):
        """Run one reviewer or verifier whose report judges `rows`; the refusal when code is 2."""
        name = attempt.replace('/', '-')
        self.execution.write_text(json.dumps({
            'host': 'claude', 'native_dispatch': True, 'agent': 'verifier' if job == 'e2e-gate' else 'reviewer',
            'job': job, 'settings': {'model': 'sonnet', 'effort': 'high'}}))
        if not (self.root / f'{name}.jsonl').exists():
            packet = support.assignment_file(self.root, job, attempt=attempt).rename(self.root / f'{name}.txt')
            packet.write_text(packet.read_text().replace('/fixture/angle', angle))
            self.register(attempt, attempt, session=f'native-{name}', worker=f'pane-{name}', packet=str(packet),
                          head=head)
            self.ready(attempt)
        report = self.run / f'reports/{name}.md'
        body = ''.join(json.dumps(row) + '\n' for row in rows) if text is None else text
        verdict = f'review_status: {status}\nreview_head: {says or head}\n' if job == 'diff-review' else ''
        report.write_text(f'---\n{verdict}e2e_head: {e2e or says or head}\n---\n## Coverage\n\nAll.\n\n## Review round 1\n\nRead.\n\n'
                          f'## E2E\n\nRan.\n\n## Criteria\n{body}\n## Findings\n')
        return self.completed(attempt, code=code, status='completed', head=head, report=str(report), evidence=['read'],
                              **fields)

    def test_collection_refuses_a_judgment_a_script_cannot_check(self):
        good = judged(1, evidence=['reports/title.log'])
        for row, reason in [
                (judged(3, evidence=['reports/title.log']), 'criterion 3: the run has criteria 1 to 2'),
                (judged(0, evidence=['reports/title.log']), 'criterion 0: the run has criteria 1 to 2'),
                (judged(2, 'passed'), "criterion 2: result 'passed' is not one of proven, unproven, ci, dropped"),
                (judged(2), 'criterion 2: proven needs the evidence files that show it'),
                (judged(2, evidence=['reports/gone.log']), 'criterion 2: no evidence file reports/gone.log'),
                (judged(2, 'unproven'), 'criterion 2: unproven needs a note'),
                (judged(2, 'dropped'), 'criterion 2: dropped needs a note'),
                (judged(2, 'dropped', note=True), 'criterion 2: dropped needs a note'),
                (judged(1, 'ci'), 'criterion 1 is judged twice'),
                (judged(2, 'ci', proof='x'), 'criterion 2: unknown field proof')]:
            with self.subTest(reason=reason):
                self.assertIn(reason, self.report('review/1', good, row, code=2))
        self.assertIn('line 1 under `## Criteria` is not a JSON object: {"criterion": 1,',
                      self.report('review/1', text='{"criterion": 1,\n', code=2))
        # A file of the reviewed checkout, with or without its line, is evidence as well as one of the run.
        self.report('review/1', good, judged(2, evidence=['NOTES.md:1', str(self.root / 'NOTES.md')]))

    def test_a_clean_review_leaves_no_criterion_unjudged(self):
        good = judged(1, evidence=['reports/title.log'])
        self.assertIn('no row under `## Criteria` judges criterion 2 (Given an edit, when it is saved, then a restart '
                      'keeps it.)', self.report('review/1', good, code=2))
        self.assertIn('judges criterion 2', self.report('review/sweep', good, angle='sweep', code=2))
        self.assertIn('judges criterion 2', self.report('review/All', good, angle='`All`', code=2))
        # A review that is not clean comes back anyway; so does one that covers a single angle of the range.
        self.report('review/1', good, status='incomplete')
        self.report('review/2', good, angle='security')
        # A later reader of the same commit adds what the earlier ones left; a new commit is judged whole.
        self.report('review/3', judged(2, 'unproven', note='needs the restart run'))
        self.assertIn('judges criterion 1', self.report('review/4', judged(2, 'ci'), head='head-2', code=2))

    def said(self, attempt):
        """What collection stored of an attempt's judgments: (criterion, result)."""
        with sqlite3.connect(self.state) as db:
            result = worker_lifecycle.get(db, attempt)['result'].get('criteria')
        db.close()
        return result and [(run_criteria.title(text), judgment['result']) for text, judgment in result['judged'].items()]

    def test_a_run_whose_criteria_were_never_saved_still_collects_its_review(self):
        # A run that was building before criteria were saved may hold some a script cannot read.
        card, good = self.run / 'autopilot.md', card_text(LOADS)
        (self.run / 'reports/criteria.json').unlink()
        card.write_text(card_text('Given no check, then nobody knows.'))
        self.report('review/1')
        self.assertIsNone(self.said('review/1'))
        # A report that judges them is kept, or refused by the card's own fault.
        rows = [judged(1, evidence=['reports/title.log'])]
        self.assertRegex(self.report('review/2', *rows, code=2), r'autopilot\.md criterion 1: no `Verify \(code')
        card.write_text(good)
        self.report('review/2', *rows)
        self.assertEqual(self.said('review/2'), [('Given a file, when it opens, then its title shows.', 'proven')])

    def test_a_criterion_a_review_was_collected_with_stays_owed(self):
        card = self.run / 'autopilot.md'
        first = card.read_text()
        card.write_text(card_text(LOADS, SAVES, 'Given a late wish, then it works.\n      Verify (agent): try it'))
        # A refused collection leaves the card's own word: nobody has judged by the new list yet.
        self.report('review/1', judged(1, evidence=['reports/title.log']), status='incomplete', says='head-0', code=2)
        self.assertEqual(len(run_criteria.saved(self.run)), 2)
        self.report('review/1', status='incomplete')
        card.write_text(first)
        self.assertEqual(len(run_criteria.required(self.run)), 3)

    def test_a_judgment_comes_only_from_the_collected_report_and_for_its_own_commit(self):
        row = judged(1, evidence=['reports/title.log'])
        for job in ('diff-review', 'e2e-gate'):
            self.assertIn('the report judges commit head-0, not head-1',
                          self.report(f'{job}/1', row, job=job, status='incomplete', says='head-0',
                                      e2e='head-1' if job == 'diff-review' else None, code=2))
        # What a caller passes of its own is not a worker's word.
        (self.run / 'reports/criteria.json').unlink()
        self.report('e2e/2', job='e2e-gate', criteria={'at': 1, 'judged': {'x': {'result': 'proven'}}})
        self.assertIsNone(self.said('e2e/2'))

    def test_an_example_in_a_code_block_is_no_judgment(self):
        example = '```\n## Criteria\n' + json.dumps(judged(1, evidence=['reports/title.log'])) + '\n```\n'
        self.assertEqual(run_criteria.rows('## Criteria\n\nNone.\n\n## Notes\n' + example), [])
        row = judged(2, 'ci')
        self.assertEqual(run_criteria.rows(f'## Criteria\n```json\n{json.dumps(row)}\n```\n'), [row])

    def test_a_verifier_judges_the_criteria_it_checked(self):
        self.report('e2e/1', judged(2, evidence=['reports/title.log']), job='e2e-gate')
        self.assertEqual(self.said('e2e/1'), [('Given an edit, when it is saved, then a restart keeps it.', 'proven')])

    def test_a_review_outside_an_autopilot_run_has_no_criteria_to_judge(self):
        for name in ('autopilot.md', 'reports/criteria.json'):
            (self.run / name).unlink()
        self.report('review/1', text='{\n  "example": 1\n}\n')


if __name__ == '__main__':
    unittest.main()

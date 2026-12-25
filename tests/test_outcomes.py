#!/usr/bin/env python3
"""Exercise the machine-wide outcome ledger through the lifecycle and outcomes CLIs."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import support
from native_records import assistant_turn, session_record, user_message

import journal_store
import decisions


LIFECYCLE = support.script('worker_lifecycle.py')
OUTCOMES = support.script('outcomes.py')


class OutcomeLedger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='zloop outcomes ')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.enterContext(patch.dict(os.environ, {'XDG_STATE_HOME': str(self.root / 'state'),
                                                 'CODEX_SESSION_ID': 'codex-host'}))
        self.state = self.root / 'workers.sqlite'

    def run_script(self, script, *args, code=0):
        process = subprocess.run([sys.executable, '-B', str(script), *args], capture_output=True, text=True)
        self.assertEqual(process.returncode, code, process.stdout + process.stderr)
        return json.loads(process.stdout) if process.stdout else process.stderr

    def record(self, kind, attempt, **fields):
        path = self.root / 'event.json'
        path.write_text(json.dumps(dict(kind=kind, attempt=attempt, **fields)))
        return self.run_script(LIFECYCLE, 'record', '--state', str(self.state), '--input', str(path))

    def attempt(self, attempt, job='ticket', candidate='sonnet', status='completed', decision=None, head='head-1',
                usage=(), session=None, damaged=False, probe=(), **closure):
        """Register, run and collect one attempt; close it with the given fields when any are given. Its worker's log
        records each `usage` as one response, or carries on the log of `session`, an earlier attempt's number. With
        `probe`, responses from before its assignment, the assignment is sent through `submit`."""
        execution = self.root / f'{attempt.replace("/", "-")}.execution.json'
        agent = {'ticket': 'builder', 'diff-review': 'reviewer'}[job]
        execution.write_text(json.dumps({'host': 'claude', 'native_dispatch': True, 'agent': agent, 'job': job, 'candidate': candidate,
                                         'settings': {'model': candidate, 'effort': 'high'},
                                         **({'selection_source': 'decision-model', 'decision_model': decision}
                                            if decision else {})}))
        number = session or len(list(self.root.glob('*.execution.json')))
        self.record('register', attempt, assignment=attempt.split('/')[0], repo=str(self.root),
                    worktree=str(self.root), head='head-1', execution=str(execution), runtime='claude',
                    worker=f'pane-{number}', native_session=f'native-{number}', owned=True,
                    packet=str(support.assignment_file(self.root, job, attempt=attempt)))
        native = self.root / f'native-{number}.jsonl'
        if not session:
            session_record(native, 'claude', f'native-{number}', self.root, model=candidate)

        def respond(responses, kind):
            for count, response in enumerate(responses):
                with native.open('a') as log:
                    log.write(json.dumps({'type': 'assistant', 'sessionId': f'native-{number}', 'cwd': str(self.root),
                                          'timestamp': datetime.now(timezone.utc).isoformat(), 'perTurnEffort': 'high',
                                          'message': {'id': f'{attempt}-{kind}-{count}', 'role': 'assistant',
                                                      'model': candidate, 'content': [], 'usage': response}}) + '\n')

        respond(probe, 'probe')
        if probe:
            request = self.root / 'submit.json'
            request.write_text(json.dumps({'native': str(native), 'timeout': 5, 'argv': [sys.executable, '-c', 'pass']}))
            self.run_script(LIFECYCLE, 'submit', '--state', str(self.state), '--attempt', attempt, '--input', str(request))
            self.record('reconciled', attempt, evidence=['submit receipt'])
        else:
            self.record('startup', attempt, native=str(native))
            self.record('submitted', attempt, evidence=['native.jsonl:2'])
        report = self.root / f'{attempt.replace("/", "-")}.md'
        report.write_text(f'## Implemented\n\nReport for {attempt}\n\n## Findings\n')
        user_message(native, 'claude', f'assignment: {attempt.split("/")[0]}  attempt: {attempt}')
        assistant_turn(native, 'claude')
        respond(usage, 'work')
        if damaged:
            with native.open('a') as log:
                log.write('{"type": "assistant", "message": {"usage"\n')
        self.record('result', attempt, status=status, head=head, report=str(report), native=str(native),
                    evidence=['checks.log'])
        for receipt in self.run_script(LIFECYCLE, 'status', '--state', str(self.state))['pending']:
            self.run_script(LIFECYCLE, 'ack', '--state', str(self.state), '--event-id', str(receipt['id']))
        if closure:
            self.record('closed', attempt, evidence=['native session exited'], **closure)

    def decide(self, journal, assignment, agent='builder', job='ticket'):
        """Journal a recommended worker-selection decision for sonnet or haiku, choosing sonnet."""
        options = {f'option_{index}': json.dumps({'candidate': name, 'model': name, 'runtime': 'claude'})
                   for index, name in enumerate(('sonnet', 'haiku'))}

        def transport(backend, payload):
            qid, question = next(iter(payload['questions'].items()))
            return {'model': backend['model'], 'answers': {qid: {
                'type': 'choice', 'choice': 'option_0',
                'probabilities': {key: float(key == 'option_0') for key in question['criteria']}}}}
        policy = {'enabled': ['worker-selection'], 'backend': {
            'protocol': 'systemone', 'endpoint': 'http://localhost:1241/v1/systemone', 'model': 'test-model'}}
        trace = journal_store.trace_config(journal, self.root, assignment)
        return decisions.decide(policy, {'family': 'worker-selection', 'state': f'Agent: {agent}\nJob: {job}\n',
                                         'instruction': 'Choose a worker.', 'options': options},
                                trace=trace, transport=transport)

    def summary(self, *args):
        return self.run_script(OUTCOMES, 'summary', *args)['agents']

    def test_lifecycle_outcomes_reach_the_ledger_and_count_acceptance_for_jobs_that_need_it(self):
        accepted = {'decision': 'accepted', 'commit': 'merge-1', 'evidence': ['git log merge-1']}
        self.attempt('t1/1', acceptance=accepted)
        self.attempt('t2/1', acceptance={'decision': 'declined', 'reason': 'criteria unmet'})
        self.attempt('t3/1', acceptance={'decision': 'deferred', 'reason': 'gate running'})
        self.attempt('t4/1', candidate='glm', status='failed', acceptance={'decision': 'deferred', 'reason': 'n/a'})
        self.attempt('t5/1', acceptance=accepted)
        self.run_script(LIFECYCLE, 'attribute', '--state', str(self.state), '--attempt', 't5/1', '--kind', 'revert',
                        '--count', '1', '--evidence', 'revert commit r-1')
        self.attempt('r1/1', job='diff-review', candidate='opus')
        # A blocked attempt waits on something outside the worker; it does not count against the model.
        self.attempt('r2/1', job='diff-review', candidate='opus', status='blocked')
        self.attempt('r3/1', job='diff-review', candidate='opus', status='failed')
        # A revert still fails it.
        self.attempt('r4/1', job='diff-review', candidate='opus', status='blocked')
        self.run_script(LIFECYCLE, 'attribute', '--state', str(self.state), '--attempt', 'r4/1', '--kind', 'revert',
                        '--count', '1', '--evidence', 'revert commit r-4')
        self.assertEqual(self.summary(), {
            'builder': {'ticket': {'sonnet': {'successes': 1, 'failures': 2, 'pending': 1},
                                   'glm': {'successes': 0, 'failures': 1, 'pending': 0}}},
            'reviewer': {'diff-review': {'opus': {'successes': 1, 'failures': 2, 'pending': 1}}}})
        # A later acceptance settles the deferred attempt.
        self.record('accepted', 't3/1', commit='merge-3', evidence=['git log merge-3'])
        self.assertEqual(self.summary('--agent', 'builder', '--job', 'ticket')['builder']['ticket']['sonnet'],
                         {'successes': 2, 'failures': 2, 'pending': 0})

    def test_past_decision_journals_import_once(self):
        journal = self.root / 'decisions.jsonl'
        for assignment, agent, job, chosen, status, metrics in (
                ('t1/1', 'builder', 'ticket', None, 'succeeded', {}),
                ('t2/1', 'builder', 'ticket', 'option_1', 'failed', {}),
                ('t3/1', 'builder', 'ticket', None, 'succeeded', {'reverts': 1}),
                ('t4/1', 'verifier', 'e2e-gate', None, None, {}),
                # The lifecycle records success at completion, so its journal outcome is not an acceptance.
                ('t5/1', 'builder', 'ticket', 'lifecycle', 'succeeded', {})):
            result = self.decide(journal, assignment, agent, job)
            did = result['decision_id']
            lifecycle = chosen == 'lifecycle'
            chosen = None if lifecycle else chosen
            journal_store.record(journal, {'event': 'action', 'decision_id': did,
                                              'actor': 'worker-lifecycle' if lifecycle else 'host',
                                              'disposition': 'overridden' if chosen else 'accepted',
                                              'choice': chosen or 'option_0', 'reason': 'host choice'})
            if status:
                journal_store.record(journal, {'event': 'outcome', 'decision_id': did, 'status': status,
                                                  'evidence': ['report.md'], 'metrics': metrics})
        self.assertEqual(self.run_script(OUTCOMES, 'import', str(journal)), {'imported': 5, 'already': 0})
        self.assertEqual(self.run_script(OUTCOMES, 'import', str(journal)), {'imported': 0, 'already': 5})
        self.assertEqual(self.summary(), {
            'builder': {'ticket': {'sonnet': {'successes': 1, 'failures': 1, 'pending': 1},
                                   'haiku': {'successes': 0, 'failures': 1, 'pending': 0}}},
            'verifier': {'e2e-gate': {'sonnet': {'successes': 0, 'failures': 0, 'pending': 1}}}})


    def test_lifecycle_states_import_once_and_a_damaged_source_does_not_stop_the_rest(self):
        self.attempt('t1/1', acceptance={'decision': 'accepted', 'commit': 'm', 'evidence': ['git log m']})
        self.attempt('t2/1', candidate='glm', status='failed', acceptance={'decision': 'deferred', 'reason': 'n/a'})
        damaged = self.root / 'damaged-decisions.jsonl'
        damaged.write_text('{"event": "decision"\n')
        os.environ['XDG_STATE_HOME'] = str(self.root / 'other-state')
        result = self.run_script(OUTCOMES, 'import', str(damaged), str(self.state), code=1)
        self.assertEqual((result['imported'], result['already']), (2, 0))
        self.assertEqual(list(result['errors']), [str(damaged)])
        self.assertEqual(self.summary(), {'builder': {'ticket': {
            'sonnet': {'successes': 1, 'failures': 0, 'pending': 0},
            'glm': {'successes': 0, 'failures': 1, 'pending': 0}}}})
        self.assertEqual(self.run_script(OUTCOMES, 'import', str(self.state)), {'imported': 0, 'already': 2})


    def test_a_lifecycle_attempt_counts_once_whichever_of_its_journal_or_state_is_imported(self):
        journal = self.root / 'decisions.jsonl'
        for name, closure in (('t1/1', {'decision': 'declined', 'reason': 'criteria unmet'}),
                              ('t2/1', {'decision': 'deferred', 'reason': 'gate running'})):
            decision = dict(self.decide(journal, name), journal=str(journal))
            self.attempt(name, decision=decision, acceptance=closure)
        expected = {'builder': {'ticket': {'sonnet': {'successes': 0, 'failures': 1, 'pending': 1}}}}
        self.assertEqual(self.summary(), expected)
        self.assertEqual(self.run_script(OUTCOMES, 'import', str(journal)), {'imported': 0, 'already': 2})
        self.assertEqual(self.summary(), expected)
        # Imported the other way round, the state file replaces its journal copies, including a state
        # from before the lifecycle kept the link, which still holds it in the resolved route.
        with sqlite3.connect(self.state) as db:
            for attempt, data in list(db.execute('SELECT id, data FROM attempts')):
                saved = json.loads(data)
                saved.pop('decision', None)
                db.execute('UPDATE attempts SET data = ? WHERE id = ?', (json.dumps(saved), attempt))
        os.environ['XDG_STATE_HOME'] = str(self.root / 'other-state')
        self.run_script(OUTCOMES, 'import', str(journal))
        self.assertEqual(self.summary(), {'builder': {'ticket': {'sonnet': {'successes': 0, 'failures': 0, 'pending': 2}}}})
        self.run_script(OUTCOMES, 'import', str(self.state))
        self.assertEqual(self.summary(), expected)
        # Both in one call, state first, still count each attempt once.
        os.environ['XDG_STATE_HOME'] = str(self.root / 'third-state')
        self.run_script(OUTCOMES, 'import', str(self.state), str(journal))
        self.assertEqual(self.summary(), expected)

    def test_the_quality_report_counts_reviews_and_rounds_by_reviewed_commit(self):
        # A review is one state; a round is one commit a completed diff-review read, however many passes read it. A
        # blocked review and another job read no commit to its end.
        for attempt, head, fields in (('r1/1', 'head-1', {}), ('r1/2', 'head-1', {}), ('r1/3', 'head-2', {}),
                                      ('r1/4', 'head-3', {'status': 'blocked'}),
                                      ('t1/1', 'head-4', {'job': 'ticket'})):
            self.attempt(attempt, head=head, **{'job': 'diff-review', 'candidate': 'opus', **fields})
        first, self.state = self.state, self.root / 'other.sqlite'
        for number in range(1, 5):
            self.attempt(f'r2/{number}', job='diff-review', candidate='opus', head=f'head-{number}')
        expected = {'reviews': 2, 'rounds': 6, 'two_or_more_rounds': 2, 'four_or_more_rounds': 1}
        self.assertEqual(self.run_script(OUTCOMES, 'summary', '--quality')['reviews'], expected)
        # Rows written before they named a commit count nowhere, until an import reads it from the states.
        with sqlite3.connect(Path(os.environ['XDG_STATE_HOME']) / 'zloop/outcomes.sqlite') as db:
            for key, data in list(db.execute('SELECT key, data FROM outcomes')):
                row = json.loads(data)
                self.assertTrue(row.pop('head').startswith('head-'))
                db.execute('UPDATE outcomes SET data = ? WHERE key = ?', (json.dumps(row), key))
        report = self.run_script(OUTCOMES, 'summary', '--quality')
        self.assertEqual(report['reviews'], dict.fromkeys(expected, 0))
        self.assertEqual(report['coverage']['reviews_without_commit'], 7)
        self.run_script(OUTCOMES, 'import', str(first), str(self.state))
        report = self.run_script(OUTCOMES, 'summary', '--quality')
        self.assertEqual((report['reviews'], report['coverage']['reviews_without_commit']), (expected, 0))

    def reviewer(self):
        report = self.run_script(OUTCOMES, 'summary', '--quality')
        return report['agents']['reviewer']['diff-review']['opus']

    def test_the_quality_report_keeps_each_reviews_tokens_after_its_log_is_gone(self):
        # Rule: what a review used is read when it is collected; a later import still has it without the log. A session
        # that carries on counts for each attempt only what it used since the attempt before it was collected.
        first = {'input_tokens': 10, 'cache_creation_input_tokens': 200, 'cache_read_input_tokens': 3000, 'output_tokens': 40}
        self.attempt('r1/1', job='diff-review', candidate='opus', usage=[first, first])
        self.record('retain', 'r1/1', next_use='the next round', reason='same change', evidence=['review.md'])
        self.assertEqual(self.reviewer()['tokens'], {'input': 20, 'cache_write': 400, 'cache_read': 6000, 'output': 80})
        self.attempt('r1/2', job='diff-review', candidate='opus', session=1, head='head-2',
                     usage=[{'input_tokens': 1, 'output_tokens': 2}])
        total = {'input': 21, 'cache_write': 400, 'cache_read': 6000, 'output': 82}
        self.assertEqual((self.reviewer()['tokens'], self.reviewer()['measured_attempts']), (total, 2))
        (self.root / 'native-1.jsonl').unlink()
        os.environ['XDG_STATE_HOME'] = str(self.root / 'other-state')
        self.run_script(OUTCOMES, 'import', str(self.state))
        self.assertEqual((self.reviewer()['tokens'], self.reviewer()['measured_attempts']), (total, 2))

    def test_what_a_worker_used_before_its_assignment_was_sent_is_not_the_attempts(self):
        # Rule: a session's startup probe, or work it did for another run, is not what the submitted assignment cost.
        self.attempt('r1/1', job='diff-review', candidate='opus', probe=[{'input_tokens': 1000, 'output_tokens': 1000}],
                     usage=[{'input_tokens': 5, 'output_tokens': 7}])
        self.assertEqual(self.reviewer()['tokens'], {'input': 5, 'cache_write': 0, 'cache_read': 0, 'output': 7})

    def test_tokens_and_escapes_nobody_observed_are_unknown_not_zero(self):
        # Rule: a log without usage, and a state or row from before tokens were kept, report null; so do escapes until
        # an owner-defect is attributed. An unmeasured attempt beside a measured one leaves the total, counted apart.
        self.attempt('r1/1', job='diff-review', candidate='opus')
        self.assertEqual(self.run_script(OUTCOMES, 'import', str(self.state)), {'imported': 0, 'already': 1})
        seen = self.reviewer()
        self.assertEqual([seen[key] for key in ('attempts', 'tokens', 'measured_attempts', 'owner_defects')],
                         [1, None, 0, None])
        self.attempt('r2/1', job='diff-review', candidate='opus', usage=[{'input_tokens': 5, 'output_tokens': 7}])
        self.run_script(LIFECYCLE, 'attribute', '--state', str(self.state), '--attempt', 'r2/1', '--kind', 'owner-defect',
                        '--count', '2', '--evidence', 'user report')
        seen = self.reviewer()
        self.assertEqual([seen[key] for key in ('attempts', 'tokens', 'measured_attempts', 'owner_defects')],
                         [2, {'input': 5, 'cache_write': 0, 'cache_read': 0, 'output': 7}, 1, 2])

    def test_a_log_that_cannot_be_read_whole_leaves_the_tokens_unknown(self):
        # Rule: a damaged line may hold usage, so a count without it would be too low.
        self.attempt('r1/1', job='diff-review', candidate='opus', usage=[{'input_tokens': 5, 'output_tokens': 7}],
                     status='failed', damaged=True)
        self.assertEqual((self.reviewer()['tokens'], self.reviewer()['measured_attempts']), (None, 0))

    def test_rows_from_before_agents_and_jobs_are_not_counted(self):
        self.attempt('t1/1', acceptance={'decision': 'accepted', 'commit': 'm-1', 'evidence': ['git log m-1']})
        with sqlite3.connect(Path(os.environ['XDG_STATE_HOME']) / 'zloop/outcomes.sqlite') as db:
            db.execute('INSERT INTO outcomes VALUES (?, ?)', ('old#1', json.dumps(
                {'role': 'implementer', 'candidate': 'sonnet', 'status': 'failed'})))
        self.assertEqual(self.summary(), {'builder': {'ticket': {
            'sonnet': {'successes': 1, 'failures': 0, 'pending': 0}}}})

    def test_reimporting_a_state_file_refreshes_its_rows(self):
        self.attempt('t1/1', acceptance={'decision': 'deferred', 'reason': 'gate running'})
        with sqlite3.connect(Path(os.environ['XDG_STATE_HOME']) / 'zloop/outcomes.sqlite') as db:
            key, data = db.execute('SELECT key, data FROM outcomes').fetchone()
            row = json.loads(data)
            row.update(result=None, status='failed')  # As an earlier version wrote it.
            db.execute('UPDATE outcomes SET data = ? WHERE key = ?', (json.dumps(row), key))
        self.assertEqual(self.summary()['builder']['ticket']['sonnet']['failures'], 1)
        self.assertEqual(self.run_script(OUTCOMES, 'import', str(self.state)), {'imported': 0, 'already': 1})
        self.assertEqual(self.summary(), {'builder': {'ticket': {'sonnet': {'successes': 0, 'failures': 0, 'pending': 1}}}})


if __name__ == '__main__':
    unittest.main()

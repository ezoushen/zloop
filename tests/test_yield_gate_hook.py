#!/usr/bin/env python3
"""The Stop hook keeps a host working while a lifecycle worker could finish unseen."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

import support
from gate_case import GateRepo
from native_records import codex_child_session, session_record

ROOT = support.ROOT
HOOK = ROOT / 'hooks' / 'yield_gate.py'
LAUNCH = ROOT / 'hooks' / 'herdr_launch.py'
LIFECYCLE = ROOT / 'scripts' / 'worker_lifecycle.py'
TICKETS = ROOT / 'scripts' / 'next_tickets.py'


NO_CODEX_REVIEWER = {'models': {'local': {'description': 'Local reviewer',
                                          'bindings': [{'runtime': 'pi', 'id': 'local/reviewer'}]}},
                     'transports': {'pi': ['subagent']},
                     'agents': {'reviewer': {'model': 'local'}}}


def bounded_card(path, session):
    """An owned card whose run ended with evidence but whose `confirmed:` was not written by `confirm`: its only gap is
    one the hold count bounds, unlike an unended run's."""
    return support.run_card(path, 'run', phase='refine', session=session, confirmed='yes', terminal='blocked',
                            evidence='the probe ended')


class ReviewHold(GateRepo):
    def setUp(self):
        super().setUp()
        self.report = self.repo / '.scratch/reviews/feature-abc/review.md'
        self.report.parent.mkdir(parents=True)
        self.state = self.report.with_name('workers.sqlite')
        self.command = f'python3 {ROOT}/scripts/agent_models.py --repo {self.repo} --host codex --job diff-review'
        self.binding = self.report.with_name('review.json')
        self.binding.write_text(json.dumps(dict(pane='w1:p1', sessions=['host-1'], report=str(self.report),
                                                state=str(self.state), route={'status': 'resolved', 'reason': 'configured reviewer'},
                                                next_commands={'route': self.command,
                                                               'submit': 'worker_lifecycle.py submit --state review-state',
                                                               'collect': 'worker_lifecycle.py collect --state review-state'})))
        self.review()

    def review(self, **fields):
        values = dict(dict(review_head='a' * 40, review_by='none', blocker='none'), **fields)
        self.report.write_text('---\n' + ''.join(f'{key}: {value}\n' for key, value in values.items()) + '---\n')

    def collected(self, **fields):
        shutil.rmtree(self.repo / '.scratch/reviewer', ignore_errors=True)
        state = support.collected_attempt(self.repo, 'reviewer', 'review/1', self.report,
                                           **dict(dict(job='diff-review', head='a' * 40), **fields))
        shutil.copy2(state, self.state)

    def test_a_review_without_a_collected_reviewer_holds_with_the_next_command(self):
        for host in ('claude', 'codex'):
            decision = self.stop(host=host, session='host-1')
            self.assertIsNotNone(decision)
            self.assertEqual(decision['decision'], 'block')
            self.assertIn('review_by: none names no collected worker attempt', decision['reason'])
            self.assertIn(self.command, decision['reason'])
        gaps = self.check(session='host-1')
        self.assertEqual(len(gaps), 1)
        self.assertIn(self.command, gaps[0])

    def test_antigravity_continues_only_the_owning_root_conversation_on_a_normal_stop(self):
        [events] = json.loads((ROOT / 'hooks.json').read_text()).values()
        [hook] = events['Stop']

        def stop(**extra):
            payload = dict(hookEventName='Stop', conversationId='host-1', rootConversationId='host-1',
                           cwd=str(self.repo), terminationReason='NO_TOOL_CALL')
            result = subprocess.run(shlex.split(hook['command']), cwd=ROOT, env=self.env(None),
                                    input=json.dumps(dict(payload, **extra)), capture_output=True, text=True, check=True)
            return json.loads(result.stdout)

        self.assertEqual(stop(conversationId='other', rootConversationId='other'), {})
        self.assertEqual(stop(rootConversationId='parent'), {})
        self.assertEqual(stop(terminationReason='USER_CANCELED'), {})
        held = stop()
        self.assertEqual(held['decision'], 'continue')
        self.assertIn(self.command, held['reason'])
        self.review(review_by='review/1', review_status='clean', documentation_status='passed')
        self.collected()
        self.assertEqual(stop(continuationActive=True), {})
        support.run_card(self.repo / '.scratch/run/autopilot.md', 'run', phase='refine', session='host-1')
        self.assertEqual(stop()['decision'], 'continue')

    def antigravity_stop(self, execution, **env):
        payload = dict(hookEventName='Stop', conversationId='host-1', rootConversationId='host-1', cwd=str(self.repo),
                       terminationReason='NO_TOOL_CALL', executionNum=execution, continuationActive=bool(execution))
        result = support.run_cli(HOOK, 'antigravity', input=json.dumps(payload), env=self.env(None, **env))
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_antigravity_tells_the_user_once_that_the_gate_gave_up(self):
        # Its Stop output has only `decision` and `reason`, and shows the reason only when the session continues.
        self.review(review_by='review/1', review_status='clean', documentation_status='passed')
        self.collected()
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', session='host-1')
        stops = [self.antigravity_stop(execution) for execution in range(5)]
        self.assertEqual([stop.get('decision') for stop in stops], ['continue'] * 4 + [None])
        self.assertNotIn('gave up', stops[2]['reason'])
        self.assertTrue(stops[3]['reason'].startswith('Tell the user this, then stop:\n'), stops[3])
        self.assertIn('gave up holding the stop after 3 holds of the same gaps', stops[3]['reason'])

    def test_antigravity_reports_an_unwritable_count_once_a_turn_and_never_loops_on_it(self):
        self.review(review_by='review/1', review_status='clean', documentation_status='passed')
        self.collected()
        state = Path(os.environ['XDG_STATE_HOME'])
        shutil.rmtree(state / 'zloop', ignore_errors=True)
        (state / 'elsewhere').mkdir(parents=True)
        (state / 'zloop').symlink_to(state / 'elsewhere')
        self.addCleanup((state / 'zloop').unlink)
        first, second = self.antigravity_stop(0), self.antigravity_stop(1)
        self.assertEqual(first.get('decision'), 'continue')
        self.assertIn('could not persist the stop count', first['reason'])
        self.assertEqual(second, {})

    def test_a_completed_collected_reviewer_at_the_report_head_releases_even_with_findings(self):
        self.review(review_by='review/1', review_status='findings', documentation_status='findings')
        self.collected()
        self.assertEqual(self.check(session='host-1'), [])
        self.assertIsNone(self.stop(session='host-1'))

    def test_only_a_completed_diff_review_at_the_report_head_counts(self):
        for options, reason in (({'status': 'failed'}, 'returned failed'),
                                 ({'job': 'e2e-gate'}, 'is not a diff-review attempt'),
                                 ({'head': 'b' * 40}, 'is not review_head')):
            with self.subTest(options=options):
                self.review(review_by='review/1')
                self.collected(**options)
                gaps = self.check(session='host-1')
                self.assertEqual(len(gaps), 1)
                self.assertIn(reason, gaps[0])

    def test_a_blocker_without_a_reviewer_attempt_still_requires_launching_the_reviewer(self):
        self.review(blocker='reviewer capacity could not be reconciled')
        gaps = self.check(session='host-1')
        self.assertEqual(len(gaps), 1)
        self.assertIn('review_by: none names no collected worker attempt', gaps[0])
        self.assertIn(self.command, gaps[0])
        for host in ('claude', 'codex'):
            decision = self.stop(host=host, session='host-1')
            self.assertIsNotNone(decision)
            self.assertEqual(decision['decision'], 'block')
            self.assertIn(self.command, decision['reason'])

    def test_a_completed_reviewer_releases_a_blocked_report(self):
        # A blocker beside a completed collected reviewer at the report's head is that review's evidence;
        # the router's reason for a local review is not asked of it.
        self.review(review_by='review/1', blocker='the staging device is offline')
        self.collected()
        self.assertEqual(self.check(session='host-1'), [])

    def test_the_router_is_asked_for_each_host_once_and_answers_for_that_host_alone(self):
        # One stop asks the router once per host; Codex finding no reviewer must not speak for Pi.
        home = Path(self.tmp.name) / 'home'
        home.mkdir()
        config = self.repo / '.zloop/executors.json'
        config.parent.mkdir()
        config.write_text(json.dumps(NO_CODEX_REVIEWER))  # Pi's runtime reviews; nothing reaches it from Codex.
        self.binding.unlink()
        for name, host in (('one', 'codex'), ('two', 'pi')):
            report = self.repo / f'.scratch/reviews/{name}/review.md'
            report.parent.mkdir(parents=True)
            report.write_text(f"---\nreview_head: {'a' * 40}\nreview_by: local\nblocker: none\n---\n")
            report.with_name('review.json').write_text(json.dumps({
                'pane': 'w1:p1', 'sessions': ['host-1'], 'report': str(report), 'state': str(report.with_name('workers.sqlite')),
                'host': host, 'route': {'status': 'no_route', 'reason': 'none then'},
                'next_commands': {'route': 'the route command'}}))
        gaps = self.check(session='host-1', env={'HOME': str(home)})
        self.assertEqual(len(gaps), 1, gaps)
        self.assertIn('.scratch/reviews/two/review.md: review_by: local, but the router now routes diff-review from pi to',
                      gaps[0])

    def test_a_blocker_releases_after_a_diff_reviewer_settles_without_completing(self):
        self.review(blocker='reviewer could not complete')
        for status in ('failed', 'blocked', 'cancelled'):
            with self.subTest(status=status):
                self.collected(status=status)
                self.assertEqual(self.check(session='host-1'), [])
                self.assertIsNone(self.stop(session='host-1'))

    def test_a_blocker_does_not_release_once_a_later_reviewer_at_the_head_completed(self):
        # Once a reviewer at the head completed, a blocker no longer releases the stop, though an earlier one failed:
        # review_by must name that collected attempt, and prose there is a gap that holds the stop.
        self.review(review_by='review/2 (the Pi reviewer)', blocker='the first reviewer failed')
        shutil.rmtree(self.repo / '.scratch/reviewer', ignore_errors=True)
        for attempt, status in (('review/1', 'failed'), ('review/2', 'completed')):
            state = support.collected_attempt(self.repo, 'reviewer', attempt, self.report, job='diff-review',
                                               head='a' * 40, status=status)
        shutil.copy2(state, self.state)
        gaps = self.check(session='host-1')
        self.assertEqual(len(gaps), 1, gaps)
        self.assertIn('review_by: review/2 (the Pi reviewer) names no collected worker attempt', gaps[0])
        self.assertEqual(self.stop(session='host-1')['decision'], 'block')
        # Every reviewer settling without completing still releases the blocker.
        shutil.rmtree(self.repo / '.scratch/reviewer', ignore_errors=True)
        for attempt, status in (('review/1', 'failed'), ('review/2', 'cancelled')):
            state = support.collected_attempt(self.repo, 'reviewer', attempt, self.report, job='diff-review',
                                               head='a' * 40, status=status)
        shutil.copy2(state, self.state)
        self.assertEqual(self.check(session='host-1'), [])

    def test_a_blocker_releases_with_a_recorded_no_route_only_while_the_router_still_finds_no_reviewer(self):
        # The router's answers themselves are pinned by
        # test_local_review_releases_only_while_the_router_still_finds_no_reviewer_for_its_host; this pins the
        # blocker's call site.
        home = Path(self.tmp.name) / 'home'
        home.mkdir()
        env = {'HOME': str(home)}
        self.review(blocker='no reviewer route is configured')
        binding = json.loads(self.binding.read_text())
        self.binding.write_text(json.dumps(dict(binding, host='codex', route={'status': 'no_route', 'reason': 'none'})))
        gaps = self.check(session='host-1', env=env)  # A native subagent is routable now, and the hold says so.
        self.assertEqual(len(gaps), 1)
        self.assertIn('the router now routes diff-review from codex to a codex native subagent', gaps[0])
        config = self.repo / '.zloop/executors.json'
        config.parent.mkdir()
        config.write_text(json.dumps(NO_CODEX_REVIEWER))
        self.assertEqual(self.check(session='host-1', env=env), [])
        self.assertIsNone(self.stop(session='host-1', env=env))

    def test_a_blocker_cannot_use_a_registered_then_cancelled_reviewer_that_never_launched(self):
        self.review(blocker='reviewer capacity could not be reconciled')
        self.execution.write_text(json.dumps({'host': 'claude', 'native_dispatch': True, 'agent': 'reviewer',
                                              'job': 'diff-review', 'settings': {'model': 'sonnet'}}))
        self.lifecycle('register', attempt='review/1', assignment='review', repo=str(self.repo),
                       worktree=str(self.repo), head='a' * 40, execution=str(self.execution), runtime='claude',
                       worker='ghost', native_session='ghost-1', owned=True,
                       packet=str(support.assignment_file(self.execution.parent, 'diff-review')))
        self.lifecycle('result', attempt='review/1', status='cancelled', head='a' * 40,
                       report=str(self.report), evidence=['no launch'])
        gaps = self.check(session='host-1')
        self.assertEqual(len(gaps), 1)
        self.assertIn('review_by: none names no collected worker attempt', gaps[0])
        self.assertIn(self.command, gaps[0])

    def test_a_blocker_cannot_use_a_reviewer_from_an_older_head(self):
        self.review(blocker='reviewer capacity could not be reconciled')
        for registered, returned in (('b', 'b'), ('b', 'a'), ('a', 'b')):
            with self.subTest(registered=registered, returned=returned):
                self.collected(status='failed', head=registered * 40)
                with sqlite3.connect(self.state) as db:
                    saved = json.loads(db.execute('SELECT data FROM attempts').fetchone()[0])
                    saved['result']['head'] = returned * 40
                    db.execute('UPDATE attempts SET data = ?', (json.dumps(saved),))
                gaps = self.check(session='host-1')
                self.assertEqual(len(gaps), 1)
                self.assertIn('review_by: none names no collected worker attempt', gaps[0])
                self.assertIn(self.command, gaps[0])

    def test_a_blocker_with_an_unsettled_or_unrelated_attempt_still_names_the_launch_command(self):
        self.review(blocker='reviewer unavailable', review_by='local')
        for job, settled in (('diff-review', False), ('e2e-gate', True)):
            with self.subTest(job=job, settled=settled):
                self.collected(job=job, status='failed')
                if not settled:
                    with sqlite3.connect(self.state) as db:
                        saved = json.loads(db.execute('SELECT data FROM attempts').fetchone()[0])
                        del saved['result']
                        db.execute('UPDATE attempts SET data = ?', (json.dumps(saved),))
                gaps = self.check(session='host-1')
                review_gaps = [gap for gap in gaps if str(self.report) in gap]
                self.assertEqual(len(review_gaps), 1)
                review_gap = review_gaps[0]
                self.assertIn('review_by: local counts only where review_target.py found no reviewer route', review_gap)
                self.assertIn(self.command, review_gap)

    def test_local_review_releases_only_while_the_router_still_finds_no_reviewer_for_its_host(self):
        # A review the orchestrator did itself counts only while the router, asked again for the host the review
        # started from, still finds none.
        home = Path(self.tmp.name) / 'home'  # No user routing configuration.
        home.mkdir()
        env = {'HOME': str(home)}
        self.review(review_by='local')
        recorded = ('review_by: local counts only where review_target.py found no reviewer route for its host; launch '
                    'the reviewer it routes and name its attempt in review_by')
        binding = json.loads(self.binding.read_text())
        for route, host in (({'status': 'resolved'}, 'codex'), ({'status': 'no_route', 'reason': 'inline by order'}, None)):
            with self.subTest(route=route, host=host):
                self.binding.write_text(json.dumps(dict(binding, route=route, **({'host': host} if host else {}))))
                gaps = self.check(session='host-1', env=env)
                self.assertEqual(len(gaps), 1)
                self.assertIn(recorded, gaps[0])
        self.binding.write_text(json.dumps(dict(binding, route={'status': 'no_route', 'reason': 'none then'}, host='codex')))
        gaps = self.check(session='host-1', env=env)  # The router routes codex's reviewer to a native subagent now.
        self.assertEqual(len(gaps), 1)
        self.assertIn('review_by: local, but the router now routes diff-review from codex to a codex native subagent: '
                      'launch that reviewer and name its attempt in review_by', gaps[0])
        config = self.repo / '.zloop/executors.json'
        config.parent.mkdir()
        config.write_text(json.dumps(NO_CODEX_REVIEWER))
        self.assertEqual(self.check(session='host-1', env=env), [])
        config.write_text('{broken')
        gaps = self.check(session='host-1', env=env)
        self.assertEqual(len(gaps), 1)
        self.assertIn('review_by: local cannot be judged, the router failed: ', gaps[0])
        # Under Herdr a reviewer on another runtime is a route too, asked with the review's reports folder.
        config.write_text(json.dumps({'models': {'cx': {'description': 'Codex reviewer',
                                                        'bindings': [{'runtime': 'codex', 'id': 'gpt-x'}]}},
                                      'transports': {'codex': ['subagent']},
                                      'agents': {'reviewer': {'model': 'cx'}}}))
        self.binding.write_text(json.dumps(dict(binding, route={'status': 'no_route', 'reason': 'none then'}, host='pi')))
        gaps = self.check(session='host-1', env=dict(env, HERDR_ENV='1'))
        self.assertEqual(len(gaps), 1)
        self.assertIn('review_by: local, but the router now routes diff-review from pi to codex (gpt-x) through herdr: '
                      'launch that reviewer and name its attempt in review_by', gaps[0])
        self.binding.write_text(json.dumps(dict(binding, route={'status': 'no_route', 'reason': 'none then'}, host='codex')))
        # A pool of reviewers that needs a choice is a reviewer to choose, not "None" to launch.
        config.write_text(json.dumps({
            'models': {name: {'description': name, 'bindings': [{'runtime': 'codex', 'id': name}]}
                       for name in ('first', 'second')},
            'transports': {'codex': ['subagent']},
            'agents': {'reviewer': {'candidates': ['first', 'second']}}}))
        gaps = self.check(session='host-1', env=env)
        self.assertEqual(len(gaps), 1)
        self.assertIn('review_by: local, but the router has reviewers for codex to choose from (first, second)', gaps[0])
        self.assertIn('--assignment', gaps[0])
        self.assertIn('--selection', gaps[0])
        self.assertNotIn('--candidate', gaps[0])

    def test_a_live_reviewer_with_an_armed_wait_yields_until_its_wait_is_lost(self):
        self.collected()
        with sqlite3.connect(self.state) as db:
            saved = json.loads(db.execute('SELECT data FROM attempts').fetchone()[0])
            del saved['result']
            saved['monitor'] = dict(state='running', pid=os.getpid(), stamp='live-process',
                                    notify={'argv': ['wake-parent']})
            db.execute('UPDATE attempts SET data = ?', (json.dumps(saved),))
        process_table = self.bin / 'ps'
        process_table.write_text(f'#!{sys.executable}\nprint("live-process")\n')
        process_table.chmod(0o700)
        self.assertEqual(self.check(session='host-1'), [])
        process_table.write_text(f'#!{sys.executable}\n')
        gaps = self.check(session='host-1')
        self.assertEqual(len(gaps), 1)
        self.assertIn('review_by: none names no collected worker attempt', gaps[0])

    def test_a_review_that_could_not_be_checked_holds_every_stop_with_the_retry_advice(self):
        self.report.unlink()
        self.assertIn('could not check review', self.check(session='host-1')[0])
        self.held_every_stop_with_retry_advice('host-1')

    def test_review_bindings_hold_only_their_session_else_their_pane(self):
        self.assertEqual(self.check(session='host-2'), [])
        self.assertEqual(self.check(pane='w1:p9', session=None), [])
        self.assertEqual(len(self.check(pane='w1:p9', session='host-1')), 1)
        self.assertEqual(len(self.check(session=None)), 1)
        self.binding.rename(self.repo / '.scratch/workstream/reports/review.json')
        self.assertEqual(self.check(session='host-2'), [])
        self.assertEqual(len(self.check(session='host-1')), 1)

    def test_another_sessions_unreadable_standalone_state_cannot_hold_this_session(self):
        self.state.write_bytes(b'not a sqlite database')
        self.assertEqual(self.check(session='host-2'), [])
        mine = self.check(session='host-1')
        self.assertTrue(any('cannot be read' in gap for gap in mine))

    def test_a_standalone_review_state_accounts_for_its_registered_herdr_launch(self):
        self.review(review_by='review/1')
        self.collected()
        shutil.rmtree(self.repo / '.scratch/reviewer')
        with sqlite3.connect(self.state) as db:
            saved = json.loads(db.execute('SELECT data FROM attempts').fetchone()[0])
            saved.update(worker='w1:p5', session='host-1', sessions=['host-1'])
            db.execute('UPDATE attempts SET data = ?', (json.dumps(saved),))
        worktree = self.repo / '.worktrees/reviewer'
        worktree.mkdir(parents=True)
        self.launch('herdr agent start reviewer --kind codex --pane w1:p5', cwd=worktree)
        self.assertEqual(self.check(session='host-1'), [])

    def test_an_uncollected_reviewer_names_the_collect_command(self):
        self.review(review_by='review/1')
        self.collected()
        with sqlite3.connect(self.state) as db:
            saved = json.loads(db.execute('SELECT data FROM attempts').fetchone()[0])
            del saved['result']
            db.execute('UPDATE attempts SET data = ?', (json.dumps(saved),))
        gaps = self.check(session='host-1')
        review_gap = next(gap for gap in gaps if str(self.report) in gap)
        self.assertIn('review_by: review/1 names no collected worker attempt', review_gap)
        self.assertIn('worker_lifecycle.py collect --state review-state', review_gap)


class YieldGateHook(GateRepo):
    def setUp(self):
        super().setUp()
        self.lifecycle('register', assignment='ticket-1', repo=str(self.repo), worktree=str(self.repo),
                       head='head-1', execution=str(self.execution), runtime='claude', worker='pane-1',
                       native_session='native-1', owned=True,
                       packet=str(support.assignment_file(self.execution.parent, 'ticket')))
        self.lifecycle('startup', native=str(self.native('ticket-1/1')))
        self.lifecycle('submitted', evidence=['native.jsonl:2:accepted prompt'])

    def test_a_live_worker_without_a_wake_path_blocks_the_stop(self):
        decision = self.stop(cwd=self.repo / '.scratch')
        self.assertEqual(decision['decision'], 'block')
        self.assertIn('ticket-1/1: no armed wait', decision['reason'])
        self.assertIn(str(self.state), decision['reason'])
        self.assertIn('workers/wait.md', decision['reason'])
        # A stop that a stop hook already continued is held again: StopHolds bounds the repeats.
        self.assertEqual(self.stop(active=True)['decision'], 'block')
        self.assertIsNone(self.stop(env={'ZLOOP_YIELD_HOOK': 'off'}))

    def test_an_unreadable_launch_log_line_is_named_to_the_session_it_names_and_hides_no_other_gap(self):
        # A torn or hand-broken line is reported by number to a session its raw text names, and
        # ignored for matching; the lifecycle gaps and the readable launches still show. One that names no session or
        # pane holds no one.
        log = self.repo / '.scratch/herdr-launches.jsonl'
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5')
        with log.open('a') as stream:
            stream.write('{"time": "2026-10-2\n{"agent": "builder-9"}\n')
        self.launch('herdr agent start builder-2 --kind codex --pane w1:p6')
        with log.open('a') as stream:
            stream.write('{"time": "2026-10-2", "orchestrator": {"pane": null, "session": "host-1"\n')
        self.assertEqual(self.check(), [f'{self.state}: ticket-1/1: no armed wait', self.gap('builder-1', 'w1:p5'),
                                        self.gap('builder-2', 'w1:p6')])
        self.assertEqual(self.check(pane=None, session='host-1'), [
            self.gap('builder-1', 'w1:p5'), self.gap('builder-2', 'w1:p6'),
            f'{log}: launch log line 5 is unreadable; fix or remove it'])
        self.assertEqual(self.check(pane=None, session='host-2'), [])

    def test_a_line_with_malformed_fields_is_named_like_an_unreadable_one(self):
        # Valid JSON whose fields have the wrong shape (the probe's empty orchestrator, a bad time, a
        # number for a name or cwd, a dismissal without its host session) is named and ignored for matching.
        log = self.repo / '.scratch/herdr-launches.jsonl'
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5')
        at, orchestrator = '2026-10-20T10:00:00Z', {'pane': 'w1:p1', 'session': None}
        bad = [{'time': 'x', 'agent': 'b', 'pane': 'w1:p9', 'orchestrator': {}},
               {'time': 'yesterday', 'agent': 'b', 'pane': 'w1:p9', 'orchestrator': orchestrator},
               {'time': at, 'agent': 7, 'pane': 'w1:p9', 'orchestrator': orchestrator},
               {'time': at, 'agent': 'b', 'pane': 'w1:p9', 'orchestrator': orchestrator, 'cwd': 5},
               {'time': at, 'dismissed': {'pane': 'w1:p5'}, 'by': {'pane': 'w1:p1'}, 'reason': 'probe'}]
        with log.open('a') as stream:
            stream.writelines(json.dumps(record) + '\n' for record in bad)
        # The line with the empty orchestrator names no session or pane that launched it, only pane w1:p9, so only
        # the session in that pane is held for it; the other three lines of pane w1:p9 also name their launching
        # pane w1:p1.
        self.assertEqual(self.check(session='host-1'), [
            f'{self.state}: ticket-1/1: no armed wait', self.gap('builder-1', 'w1:p5'),
            *(f'{log}: launch log line {number} is unreadable; fix or remove it' for number in range(3, 7))])
        self.assertEqual(self.check(pane='w1:p9', session='host-3'),
                         [f'{log}: launch log line {number} is unreadable; fix or remove it' for number in range(2, 6)])
        self.assertEqual(self.check(pane='w1:p7', session='host-4'), [])

    def test_a_checkout_without_worktrees_never_asks_herdr(self):
        # A Herdr session in a repository with no .worktrees/ has no ticket worker to look for, so a broken
        # Herdr neither slows nor holds it; its lifecycle gaps still show.
        self.serve(fail='connection refused')
        self.assertEqual(self.check(), [f'{self.state}: ticket-1/1: no armed wait'])

    def test_malformed_attempt_rows_are_named_only_to_their_workstreams_orchestrator_and_break_no_check(self):
        # Rule: a run state written by hand (a demo or fixture) may hold rows the lifecycle never writes. Each is left
        # out of every check and named only to the session bound to its workstream or the session the row itself
        # records, so it neither breaks nor holds another
        # session's check; a row with no worktree but otherwise whole is an ordinary attempt.
        other = self.repo / '.scratch/demo/reports/workers.sqlite'
        other.parent.mkdir(parents=True)
        db = sqlite3.connect(other)
        db.execute('CREATE TABLE attempts (id TEXT PRIMARY KEY, data TEXT NOT NULL)')
        db.execute('CREATE TABLE events (id INTEGER PRIMARY KEY, attempt TEXT NOT NULL, kind TEXT NOT NULL, '
                   'payload TEXT NOT NULL, acknowledged INTEGER NOT NULL)')
        whole = support.attempt_row(self.repo, attempt='demo/1', assignment='demo/01', native_session='demo-a', worker='w-demo-a')
        rows = {'demo/1': whole,
                'demo/2': {key: value for key, value in whole.items() if key != 'worker'},
                'demo/3': {key: value for key, value in whole.items() if key != 'attempt'},
                'demo/4': dict({key: value for key, value in whole.items() if key != 'runtime'}, closed=True),
                'demo/5': dict(whole, attempt='demo/5', worktree=7),
                'demo/6': dict(whole, attempt='demo/6', herdr={'tab_id': 'w1:t1'}, result={'status': 'completed'},
                               orchestrator='w1:p7'),
                'demo/7': dict(whole, attempt='demo/7', launch_sessions='pi-parent')}
        db.executemany('INSERT INTO attempts VALUES (?, ?)', [(key, json.dumps(row)) for key, row in rows.items()])
        db.execute('INSERT INTO events VALUES (1, ?, ?, ?, 0)', ('demo/1', 'register', json.dumps({})))
        db.commit()
        db.close()
        old = time.time() - 3 * 24 * 3600
        os.utime(other, (old, old))  # However old the state, it holds no other session.
        self.assertEqual(self.check(), [f'{self.state}: ticket-1/1: no armed wait'])
        support.ticket_file(self.repo, 'demo/01', touches='t01')
        self.bind(pane=None, slug='demo', CLAUDE_CODE_SESSION_ID='host-9')
        os.utime(other, (old, old))
        self.assertEqual(self.check(pane=None, session='host-9'),
                         [f'{other}: attempt row {key} is malformed; fix or remove it'
                          for key in ('demo/2', 'demo/3', 'demo/4', 'demo/5', 'demo/6', 'demo/7')])

    def test_codex_uses_the_same_stop_protocol(self):
        self.assertEqual(self.stop(host='codex')['decision'], 'block')
        self.assertEqual(self.stop(host='codex', active=True)['decision'], 'block')

    def test_a_worker_this_session_registered_is_judged_however_old_its_state(self):
        # Attribution, not the state's age, decides for an attributed attempt.
        stale = time.time() - 2 * 24 * 3600
        os.utime(self.state, (stale, stale))
        self.assertEqual(self.stop()['decision'], 'block')
        # Checking reads the state without touching it.
        self.assertEqual(self.state.stat().st_mtime, stale)
        self.assertIsNone(self.stop(pane='w1:p9'))
        outside = Path(self.tmp.name) / 'elsewhere'
        outside.mkdir()
        self.assertIsNone(self.stop(cwd=outside))

    @unittest.skipUnless(shutil.which('node'), 'Node.js runs the Pi extension')
    def test_pi_continues_a_completed_run_while_the_gate_holds_then_says_it_gave_up(self):
        # On Pi: the extension obeys the check, three holds of an identical gap set, then the notice; an abort is
        # never resumed, and the extension keeps no once-per-run guard of its own.
        results = self.pi("""
const settle = async (outcome) => (await handlers.agent_before_settle(
  { type: 'agent_before_settle', outcome, entries: [], continue: false }, ctx)) ?? null;
console.log(JSON.stringify([await settle('completed'), await settle('completed'), await settle('aborted'),
  await settle('completed'), await settle('completed'), await settle('completed'), 'agent_settled' in handlers]));
""", pane='w1:p1')
        first, second, aborted, third, notice, after, has_settled_handler = results
        for decision in (first, second, third):
            self.assertTrue(decision['continue'])
            self.assertEqual(decision['entries'][0]['type'], 'custom_message')
            self.assertIn('ticket-1/1: no armed wait', decision['entries'][0]['content'])
        self.assertIsNone(aborted)
        self.assertFalse(notice['continue'])
        self.assertIn('gave up holding the stop after 3 holds of the same gaps', notice['entries'][0]['content'])
        self.assertIsNone(after, 'the notice is said once')
        self.assertFalse(has_settled_handler)


class StopHolds(GateRepo):
    """A stop is held while its gaps stand, up to three holds of an identical gap set per session; every host asks the
    same gate."""

    def setUp(self):
        super().setUp()
        (self.repo / '.worktrees').mkdir()

    def launch_gap(self, name='builder-1', pane='w1:p5', session='host-1'):
        """An unregistered launch of `session`: one gap that only a registration or a dismissal clears."""
        self.launch(f'herdr agent start {name} --kind codex --pane {pane}', session=session)

    def clear_gap(self, pane='w1:p5', session='host-1'):
        subprocess.run([sys.executable, str(LAUNCH), 'dismiss', '--pane', pane, '--session', session, '--reason',
                        'probe'], cwd=self.repo, check=True, capture_output=True, env=self.env())

    def verdict(self, session='host-1', env=None):
        result = support.run_cli(HOOK, 'stop', str(self.repo), session, env=self.env(**(env or {})), timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def held(self, session='host-1', host='claude', active=False):
        """Whether the stop is held; a stop let through carries no decision."""
        decision = self.stop(session=session, host=host, active=active)
        self.assertTrue(decision is None or decision.get('decision') in (None, 'block'), decision)
        return bool(decision and decision.get('decision') == 'block')

    def test_claude_and_codex_hold_a_stop_three_times_while_its_gaps_stand_then_say_they_gave_up(self):
        # stop_hook_active does not mean "allow"; the bound is three consecutive holds of an identical set.
        for host, session in (('claude', 'host-1'), ('codex', 'host-2')):
            self.launch_gap(session=session)
            for round in range(3):
                decision = self.stop(session=session, host=host, active=bool(round))
                self.assertEqual(decision['decision'], 'block', (host, round))
                self.assertIn(f'- {self.gap("builder-1", "w1:p5")}\n', decision['reason'])
            given_up = self.stop(session=session, host=host, active=True)
            self.assertNotIn('decision', given_up)
            self.assertIn('gave up holding the stop after 3 holds of the same gaps', given_up['systemMessage'])
            self.assertIn(self.gap('builder-1', 'w1:p5'), given_up['systemMessage'])
            self.assertIsNone(self.stop(session=session, host=host), 'a later stop passes without saying it again')

    def test_a_changed_gap_set_restarts_the_count(self):
        self.launch_gap()
        self.assertEqual([self.held(), self.held()], [True, True])
        self.launch_gap('builder-2', 'w1:p6')  # A different set: three new holds.
        self.assertEqual([self.held() for _ in range(4)], [True, True, True, False])

    def test_a_cleared_gap_set_ends_the_count_so_the_same_gap_again_is_held_afresh(self):
        self.launch_gap()
        self.assertEqual([self.held(), self.held()], [True, True])
        self.clear_gap()
        self.assertFalse(self.held(), 'no gap, no hold')
        self.launch_gap()
        self.assertEqual([self.held() for _ in range(4)], [True, True, True, False])

    def test_clean_sessions_leave_no_locks_and_preserve_other_counts(self):
        self.launch_gap()
        self.assertTrue(self.held())
        directory = Path(os.environ['XDG_STATE_HOME']) / 'zloop'
        active = set(directory.glob('hold-*'))
        self.assertTrue(active)
        for index in range(10):
            self.assertFalse(self.held(f'clean-{index}'))
        with self.subTest('no new locks'):
            self.assertEqual(set(directory.glob('hold-*')), active)
        self.assertEqual([self.held() for _ in range(3)], [True, True, False])
        self.clear_gap()
        self.assertFalse(self.held())
        self.assertEqual(list(directory.glob('hold-*')), [])

    def test_read_only_holds_keeps_stop_bounded_for_fresh_and_active_sessions(self):
        directory = Path(os.environ['XDG_STATE_HOME']) / 'zloop/holds'
        directory.mkdir(parents=True)
        self.launch_gap()
        self.launch_gap('builder-2', 'w1:p6', session='host-2')
        self.assertTrue(self.held())
        directory.chmod(0o555)
        try:
            for session, remaining in (('host-2', 3), ('host-1', 2)):
                with self.subTest(session=session):
                    self.assertEqual([self.held(session) for _ in range(remaining + 2)],
                                     [True] * remaining + [False, False])
            self.clear_gap()
            self.assertFalse(self.held())
            self.launch_gap()
            self.assertTrue(self.held())
        finally:
            directory.chmod(0o700)

    def test_unavailable_counter_storage_blocks_with_a_diagnostic(self):
        self.launch_gap()
        gate = support.load_script(HOOK)
        for kind in ('occupied', 'read-only', 'lock'):
            with self.subTest(kind=kind):
                state = Path(self.tmp.name) / kind
                state.mkdir()
                env = {'XDG_STATE_HOME': str(state)}
                if kind == 'occupied':
                    (state / 'zloop').write_text('keep')
                elif kind == 'read-only':
                    state.chmod(0o555)
                    self.addCleanup(state.chmod, 0o700)
                    if os.access(state, os.W_OK):
                        self.skipTest('this user can write mode 0555 directories')
                else:
                    with patch.dict(os.environ, env):
                        record = gate.hold_path(self.repo, 'session-host-1')
                    lock = record.with_name(record.name + '.lock')
                    lock.mkdir(parents=True)
                    (lock / 'sentinel').write_text('keep')
                result = self.verdict(env=env)
                self.assertTrue(result['hold'], result)
                self.assertTrue(result['missing'])
                self.assertIn('XDG_STATE_HOME', result['reason'])
                host = self.stop(session='host-1', env=env)
                self.assertEqual(host['decision'], 'block')
                self.assertIn('XDG_STATE_HOME', host['reason'])
                if kind == 'occupied':
                    self.assertEqual((state / 'zloop').read_text(), 'keep')
                elif kind == 'read-only':
                    self.assertEqual(list(state.iterdir()), [])
                else:
                    self.assertEqual((lock / 'sentinel').read_text(), 'keep')

    def test_swapping_state_directory_cannot_revive_an_exhausted_count(self):
        directory = Path(os.environ['XDG_STATE_HOME']) / 'zloop/holds'
        directory.mkdir(parents=True)
        saved = directory.with_name('saved')
        for kind in ('link', 'file'):
            with self.subTest(kind=kind):
                card = bounded_card(self.repo / '.scratch/run/autopilot.md', kind)
                saved_card = card.read_text()
                self.assertEqual([self.held(kind) for _ in range(5)], [True] * 3 + [False, False])
                directory.rename(saved)
                if kind == 'link':
                    directory.symlink_to(saved)
                else:
                    directory.write_text('keep')
                continued = self.held(kind)
                card.unlink()
                self.assertFalse(self.held(kind))
                if kind == 'file':
                    self.assertEqual(directory.read_text(), 'keep')
                directory.unlink()
                saved.rename(directory)
                card.write_text(saved_card)
                self.assertEqual((continued, self.held(kind)), (False, True))
                card.unlink()

    def test_equal_birth_times_do_not_merge_repositories(self):
        gate = support.load_script(HOOK)
        original = Path.stat

        class SameBirth:
            st_birthtime = 12345

            def __init__(self, info):
                self.info = info

            def __getattr__(self, name):
                return getattr(self.info, name)

        def stat(path, *args, **kwargs):
            return SameBirth(original(path, *args, **kwargs))

        for separate in (False, True):
            with self.subTest(separate=separate):
                outer = Path(self.tmp.name) / f'outer-{separate}'
                repo = outer / '.scratch/project'
                repo.mkdir(parents=True)
                meta = outer / 'metadata' if separate else repo / '.git'
                support.git(repo, 'init', '-q', *(['--separate-git-dir', str(meta)] if separate else []))
                replacement = outer / 'replacement'
                support.git(outer, '--git-dir', str(replacement), 'init', '-q')
                self.assertNotEqual(meta.stat().st_ino, replacement.stat().st_ino)
                with patch.object(Path, 'stat', stat):
                    def stop():
                        return gate.count_hold(outer, 'host-1', ['gap'], [repo])[0]

                    self.assertEqual([stop() for _ in range(5)], [True] * 3 + [False, False])
                    meta.rename(outer / 'saved')
                    replacement.rename(meta)
                    self.assertTrue(stop())

    def test_active_state_reset_survives_redirect_or_denied_cleanup(self):
        gate = support.load_script(HOOK)
        home = Path(os.environ['XDG_STATE_HOME'])
        directory = home / 'zloop'
        for kind in ('redirect', 'read-only', 'replacement'):
            with self.subTest(kind=kind):
                def stop(gaps):
                    return gate.count_hold(self.repo, kind, gaps)

                self.assertEqual([stop(['gap'])[0] for _ in range(5)], [True] * 3 + [False, False])
                if kind == 'read-only':
                    directory.chmod(0o555)
                else:
                    directory.rename(home / 'saved')
                    if kind == 'redirect':
                        (home / 'other').mkdir()
                        directory.symlink_to(home / 'other')
                    else:
                        directory.mkdir()
                try:
                    if kind == 'redirect':
                        held, notice = stop(['gap'])
                    self.assertFalse(stop([])[0])
                finally:
                    if kind == 'read-only':
                        directory.chmod(0o700)
                    else:
                        if directory.is_symlink():
                            directory.unlink()
                        else:
                            directory.rmdir()
                        (home / 'saved').rename(directory)
                self.assertEqual(stop(['gap']), (True, None))
                if kind == 'redirect':
                    self.assertTrue(held)
                    self.assertIn('XDG_STATE_HOME', notice)
                    self.assertEqual(list((home / 'other').iterdir()), [])

    def test_clean_stop_does_not_create_a_dangling_lock_target(self):
        gate = support.load_script(HOOK)
        self.assertTrue(gate.count_hold(self.repo, 'host-1', ['gap'])[0])
        record = gate.hold_path(self.repo, 'session-host-1')
        lock = record.with_name(record.name + '.lock')
        target = Path(self.tmp.name) / 'outside'
        lock.unlink()
        lock.symlink_to(target)
        result = self.verdict()
        self.assertFalse(target.exists())
        self.assertTrue(lock.is_symlink())
        self.assertFalse(result['hold'])
        self.assertIn('XDG_STATE_HOME', result['notice'])

    def test_invalid_relative_state_home_uses_default(self):
        self.launch_gap()
        env = {'XDG_STATE_HOME': '~zloop_nonexistent_99999/state', 'HOME': self.tmp.name}
        self.assertTrue(self.verdict(env=env)['hold'])
        self.assertTrue(list((Path(self.tmp.name) / '.local/state/zloop').glob('hold-*.json')))

    def test_storage_failure_keeps_blocking_until_repaired(self):
        self.assertEqual(support.rule_owners('workers.stop-storage'), [(ROOT / 'runtime/workers/wait.md', None)])
        gate = support.load_script(HOOK)
        home = Path(os.environ['XDG_STATE_HOME'])
        home.mkdir(exist_ok=True)
        occupied = home / 'zloop'
        occupied.write_text('keep')
        for _ in range(5):
            held, notice = gate.count_hold(self.repo, 'host-1', ['gap'])
            self.assertTrue(held)
            self.assertIn('XDG_STATE_HOME', notice)
        occupied.unlink()
        self.assertEqual([gate.count_hold(self.repo, 'host-1', ['gap'])[0] for _ in range(4)], [True] * 3 + [False])

    def test_pi_honors_a_hold_with_a_counter_storage_diagnostic(self):
        self.launch_gap(session='pi-1')
        home = Path(os.environ['XDG_STATE_HOME'])
        home.mkdir(exist_ok=True)
        (home / 'zloop').write_text('occupied')
        decision = self.pi("""
console.log(JSON.stringify(await handlers.agent_before_settle({ outcome: 'completed' }, ctx)));
""")
        self.assertTrue(decision['continue'])
        message = decision['entries'][0]['content']
        self.assertIn(self.gap('builder-1', 'w1:p5'), message)
        self.assertIn('XDG_STATE_HOME', message)

    def test_config_edits_without_birthtime_do_not_restart_the_count(self):
        gate = support.load_script(HOOK)
        original = Path.stat

        def stat(path, *args, **kwargs):
            info = original(path, *args, **kwargs)
            return os.stat_result(tuple(info)) if path == self.repo / '.git' else info

        decisions = []
        with patch.object(Path, 'stat', stat):
            for number in range(5):
                support.git(self.repo, 'config', 'review.round', str(number))
                decisions.append(gate.count_hold(self.repo, 'host-1', ['gap'])[0])
        self.assertEqual(decisions, [True, True, True, False, False])

    def test_an_occupied_state_directory_still_returns_a_bounded_stop_decision(self):
        self.launch_gap()
        occupied = Path(os.environ['XDG_STATE_HOME']) / 'zloop/holds'
        occupied.parent.mkdir(parents=True, exist_ok=True)
        occupied.write_text('untouched')
        self.assertEqual([self.held() for _ in range(5)], [True, True, True, False, False])
        self.assertEqual(occupied.read_text(), 'untouched')

    def test_each_session_counts_its_own_holds_in_a_separate_record(self):
        self.launch_gap(session='host-1')
        self.launch_gap('builder-2', 'w1:p6', session='host-2')
        self.assertEqual([self.held('host-1') for _ in range(4)], [True, True, True, False])
        self.assertEqual([self.held('host-2') for _ in range(4)], [True, True, True, False])
        records = sorted((Path(os.environ['XDG_STATE_HOME']) / 'zloop').glob('hold-*.json'))
        self.assertEqual(len(records), 2, records)
        for record in records:
            self.assertEqual(json.loads(record.read_text())['holds'], 3)  # Written whole: each record parses.

    def test_concurrent_stops_of_one_session_are_counted_one_at_a_time(self):
        # Stops of one session are counted one at a time: the count is read, raised and written under the record's
        # lock, so a stop waits while another holds it.
        sys.path.insert(0, str(ROOT / 'scripts'))
        self.addCleanup(sys.path.remove, str(ROOT / 'scripts'))
        import state_files
        self.launch_gap()
        self.assertTrue(self.held())  # The record exists now.
        record, = (Path(os.environ['XDG_STATE_HOME']) / 'zloop').glob('hold-*.json')
        with state_files.locked(record):
            stop = subprocess.Popen([sys.executable, str(HOOK), 'stop', str(self.repo), 'host-1'], env=self.env(),
                                    stdout=subprocess.PIPE, text=True)
            self.addCleanup(stop.kill)
            time.sleep(1.5)
            self.assertIsNone(stop.poll(), 'the stop counted its hold while another had the record locked')
        self.assertTrue(json.loads(stop.communicate(timeout=20)[0])['hold'])

    def test_the_stop_command_says_to_hold_and_then_that_it_gave_up(self):
        self.launch_gap()
        for _ in range(4):  # Reporting the gaps with `check` counts no stop.
            self.assertEqual(self.check(session='host-1'), [self.gap('builder-1', 'w1:p5')])
        verdicts = [self.verdict() for _ in range(5)]
        self.assertEqual([verdict['hold'] for verdict in verdicts], [True, True, True, False, False])
        self.assertEqual(verdicts[4]['missing'], [self.gap('builder-1', 'w1:p5')], 'the gaps are reported whatever the count')
        self.assertIn('gave up holding the stop after 3 holds of the same gaps', verdicts[3]['notice'])
        self.assertEqual([verdict['notice'] for verdict in verdicts[:3] + verdicts[4:]], [None] * 4, 'said once')
        self.launch_gap('builder-2', 'w1:p6')
        self.assertEqual((self.verdict()['hold'], self.verdict()['notice']), (True, None))

    def test_a_check_that_could_not_run_holds_once_but_a_real_gap_beside_it_holds_three_times(self):
        broken = Path(self.tmp.name) / 'broken-git'
        broken.mkdir()
        (broken / 'git').write_text('#!/bin/sh\necho "fatal: unable to read index" >&2\nexit 128\n')
        (broken / 'git').chmod(0o700)
        env = {'PATH': f"{broken}{os.pathsep}{self.env()['PATH']}"}
        self.assertTrue(self.stop(env=env, session='host-1', active=True)['decision'])
        self.assertNotIn('decision', self.stop(env=env, session='host-1') or {})
        self.serve(fail='connection refused')  # Herdr cannot be asked, beside a real launch gap.
        self.launch_gap(session='host-3')
        self.assertEqual([self.held('host-3') for _ in range(4)], [True, True, True, False])


class UnregisteredWorkers(GateRepo):
    """Each `herdr agent start` is logged, so a worker its orchestrator never registered is named at stop."""

    def setUp(self):
        super().setUp()
        self.worktree = self.repo / '.worktrees/ticket-1'
        self.worktree.mkdir(parents=True)
        self.serve(panes={'default': {'w1:p5': {'pane_id': 'w1:p5', 'cwd': str(self.worktree)}}})
        # These registrations stand for any worker its orchestrator accounted for; as native children with a recorded
        # startup they need no wait, which these tests do not judge (Waits does).
        self.execution.write_text(json.dumps(dict(json.loads(self.execution.read_text()), native_dispatch=True)))

    def register(self, worker, attempt, native_session=None, pane='w1:p1', worktree=None, session=None):
        """Register `worker` for an attempt in the run's workers.sqlite, as prepare.md has the orchestrator in
        Herdr pane `pane` (None: outside Herdr) do, from a Claude Code host exporting `session` when given."""
        self.lifecycle('register', attempt, pane, env={'CLAUDE_CODE_SESSION_ID': session} if session else None,
                       assignment=attempt.split('/')[0], repo=str(self.repo),
                       worktree=str(worktree or self.worktree), head='head-1', execution=str(self.execution), runtime='claude',
                       worker=worker, native_session=native_session or f'native-{attempt}', owned=True,
                       packet=str(support.assignment_file(self.execution.parent, 'ticket')))
        self.lifecycle('startup', attempt, pane, native=str(self.native(attempt)))

    @staticmethod
    def agent(name, pane, cwd, workspace='w1'):
        """A live agent as `herdr agent list` reports it."""
        return {'agent': 'codex', 'agent_status': 'idle', 'name': name, 'pane_id': pane, 'tab_id': f'{workspace}:t9',
                'workspace_id': workspace, 'cwd': str(cwd)}

    @staticmethod
    def live(name, pane, cwd):
        return f'Herdr agent {name} (pane {pane}) runs in {cwd} without a registered attempt'

    def test_a_logged_launch_with_no_name_or_pane_is_named_only_to_its_orchestrator(self):
        # Rule: an older hook logged such a line; no registration or dismissal can match it, so the stop names the line
        # to remove, and only to the session that logged it.
        log = self.repo / '.scratch/herdr-launches.jsonl'
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5')
        with log.open('a') as stream:
            stream.write(json.dumps({'time': '2026-10-20T10:00:00Z', 'agent': None, 'pane': None,
                                     'orchestrator': {'pane': 'w1:p1', 'session': 'host-1'}}) + '\n')
        unnamed = f'{log}: launch log line 2 names no agent or pane, so no attempt or dismissal can clear it; remove it'
        self.assertEqual(self.check(session='host-1'), [self.gap('builder-1', 'w1:p5'), unnamed])
        self.assertNotIn(unnamed, self.check(pane='w1:p2', session='host-2'))

    def test_a_start_whose_name_or_pane_is_a_shell_expansion_is_not_logged_but_the_live_agent_still_is_named(self):
        # `herdr agent start $name --pane $pane` in a function or script names no real agent or pane, so
        # logging its text would demand a registration for a pane that does not exist; the live agent it started is
        # found by the live-agent scan.
        for command in ('spawn() { herdr agent start "$1" --pane "$2"; }; spawn w1 p1',
                        'herdr agent start $name --pane $pane', 'herdr agent start w1 --pane "${PANE}"',
                        'herdr agent start w1 --pane `herdr pane current`', 'herdr agent start "$(name)" --pane w1:p5',
                        'herdr --session "$server" agent start w1 --pane w1:p5',
                        'herdr --session=$server agent start w1 --pane w1:p5'):
            self.launch(command)
            self.assertEqual(self.logged(), [], command)
        self.launch('herdr agent start w1 --kind codex --pane w1:p5')
        self.assertEqual([record['agent'] for record in self.logged()], ['w1'])
        self.serve(agents=[self.agent('real-1', 'w1:p6', self.worktree)])
        self.assertEqual(self.check(session='host-1'), [self.gap('w1', 'w1:p5'),
                                                        self.live('real-1', 'w1:p6', self.worktree)])

    def test_pi_logs_launches_from_bash_and_bg_run_without_blocking_them(self):
        # Rule 1 on Pi: its tool_call covers bash and bg_run; the orchestrator's session is Pi's session ID.
        verdicts = self.pi("""
const call = (toolName, command) => handlers.tool_call({ type: 'tool_call', toolCallId: toolName, toolName,
  input: { command, name: 'launch' } }, ctx);
console.log(JSON.stringify([await call('bash', 'herdr agent start builder-1 --kind codex --pane w1:p5'),
  await call('bg_run', 'herdr agent start builder-2 --kind pi --pane w1:p6')]));
""")
        self.assertEqual(verdicts, [None, None])
        self.assertEqual([{key: value for key, value in record.items() if key != 'time'} for record in self.logged()], [
            {'agent': 'builder-1', 'pane': 'w1:p5', 'herdr_session': 'default',
             'orchestrator': {'pane': None, 'session': 'pi-1'}, 'cwd': str(self.worktree)},
            {'agent': 'builder-2', 'pane': 'w1:p6', 'herdr_session': 'default',
             'orchestrator': {'pane': None, 'session': 'pi-1'}}])

    def test_an_unregistered_launch_into_a_worktree_holds_its_orchestrator_after_the_pane_closed(self):
        # Rule 2: the log outlives the panes; an attempt whose worker is the pane or the agent name clears the gap.
        self.serve(panes={'default': {pane: {'pane_id': pane, 'cwd': str(self.worktree)} for pane in ('w1:p5', 'w1:p6')}})
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', pane=None)
        self.launch('herdr agent start builder-2 --kind codex --pane w1:p6', pane=None)
        self.serve()  # Both panes closed: Herdr no longer reports them.
        missing = [self.gap('builder-1', 'w1:p5'), self.gap('builder-2', 'w1:p6')]
        self.assertEqual(self.check(pane=None, session='host-1'), missing)
        for host in ('claude', 'codex'):
            decision = self.stop(pane=None, session='host-1', host=host)
            self.assertEqual(decision['decision'], 'block')
            self.assertIn(''.join(f'- {gap}\n' for gap in missing), decision['reason'])
            self.assertIn('workers/prepare.md', decision['reason'])
        self.register('w1:p5', 'ticket-1/1', pane=None, session='host-1')
        self.assertEqual(self.check(pane=None, session='host-1'), [self.gap('builder-2', 'w1:p6')])
        self.register('builder-2', 'ticket-2/1', pane=None, session='host-1')
        self.assertEqual(self.check(pane=None, session='host-1'), [])
        self.assertIsNone(self.stop(pane=None, session='host-1'))

    def dismiss(self, *args, pane=None):
        """Run the launch hook's `dismiss` command from the ticket worktree, in Herdr pane `pane` or outside Herdr."""
        return subprocess.run([sys.executable, str(LAUNCH), 'dismiss', *args], cwd=self.worktree, capture_output=True,
                              text=True, env=self.env(pane), timeout=20)

    def test_a_dismissal_clears_only_the_launches_of_the_orchestrator_that_dismissed(self):
        # A dismissal records who dismissed (pane and host session) and accounts only for that
        # orchestrator's launches; with no identity it could account for nothing, so it is refused.
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', pane=None, session='host-1')
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p6', pane=None, session='host-2')
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p7', pane='w1:p1', session='host-3')
        self.serve()
        self.assertIn(f'herdr_launch.py dismiss --pane <pane> --session host-1 --reason <why>',
                      self.stop(pane=None, session='host-1')['reason'])
        self.assertEqual(self.dismiss('--name', 'builder-1', '--session', 'host-2', '--reason', 'probe').returncode, 0)
        self.assertEqual(self.logged()[-1]['by'], {'pane': None, 'session': 'host-2'})
        self.assertEqual(self.dismiss('--pane', 'w1:p7', '--reason', 'probe', pane='w1:p1').returncode, 0)
        self.assertEqual(self.check(pane=None, session='host-1'), [self.gap('builder-1', 'w1:p5')])
        self.assertEqual(self.check(pane=None, session='host-2'), [])
        self.assertEqual(self.check(session='host-3'), [])
        refused = self.dismiss('--name', 'builder-1', '--reason', 'probe')
        self.assertEqual(refused.returncode, 2)
        self.assertIn('--session', refused.stderr)

    def test_a_dismissal_also_accounts_for_a_live_agent_of_the_orchestrator_that_dismissed(self):
        # A live agent that needs no attempt (a probe left running) is dismissed the same way.
        self.serve(agents=[self.agent('probe-1', 'w1:p5', self.worktree), self.agent('probe-2', 'w1:p6', self.worktree)])
        self.assertEqual(self.dismiss('--name', 'probe-1', '--reason', 'probe', pane='w1:p1').returncode, 0)
        self.assertEqual(self.dismiss('--pane', 'w1:p6', '--reason', 'probe', pane='w1:p9').returncode, 0)
        self.assertEqual(self.check(session='host-1'), [self.live('probe-2', 'w1:p6', self.worktree)])

    def test_a_dismissal_with_a_reason_accounts_for_a_launch_logged_before_it(self):
        # Rule: a failed, denied or probe launch stays a gap until a dismissal with a reason accounts for it;
        # a later launch of the same pane or name is a new launch.
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', pane=None)
        self.launch('herdr agent start builder-2 --kind codex --pane w1:p6', pane=None)
        self.serve()
        self.assertIn('herdr_launch.py dismiss', self.stop(pane=None, session='host-1')['reason'])
        result = self.dismiss('--pane', 'w1:p5', '--session', 'host-1', '--reason',
                              'agent_not_ready; the user closed the pane')
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(self.check(pane=None, session='host-1'), [self.gap('builder-2', 'w1:p6')])
        self.assertEqual(self.dismiss('--name', 'builder-2', '--session', 'host-1', '--reason', 'probe').returncode, 0)
        self.assertEqual(self.check(pane=None, session='host-1'), [])
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', pane=None)
        self.assertEqual(self.check(pane=None, session='host-1'), [self.gap('builder-1', 'w1:p5')])

    def test_a_socket_launch_is_held_then_cleared_by_registration_or_dismissal_on_any_server(self):
        for index, how in enumerate(('name', 'pane', 'dismiss-name', 'dismiss-pane'), 1):
            with self.subTest(how=how):
                name, pane = f'socket-{index}', f'w1:p{index + 10}'
                self.launch(f'HERDR_SOCKET_PATH=/other/herdr.sock herdr agent start {name} --pane {pane}',
                            pane=None)
                self.serve()
                self.assertIn(self.gap(name, pane), self.check(pane=None, session='host-1'))
                self.assertIn(name, self.stop(pane=None, session='host-1')['reason'])
                if how.startswith('dismiss'):
                    result = self.dismiss('--name' if how == 'dismiss-name' else '--pane',
                                          name if how == 'dismiss-name' else pane,
                                          '--session', 'host-1', '--reason', 'failed launch')
                    self.assertEqual((result.returncode, result.stderr), (0, ''))
                else:
                    self.register(name if how == 'name' else pane, f'socket-{index}/1', pane=None, session='host-1')
                self.assertEqual(self.check(pane=None, session='host-1'), [])
                self.assertIsNone(self.stop(pane=None, session='host-1'))

    def test_a_launch_without_a_server_option_ran_in_its_shells_server_and_only_that_servers_registration_clears_it(self):
        # No `--session` means the server the launching shell talks to (its HERDR_SOCKET_PATH names it), not
        # a wildcard: a worker placed on another server clears neither the launch nor hides the live agent of the
        # same pane.
        s2 = {'HERDR_SOCKET_PATH': '/home/u/.config/herdr/sessions/s2/herdr.sock'}
        self.launch('herdr agent start alpha --kind codex --pane w1:p5', pane=None)
        self.launch('herdr agent start beta --kind codex --pane w1:p6', pane=None, env=s2)
        self.assertEqual([record['herdr_session'] for record in self.logged()], ['default', 's2'])
        self.serve()
        with (self.repo / '.scratch/herdr-launches.jsonl').open('a') as stream:  # A line that names no server.
            stream.write(json.dumps({'time': '2026-10-20T10:00:00Z', 'agent': 'gamma', 'pane': 'w1:p7',
                                     'herdr_session': None, 'orchestrator': {'pane': None, 'session': 'host-1'}}) + '\n')
        rows = [self.placed('w1:p5', 'ticket-1/1', 's2'), self.placed('w1:p6', 'ticket-2/1', 'default'),
                self.placed('w1:p7', 'ticket-7/1', 's2')]
        self.write_rows(*rows)
        gaps = [self.gap('alpha', 'w1:p5'), self.gap('beta', 'w1:p6')]
        self.assertEqual(self.check(pane=None, session='host-1'), gaps)
        rows += [self.placed('w1:p5', 'ticket-3/1', 'default'), self.placed('w1:p6', 'ticket-4/1', 's2'),
                 self.placed('w1:p7', 'ticket-8/1', 'default')]
        self.write_rows(*rows)
        self.assertEqual(self.check(pane=None, session='host-1'), [])
        live = self.agent('live-1', 'w1:p9', self.worktree)
        self.serve(agents=[live])
        rows.append(self.placed('w1:p9', 'ticket-5/1', 's2', session='host-2', orchestrator='w1:p3'))
        self.write_rows(*rows)
        self.assertEqual(self.check(session='host-1'), [self.live('live-1', 'w1:p9', self.worktree)])
        self.assertEqual(self.check(session='host-1', env=s2), [])
        self.write_rows(*rows, self.placed('w1:p9', 'ticket-6/1', 'default', session='host-2', orchestrator='w1:p3'))
        self.assertEqual(self.check(session='host-1'), [])

    def test_a_pi_subagents_child_binds_and_registers_under_the_same_sessions(self):
        # Rule (one exported-session reader): the sessions a binding names are the ones registration records, parent
        # included, so the card, the binding and the attempt of one run agree; an attempt records `sessions` alone.
        child = {'PI_SUBAGENT_CHILD': '1', 'PI_SUBAGENT_PARENT_SESSION': 'pi-parent', 'PI_SESSION_ID': 'pi-child'}
        support.ticket_file(self.repo, 'demo/01', touches='t01')
        self.bind(pane=None, slug='demo', **child)
        bound = json.loads((self.repo / '.scratch/demo/reports/orchestrator.json').read_text())['sessions']
        self.lifecycle('register', 'ticket-1/2', None, env=child, assignment='ticket-1', repo=str(self.repo),
                       worktree=str(self.worktree), head='head-1', execution=str(self.execution), runtime='claude',
                       worker='w1:p5', native_session='native-2', owned=True,
                       packet=str(support.assignment_file(self.execution.parent, 'ticket')))
        db = sqlite3.connect(self.state)
        saved = json.loads(db.execute('SELECT data FROM attempts').fetchone()[0])
        db.close()
        self.assertEqual((bound, saved['sessions'], 'session' in saved), (['pi-child', 'pi-parent'],) * 2 + (False,))

    def test_a_registration_with_a_placement_hides_a_live_agent_only_in_its_server_and_tab(self):
        # A bare name registered on another Herdr server (or in another tab) is not the default server's
        # live agent of that name.
        live = self.agent('builder', 'w1:p9', self.worktree)  # Tab w1:t9 of the stopping session's server.
        self.serve(agents=[live])
        def row(server, tab):
            return support.attempt_row(self.repo, attempt='run/1', assignment='run/01', worker='builder', session='host-1',
                                       orchestrator='w1:p1', result={'status': 'completed'},
                                       herdr={'session': server, 'workspace_id': 'w1', 'tab_id': tab})
        expected = [self.live('builder', 'w1:p9', self.worktree)]
        for server, tab in (('s2', 'w1:t9'), ('default', 'w1:t3')):
            self.write_rows(row(server, tab))
            self.assertEqual(self.check(session='host-1'), expected, (server, tab))
        self.write_rows(row('default', 'w1:t9'))
        self.assertEqual(self.check(session='host-1'), [])

    def test_an_opencode_launch_logged_with_its_session_and_no_pane_is_cleared_by_that_sessions_registration(self):
        # OpenCode exports no Herdr pane, so its launches are logged under the host session alone; the attempt
        # its OPENCODE_SESSION_ID registration records (session and sessions, no orchestrator pane) clears them, and
        # only that session's. Written against the record's shape the registration produces.
        self.launch('herdr agent start oc-builder --kind codex --pane w1:p5', pane=None, session='oc-1')
        self.launch('herdr agent start oc-other --kind codex --pane w1:p6', pane=None, session='oc-2')
        self.assertEqual(self.logged()[0]['orchestrator'], {'pane': None, 'session': 'oc-1'})
        self.serve()
        self.assertEqual(self.check(pane=None, session='oc-1'), [self.gap('oc-builder', 'w1:p5')])
        self.write_rows(support.attempt_row(self.repo, runtime='opencode', worker='oc-builder', session='oc-1',
                                            sessions=['oc-1'], result={'status': 'completed'}))
        self.assertEqual(self.check(pane=None, session='oc-1'), [])
        self.assertEqual(self.check(pane=None, session='oc-2'), [self.gap('oc-other', 'w1:p6')])

    def test_a_dismissed_launch_whose_pane_is_still_open_holds_its_session_until_it_is_closed_or_kept(self):
        # A probe or failed launch dismissed but left open is still a worker nobody accounts for; closing the
        # pane or recording it kept on purpose (`--keep <reason>`) ends the hold, and only the dismissing session is held.
        open_pane = 'w1:p5: dismissed launch is still open; close it, or dismiss with --keep <reason>'
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', pane=None, session='host-1')
        self.launch('herdr agent start builder-2 --kind codex --pane w1:p6', pane=None, session='host-2')
        self.serve(panes={'default': {pane: {'pane_id': pane, 'cwd': str(self.worktree)} for pane in ('w1:p5', 'w1:p6')}})
        self.assertEqual(self.dismiss('--pane', 'w1:p5', '--session', 'host-1', '--reason', 'probe').returncode, 0)
        self.assertEqual(self.check(pane=None, session='host-1'), [open_pane])
        self.assertIn(open_pane, self.stop(pane=None, session='host-1')['reason'])
        self.assertEqual(self.check(pane=None, session='host-2'), [self.gap('builder-2', 'w1:p6')],
                         'the other session is held for its own launch only')
        self.serve(panes={'default': {'w1:p6': {'pane_id': 'w1:p6', 'cwd': str(self.worktree)}}})  # p5 closed.
        self.assertEqual(self.check(pane=None, session='host-1'), [])
        self.serve(panes={'default': {'w1:p5': {'pane_id': 'w1:p5', 'cwd': str(self.worktree)}}})  # Open again.
        self.assertEqual(self.check(pane=None, session='host-1'), [open_pane])
        for reason in ('', '  '):
            refused = self.dismiss('--pane', 'w1:p5', '--session', 'host-1', '--keep', reason)
            self.assertEqual(refused.returncode, 2, reason)
            self.assertIn('--keep', refused.stderr)
        both = self.dismiss('--pane', 'w1:p5', '--session', 'host-1', '--reason', 'probe', '--keep', 'user asked')
        self.assertEqual(both.returncode, 2)
        kept = self.dismiss('--pane', 'w1:p5', '--session', 'host-1', '--keep', 'the user reads its output')
        self.assertEqual((kept.returncode, kept.stderr), (0, ''))
        self.assertEqual(self.check(pane=None, session='host-1'), [], 'a pane kept on purpose never holds')
        self.launch('herdr agent start builder-4 --kind codex --pane w1:p8', pane=None, session='host-1')
        self.serve(panes={'default': {pane: {'pane_id': pane, 'cwd': str(self.worktree)} for pane in ('w1:p5', 'w1:p8')}})
        self.assertEqual(self.dismiss('--pane', 'w1:p8', '--session', 'host-1', '--keep', 'kept from the start').returncode, 0)
        self.assertEqual(self.check(pane=None, session='host-1'), [], 'kept at its first dismissal, it never holds')
        self.serve(fail='connection refused')  # Whether the pane is open cannot be told: named, never a pass.
        self.launch('herdr agent start builder-3 --kind codex --pane w1:p7', pane=None, session='host-1')
        self.assertEqual(self.dismiss('--pane', 'w1:p7', '--session', 'host-1', '--reason', 'probe').returncode, 0)
        [failure] = self.check(pane=None, session='host-1')
        self.assertRegex(failure, r'^could not check Herdr workers: herdr pane get exited 1: .*connection refused')

    def test_a_dismissal_without_a_reason_is_refused_and_changes_nothing(self):
        # Rule: accounting for a launch needs a stated reason.
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', pane=None)
        logged = self.logged()
        for reason in ([], ['--reason', ''], ['--reason', '  ']):
            result = self.dismiss('--pane', 'w1:p5', '--session', 'host-1', *reason)
            self.assertEqual(result.returncode, 2, reason)
            self.assertIn('--reason', result.stderr)
        self.assertEqual(self.logged(), logged)
        self.assertEqual(self.check(pane=None, session='host-1'), [self.gap('builder-1', 'w1:p5')])

    def test_only_the_launching_pane_clears_a_herdr_launch(self):
        # A launch made inside Herdr is cleared only by an attempt whose recorded orchestrator is that
        # pane, whatever run it is in; one made outside Herdr by no attempt that recorded a pane.
        def run(slug):
            (self.repo / f'.scratch/{slug}/reports').mkdir(parents=True, exist_ok=True)
            return self.repo / f'.scratch/{slug}/reports/workers.sqlite'
        self.state = run('old-run')
        self.register('builder-1', 'old-1/1', pane='w1:p9')
        for index in range(1, 5):
            self.launch(f'herdr agent start builder-{index} --kind codex --pane w1:p{index + 4}')
        for index in (5, 6):
            self.launch(f'herdr agent start builder-{index} --kind codex --pane w1:p{index + 4}', pane=None)
        self.state = run('workstream')
        self.register('builder-2', 'ticket-2/1', pane='w1:p9')
        self.register('builder-3', 'ticket-3/1', pane='w1:p1')
        self.register('builder-5', 'ticket-5/1', pane='w1:p1')
        self.serve()
        # Every launch here is host-1's, whose session alone names it, in whatever pane it stops.
        missing = [self.gap(f'builder-{index}', f'w1:p{index + 4}') for index in (1, 2, 4, 5, 6)]
        self.assertEqual(self.check(session='host-1'), missing)
        self.assertEqual(self.check(pane=None, session='host-1'), missing)

    def test_a_registration_from_another_host_session_does_not_clear_a_launch(self):
        # A registration records its host session, and where it and the launch's orchestrator both know one, the
        # session alone decides whether it accounts for the launch, as for whose launch it is. Probes: a later
        # registration from another session, in the launching pane or outside Herdr.
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', pane='w1:p1', session='host-1')
        self.launch('herdr agent start builder-2 --kind codex --pane w1:p6', pane=None, session='host-1')
        self.launch('herdr agent start builder-3 --kind codex --pane w1:p7', pane='w1:p17', session='host-1')
        self.launch('herdr agent start builder-4 --kind codex --pane w1:p8', pane='w1:p1', session='host-1')
        self.serve()
        time.sleep(1.1)  # The log keeps whole seconds: the registrations come strictly later.
        self.register('builder-1', 'ticket-1/1', pane='w1:p1', session='host-2')
        self.register('builder-2', 'ticket-2/1', pane=None, session='host-2')
        self.register('builder-3', 'ticket-3/1', pane='w2:p1', session='host-1')  # A stale pane: the session decides.
        self.register('builder-4', 'ticket-4/1', pane='w1:p1', session='host-1')
        missing = [self.gap('builder-1', 'w1:p5'), self.gap('builder-2', 'w1:p6')]
        self.assertEqual(self.check(session='host-1'), missing)
        self.assertEqual(self.check(pane=None, session='host-1'), missing)

    def test_a_worker_clears_a_launch_only_by_its_whole_name_or_pane(self):
        # Rule: one form names a registered worker, its agent name or pane, whole; a `server/pane/name` worker is no
        # handle, so it clears no launch of that pane.
        self.serve(panes={'default': {pane: {'pane_id': pane, 'cwd': str(self.worktree)} for pane in ('w1:p5', 'w1:p6')}})
        for agent, pane in (('builder-1', 'w1:p5'), ('builder-2', 'w1:p6')):
            self.launch(f'herdr agent start {agent} --kind codex --pane {pane}', pane=None)
        self.serve()
        self.register('default/w1:p5/builder-9', 'ticket-1/1', pane=None, session='host-1')
        self.register('w1:p6', 'ticket-2/1', pane=None, session='host-1')
        self.assertEqual(self.check(pane=None, session='host-1'), [self.gap('builder-1', 'w1:p5')])

    def placed(self, worker, attempt, server, session='host-1', orchestrator=None):
        """A collected attempt of `session` whose worker (an agent name or pane) Herdr placed on `server`."""
        return support.attempt_row(self.repo, attempt=attempt, assignment=attempt.split('/')[0], worker=worker,
                                   sessions=[session], orchestrator=orchestrator, result={'status': 'completed'},
                                   herdr={'session': server, 'workspace_id': 'w1', 'tab_id': 'w1:t9'})

    def test_a_registration_clears_only_the_launch_in_its_own_herdr_server(self):
        # Rule: the launch log keeps the Herdr server a launch ran in, so a worker placed in pane w1:p5 of server
        # s1 does not also clear an unrelated launch in pane w1:p5 of server s2.
        panes = {server: {'w1:p5': {'pane_id': 'w1:p5', 'cwd': str(self.worktree)}} for server in ('s1', 's2')}
        self.serve(panes=panes)
        self.launch('herdr --session s1 agent start alpha --kind codex --pane w1:p5', pane=None)
        self.launch('herdr --session=s2 agent start beta --kind codex --pane w1:p5', pane=None)
        self.launch('herdr agent start gamma --kind codex --pane w1:p6', pane=None)
        self.assertEqual([record['herdr_session'] for record in self.logged()], ['s1', 's2', 'default'])
        self.serve()
        rows = [self.placed('w1:p5', 'ticket-1/1', 's1')]
        self.write_rows(*rows)
        self.assertEqual(self.check(pane=None, session='host-1'),
                         [self.gap('beta', 'w1:p5'), self.gap('gamma', 'w1:p6')])
        self.write_rows(*rows, self.placed('w1:p5', 'ticket-2/1', 's2'))
        self.assertEqual(self.check(pane=None, session='host-1'), [self.gap('gamma', 'w1:p6')])

    def test_another_sessions_attempt_hides_a_live_agent_only_by_its_pane_or_its_logged_name_and_pane(self):
        # A name is reused freely, so another session's registered `build-1` does not account for a different
        # pane's `build-1`; this session's own attempt does by name, and the pane or the launch log ties a name to its pane.
        agents = [self.agent('build-1', 'w1:p9', self.worktree), self.agent('build-2', 'w1:p8', self.worktree),
                  self.agent('build-3', 'w1:p7', self.worktree), self.agent('build-4', 'w1:p6', self.worktree)]
        self.serve(agents=agents)
        self.register('build-1', 'ticket-1/1', pane='w1:p3', session='host-2')  # Another session's, name only.
        self.assertEqual(self.check(session='host-1'), [self.live(agent['name'], agent['pane_id'], self.worktree)
                                                        for agent in agents])
        self.register('build-2', 'ticket-2/1', pane='w1:p1', session='host-1')  # Its own.
        self.register('w1:p7', 'ticket-3/1', pane='w1:p3', session='host-2')  # Another's, by pane.
        self.launch('herdr agent start build-4 --kind codex --pane w1:p6', pane='w1:p3', session='host-2')
        self.register('build-4', 'ticket-4/1', pane='w1:p3', session='host-2')  # Another's, with a logged pane.
        self.assertEqual(self.check(session='host-1'), [self.live('build-1', 'w1:p9', self.worktree)])

    def test_launches_outside_worktrees_are_not_gaps_but_an_unknown_cwd_is(self):
        # Rule 2: E2E subjects and demos run in panes outside .worktrees/; a cwd Herdr did not report still counts.
        demo = Path(self.tmp.name) / 'demo'
        demo.mkdir()
        cwds = {'w1:p5': demo, 'w1:p6': self.repo, 'w1:p8': self.repo / '.worktrees-archive/ticket-1'}
        self.serve(panes={'default': {pane: {'pane_id': pane, 'cwd': str(cwd)} for pane, cwd in cwds.items()}})
        for agent, pane in (('demo-1', 'w1:p5'), ('e2e-1', 'w1:p6'), ('helper-1', 'w1:p7'), ('old-1', 'w1:p8')):
            self.launch(f'herdr agent start {agent} --kind codex --pane {pane}', pane=None)
        self.serve()
        self.assertEqual(self.check(pane=None, session='host-1'), [self.gap('helper-1', 'w1:p7')])

    def test_only_the_orchestrator_that_launched_a_worker_is_held_for_it(self):
        # Rule 2: a launch belongs to the host session that ran it, else to its Herdr pane; no identity, no owner.
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', pane='w1:p1', session='host-1')
        self.launch('herdr agent start builder-2 --kind codex --pane w1:p5', pane=None, session='host-1')
        self.launch('herdr agent start builder-3 --kind codex --pane w1:p5', pane=None, session=None)
        self.serve()
        both = [self.gap('builder-1', 'w1:p5'), self.gap('builder-2', 'w1:p5')]
        self.assertEqual(self.check(pane='w1:p1'), [self.gap('builder-1', 'w1:p5')])
        self.assertEqual(self.check(pane='w1:p9', session='host-1'), both)
        self.assertEqual(self.check(pane=None, session='host-1'), both)
        self.assertEqual(self.check(pane=None, session='host-2'), [])
        self.assertEqual(self.check(pane=None), [])

    def test_a_reused_pane_with_another_host_session_inherits_no_launches(self):
        # When the launch and the stopping session both carry a host session, it alone decides; the pane
        # decides only when one side has no session (a restarted Herdr may reuse
        # pane ids, so another session in the reused pane inherits nothing).
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', pane='w1:p1', session='old-1')
        self.launch('herdr agent start builder-2 --kind codex --pane w1:p5', pane='w1:p1', session=None)
        self.serve()
        both = [self.gap('builder-1', 'w1:p5'), self.gap('builder-2', 'w1:p5')]
        self.assertEqual(self.check(pane='w1:p1', session='new-1'), [self.gap('builder-2', 'w1:p5')])
        self.assertEqual(self.check(pane='w1:p1', session='old-1'), both)
        self.assertEqual(self.check(pane='w1:p1'), both)
        self.assertEqual(self.check(pane='w1:p2', session='old-1'), [self.gap('builder-1', 'w1:p5')])

    def test_launches_and_registrations_count_however_long_ago_their_run_was_active(self):
        # Rule 2: neither the launch log nor a run's registrations age out: the gate reads them however old.
        log, stale = self.repo / '.scratch/herdr-launches.jsonl', time.time() - 2 * 24 * 3600
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', pane=None)
        self.register('builder-1', 'ticket-1/1', pane=None, session='host-1')
        self.launch('herdr agent start builder-2 --kind codex --pane w1:p6', pane=None)
        self.serve()
        for path in (self.state, log):
            os.utime(path, (stale, stale))
        self.assertEqual(self.check(pane=None, session='host-1'), [self.gap('builder-2', 'w1:p6')])

    @unittest.skipUnless(shutil.which('node'), 'Node.js runs the Pi extension')
    def test_pi_holds_the_run_that_launched_an_unregistered_worker(self):
        # Rule 2 on Pi: the settle check runs as this Pi session, so the launch its tool_call logged is named.
        settled = self.pi("""
await handlers.tool_call({ type: 'tool_call', toolCallId: '1', toolName: 'bash',
  input: { command: 'herdr agent start builder-1 --kind codex --pane w1:p5' } }, ctx);
console.log(JSON.stringify(await handlers.agent_before_settle(
  { type: 'agent_before_settle', outcome: 'completed', entries: [], continue: false }, ctx) ?? null));
""")
        self.assertTrue(settled['continue'])
        self.assertIn(f"- {self.gap('builder-1', 'w1:p5')}\n", settled['entries'][0]['content'])
        self.assertIn('workers/prepare.md', settled['entries'][0]['content'])
        self.assertIn('herdr_launch.py dismiss --pane <pane> --session pi-1 --reason <why>',
                      settled['entries'][0]['content'])

    def test_a_pi_subagents_childs_launch_holds_its_parent_until_the_child_registers_it(self):
        # A background pi-subagents child is never held: its launch is its parent's, and so is its registration, so
        # the parent's stop is held for the launch until the child registers it.
        child = {'PI_SUBAGENT_CHILD': '1', 'PI_SUBAGENT_PARENT_SESSION': 'pi-parent', 'PI_SESSION_ID': 'pi-1'}
        self.pi("""
await handlers.tool_call({ type: 'tool_call', toolCallId: '1', toolName: 'bash',
  input: { command: 'herdr agent start builder-1 --kind codex --pane w1:p5' } }, ctx);
console.log('null');
""", env=child)
        self.assertEqual(self.check(pane=None, session='pi-parent'), [self.gap('builder-1', 'w1:p5')])
        self.lifecycle('register', 'ticket-1/2', None, env=child, assignment='ticket-1', repo=str(self.repo),
                       worktree=str(self.worktree), head='head-1', execution=str(self.execution), runtime='claude',
                       worker='w1:p5', native_session='native-2', owned=True,
                       packet=str(support.assignment_file(self.execution.parent, 'ticket')))
        self.assertNotIn(self.gap('builder-1', 'w1:p5'), self.check(pane=None, session='pi-parent'))

    def test_a_pi_subagents_child_in_a_claude_shell_clears_its_parents_hold_by_registering(self):
        # The whole Pi tree runs in a Claude session's shell, so the child exports the outer session first; its
        # registration still clears the launch Pi logged under the parent.
        child = {'PI_SUBAGENT_CHILD': '1', 'PI_SUBAGENT_PARENT_SESSION': 'pi-parent', 'PI_SESSION_ID': 'pi-1',
                 'CLAUDE_CODE_SESSION_ID': 'claude-outer'}
        self.pi("""
await handlers.tool_call({ type: 'tool_call', toolCallId: '1', toolName: 'bash',
  input: { command: 'herdr agent start builder-1 --kind codex --pane w1:p5' } }, ctx);
console.log('null');
""", env=child)
        self.assertEqual(self.check(pane=None, session='pi-parent'), [self.gap('builder-1', 'w1:p5')])
        self.lifecycle('register', 'ticket-1/2', None, env=child, assignment='ticket-1', repo=str(self.repo),
                       worktree=str(self.worktree), head='head-1', execution=str(self.execution), runtime='claude',
                       worker='w1:p5', native_session='native-2', owned=True,
                       packet=str(support.assignment_file(self.execution.parent, 'ticket')))
        self.assertEqual(self.check(pane=None, session='pi-parent'), [])

    def test_only_a_pi_subagents_child_registers_under_its_parent_session(self):
        # A Claude session a Pi child started, and a root Pi session with a parent session left in its environment,
        # each register under their own session, as their launches are logged. The Claude session inherits the
        # child's markers and PI_SESSION_ID from Pi's bash.
        child = {'PI_SUBAGENT_CHILD': '1', 'PI_SUBAGENT_PARENT_SESSION': 'pi-parent', 'PI_SESSION_ID': 'pi-child'}
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', pane=None, session='host-1')
        self.pi("""
await handlers.tool_call({ type: 'tool_call', toolCallId: '1', toolName: 'bash',
  input: { command: 'herdr agent start builder-2 --kind codex --pane w1:p6' } }, ctx);
console.log('null');
""", env={'PI_SUBAGENT_PARENT_SESSION': 'pi-stale'})
        self.launch('herdr agent start builder-3 --kind codex --pane w1:p6', pane=None, session='pi-stale')
        for attempt, worker, env in (('ticket-1/2', 'w1:p5', dict(child, CLAUDE_CODE_SESSION_ID='host-1')),
                                     ('ticket-1/3', 'w1:p6', {'PI_SUBAGENT_PARENT_SESSION': 'pi-stale',
                                                              'PI_SESSION_ID': 'pi-1'})):
            self.lifecycle('register', attempt, None, env=env, assignment='ticket-1', repo=str(self.repo),
                           worktree=str(self.worktree), head='head-1', execution=str(self.execution), runtime='claude',
                           worker=worker, native_session=f'native-{attempt}', owned=True,
                           packet=str(support.assignment_file(self.execution.parent, 'ticket')))
        self.assertNotIn(self.gap('builder-1', 'w1:p5'), self.check(pane=None, session='host-1'))
        self.assertNotIn(self.gap('builder-2', 'w1:p6'), self.check(pane=None, session='pi-1'))
        # The root Pi session clears nothing the stale session it names launched.
        self.assertIn(self.gap('builder-3', 'w1:p6'), self.check(pane=None, session='pi-stale'))
        # Neither session's worker holds the Pi parent, which launched neither.
        claude = dict(child, CLAUDE_CODE_SESSION_ID='host-1')
        self.lifecycle('startup', 'ticket-1/2', None, env=claude, native=str(self.native('ticket-1/2')))
        self.lifecycle('submitted', 'ticket-1/2', None, env=claude, evidence=['native.jsonl:2:accepted prompt'])
        self.assertTrue(any('ticket-1/2' in gap for gap in self.check(pane=None, session='host-1')))
        self.assertFalse([gap for gap in self.check(pane=None, session='pi-parent') if 'ticket-1/' in gap])

    def test_a_live_agent_in_a_worktree_is_a_gap_until_an_attempt_registers_it(self):
        # Rule 3: an agent nobody logged (started by hand, or before the hook) still holds its workspace's orchestrator.
        other = self.repo / '.worktrees/ticket-2'
        self.serve(agents=[self.agent('builder-1', 'w1:p5', self.worktree), self.agent('builder-2', 'w1:p6', other)])
        self.assertEqual(self.check(), [self.live('builder-1', 'w1:p5', self.worktree),
                                        self.live('builder-2', 'w1:p6', other)])
        decision = self.stop()
        self.assertEqual(decision['decision'], 'block')
        self.assertIn(f"- {self.live('builder-1', 'w1:p5', self.worktree)}\n", decision['reason'])
        self.register('w1:p5', 'ticket-1/1')
        self.register('builder-2', 'ticket-2/1')
        self.assertEqual(self.check(), [])

    def test_a_live_agent_registered_by_any_host_session_is_accounted_for(self):
        # A live-agent gap is an agent nobody registered, so a registration from any session clears it; only a launch
        # the orchestrator itself logged is scoped to its session. Probes: the same pane's restarted session, and a
        # second orchestrator's worker in the same workspace.
        other = self.repo / '.worktrees/ticket-2'
        other.mkdir()
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', session='host-1')
        self.register('builder-1', 'ticket-1/1', session='host-1')
        self.launch('herdr agent start builder-2 --kind codex --pane w1:p6', pane='w1:p9', session='host-2')
        self.register('builder-2', 'ticket-2/1', pane='w1:p9', worktree=other, session='host-2')
        self.serve(agents=[self.agent('builder-1', 'w1:p5', self.worktree), self.agent('builder-2', 'w1:p6', other)])
        self.assertEqual(self.check(session='host-2'), [])
        self.assertEqual(self.check(session='host-1'), [])
        self.assertEqual(self.check(), [])

    def test_only_other_live_agents_in_the_orchestrators_workspace_and_worktrees_count(self):
        # Rule 3: other workspaces, the orchestrator's own pane and agents outside .worktrees/ are not its workers; a
        # session outside Herdr has no workspace to check; a logged launch that is still live is named once.
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5')
        self.serve(agents=[self.agent('elsewhere-1', 'w2:p5', self.worktree, workspace='w2'),
                           self.agent('orchestrator', 'w1:p1', self.worktree),
                           self.agent('e2e-1', 'w1:p7', self.repo),
                           self.agent('builder-1', 'w1:p5', self.worktree)])
        self.assertEqual(self.check(), [self.gap('builder-1', 'w1:p5')])
        # Outside Herdr only the launch host-1 logged is named, not the workspace's live agents.
        self.assertEqual(self.check(pane=None, session='host-1'), [self.gap('builder-1', 'w1:p5')])

    def test_a_live_agent_another_orchestrator_launched_holds_only_that_orchestrator(self):
        # Rule (sessions sharing a folder): an agent whose launch another session logged is that session's worker, not
        # a sibling of every orchestrator in the Herdr workspace.
        self.launch('herdr agent start panel-1 --kind codex --pane w1:p5', pane='w1:p2', session='host-2')
        self.serve(agents=[self.agent('panel-1', 'w1:p5', self.worktree)])
        self.assertEqual(self.check(session='host-1'), [])
        self.assertEqual(self.check(pane='w1:p2', session='host-2'), [self.gap('panel-1', 'w1:p5')])
        # Its orchestrator dismissing it hands it to nobody else.
        self.assertEqual(self.dismiss('--pane', 'w1:p5', '--session', 'host-2', '--reason', 'a demo pane',
                                      pane='w1:p2').returncode, 0)
        self.assertEqual(self.check(session='host-1'), [])

    def test_a_name_another_session_once_launched_does_not_hide_a_new_agent_in_another_pane(self):
        # Rule: another session's launch identifies its agent by pane, which a running Herdr server never reuses; an agent
        # name may be.
        self.launch('herdr agent start builder --kind codex --pane w1:p5', pane='w1:p2', session='host-2')
        self.serve(agents=[self.agent('builder', 'w1:p9', self.worktree)])
        self.assertEqual(self.check(session='host-1'), [self.live('builder', 'w1:p9', self.worktree)])

    def test_a_row_that_cannot_be_read_hides_no_gap_of_the_sessions_own_workers(self):
        # Rule: a broken row of a shared run state is left out; this session's own workers are still checked.
        self.live_attempt('ticket-1/1', 'w1:p1', 'host-1')
        db = sqlite3.connect(self.state)
        db.execute('INSERT INTO attempts VALUES (?, ?)', ('zz/1', '{not json'))
        db.commit()
        db.close()
        self.assertEqual(self.check(session='host-1'), [f'{self.state}: ticket-1/1: no armed wait'])

    def test_a_state_that_cannot_be_read_is_named_only_to_the_sessions_it_can_be_attributed_to(self):
        # An unreadable state hides its owners' gaps, so it holds a session whose binding sits beside
        # it or whose pane or host session its bytes still record, however recent; any other session is not held.
        self.live_attempt('ticket-1/1', 'w1:p1', 'host-1')
        db = sqlite3.connect(self.state)
        db.execute('DROP TABLE events')
        db.commit()
        db.close()
        unreadable = self.check(session='host-1')
        self.assertEqual(len(unreadable), 1, unreadable)
        self.assertRegex(unreadable[0], rf'^{re.escape(str(self.state))}: cannot be read \(.+\); fix or remove it$')
        self.assertEqual(self.check(pane='w1:p2', session='host-2'), [])
        self.state.write_bytes(b'not a database')
        self.assertEqual(self.check(pane='w1:p2', session='host-2'), [])
        self.state.with_name('orchestrator.json').write_text(json.dumps({'pane': None, 'sessions': ['host-2']}))
        self.assertRegex(self.check(pane='w1:p2', session='host-2')[0], 'cannot be read')
        self.assertEqual(self.check(pane='w1:p3', session='host-3'), [])
        self.state.with_name('orchestrator.json').unlink()
        self.state.write_bytes(b'not a database ' + b'"orchestrator": "w1:p1"')
        self.assertRegex(self.check(session='host-1')[0], 'cannot be read')

    def test_a_state_that_cannot_be_read_holds_every_stop_with_the_retry_advice(self):
        self.live_attempt('ticket-1/1', 'w1:p1', 'host-1')
        self.state.write_bytes(b'not a database')
        self.state.with_name('orchestrator.json').write_text(json.dumps({'pane': None, 'sessions': ['host-1']}))
        self.held_every_stop_with_retry_advice('host-1')

    def test_a_launch_is_cleared_by_its_hosts_registration_under_an_inherited_outer_session(self):
        # Rule: the attempt counts every host session its registrar exported, for launches as for its gaps.
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', session='codex-inner')
        self.lifecycle('register', 'ticket-1/1', 'w1:p1',
                       env={'CLAUDE_CODE_SESSION_ID': 'claude-outer', 'CODEX_SESSION_ID': 'codex-inner'},
                       assignment='ticket-1', repo=str(self.repo), worktree=str(self.worktree), head='head-1',
                       execution=str(self.execution), runtime='claude', worker='builder-1', native_session='native-1',
                       owned=True, packet=str(support.assignment_file(self.execution.parent, 'ticket')))
        self.lifecycle('startup', 'ticket-1/1', 'w1:p1', native=str(self.native('ticket-1/1')))
        self.assertEqual(self.check(session='codex-inner'), [])

    def write_rows(self, *rows, events=True):
        """A run state of hand-written attempt rows, recent, with no orchestrator binding."""
        support.write_attempts(self.state, rows, events)

    def ownerless(self, attempt='e/1', **fields):
        """A live attempt with no recorded pane or host session and no wait."""
        return support.attempt_row(self.repo, attempt=attempt, assignment='e/01', submitted=True, **fields)

    def test_a_malformed_session_list_breaks_no_other_sessions_check(self):
        self.write_rows(dict(self.ownerless(), session='host-A', sessions=42))
        self.assertEqual(self.check(pane='w1:p2', session='host-B'), [])

    def test_an_unreadable_ownerless_state_with_herdr_placement_holds_no_one(self):
        # Rule: a Herdr server's session name in a row is no host session; recording no owner, the state is attributed
        # to no one, so it is named to no session.
        self.write_rows(self.ownerless(herdr={'session': 'default', 'workspace_id': 'w1', 'tab_id': 'w1:t5'}),
                        events=False)
        self.assertEqual(self.check(pane='w1:p2', session='host-A'), [])

    def test_a_row_recording_neither_session_nor_pane_holds_no_session(self):
        # Rule: the lifecycle refuses to register without a host session or Herdr pane, so a row that records neither
        # is nobody's worker: not held by a recent state's pane, a session, or the session bound to its workstream.
        self.write_rows(self.ownerless())
        everyone = (('w1:p2', 'host-B'), (None, 'host-3'), (None, None))
        for pane, session in everyone:
            self.assertEqual(self.check(pane=pane, session=session), [], (pane, session))
        support.ticket_file(self.repo, 'workstream/01', touches='t01')
        self.bind(pane=None, slug='workstream', CLAUDE_CODE_SESSION_ID='host-3')
        for pane, session in everyone:
            self.assertEqual(self.check(pane=pane, session=session), [], (pane, session))

    def live_attempt(self, attempt, pane, session):
        self.register(f'builder-{attempt[7]}', attempt, pane=pane, session=session)
        self.lifecycle('startup', attempt, pane, native=str(self.native(attempt)))
        self.lifecycle('submitted', attempt, pane, evidence=['native.jsonl:2:accepted prompt'])

    def test_a_worker_registered_by_a_host_started_inside_another_holds_the_inner_host(self):
        # Rule: only the session that registered a worker is held for its lifecycle gaps, in Herdr or outside it; a host
        # started in another host's shell inherits the outer session ID, and the worker still holds the inner one.
        self.lifecycle('register', 'ticket-1/1', None,
                       env={'CLAUDE_CODE_SESSION_ID': 'claude-outer', 'CODEX_SESSION_ID': 'codex-inner'},
                       assignment='ticket-1', repo=str(self.repo), worktree=str(self.worktree), head='head-1',
                       execution=str(self.execution), runtime='claude', worker='builder-1', native_session='native-1',
                       owned=True, packet=str(support.assignment_file(self.execution.parent, 'ticket')))
        self.lifecycle('startup', 'ticket-1/1', None, native=str(self.native('ticket-1/1')))
        self.lifecycle('submitted', 'ticket-1/1', None, evidence=['native.jsonl:2:accepted prompt'])
        self.assertEqual(self.check(pane=None, session='codex-inner'), [f'{self.state}: ticket-1/1: no armed wait'])
        self.assertEqual(self.check(pane=None, session='host-2'), [])
        self.assertEqual(self.check(pane='w1:p2', session='host-2'), [])  # Another session in another pane, too.

    def test_an_unmarked_worker_in_its_registered_worktree_is_not_held_for_the_runs_lifecycle_gaps(self):
        # A session that registered no attempt is not held for the run's lifecycle gaps, wherever its cwd. Probe: a
        # native worker in its registered worktree, outside Herdr, unmarked.
        sibling = self.repo / '.worktrees/ticket-2'
        sibling.mkdir()
        for attempt, worktree in (('ticket-1/1', self.worktree), ('ticket-2/1', sibling)):
            self.register(f'builder-{attempt[7]}', attempt, worktree=worktree)
            self.lifecycle('startup', attempt, native=str(self.native(attempt)))
            self.lifecycle('submitted', attempt, evidence=['native.jsonl:2:accepted prompt'])
        self.assertEqual(self.check(cwd=self.worktree, pane=None, session='native-child'), [])
        self.assertEqual(self.check(session='host-1'),
                         [f'{self.state}: ticket-1/1: no armed wait', f'{self.state}: ticket-2/1: no armed wait'])

    def test_a_marked_worker_answers_for_its_own_launches_but_not_its_siblings_wherever_it_runs(self):
        # Rule 4: ZLOOP_WORKER skips only the live-sibling scan. Each marked session (in its worktree, at the
        # checkout root, in its orchestrator's inherited pane, outside Herdr) is held for the helper it launched,
        # even after the helper's pane closed (probe H), and never for its siblings or its orchestrator's launches.
        sibling, marked = self.repo / '.worktrees/ticket-2', {'ZLOOP_WORKER': 'workstream/ticket-1'}
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', session='coord-1')
        workers = (('w1:p5', 'builder-session', self.worktree), ('w1:p7', 'other-session', self.repo),
                   ('w1:p1', 'worker-1', self.worktree), (None, 'worker-2', self.repo))
        for pane, session, cwd in workers:
            self.launch('herdr agent start helper-1 --kind codex --pane w1:p8', cwd=cwd, pane=pane, session=session,
                        env=marked)
        self.serve(agents=[self.agent('builder-1', 'w1:p5', self.worktree), self.agent('builder-2', 'w1:p6', sibling)])
        for pane, session, cwd in workers:
            self.assertEqual(self.check(cwd=cwd, pane=pane, session=session, env=marked),
                             [self.gap('helper-1', 'w1:p8')], (pane, session))
        self.assertEqual(self.check(session='coord-1'), [self.gap('builder-1', 'w1:p5'),
                                                         self.live('builder-2', 'w1:p6', sibling)])
        if shutil.which('node'):  # Pi's settle check inherits the marker from its process environment.
            self.assertIsNone(self.pi("""
console.log(JSON.stringify((await handlers.agent_before_settle(
  { type: 'agent_before_settle', outcome: 'completed', entries: [], continue: false }, ctx)) ?? null));
""", pane='w1:p5', env=marked))

    def test_an_unmarked_session_in_a_reused_or_once_registered_pane_is_still_held(self):
        # Rule 4: pane history says nothing about who runs there now. A launch into another Herdr
        # server's w1:p1, an old run's attempt for w1:p1 and a dismissed failed launch into w1:p7 leave the
        # orchestrators now in those panes held for their own unregistered launches and live agents.
        self.launch('herdr --session s2 agent start remote-1 --kind codex --pane w1:p1', pane=None, session='host-9')
        self.state = self.repo / '.scratch/old-run/reports/workers.sqlite'
        self.state.parent.mkdir(parents=True)
        self.register('w1:p1', 'old-1/1', pane='w1:p0')
        self.launch('herdr agent start builder-0 --kind codex --pane w1:p7', session='coord-1')
        self.assertEqual(self.dismiss('--pane', 'w1:p7', '--session', 'coord-1', '--reason', 'failed at trust dialog',
                                      pane='w1:p1').returncode, 0)
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', session='host-1')
        self.launch('herdr agent start builder-3 --kind codex --pane w1:p9', pane='w1:p7', session='coord-7')
        self.serve(agents=[self.agent('builder-2', 'w1:p6', self.worktree)])
        live = self.live('builder-2', 'w1:p6', self.worktree)
        self.assertEqual(self.check(session='host-1'), [self.gap('builder-1', 'w1:p5'), live])
        self.assertEqual(self.check(pane='w1:p7', session='coord-7'), [self.gap('builder-3', 'w1:p9'), live])

    @unittest.skipUnless(shutil.which('node'), 'Node.js runs the Pi extension')
    def test_a_pi_subagents_child_skips_the_settle_check_but_a_forked_orchestrator_does_not(self):
        # Third review 1 (probe G): pi-subagents hosts background children in a runner process marked
        # PI_SUBAGENT_CHILD=1, where they load ambient extensions such as this one; a child does not stop for its
        # orchestrator's gaps, and its own launches stay its own. /fork also sets the header's parentSession, so a
        # forked orchestrator, without the runner's marker, is still checked.
        sibling = self.repo / '.worktrees/ticket-2'
        sibling.mkdir()
        self.register('builder-1', 'ticket-1/1')
        self.lifecycle('startup', native=str(self.native('ticket-1/1')))
        self.lifecycle('submitted', evidence=['native.jsonl:2:accepted prompt'])
        self.serve(agents=[self.agent('builder-2', 'w1:p6', sibling)])
        settle = """
const forked = { ...ctx, sessionManager: { getSessionId: () => 'pi-2', getHeader: () => ({ parentSession: '/s.jsonl' }) } };
const child = { ...forked, cwd: %s, sessionManager: { getSessionId: () => 'child-1' } };
const use = process.env.PI_SUBAGENT_CHILD === '1' ? child : forked;
await handlers.tool_call({ type: 'tool_call', toolCallId: '1', toolName: 'bash',
  input: { command: 'herdr agent start helper-9 --kind codex --pane w1:p9' } }, use);
console.log(JSON.stringify((await handlers.agent_before_settle(
  { type: 'agent_before_settle', outcome: 'completed', entries: [], continue: false }, use)) ?? null));
""" % json.dumps(str(self.worktree))
        self.assertIsNone(self.pi(settle, pane='w1:p1', env={'PI_SUBAGENT_CHILD': '1', 'PI_SUBAGENT_RUNNER_PID': '1'}))
        self.assertEqual(self.logged()[-1]['orchestrator'], {'pane': 'w1:p1', 'session': 'child-1'})
        forked = self.pi(settle, pane='w1:p1')
        self.assertTrue(forked['continue'])
        self.assertIn(f'{self.state}: ticket-1/1: no armed wait', forked['entries'][0]['content'])

    def test_a_marked_worker_of_a_orchestrator_in_another_checkout_is_not_held(self):
        # Rule 4: the orchestrator in this checkout launched and registered both workers in another
        # checkout's worktrees; neither worker has a launch or attempt there, but the marker exempts them.
        other = Path(self.tmp.name).resolve() / 'other'
        subprocess.run(['git', 'init', '-q', str(other)], check=True)
        first, second = other / '.worktrees/t1', other / '.worktrees/t2'
        first.mkdir(parents=True)
        second.mkdir(parents=True)
        self.serve(panes={'default': {'w1:p5': {'pane_id': 'w1:p5', 'cwd': str(first)},
                                      'w1:p6': {'pane_id': 'w1:p6', 'cwd': str(second)}}})
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5; '
                    'herdr agent start builder-2 --kind codex --pane w1:p6')
        self.register('w1:p5', 'ticket-1/1')
        self.register('w1:p6', 'ticket-2/1')
        self.serve(agents=[self.agent('builder-1', 'w1:p5', first), self.agent('builder-2', 'w1:p6', second)])
        self.assertEqual(self.check(cwd=first, pane='w1:p5', session='worker-session',
                                    env={'ZLOOP_WORKER': 'workstream/ticket-1'}), [])
        self.assertEqual(self.check(session='host-1'), [])

    def test_a_orchestrator_inside_a_worktree_is_still_held(self):
        # Rule 4: an unmarked session is an orchestrator wherever it works, so cd'ing into .worktrees/ keeps both checks.
        inside = self.repo / '.worktrees/coord'
        inside.mkdir()
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5', cwd=inside)
        self.launch('herdr agent start builder-3 --kind codex --pane w1:p9', cwd=inside, pane=None, session='host-2')
        self.serve(agents=[self.agent('builder-2', 'w1:p6', self.worktree)])
        self.assertEqual(self.check(cwd=inside, session='host-1'), [self.gap('builder-1', 'w1:p5'),
                                                                    self.live('builder-2', 'w1:p6', self.worktree)])
        self.assertEqual(self.check(cwd=inside, pane=None, session='host-2'), [self.gap('builder-3', 'w1:p9')])

    def test_a_herdr_failure_or_timeout_is_a_named_gap_that_holds_once(self):
        # Rule 5: a check that cannot run is a named gap, never a pass, and Stop is still held only once.
        self.serve(fail='connection refused')
        gap = ('could not check Herdr workers: herdr agent list exited 1: '
               '{"error": {"code": "server_unavailable", "message": "connection refused"}}')
        self.assertEqual(self.check(), [gap])
        decision = self.stop()
        self.assertEqual(decision['decision'], 'block')
        self.assertIn(f'- {gap}\n', decision['reason'])
        self.assertIn('gave up holding the stop after 1 hold', self.stop(active=True)['systemMessage'])  # Held once.
        self.assertIsNone(self.stop(env={'ZLOOP_YIELD_HOOK': 'off'}))
        # A session outside Herdr has no workspace to check, so a broken Herdr is no gap there.
        self.assertEqual(self.check(pane=None, session='host-1'), [])
        self.serve(hang=True)
        [gap] = self.check()
        self.assertRegex(gap, r"^could not check Herdr workers: Herdr did not answer agent list within 5 s$")

    def test_a_check_that_could_not_run_advises_a_retry_not_registering_or_dismissing(self):
        # Registering or dismissing cannot clear an unreachable Herdr; a retry or the hook switch can.
        self.serve(fail='connection refused')
        reason = self.stop()['reason']
        self.assertIn('A check that could not run clears when its named cause is fixed: fix it, then retry the stop.', reason)
        self.assertIn('ZLOOP_YIELD_HOOK=off', reason)
        self.assertNotIn('Register each launched worker', reason)
        self.assertNotIn('herdr_launch.py dismiss', reason)
        # With a real worker gap beside it, the worker advice stays.
        self.launch('herdr agent start builder-1 --kind codex --pane w1:p5')
        reason = self.stop(active=False)['reason']
        self.assertIn('Register each launched worker', reason)
        self.assertIn('ZLOOP_YIELD_HOOK=off', reason)

    def test_a_git_failure_is_a_named_gap_not_a_pass(self):
        # Rule 5: when git cannot name the session's checkout the gate says so; outside any repository is no checkout.
        broken = Path(self.tmp.name) / 'broken-git'
        broken.mkdir()
        (broken / 'git').write_text('#!/bin/sh\necho "fatal: unable to read index" >&2\nexit 128\n')
        (broken / 'git').chmod(0o700)
        env = {'PATH': f"{broken}{os.pathsep}{self.env()['PATH']}"}
        gap = 'could not check workers: git rev-parse exited 128: fatal: unable to read index'
        self.assertEqual(self.check(env=env), [gap])
        self.assertIn(f'- {gap}\n', self.stop(env=env)['reason'])
        self.assertNotIn('decision', self.stop(env=env, active=True))  # Held once.
        outside = Path(self.tmp.name) / 'elsewhere'
        outside.mkdir()
        self.assertEqual(self.check(cwd=outside), [])

    @unittest.skipUnless(shutil.which('node'), 'Node.js runs the Pi extension')
    def test_pi_surfaces_a_check_that_could_not_run_and_continues_once(self):
        # Rule 5 on Pi: when the yield gate itself cannot run, the settle hook names the failure and holds once, however
        # often it settles after.
        broken = Path(self.tmp.name) / 'broken-python'
        broken.mkdir()
        (broken / 'python3').write_text('#!/bin/sh\necho "python3: simulated crash" >&2\nexit 1\n')
        (broken / 'python3').chmod(0o700)
        first, repeated, third = self.pi("""
const settle = async () => (await handlers.agent_before_settle(
  { type: 'agent_before_settle', outcome: 'completed', entries: [], continue: false }, ctx)) ?? null;
console.log(JSON.stringify([await settle(), await settle(), await settle()]));
""", pane='w1:p1', env={'PATH': f"{broken}{os.pathsep}{self.env()['PATH']}"})
        self.assertTrue(first['continue'])
        self.assertRegex(first['entries'][0]['content'],
                         r'\n- could not check workers: Command failed: python3 \S+/hooks/yield_gate\.py stop .+ pi-1\n'
                         r'python3: simulated crash\n')
        self.assertIn('retry the stop', first['entries'][0]['content'])
        self.assertIn('ZLOOP_YIELD_HOOK=off', first['entries'][0]['content'])
        self.assertNotIn('Register each launched worker', first['entries'][0]['content'])
        self.assertIsNone(repeated)
        self.assertIsNone(third)


class DeliveryHold(GateRepo):
    """Dispatch binds the session that orchestrates a workstream; that session alone is held when it stops with the
    workstream's delivery failing under autofix. The fixture: every ticket done, a repair committed after review left
    review_head stale, and E2E never ran."""

    def setUp(self):
        super().setUp()
        self.git('commit', '-q', '--allow-empty', '-m', 'start')
        self.start = self.git('rev-parse', 'HEAD')
        self.git('switch', '-q', '-c', 'feat/fix')
        self.git('commit', '-q', '--allow-empty', '-m', 'reviewed work')
        self.reviewed = self.git('rev-parse', 'HEAD')
        self.git('commit', '-q', '--allow-empty', '-m', 'repair after review')
        self.head = self.git('rev-parse', 'HEAD')
        self.git('switch', '-q', '-')
        self.ticket('01', 'done')
        self.report = self.repo / '.scratch/fix/reports/spec-review.md'
        self.report.parent.mkdir(parents=True)
        (self.repo / '.scratch/crew.md').write_text('# Crew\n- fix: builder\n')
        (self.repo / '.scratch/fix/reports/dispatch.md').write_text('## Candidate ADRs\n\nNone: a fixture fix.\n')
        self.review()
        support.collected_attempt(self.repo, 'fix', 'readiness/fix', self.report, job='readiness', head=self.start)

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def ticket(self, number, status):
        support.ticket_file(self.repo, f'fix/{number}', status, touches=f't{number}')

    def review(self, delivered=False, **fields):
        """The review report's front matter: by default clean at the stale review_head with E2E not run, or current
        and passed when `delivered`; `fields` replace values, and a None value leaves the field out."""
        head = self.head if delivered else self.reviewed
        self.rounds = n = getattr(self, 'rounds', 0) + 1
        recorded = dict(dict(autofix='true', blocker='none', review_status='clean', documentation_status='passed',
                             review_head=head, review_base=self.start, review_diff_base=self.start,
                             e2e_status='passed' if delivered else 'not-run',
                             e2e_head=self.head if delivered else 'none',
                             review_by=f'review/fix/{n}', e2e_by=f'e2e/fix/{n}' if delivered else 'none'), **fields)
        self.report.write_text('---\n' + ''.join(f'{key}: {value}\n' for key, value in recorded.items()
                                                 if value is not None) + '---\n')
        # The reviewer and the E2E worker returned this report, as collected attempts.
        for key, job, at in (('review_by', 'diff-review', head), ('e2e_by', 'e2e-gate', recorded['e2e_head'])):
            if str(recorded.get(key)).startswith(('review/fix/', 'e2e/fix/')):
                support.collected_attempt(self.repo, 'fix', recorded[key], self.report, job=job, head=at)

    def gap(self):
        return (f'fix: delivery incomplete under autofix: e2e_status: not-run (needs passed); e2e_by: none names no '
                f'worker run; review_head: {self.reviewed} is stale against feat/fix head {self.head}, so have that '
                f'head reviewed, as the review levels say, and name its reviewer attempts in review_by; e2e_head: none is stale against '
                f'feat/fix head {self.head}, so name in e2e_by a passing E2E run at that head, rerunning only the checks '
                f'the commits since the last run can affect. Continue the autofix handoff '
                f'({ROOT}/skills/dispatch/handoff.md) until `python3 {ROOT}/scripts/next_tickets.py --repo {self.repo} '
                f'fix --delivery` passes, or record `blocker: <reason>` in {self.report}')

    def test_the_bound_orchestrator_stopping_with_delivery_failing_under_autofix_is_held(self):
        # Rules 3 and 4: dispatch bound this Herdr pane. Its stop is held on Claude and Codex, also once already continued, naming the
        # failing fields and the command to continue; the hook's off switch still disables it; delivered, nothing holds it.
        self.bind(pane='w1:p1')
        self.assertEqual(self.check(pane='w1:p1'), [self.gap()])
        for host in ('claude', 'codex'):
            decision = self.stop(pane='w1:p1', host=host, session=host)
            self.assertEqual(decision['decision'], 'block')
            # A delivery-only hold carries its gap and command, without the worker-registration advice.
            self.assertEqual(decision['reason'], f'Stopping now leaves these gaps:\n- {self.gap()}\n')
            self.assertEqual(self.stop(pane='w1:p1', host=host, session=host, active=True)['decision'], 'block')
        self.assertIsNone(self.stop(pane='w1:p1', env={'ZLOOP_YIELD_HOOK': 'off'}))
        # Its criteria are not its stop's to demand: some only the PR's checks can prove.
        support.run_card(self.repo / '.scratch/fix/autopilot.md', phase='pr', session='other')
        self.review(delivered=True)
        self.assertEqual(self.check(pane='w1:p1'), [])

    def test_one_stop_reads_the_checkout_layout_and_the_branch_list_once(self):
        # Rule: one stop is one snapshot, as one board command is: however many of its checks ask, it reads the Git
        # common directory of a checkout once and lists the branches once. Outside a stop each call reads afresh,
        # the board it loaded included.
        self.bind(pane='w1:p1')
        gate = support.load_script(HOOK)
        with patch.dict(os.environ, self.env('w1:p1'), clear=True), \
                patch.object(sys, 'argv', ['yield_gate.py', 'stop', str(self.repo)]), \
                patch.object(subprocess, 'run', wraps=subprocess.run) as run, patch('builtins.print') as printed:
            gate.main()
            commands = [call.args[0] for call in run.call_args_list if call.args[0][0] == 'git']
            self.assertEqual(json.loads(printed.call_args.args[0])['missing'], [self.gap()])
            self.assertEqual(sum('--git-common-dir' in command for command in commands), 1, commands)
            self.assertEqual(sum('for-each-ref' in command for command in commands), 1, commands)
            self.assertIsNone(gate.script('next_tickets').BRANCH_NAMES)
            run.reset_mock()
            gate.main_checkout(self.repo)
            gate.main_checkout(self.repo)
            self.assertEqual(run.call_count, 2)

    def test_nested_one_stop_restores_previous_stop_and_board_cache(self):
        # Issue #51: nesting one_stop() must not wipe the outer STOP or raise TypeError in the outer finally, and must
        # restore the outer board target (ROOT, ISSUES, BRANCH_NAMES) across arbitrary nesting depths.
        gate = support.load_script(HOOK)
        inner_repo = Path(self.tmp.name).resolve() / 'inner'
        inner_repo.mkdir()
        self.assertIsNone(gate.STOP)
        with gate.one_stop():
            outer_stop = gate.STOP
            gate.main_checkout(self.repo)
            board = gate.pointed(self.repo)
            self.assertEqual((board.ROOT, board.ISSUES), (self.repo, self.repo / '.scratch'))
            self.assertIs(board.BRANCH_NAMES, outer_stop['branches'])
            with gate.one_stop():
                inner_stop = gate.STOP
                self.assertIsNot(inner_stop, outer_stop)
                gate.pointed(inner_repo)
                self.assertEqual((board.ROOT, board.ISSUES), (inner_repo, inner_repo / '.scratch'))
                self.assertIs(board.BRANCH_NAMES, inner_stop['branches'])
            self.assertIs(gate.STOP, outer_stop)
            self.assertEqual((board.ROOT, board.ISSUES), (self.repo, self.repo / '.scratch'))
            self.assertIs(board.BRANCH_NAMES, outer_stop['branches'])

            # Three-level nesting where the middle stop never points the board still restores outer board state.
            with gate.one_stop():
                middle_stop = gate.STOP
                with gate.one_stop():
                    gate.pointed(inner_repo)
                    self.assertEqual((board.ROOT, board.ISSUES), (inner_repo, inner_repo / '.scratch'))
                self.assertIs(gate.STOP, middle_stop)
                self.assertEqual((board.ROOT, board.ISSUES), (self.repo, self.repo / '.scratch'))
                self.assertIs(board.BRANCH_NAMES, outer_stop['branches'])
            self.assertIs(gate.STOP, outer_stop)
            self.assertEqual((board.ROOT, board.ISSUES), (self.repo, self.repo / '.scratch'))
            self.assertIs(board.BRANCH_NAMES, outer_stop['branches'])
        self.assertIsNone(gate.STOP)
        self.assertIsNone(board.BRANCH_NAMES)

        # When only the inner stop points the board, exiting it clears BRANCH_NAMES so outer exit leaves none behind.
        with gate.one_stop():
            outer_stop = gate.STOP
            with gate.one_stop():
                gate.pointed(inner_repo)
                self.assertIsNotNone(board.BRANCH_NAMES)
            self.assertIs(gate.STOP, outer_stop)
            self.assertIsNone(board.BRANCH_NAMES)
        self.assertIsNone(gate.STOP)
        self.assertIsNone(board.BRANCH_NAMES)

        # An exception raised inside a nested stop still propagates without being masked by TypeError.
        with self.assertRaisesRegex(RuntimeError, 'inner failure'):
            with gate.one_stop():
                gate.pointed(self.repo)
                with gate.one_stop():
                    gate.pointed(inner_repo)
                    raise RuntimeError('inner failure')
        self.assertIsNone(gate.STOP)
        self.assertIsNone(board.BRANCH_NAMES)

    def test_the_autofix_hold_names_the_problems_the_board_finds_in_its_workstream(self):
        self.bind(pane='w1:p1')
        self.review(delivered=True)
        self.ticket('01', 'done')
        path = self.repo / '.scratch/fix/issues/01-task.md'
        path.write_text(re.sub(r'accepted.*\n', '', path.read_text()))
        self.assertEqual(self.check(pane='w1:p1'), [self.held(
            'fix', 'fix/01: status done with no acceptance; accept it with --accept fix/01, or --accept fix/01 --delivered-by'
                   ' <url> for a merged PR or successful CI run')])

    def test_a_workstream_the_card_and_the_autofix_binding_both_hold_is_named_once(self):
        self.bind(pane='w1:p1', autofix=True, CLAUDE_CODE_SESSION_ID='host-1')
        card = support.run_card(self.repo / '.scratch/fix/autopilot.md', phase='pr', terminal='merged', evidence='merged',
                                **{'publish-probe': 'ok 2026-11-27T09:00:00Z acme/widgets'})
        gaps = self.check(pane='w1:p1', session='host-1')
        self.assertEqual(len(gaps), 1, gaps)
        self.assertTrue(gaps[0].startswith(f"{card}: this session's autopilot run records `terminal: merged` while its "
                                           'workstream is not delivered: '), gaps)
        self.assertIn('e2e_status: not-run (needs passed)', gaps[0])

    def test_outside_herdr_the_session_id_each_host_exports_binds_the_orchestrator(self):
        # Rule 3: Claude Code, Codex and Pi export their session ID to the orchestrator's shell; the binding records
        # it, and the stop check holds the session the host then reports, and no other.
        for variable, host in (('CLAUDE_CODE_SESSION_ID', 'claude'), ('CODEX_SESSION_ID', 'codex'),
                               ('PI_SESSION_ID', None)):
            self.bind(pane=None, take_over=True, **{variable: f'{variable}-1'})  # Each host takes the workstream over.
            self.assertEqual(self.check(pane=None, session=f'{variable}-1'), [self.gap()], variable)
            self.assertEqual(self.check(pane=None, session='other-1'), [], variable)
            if host:
                self.assertEqual(self.stop(pane=None, session=f'{variable}-1', host=host)['decision'], 'block')
                self.assertIsNone(self.stop(pane=None, session='other-1', host=host))

    def test_a_codex_orchestrator_bound_under_a_stale_herdr_pane_is_held_by_its_session(self):
        # Rule: a binding that recorded a stale pane (the app-server's w1:p17) beside the right CODEX_SESSION_ID holds
        # that session in whatever pane it reports, and no other session in the stale pane.
        self.bind(pane='w1:p17', CODEX_SESSION_ID='codex-1')
        self.assertEqual(self.check(pane='w2:p1', session='codex-1'), [self.gap()])
        self.assertEqual(self.check(pane=None, session='codex-1'), [self.gap()])
        self.assertEqual(self.stop(pane='w2:p1', session='codex-1', host='codex')['decision'], 'block')
        self.assertEqual(self.check(pane='w1:p17', session='codex-2'), [])
        self.assertIsNone(self.stop(pane='w1:p17', session='codex-2', host='codex'))

    def test_a_orchestrator_with_no_identity_is_refused(self):
        # Outside Herdr, on a host that exports no session ID, nothing can match a stopping session, so the
        # binding refuses, saying the stop hold cannot bind, and records nothing.
        refused = self.bind(pane=None, code=1)
        self.assertEqual(refused.stderr, 'no Herdr pane (HERDR_PANE_ID) or host session ID (CLAUDE_CODE_SESSION_ID, '
                                         'CODEX_SESSION_ID, PI_SESSION_ID, OPENCODE_SESSION_ID, '
                                         'ANTIGRAVITY_CONVERSATION_ID) here: the stop hold cannot bind this session\n')
        self.assertFalse((self.repo / '.scratch/fix/reports/orchestrator.json').exists())

    def test_no_other_session_is_held(self):
        # Rule 4: when the binding and the stopping session both know a host session, it alone decides, so the
        # bound pane now running another conversation (or a restarted Herdr's reused pane ID) is not held, while the
        # same host session in another pane is; with no session on one side the pane decides.
        self.bind(pane='w1:p1', CLAUDE_CODE_SESSION_ID='host-1')
        for pane, session in (('w1:p1', 'host-1'), ('w1:p1', None), ('w1:p9', 'host-1')):
            self.assertEqual(self.check(pane=pane, session=session), [self.gap()], (pane, session))
        for pane, session in (('w1:p1', 'host-2'), ('w1:p9', None), (None, 'host-2')):
            self.assertEqual(self.check(pane=pane, session=session), [], (pane, session))

    def test_another_workstreams_ticket_the_board_refuses_holds_no_orchestrator(self):
        # Sessions share the checkout, so another workstream's malformed or unreadable ticket holds no orchestrator for
        # a file not its own; its own still holds it, named.
        self.bind(pane='w1:p1')
        other = self.repo / '.scratch/other/issues'
        other.mkdir(parents=True)
        support.ticket_file(self.repo, 'other/one', path=other / '01-task.md')
        (other / '02-task.md').write_bytes(b'---\nticket: other/02\nstatus: \xff\n---\n')
        self.assertEqual(self.check(pane='w1:p1'), [self.gap()])
        self.review(delivered=True)
        self.assertEqual(self.check(pane='w1:p1'), [])
        own = self.repo / '.scratch/fix/issues/02-task.md'
        own.write_text('---\nticket: fix/two\nstatus: done\nblocked_by: []\ntouches: []\ndevices: []\n---\n')
        self.assertEqual(self.check(pane='w1:p1'), [self.held(
            'fix', f"it cannot be checked: {own}: invalid ticket id 'fix/two'")])

    def test_a_local_review_is_delivery_evidence_only_while_the_router_finds_no_reviewer(self):
        # --delivery and the stop check ask the router again: a local review with a no_route record is delivery evidence
        # only while the router still finds no reviewer.
        home = Path(self.tmp.name) / 'home'
        home.mkdir()
        env = {'HOME': str(home)}
        self.bind(pane='w1:p1', autofix=True)
        support.ticket_file(self.repo, 'fix/01', 'done', touches='t01')
        self.review(delivered=True, review_by='local')
        record = self.report.with_name('review.json')
        record.write_text(json.dumps({'route': {'status': 'no_route', 'reason': 'inline by order'}, 'host': 'codex',
                                      'report': str(self.report)}))
        routed = ('review_by: local, but the router now routes diff-review from codex to a codex native subagent: launch '
                  'that reviewer and name its attempt in review_by')
        gaps = self.check(pane='w1:p1', env=env)
        self.assertEqual(len(gaps), 1)
        self.assertIn(routed, gaps[0])
        delivery = support.run_cli(TICKETS, '--repo', str(self.repo), 'fix', '--delivery', env=self.env(None, **env))
        self.assertEqual(delivery.returncode, 1, delivery.stdout + delivery.stderr)
        self.assertIn(routed, delivery.stdout + delivery.stderr)
        config = self.repo / '.zloop/executors.json'
        config.parent.mkdir()
        config.write_text(json.dumps(NO_CODEX_REVIEWER))
        self.assertEqual(self.check(pane='w1:p1', env=env), [])
        delivery = support.run_cli(TICKETS, '--repo', str(self.repo), 'fix', '--delivery', env=self.env(None, **env))
        self.assertEqual(delivery.returncode, 0, delivery.stderr)

    def test_delivery_takes_no_route_from_the_router_exit_status_not_its_wording(self):
        old = "Model 'm': No configured route from 'codex' to model runtimes ['pi'] in this environment"
        self.bind(pane='w1:p1', autofix=True)
        support.ticket_file(self.repo, 'fix/01', 'done', touches='t01')
        self.review(delivered=True, review_by='local')
        self.report.with_name('review.json').write_text(json.dumps({
            'route': {'status': 'no_route', 'reason': 'none then'}, 'host': 'codex', 'report': str(self.report)}))
        for status, refusal, counts in ((3, 'nowhere for the reviewer to run', True), (2, old, False), (1, 'boom', False)):
            with self.subTest(status=status):
                root = Path(self.tmp.name) / f'stub{status}'
                plugin = support.stub_router_plugin(root, status, refusal)
                delivery = subprocess.run([sys.executable, '-B', str(plugin / 'scripts/next_tickets.py'), '--repo',
                                           str(self.repo), 'fix', '--delivery'], capture_output=True, text=True,
                                          env=self.env(None))
                self.assertEqual(delivery.returncode, 0 if counts else 1, delivery.stdout + delivery.stderr)
                if not counts:
                    self.assertIn(f'review_by: local cannot be judged, the router failed: {refusal}',
                                  delivery.stdout + delivery.stderr)
                self.assertIn('agent_models.py', (root / 'stub.log').read_text())

    def test_a_router_that_never_answers_costs_one_wait_within_the_stop_budget(self):
        # A router that never answers costs one 5 s wait, and the hosts' Stop hook budget is 20 s, so a stop waits for it
        # once however many hosts and checks ask.
        home = Path(self.tmp.name) / 'home'
        (home / '.config/zloop').mkdir(parents=True)
        os.mkfifo(home / '.config/zloop/executors.json')  # The router opens it and waits for a writer that never comes.
        self.bind(pane='w1:p1', autofix=True, CLAUDE_CODE_SESSION_ID='host-1')
        support.ticket_file(self.repo, 'fix/01', 'done', touches='t01')
        self.review(delivered=True, review_by='local')
        self.report.with_name('review.json').write_text(json.dumps({
            'pane': 'w1:p1', 'sessions': ['host-1'], 'report': str(self.report),
            'state': str(self.report.with_name('workers.sqlite')), 'host': 'codex',
            'route': {'status': 'no_route', 'reason': 'none then'}, 'next_commands': {'route': 'the route command'}}))
        support.run_card(self.repo / '.scratch/fix/autopilot.md', phase='pr', terminal='merged', evidence='x')
        # Standalone reviews in their own folders, of other hosts, wait no longer: they get the same unanswered result.
        for name, host in (('one', 'pi'), ('two', 'opencode')):
            report = self.repo / f'.scratch/reviews/{name}/review.md'
            report.parent.mkdir(parents=True)
            report.write_text(f"---\nreview_head: {'a' * 40}\nreview_by: local\nblocker: none\n---\n")
            report.with_name('review.json').write_text(json.dumps({
                'pane': 'w1:p1', 'sessions': ['host-1'], 'report': str(report), 'state': str(report.with_name('workers.sqlite')),
                'host': host, 'route': {'status': 'no_route', 'reason': 'none then'},
                'next_commands': {'route': 'the route command'}}))
        started = time.monotonic()
        gaps = self.check(pane='w1:p1', session='host-1', env={'HOME': str(home)})
        self.assertLess(time.monotonic() - started, 12)
        self.assertEqual(len([gap for gap in gaps if 'review_by: local cannot be judged, the router did not answer '
                                                     'within 5 s' in gap]), 4, gaps)

    def test_a_recorded_blocker_lets_the_orchestrator_stop(self):
        # Rules 1 and 4: `blocker: <reason>` in the review report records why delivery cannot progress, and with it the
        # orchestrator stops; `none`, the report template's value, and an empty value are no blocker.
        self.bind(pane='w1:p1')
        self.review(blocker='the staging device is offline')
        self.assertEqual(self.check(pane='w1:p1'), [])
        self.assertIsNone(self.stop(pane='w1:p1'))
        for none in ('none', ''):
            self.review(blocker=none)
            self.assertEqual(self.check(pane='w1:p1'), [self.gap()], none)

    def test_without_autofix_the_orchestrator_stops(self):
        # Rules 1 and 4: only `autofix: true`, the recorded repair authorization, holds. A read-only review (`false`),
        # a report that records no authorization, and no report at all stop after review, as dispatch says.
        self.bind(pane='w1:p1')
        for autofix in ('false', None):
            self.review(autofix=autofix)
            self.assertEqual(self.check(pane='w1:p1'), [], autofix)
        self.report.unlink()
        self.assertEqual(self.check(pane='w1:p1'), [])

    def test_autofix_recorded_at_dispatch_start_holds_until_the_review_report_records_its_own(self):
        # Rule: `--orchestrate --autofix` records the authorization at dispatch start, so the window between the
        # last ticket done and the review report is held; once the report records `autofix`, its field wins.
        self.report.unlink()
        self.bind(pane='w1:p1', autofix=True)
        self.assertEqual(self.check(pane='w1:p1'), [
            f'fix: delivery incomplete under autofix: no review report at {self.report}. Continue the autofix handoff '
            f'({ROOT}/skills/dispatch/handoff.md) until `python3 {ROOT}/scripts/next_tickets.py --repo {self.repo} fix '
            f'--delivery` passes, or record `blocker: <reason>` in {self.report}'])
        self.review(autofix=None)
        self.assertEqual(self.check(pane='w1:p1'), [self.gap()])
        self.review(autofix='false')
        self.assertEqual(self.check(pane='w1:p1'), [])
        self.bind(pane='w1:p1')
        self.review(autofix='true')
        self.assertEqual(self.check(pane='w1:p1'), [self.gap()])

    def test_the_templates_autofix_placeholder_is_unset_so_dispatch_starts_value_counts(self):
        # The report template seeds `autofix: <true|false>`; a report copied with the placeholder left in
        # must not override `--autofix` from dispatch start, either way.
        self.review(autofix='<true|false>')
        self.bind(pane='w1:p1', autofix=True)
        self.assertEqual(self.check(pane='w1:p1'), [self.gap()])
        self.bind(pane='w1:p1')
        self.assertEqual(self.check(pane='w1:p1'), [])

    def held(self, slug, *problems):
        """The delivery hold's gap for workstream `slug`, naming `problems`."""
        return (f"{slug}: delivery incomplete under autofix: {'; '.join(problems)}. Continue the autofix handoff "
                f'({ROOT}/skills/dispatch/handoff.md) until `python3 {ROOT}/scripts/next_tickets.py --repo {self.repo} '
                f'{slug} --delivery` passes, or record `blocker: <reason>` in '
                f'{self.repo}/.scratch/{slug}/reports/spec-review.md')

    def test_a_live_worker_with_a_running_wait_lets_the_orchestrator_yield_but_a_lost_one_does_not(self):
        # Rule: the hold is for a delivery stuck with nobody working on it. While a live worker of the workstream has a
        # wait running that will wake the host, the host yields; once the wait is lost, or the worker is collected,
        # the delivery hold names the workstream again.
        self.bind(pane='w1:p1')
        self.state = self.repo / '.scratch/fix/reports/workers.sqlite'
        self.lifecycle('register', 'fix/01/1', assignment='fix/01', repo=str(self.repo), worktree=str(self.repo),
                       head='head-1', execution=str(self.execution), runtime='claude', worker='pane-1',
                       native_session='native-1', owned=True,
                       packet=str(support.assignment_file(self.execution.parent, 'ticket')))
        self.lifecycle('startup', 'fix/01/1', native=str(self.native('fix/01/1')))
        self.lifecycle('submitted', 'fix/01/1', evidence=['native.jsonl:2:accepted prompt'])
        pidfile = self.start_wait('fix/01/1')
        self.assertEqual(self.check(pane='w1:p1'), [])
        self.lose_wait(pidfile)
        self.assertEqual(self.check(pane='w1:p1'), [f'{self.state}: fix/01/1: wait process lost', self.gap()])

    def test_a_workstream_is_finished_only_when_merged_deleted_and_e2e_passed_at_a_head_in_main(self):
        # The board records a finished workstream as its branch gone, its reviewed head in main and
        # a passing E2E at a head in main. Merged and deleted before E2E ran, it is still held;
        # so is a passing E2E at a head main lacks, and a reviewed head main lacks.
        self.bind(pane='w1:p1')
        self.git('update-ref', 'refs/heads/main', self.head)
        self.git('branch', '-D', 'feat/fix')
        missing = 'workstream branch feat/fix is not an existing branch'
        self.assertEqual(self.check(pane='w1:p1'), [
            self.held('fix', 'e2e_status: not-run (needs passed)', 'e2e_by: none names no worker run', missing)])
        self.review(delivered=True)
        self.assertEqual(self.check(pane='w1:p1'), [])
        self.review(delivered=True, e2e_status='failed')
        self.assertEqual(self.check(pane='w1:p1'), [self.held('fix', 'e2e_status: failed (needs passed)', missing)])
        update = ('; update local main from the remote (`git -C {} fetch origin main`, then fast-forward main to '
                  'origin/main)').format(self.repo)
        self.review(delivered=True, e2e_head='f' * 40)
        self.assertEqual(self.check(pane='w1:p1'), [
            self.held('fix', f'{missing}, and its e2e_head is in no main{update}')])
        self.review(delivered=True)
        self.git('update-ref', 'refs/heads/main', self.start)
        self.assertEqual(self.check(pane='w1:p1'), [
            self.held('fix', f'{missing}, and its review_head and e2e_head are in no main{update}')])

    def test_an_old_workstream_without_e2e_fields_is_bound_only_by_name_and_then_held_until_finished(self):
        # A workstream reviewed clean with no E2E or producer fields, merged into main and its branch deleted:
        # orchestrating every workstream binds only those with active work (a branch, or a ticket
        # not done), so not it; named explicitly, it is held until finished by the definition above.
        support.ticket_file(self.repo, 'audit/01', 'done', touches='a')
        report = self.repo / '.scratch/audit/reports/spec-review.md'
        report.parent.mkdir(parents=True)
        report.write_text(f'---\nreview_status: clean\ndocumentation_status: passed\nreview_base: {self.start}\n'
                          f'review_diff_base: {self.start}\nreview_head: {self.reviewed}\n---\n')
        self.git('update-ref', 'refs/heads/main', self.head)
        self.review(delivered=True)  # A live workstream branch is active work even once its delivery passes.
        bound = self.bind(slug=None).stdout
        self.assertEqual([line.split(':')[0] for line in bound.splitlines()], ['fix'], bound)
        self.review()
        self.bind(slug='audit', autofix=True)
        self.assertEqual(self.check(pane='w1:p1'), [
            self.held('audit', 'e2e_status: missing (needs passed)', 'review_by: missing names no worker run',
                      'e2e_by: missing names no worker run',
                      f'{self.repo}/.scratch/crew.md does not name audit: write its entry in the handoff step that '
                      'updates the crew profile (runtime/workers/skills.md, record and learn)',
                      f'{self.repo}/.scratch/audit/reports/dispatch.md has no `## Candidate ADRs` section: list each '
                      'ledger row that qualifies as a candidate ADR on a line naming its ID, or write `None: <reason>` '
                      "(runtime/domain/adr.md, deliver a workstream's decisions)",
                      'dispatch planned E2E under --autofix but no readiness attempt completed; launch the readiness '
                      'verifier named in dispatch Setup',
                      'workstream branch feat/audit is not an existing branch'),
            self.gap()])

    def test_orchestrating_every_workstream_binds_only_those_with_work_left_and_refuses_when_none_has(self):
        # With no slug, --orchestrate binds a workstream with a ticket not done, or with delivery incomplete and
        # its branch present; never a finished one (merged into main, branch deleted). With none left it refuses.
        for slug, status in (('wip', 'implementing'), ('old', 'done')):
            support.ticket_file(self.repo, f'{slug}/01', status, touches=slug, accepted=False)
        old = self.repo / '.scratch/old/reports/spec-review.md'
        old.parent.mkdir(parents=True)
        old.write_text(self.report.read_text())
        bound = self.bind(slug=None).stdout
        self.assertEqual(sorted(line.split(':')[0] for line in bound.splitlines()), ['fix', 'wip'], bound)
        self.assertFalse((self.repo / '.scratch/old/reports/orchestrator.json').exists())
        for slug in ('fix', 'wip'):
            (self.repo / f'.scratch/{slug}/reports/orchestrator.json').unlink(missing_ok=True)
        self.ticket('01', 'done')
        (self.repo / '.scratch/wip/issues/01-task.md').unlink()
        self.git('update-ref', 'refs/heads/main', self.head)
        self.git('branch', '-D', 'feat/fix')
        refused = self.bind(slug=None, code=1)
        self.assertEqual(refused.stderr, 'no selected workstream has work left to orchestrate\n')
        self.assertEqual(sorted(self.repo.glob('.scratch/*/reports/orchestrator.json')), [])

    def test_while_a_ticket_is_not_done_the_orchestrator_is_not_held_for_delivery(self):
        # Rule 4: the hold covers delivery once every ticket is done; an unfinished or blocked ticket is still
        # implementation, which the board and the worker gates answer for.
        self.bind(pane='w1:p1')
        for status in ('implementing', 'blocked'):
            self.ticket('02', status)
            self.assertEqual(self.check(pane='w1:p1'), [], status)
        self.ticket('02', 'done')
        self.assertEqual(self.check(pane='w1:p1'), [self.gap()])

    def test_a_delivery_that_cannot_be_judged_holds_the_orchestrator_at_every_stop(self):
        # Rule: the board loads and the report reads, so only the judgment of the delivery fails.
        self.bind(autofix=True, CLAUDE_CODE_SESSION_ID='host-1')
        with support.fault('exception', self.report.with_name('dispatch.md')):
            self.assertRegex(' '.join(self.check(session='host-1')), r'^could not check delivery of fix: \S+ codec')
            self.held_every_stop_with_retry_advice('host-1')

    def test_an_autofix_report_that_cannot_be_read_holds_every_stop_with_retry_advice(self):
        self.bind(autofix=True, CLAUDE_CODE_SESSION_ID='host-1')
        self.report.write_bytes(b'\xff\xfe')
        self.assertEqual(self.check(session='host-1'), [
            "could not check delivery of fix: 'utf-8' codec can't decode byte 0xff in position 0: invalid start byte"])
        self.held_every_stop_with_retry_advice('host-1')

    def test_a_refused_ticket_holds_the_orchestrator_with_the_delivery_fix_step(self):
        self.bind(pane='w1:p1')
        self.ticket('02', 'done')
        bad = self.repo / '.scratch/fix/issues/02-task.md'
        bad.write_text(bad.read_text().replace('ticket: fix/02', 'ticket: Fix 2'))
        gap = self.held('fix', f"it cannot be checked: {bad}: invalid ticket id 'Fix 2'")
        self.assertEqual(self.check(pane='w1:p1'), [gap])
        self.assertIn(f'- {gap}\n', self.stop(pane='w1:p1')['reason'])
        self.assertEqual(self.stop(pane='w1:p1', active=True)['decision'], 'block')
        self.assertEqual(self.check(pane='w1:p9'), [])

    @unittest.skipUnless(shutil.which('node'), 'Node.js runs the Pi extension')
    def test_pi_holds_the_bound_orchestrator_while_the_gate_holds_and_not_another_session(self):
        # Rules 3 and 4 on Pi: its bash tool exports PI_SESSION_ID; the settle check holds that session with the same
        # message for as long as the check says to, and not another Pi session.
        self.bind(pane=None, PI_SESSION_ID='pi-1')
        decisions, other = self.pi("""
const settle = async (use) => (await handlers.agent_before_settle(
  { type: 'agent_before_settle', outcome: 'completed', entries: [], continue: false }, use)) ?? null;
console.log(JSON.stringify([[await settle(ctx), await settle(ctx), await settle(ctx), await settle(ctx)],
  await settle({ ...ctx, sessionManager: { getSessionId: () => 'pi-2' } })]));
""")
        for decision in decisions[:3]:
            self.assertTrue(decision['continue'])
            self.assertEqual(decision['entries'][0]['content'], f'Stopping now leaves these gaps:\n- {self.gap()}\n')
        self.assertFalse(decisions[3]['continue'])
        self.assertIsNone(other)


class FailedChecks(GateRepo):
    """A check of the gate that fails on what this session answers for holds every stop until it runs; one that fails
    on nothing of the session's holds one."""
    SESSION = 'collected-attempt-host'

    def collected(self):
        """A run whose one worker this session registered and collected, which leaves nothing to hold."""
        report = self.repo / '.scratch/reviewer.md'
        report.write_text('## Implemented\n')
        return support.collected_attempt(self.repo, 'collected', 'ticket-1/1', report)

    def worktree(self):
        """A linked worktree of the repository, where the session works; its Git metadata is .git/worktrees/away."""
        support.git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'start')
        away = Path(self.tmp.name).resolve() / 'away'
        support.git(self.repo, 'worktree', 'add', '-q', '--detach', str(away))
        return away

    def test_an_unreadable_state_of_this_sessions_workers_holds_every_stop_on_every_host(self):
        state = self.collected()
        for host in ('claude', 'codex'):
            with self.subTest(host=host):
                support.assert_fails_closed(self, 'exception', [state], lambda: self.stop(session=self.SESSION, host=host))
        with support.fault('exception', state):
            self.assertIsNone(self.stop(session='host-9', pane=None))

    def test_a_state_whose_receipts_cannot_be_read_holds_every_stop(self):
        # Rule: its attempts read well, so only the check of their receipts fails. The orchestrator bound to the run
        # registered none of them, so nothing but that check holds it.
        state = self.collected()
        state.with_name('orchestrator.json').write_text(json.dumps({'pane': None, 'sessions': ['host-1']}))
        with sqlite3.connect(state) as db:
            db.execute("UPDATE events SET payload = '{', acknowledged = 0 WHERE kind = 'result'")
        db.close()
        [gap] = self.check(session='host-1')
        self.assertIn(f'{state}: cannot be read (', gap)
        self.held_every_stop_with_retry_advice('host-1')

    def test_a_worktree_whose_git_metadata_is_gone_does_not_count_as_no_repository(self):
        # Rule: Git answers "not a git repository" there too, but the .git file still names the main checkout, whose
        # records name this session.
        away = self.worktree()
        self.collected()
        metadata = self.repo / '.git/worktrees/away'
        support.assert_fails_closed(self, 'early-return', [metadata], lambda: self.stop(cwd=away, session=self.SESSION))
        with support.fault('early-return', metadata):
            self.assertIsNone(self.stop(cwd=away, session='host-9', pane=None))

    def test_a_newer_gits_words_for_lost_worktree_metadata_mean_no_repository(self):
        # Git 2.56 names the .git file instead of saying "not a git repository".
        away = self.worktree()
        self.collected()
        git = self.bin / 'git'
        git.unlink(missing_ok=True)
        git.write_text('#!/bin/sh\necho "fatal: gitfile does not point to a valid repository: $2/.git" >&2\nexit 128\n')
        git.chmod(0o755)
        self.assertEqual(self.stop(cwd=away, session=self.SESSION)['decision'], 'block')
        self.assertIsNone(self.stop(cwd=away, session='host-9', pane=None))

    def test_a_failing_git_holds_every_stop_of_a_session_its_main_checkout_names(self):
        # Rule: the records are found from the worktree without Git; a session they do not name is held once.
        away = self.worktree()
        self.collected()
        other = self.repo / '.scratch/another/reports/workers.sqlite'
        other.parent.mkdir(parents=True)
        other.touch(mode=0)
        support.assert_fails_closed(self, 'root', [self.bin], lambda: self.stop(cwd=away, session=self.SESSION))
        with support.fault('root', self.bin):
            self.assertEqual([(self.stop(cwd=away, session='host-9', pane=None) or {}).get('decision') for _ in range(2)],
                             ['block', None])

    def live_worker(self):
        """A submitted worker of session host-1 in the run `workstream`."""
        self.lifecycle('register', 'workstream/01/1', assignment='workstream/01', repo=str(self.repo),
                       worktree=str(self.repo), head='head-1', execution=str(self.execution), runtime='claude',
                       worker='pane-1', native_session='native-1', owned=True,
                       packet=str(support.assignment_file(self.execution.parent, 'ticket')))
        self.lifecycle('startup', 'workstream/01/1', native=str(self.native('workstream/01/1')))
        self.lifecycle('submitted', 'workstream/01/1', evidence=['native.jsonl:2:accepted prompt'])

    def waiting_card(self):
        """A live run of session host-1 that may yield, since its worker's running wait will wake the host."""
        self.live_worker()
        self.start_wait('workstream/01/1')
        return support.run_card(self.repo / '.scratch/workstream/autopilot.md', 'workstream', phase='refine')

    def test_a_legacy_card_that_cannot_be_read_holds_every_stop(self):
        support.assert_fails_closed(self, 'exception', [self.waiting_card()], lambda: self.stop(session='host-1'))

    def test_a_managed_run_is_held_whichever_of_its_card_and_control_record_cannot_be_read(self):
        # Rule: each says who owns the run and that it has not ended, so losing either one holds alike.
        card, control = self.waiting_card(), support.load_script('run_control.py')
        control.adopt(card, 'confirmed run')
        support.assert_fails_closed(self, 'entry', [card, control.location(card)], lambda: self.stop(session='host-1'))

    def test_a_card_its_user_paused_is_not_held_by_a_failed_check(self):
        # Rule: the user took control, so neither a card nor a Git that cannot be read holds the session past one stop.
        card = support.run_card(self.repo / '.scratch/run/autopilot.md', 'run', phase='refine',
                                terminal='paused-by-user', evidence='the user paused')
        for managed in (False, True):
            if managed:
                support.load_script('run_control.py').adopt(card, 'confirmed run')
            for kind, target in (('exception', card), ('root', self.bin)):
                with self.subTest(managed=managed, kind=kind), support.fault(kind, target):
                    self.assertEqual([(self.stop(session='host-1') or {}).get('decision') for _ in range(2)],
                                     ['block', None])
                self.assertIsNone(self.stop(session='host-1'))

    def test_a_live_card_alone_holds_every_stop_while_git_fails(self):
        # Rule: before its first worker is registered, the card is the only record that names the session.
        support.run_card(self.repo / '.scratch/run/autopilot.md', 'run', phase='refine')
        with support.fault('root', self.bin):
            self.held_every_stop_with_retry_advice('host-1')

    def test_a_paused_run_answers_for_itself_and_not_for_the_sessions_other_work(self):
        # Rule: the pause covers the paused run's own records, and the launch log, which names no run. A worker the
        # session registered in another run is still its work, which a failing Git leaves unchecked.
        pause = dict(phase='refine', terminal='paused-by-user', evidence='the user paused')
        self.live_worker()
        self.start_wait('workstream/01/1')
        support.run_card(self.repo / '.scratch/workstream/autopilot.md', 'workstream', **pause)
        launches = self.repo / '.scratch/herdr-launches.jsonl'
        launches.write_text('{"orchestrator": {"session": "host-1"}}\n')
        with support.fault('root', self.bin):
            self.assertEqual([(self.stop(session='host-1') or {}).get('decision') for _ in range(2)], ['block', None])
        launches.unlink()
        (self.repo / '.scratch/workstream/autopilot.md').unlink()
        support.run_card(self.repo / '.scratch/other/autopilot.md', 'other', **pause)
        support.assert_fails_closed(self, 'root', [self.bin], lambda: self.stop(session='host-1'))

    def test_a_nested_checkout_git_cannot_read_still_answers_for_its_card(self):
        # Rule: a scratch directory's checkout is searched for this session's card even when Git fails there.
        scratch = Path(self.tmp.name).resolve() / 'scratch'
        nested = scratch / '.scratch/project'
        nested.mkdir(parents=True)
        support.git(nested, 'init', '-q')
        support.run_card(nested / '.scratch/run/autopilot.md', 'run', phase='refine')
        healthy = self.check(cwd=scratch, session='host-1')
        self.assertEqual(len(healthy), 1)
        with support.fault('early-return', nested / '.git/HEAD'):
            self.assertEqual(self.check(cwd=scratch, session='host-1'), healthy)


class HerdrWorkers(GateRepo):
    """A worker placed in a Herdr tab (w1:t5 of the `default` server), registered and collected."""

    def setUp(self):
        super().setUp()
        self.tab = {'tab_id': 'w1:t5', 'workspace_id': 'w1', 'label': 'workstream/ticket-1 builder', 'pane_count': 1}
        self.serve(agents=[{'agent': 'claude', 'agent_status': 'idle', 'name': 'builder-1', 'pane_id': 'w1:p5',
                            'tab_id': 'w1:t5', 'workspace_id': 'w1',
                            'agent_session': {'kind': 'id', 'value': 'native-1'}}], tabs={'default': [self.tab]})
        self.report = self.state.parent / 'ticket-1.md'
        self.report.write_text('## Implemented\n')

    def register(self, pane='w1:p1', env=None, attempt='ticket-1/1', **fields):
        """Register builder-1 as Herdr places it (tab w1:t5 of session `default`) from Herdr pane `pane`."""
        registration = dict(assignment='ticket-1', repo=str(self.repo), worktree=str(self.repo), head='head-1',
                            execution=str(self.execution), runtime='claude', worker='builder-1',
                            native_session='native-1', owned=True, herdr={'session': 'default'},
                            packet=str(support.assignment_file(self.execution.parent, 'ticket')))
        registration.update(fields)
        self.lifecycle('register', attempt, pane=pane, env=env, **{key: value for key, value in registration.items()
                                                          if value is not None})

    def collect(self, attempt='ticket-1/1', **disposition):
        """Collect the attempt's result; with a `disposition`, through `collect` (which records it)."""
        result = dict(status='failed', head='head-1', report=str(self.report), evidence=['worker.log'])
        if not disposition:
            return self.lifecycle('result', attempt, **result)
        request = self.state.parent / 'collect.json'
        request.write_text(json.dumps(dict(result, disposition=disposition)))
        support.run_cli(LIFECYCLE, 'collect', '--state', str(self.state), '--attempt', attempt, '--input', str(request),
                        check=True, env=self.env())



class StaleTabs(HerdrWorkers):
    """A Herdr worker's tab outlives collection only when its attempt is retained; otherwise it is a gap at stop."""

    def gap(self):
        return (f'{self.state}: ticket-1/1: Herdr tab w1:t5 is still open after collection; retire the worker or '
                f'record its retention ({ROOT}/runtime/workers/collect.md)')

    def test_a_collected_attempt_whose_tab_is_still_open_is_a_gap_for_its_orchestrator_until_retained(self):
        # Rule 5: collected (it has a result), not retained, and its recorded tab still listed by its Herdr session: a
        # gap for the pane that registered it alone. A closed tab, or recorded retention, is none.
        self.register()
        self.collect()
        self.assertEqual(self.check(pane='w1:p1'), [self.gap()])
        self.assertIn(f'- {self.gap()}\n', self.stop(pane='w1:p1')['reason'])
        self.assertEqual(self.check(pane='w1:p9'), [])
        self.assertEqual(self.check(pane=None, session='host-1'), [])
        self.serve(tabs={'default': [dict(self.tab, tab_id='w1:t6')]})
        self.assertEqual(self.check(pane='w1:p1'), [])
        self.serve(tabs={'default': [self.tab]})
        self.collect(kind='retain', reason='the repair round reuses this context', next_use='ticket-1 repair',
                     evidence=['review finding F1'])
        # Retention ends the open-tab gap; with nothing else in this run, the retention reminder takes its place.
        self.assertEqual(self.check(pane='w1:p1'), [self.reminder()])

    def reminder(self, attempt='ticket-1/1', next_use='ticket-1 repair'):
        return (f'{self.state}: {attempt}: retained for "{next_use}" in Herdr tab w1:t5, and nothing in its run follows '
                'it: register that next attempt in this worker, raise a design hold for the decision it waits on, or '
                f'retire the worker ({ROOT}/runtime/resources/retire.md)')

    def retain(self):
        self.collect(kind='retain', reason='the repair round reuses this context', next_use='ticket-1 repair',
                     evidence=['review finding F1'])

    def test_a_retained_worker_nothing_in_its_run_follows_is_named_until_its_run_or_a_hold_needs_it(self):
        # Rules 1-2: retention keeps a worker for a next use. Once nothing of its run is unfinished and no design hold
        # waits on the user for its assignment, the stop names it.
        child = self.state.parent / 'child-execution.json'
        child.write_text(json.dumps(dict(json.loads(self.execution.read_text()), native_dispatch=True)))
        self.register()
        self.lifecycle('register', 'ticket-2/1', assignment='ticket-2', repo=str(self.repo), worktree=str(self.repo),
                       head='head-1', execution=str(child), runtime='claude', worker='helper-2',
                       native_session='native-2', owned=True,
                       packet=str(support.assignment_file(self.execution.parent, 'ticket')))
        self.lifecycle('startup', 'ticket-2/1', native=str(self.native('ticket-2/1')))
        self.retain()
        self.assertEqual(self.check(pane='w1:p1'), [], 'ticket-2/1 is still unfinished')
        self.lifecycle('result', 'ticket-2/1', status='failed', head='head-1', report=str(self.report),
                       evidence=['worker.log'])
        self.assertEqual(self.check(pane='w1:p1'), [self.reminder()])
        self.assertEqual(self.check(pane='w1:p9'), [], 'only its orchestrator is reminded')
        brief = self.state.parent / 'decision.md'
        brief.write_text('Repair waits on a product ruling.\n')
        self.lifecycle('hold', 'ticket-2/1', reason='another ticket waits on a ruling', brief=str(brief),
                       evidence=['its own question'])
        self.acknowledge()
        self.assertEqual(self.check(pane='w1:p1'), [self.reminder()], "another assignment's hold is not its own")
        self.lifecycle('hold', reason='the repair waits on a product ruling', brief=str(brief),
                       evidence=['P03-071 corrected test fails'])
        self.acknowledge()
        self.assertEqual(self.check(pane='w1:p1'), [], 'a design hold waits on the user')

    def acknowledge(self):
        status = support.run_cli(LIFECYCLE, 'status', '--state', str(self.state), check=True, env=self.env())
        for receipt in json.loads(status.stdout)['pending']:
            support.run_cli(LIFECYCLE, 'ack', '--state', str(self.state), '--event-id', str(receipt['id']), check=True,
                            env=self.env())

    def test_a_user_worker_is_never_reminded_to_be_retired(self):
        # An existing user worker (`owned: false`) is no cleanup target, so no reminder.
        self.register(owned=False)
        self.retain()
        self.assertEqual(self.check(pane='w1:p1'), [])

    def test_a_state_without_a_holds_table_still_has_its_open_tabs_named(self):
        # Reading design holds must not cost a state its open-tab check; no table means no hold.
        self.register()
        self.collect()
        db = sqlite3.connect(self.state)
        db.execute('DROP TABLE holds')
        db.commit()
        db.close()
        self.assertEqual(self.check(pane='w1:p1'), [self.gap()])

    def test_only_the_latest_attempt_of_a_retained_worker_is_judged(self):
        # Rule 2: a retained attempt whose worker took a later attempt has had its next use; the later one answers. The
        # later one is the later registration (ticket-1/10 after ticket-1/9), whatever the names' order.
        self.register(attempt='ticket-1/9')
        self.collect('ticket-1/9', kind='retain', reason='the repair round reuses this context',
                     next_use='ticket-1 repair', evidence=['review finding F1'])
        self.register(attempt='ticket-1/10')
        self.lifecycle('result', 'ticket-1/10', status='failed', head='head-1', report=str(self.report),
                       evidence=['worker.log'])
        self.assertEqual(self.check(pane='w1:p1'), [
            f'{self.state}: ticket-1/10: Herdr tab w1:t5 is still open after collection; retire the worker or record '
            f'its retention ({ROOT}/runtime/workers/collect.md)'])

    def test_a_retention_reminder_alone_holds_the_stop_once(self):
        # Rule 3: a reminder is said once; beside a gap that holds, the usual three holds apply.
        self.register()
        self.retain()
        first = self.stop(pane='w1:p1')
        self.assertEqual(first['decision'], 'block')
        self.assertIn(f'- {self.reminder()}\n', first['reason'])
        second = self.stop(pane='w1:p1', active=True) or {}
        self.assertEqual((second.get('decision'), 'gave up holding the stop after 1 hold' in second.get('systemMessage', '')),
                         (None, True))
        self.assertIsNone(self.stop(pane='w1:p1', active=True))
        (self.repo / '.worktrees').mkdir()
        self.launch('herdr agent start builder-9 --kind codex --pane w1:p9')
        self.assertEqual([(self.stop(pane='w1:p1', active=True) or {}).get('decision') for _ in range(4)],
                         ['block', 'block', 'block', None])

    def test_the_tabs_of_the_server_the_callers_socket_names_are_listed_through_that_socket(self):
        # Under an isolated XDG_CONFIG_HOME, `--session default` finds no socket; the server HERDR_SOCKET_PATH names is
        # asked through the socket, any other server by name.
        self.register()
        self.collect()
        for socket, expected in ((str(self.repo / '.config' / 'herdr' / 'herdr.sock'), 'tab list --workspace w1'),
                                 (str(self.repo / '.config' / 'herdr' / 'sessions' / 's2' / 'herdr.sock'),
                                  '--session default tab list --workspace w1'),
                                 (str(self.repo / 'custom.sock'), '--session default tab list --workspace w1')):
            with self.subTest(socket=socket):
                (self.bin / 'argv').write_text('')
                done = support.run_cli(HOOK, 'check', str(self.repo), env=self.env('w1:p1', HERDR_SOCKET_PATH=socket))
                self.assertIn(self.gap(), json.loads(done.stdout)['missing'])
                self.assertIn(expected, (self.bin / 'argv').read_text().splitlines())

    def test_an_open_tab_holds_only_the_host_session_that_registered_it_in_a_shared_pane(self):
        # Rule (sessions sharing a folder): as for the gate's findings, the host session decides before the pane.
        self.lifecycle('register', pane='w1:p1', env={'CLAUDE_CODE_SESSION_ID': 'host-A'}, assignment='ticket-1',
                       repo=str(self.repo), worktree=str(self.repo), head='head-1', execution=str(self.execution),
                       runtime='claude', worker='builder-1', native_session='native-1', owned=True,
                       herdr={'session': 'default'}, packet=str(support.assignment_file(self.execution.parent, 'ticket')))
        self.collect()
        self.assertEqual(self.check(pane='w1:p1', session='host-B'), [])
        self.assertEqual(self.check(pane='w1:p1', session='host-A'), [self.gap()])

    def test_a_retired_attempt_is_not_checked_for_an_open_tab(self):
        # Rule: retirement records closure only once Herdr reports its tab gone (`tab_not_found`), so a tab
        # Herdr lists under that ID later (an ID reused after a restart) is not this worker's: no gap, no Herdr call.
        self.register()
        self.collect()
        self.acknowledge()
        self.assertEqual(self.check(pane='w1:p1'), [self.gap()])
        self.serve(tabs={'default': []})  # The closure is recorded once Herdr reports the tab gone.
        self.lifecycle('closed', evidence=['retirement proof: pane_not_found, tab_not_found'])
        self.serve(tabs={'default': [self.tab]})  # The same ID listed again, as after a restart.
        self.assertEqual(self.check(pane='w1:p1'), [])
        (self.bin / 'calls').write_text('')
        self.serve(fail='connection refused')
        self.assertEqual(self.check(pane='w1:p1'), [])
        self.assertIsNone(self.stop(pane='w1:p1'))
        self.assertNotIn(' pane get ', (self.bin / 'calls').read_text())  # The stop asked Herdr nothing about it.

    def test_the_session_bound_to_orchestrate_the_workstream_sees_its_stale_tabs_instead(self):
        # Rules 3 and 5: once dispatch binds a session to the workstream (a dispatch resumed in pane w1:p2, Claude session
        # host-2), that session orchestrates the run: it sees the open tab, and the pane that registered the worker,
        # or another conversation in w1:p2, does not.
        self.register(pane='w1:p1')
        self.collect()
        support.ticket_file(self.repo, 'workstream/01', 'done', touches='a', accepted=False)
        self.bind(pane='w1:p2', slug='workstream', CLAUDE_CODE_SESSION_ID='host-2')
        self.assertEqual(self.check(pane='w1:p2', session='host-2'), [self.gap()])
        self.assertEqual(self.check(pane='w1:p1'), [])
        self.assertEqual(self.check(pane='w1:p2', session='host-3'), [])

    def test_a_malformed_binding_is_one_gap_for_a_session_it_names_and_hides_no_other_gap(self):
        # Whether a session is bound is decided before anything else can fail. A binding that cannot be read
        # (torn JSON, or the wrong shape) is one named gap for a session whose pane or host session its raw text
        # names, and skipped for every other; the open tab of the run is still reported (by its registering pane).
        self.register()
        self.collect()
        binding = self.state.with_name('orchestrator.json')
        rebind = f'python3 {ROOT}/scripts/next_tickets.py --repo {self.repo} workstream --orchestrate --take-over'
        gap = f'{binding}: the orchestrator binding cannot be read; rebind with `{rebind}`'
        binding.write_text('{"pane": "w1:p1", "sessions": ["host-1"')
        self.assertEqual(self.check(pane='w1:p1'), [self.gap(), gap])
        self.assertEqual(self.check(pane=None, session='host-1'), [gap])
        self.assertEqual(self.check(pane='w1:p9', session='host-9'), [])
        binding.write_text('["w1:p9"]')
        self.assertEqual(self.check(pane='w1:p9'), [gap])
        self.assertEqual(self.check(pane='w1:p1'), [self.gap()])
        # An ID is matched whole, so w1:p1 is not named by w1:p12, nor host-1 by host-12 or ghost-1.
        binding.write_text('{"pane": "w1:p12", "sessions": ["host-12", "ghost-1"')
        self.assertEqual(self.check(pane='w1:p1'), [self.gap()])
        self.assertEqual(self.check(pane=None, session='host-1'), [])
        self.assertEqual(self.check(pane='w1:p12'), [gap])

    def test_a_closed_workspace_or_stopped_herdr_session_means_the_tab_is_gone(self):
        # Real Herdr answers workspace_not_found for a closed workspace and server_not_running for a stopped
        # session; either way the tab is gone, so neither is a gap. Any other failure stays a named gap.
        self.register()
        self.collect()
        self.serve(tabs={'default': [dict(self.tab, tab_id='w2:t1', workspace_id='w2')]})
        self.assertEqual(self.check(pane='w1:p1'), [])
        self.serve(tabs={'other': [self.tab]})
        self.assertEqual(self.check(pane='w1:p1'), [])
        self.serve(tabs={'default': [self.tab]}, fail='connection refused')
        self.assertEqual(self.check(pane='w1:p1'), [
            'could not check worker tabs: herdr tab list exited 1: '
            '{"error": {"code": "server_unavailable", "message": "connection refused"}}'])
        self.held_once_with_retry_advice(None)

    def test_a_herdr_that_cannot_list_tabs_is_a_named_gap_that_hides_no_other_gap(self):
        # Rule 5: when Herdr fails or does not answer, the tab check is a named gap for the orchestrator, held once,
        # and the run's other gaps (here a live worker with no wait) still show.
        self.register()
        self.collect()
        self.lifecycle('register', 'ticket-2/1', assignment='ticket-2', repo=str(self.repo), worktree=str(self.repo),
                       head='head-1', execution=str(self.execution), runtime='claude', worker='pane-2',
                       native_session='native-2', owned=True,
                       packet=str(support.assignment_file(self.execution.parent, 'ticket')))
        self.lifecycle('startup', 'ticket-2/1', native=str(self.native('ticket-2/1')))
        self.lifecycle('submitted', 'ticket-2/1', evidence=['native.jsonl:2:accepted prompt'])
        self.serve(fail='connection refused')
        gap = ('could not check worker tabs: herdr tab list exited 1: '
               '{"error": {"code": "server_unavailable", "message": "connection refused"}}')
        self.assertEqual(self.check(pane='w1:p1'), [f'{self.state}: ticket-2/1: no armed wait', gap])
        self.assertIn(f'- {gap}\n', self.stop(pane='w1:p1')['reason'])
        # The live worker's gap stands beside the failed check, so the hold is repeated, not given up after one.
        self.assertEqual(self.stop(pane='w1:p1', active=True)['decision'], 'block')
        self.serve(hang=True)
        self.assertRegex(self.check(pane='w1:p1')[-1],
                         r"^could not check worker tabs: Herdr did not answer tab list --workspace w1 within 5 s$")


class StopReap(HerdrWorkers):
    """At a stop the gate closes the attempts whose status is already decided (`worker_lifecycle.py reap`); `check`
    only reports."""
    GONE = {'default': [{'tab_id': 'w1:t6', 'workspace_id': 'w1', 'label': 'other', 'pane_count': 1}]}

    def attempt(self, attempt='ticket-1/1'):
        db = sqlite3.connect(self.state)
        try:
            return json.loads(db.execute('SELECT data FROM attempts WHERE id = ?', (attempt,)).fetchone()[0])
        finally:
            db.close()

    def stop_command(self, pane='w1:p1', session=None):
        """What `yield_gate.py stop <cwd> [session]` answers, as Pi's extension and other hosts call it."""
        done = support.run_cli(HOOK, 'stop', str(self.repo), *filter(None, [session]), env=self.env(pane), timeout=20)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_a_stop_closes_a_collected_attempt_whose_herdr_tab_is_confirmed_gone_and_a_check_does_not(self):
        # Rule 1: the claude and codex hooks and the `stop` command close it, with Herdr's answer as the evidence;
        # `check` stays a pure report. The tab Herdr still lists is left alone.
        evidence = ['herdr --session default tab get w1:t5: tab_not_found']
        for mode in ('claude', 'codex', 'command'):
            with self.subTest(mode=mode):
                self.setUp()
                self.register()
                self.collect()
                self.assertEqual([self.stale_gap()], self.check(pane='w1:p1'))
                self.serve(tabs=self.GONE)
                self.assertEqual([], self.check(pane='w1:p1'))
                self.assertNotIn('closed', self.attempt())
                if mode == 'command':
                    self.assertEqual([], self.stop_command()['missing'])
                else:
                    self.assertIsNone(self.stop(host=mode))
                self.assertEqual(evidence, self.attempt()['closed']['evidence'])
        self.setUp()
        self.register()
        self.collect()
        self.assertIn(f'- {self.stale_gap()}\n', self.stop()['reason'])
        self.assertNotIn('closed', self.attempt())

    def stale_gap(self):
        return (f'{self.state}: ticket-1/1: Herdr tab w1:t5 is still open after collection; retire the worker or '
                f'record its retention ({ROOT}/runtime/workers/collect.md)')

    def refusal(self):
        return ('Settle each attempt of the conversation before closing it: ticket-1/1 lacks an intact report (record '
                f'it declined: `python3 {ROOT}/scripts/worker_lifecycle.py record --state {shlex.quote(str(self.state))} --input '
                '<JSON {"kind": "declined", "attempt": "ticket-1/1", "reason", "evidence"}>`)')

    def test_a_stop_closes_only_the_attempts_the_stopping_session_registered(self):
        # Rule 1's attribution is the holds': the host session decides before the pane, so another session in the
        # same pane, or a pane with no session, closes nothing.
        self.register(env={'CLAUDE_CODE_SESSION_ID': 'host-A'})
        self.collect()
        self.serve(tabs=self.GONE)
        self.stop(session='host-B')
        self.stop(pane='w1:p9')
        self.assertNotIn('closed', self.attempt())
        self.stop(session='host-A')
        self.assertIn('closed', self.attempt())

    def test_a_stop_closes_a_retained_native_attempt_once_its_run_card_ended(self):
        # Rule 2: no Herdr placement, retained, and the workstream's run card ended delivered, delivered-local or
        # merged; a card still running keeps it.
        self.register(herdr=None)
        self.collect(kind='retain', reason='the repair round reuses this context', next_use='ticket-1 repair',
                     evidence=['review finding F1'])
        card = self.state.parent.parent / 'autopilot.md'
        for terminal in ('', 'blocked', 'delivered'):
            support.run_card(card, confirmed='yes', terminal=terminal)
            self.assertIsNone(self.stop())
            self.assertEqual(terminal == 'delivered', 'closed' in self.attempt())
        self.assertEqual([f'{card}: terminal: delivered'], self.attempt()['closed']['evidence'])

    def test_a_closure_the_lifecycle_refuses_is_a_named_stop_gap_and_no_other_closure_waits_on_it(self):
        # Rule 3: a completed report that changed after collection cannot be closed over; the gap carries the
        # lifecycle's refusal and the command to run once settled, the hook still exits cleanly, and the other
        # attempt is closed. `check` names nothing: it settles nothing.
        second = dict(self.tab, tab_id='w1:t6')
        self.serve(agents=[{'agent': 'claude', 'agent_status': 'idle', 'name': name, 'pane_id': pane,
                            'tab_id': tab, 'workspace_id': 'w1', 'agent_session': {'kind': 'id', 'value': native}}
                           for name, pane, tab, native in (('builder-1', 'w1:p5', 'w1:t5', 'native-1'),
                                                         ('builder-2', 'w1:p6', 'w1:t6', 'native-2'))],
                   tabs={'default': [self.tab, second]})
        self.register()
        self.collect()
        self.register(attempt='ticket-2/1', assignment='ticket-2', worker='builder-2', native_session='native-2')
        self.lifecycle('result', 'ticket-2/1', status='failed', head='head-1', report=str(self.report),
                       evidence=['worker.log'])
        db = sqlite3.connect(self.state)
        data = json.loads(db.execute("SELECT data FROM attempts WHERE id = 'ticket-1/1'").fetchone()[0])
        data['result']['status'] = 'completed'
        db.execute("UPDATE attempts SET data = ? WHERE id = 'ticket-1/1'", (json.dumps(data),))
        db.commit()
        db.close()
        self.report.write_text('## Implemented\n\nrewritten after collection\n')
        self.serve(tabs={'default': [dict(self.tab, tab_id='w1:t9')]})
        gap = (f'{self.state}: ticket-1/1: not closed at stop: {self.refusal()}; settle it, then run '
               f'`python3 {ROOT}/scripts/worker_lifecycle.py reap --state {self.state}`')
        self.assertEqual([], self.check())
        decision = self.stop()
        self.assertEqual('block', decision['decision'])
        self.assertIn(f'- {gap}\n', decision['reason'])
        self.assertNotIn('closed', self.attempt('ticket-1/1'))
        self.assertIn('closed', self.attempt('ticket-2/1'))
        self.assertEqual([gap], self.stop_command()['missing'])

    def test_a_state_reap_cannot_read_through_holds_every_stop_with_retry_advice(self):
        self.register()
        self.collect()
        self.serve(tabs=self.GONE)
        db = sqlite3.connect(self.state)
        db.execute("DELETE FROM events WHERE kind = 'register'")
        db.commit()
        db.close()
        reason = self.stop()['reason']
        self.assertIn(f"- could not check settled workers in {self.state}: IndexError('list index out of range')\n",
                      reason)
        self.assertIn('retry the stop', reason)
        self.assertEqual([self.stop(active=True)['decision'] for _ in range(4)], ['block'] * 4)

    def test_one_stop_reaps_every_state_inside_one_budget(self):
        # One deadline covers every run state, so several states on a hung Herdr stay within the 20 s hook timeout;
        # the states it does not reach are left for the next stop.
        self.serve(agents=[{'agent': 'claude', 'agent_status': 'idle', 'name': 'builder-1', 'pane_id': 'w1:p5',
                            'tab_id': 'w1:t5', 'workspace_id': 'w1',
                            'agent_session': {'kind': 'id', 'value': 'native-1'}}], tabs={'default': [self.tab]})
        self.register()
        self.lifecycle('result', status='failed', head='head-1', report=str(self.report), evidence=['worker.log'])
        for name in ('other-1', 'other-2', 'other-3'):
            copy = self.repo / '.scratch' / name / 'reports' / 'workers.sqlite'
            copy.parent.mkdir(parents=True)
            shutil.copy(self.state, copy)
        self.serve(hang=True)
        started = time.monotonic()
        self.stop_command()
        # The reap's five seconds plus the gate's own Herdr checks, well inside the hosts' 20 s.
        self.assertLess(time.monotonic() - started, 15)

    def test_a_stop_reaps_the_rows_the_lifecycle_reads_not_only_those_the_gate_validates(self):
        # The gate calls a placement without tab_id malformed and names it; the lifecycle still judges it by its pane,
        # so the stop reap does too.
        self.register()
        self.collect()
        db = sqlite3.connect(self.state)
        data = self.attempt()
        del data['herdr']['tab_id']
        db.execute("UPDATE attempts SET data = ? WHERE id = 'ticket-1/1'", (json.dumps(data),))
        db.commit()
        db.close()
        self.stop_command()
        self.assertEqual(['herdr --session default pane get w1:p5: pane_not_found'],
                         self.attempt()['closed']['evidence'])


class RepairFindingsHold(GateRepo):
    def repair(self, attempt, findings, pane):
        """Register, from Herdr pane `pane`, a repair attempt whose packet's findings: line is findings."""
        packet = support.assignment_file(self.execution.parent, 'repair')
        packet = packet.rename(packet.with_name(attempt.replace('/', '-') + '.txt'))
        packet.write_text(packet.read_text().replace('findings: /fixture/findings', f'findings: {findings}'))
        self.lifecycle('register', attempt=attempt, pane=pane, assignment=attempt.split('/')[0], repo=str(self.repo),
                       worktree=str(self.repo), head='head-1', execution=str(self.execution), runtime='claude',
                       worker='pane-' + attempt, native_session='native-' + attempt, owned=True, packet=str(packet))

    def settle(self, attempt, pane, **findings):
        report = self.state.parent / (attempt.replace('/', '-') + '.md')
        report.write_text('## Fixed round 1\n\nBlocked on a seam\n')
        self.lifecycle('result', attempt=attempt, pane=pane, status='blocked', head='head-1', report=str(report),
                       evidence=['seam decision needed'], findings=findings)

    def plan(self, *findings, replace=False):
        support.run_cli(LIFECYCLE, 'plan', '--state', str(self.state), '--job', 'repair',
                        *(['--replace'] if replace else []),
                        *[part for finding in findings for part in ('--finding', finding)], check=True)

    def test_a_stop_is_held_for_planned_findings_no_repair_assignment_holds_once_nothing_runs(self):
        # A session that registered a repair holding findings of the plan is held once no repair
        # runs anywhere in the run; what any session's attempts hold is held.
        self.execution.write_text(json.dumps({'host': 'claude', 'native_dispatch': True, 'agent': 'builder',
                                              'job': 'repair', 'settings': {'model': 'sonnet'}}))
        self.plan('P01-001', 'P04-001', 'P05-001')
        self.repair('r1/1', 'P01-001', 'w1:p1')
        self.settle('r1/1', 'w1:p1', **{'P01-001': 'open'})
        self.repair('r2/1', 'P05-001', 'w1:p2')
        self.assertEqual(self.check(), [])  # Another session's repair still runs.
        self.settle('r2/1', 'w1:p2', **{'P05-001': 'open'})
        command = shlex.join(['python3', str(LIFECYCLE), 'plan', '--state', str(self.state), '--job', 'repair',
                              '--replace'])
        gap = (f'{self.state}: No repair assignment holds 1 of the 3 planned repair findings (P04-001): register a '
               "repair attempt whose packet's findings: names them, or, on the user's decision, narrow the plan with "
               f'`{command} [--finding <ID>...]`')
        self.assertEqual(self.check(), [gap])
        self.assertEqual(self.check(pane='w1:p2'), [gap])
        self.assertIn(gap, self.stop()['reason'])
        self.assertEqual(self.check(pane='w1:p3'), [])  # A session that registered none of the plan's repairs.
        # Once the plan no longer holds what a session's repairs hold, that session is not held for it.
        self.plan('P04-001', replace=True)
        self.assertEqual(self.check(), [])

    def test_a_repair_registered_with_no_worker_behind_it_does_not_end_the_hold(self):
        # A repair registered on a native-child route with no worker behind it is named by every host's stop until its
        # startup is recorded (NativeProof pins that) or a cancelled result settling its findings is collected.
        self.execution.write_text(json.dumps({'host': 'claude', 'native_dispatch': True, 'agent': 'builder',
                                              'job': 'repair', 'settings': {'model': 'sonnet'}}))
        self.plan('P01-001', 'P04-001')
        self.repair('r1/1', 'P01-001', 'w1:p1')
        self.settle('r1/1', 'w1:p1', **{'P01-001': 'open'})
        self.repair('r1/2', 'P04-001', 'w1:p1')
        gap = (f'{self.state}: r1/2: native child with no recorded startup; record `startup` with native: its session '
               'record, or `collect` a cancelled result if it never started')
        self.assertEqual(self.check(), [gap])
        for host in ('claude', 'codex'):
            self.assertIn(gap, self.stop(host=host)['reason'])
        report = self.state.parent / 'r1-2.md'
        report.write_text('## Fixed round 1\n\nNo worker was started\n')
        request = self.state.parent / 'collect.json'
        request.write_text(json.dumps({'status': 'cancelled', 'head': 'head-1', 'report': str(report),
                                       'evidence': ['no worker was started'], 'findings': {'P04-001': 'open'},
                                       'disposition': {'kind': 'retire', 'evidence': ['no worker was started']}}))
        support.run_cli(LIFECYCLE, 'collect', '--state', str(self.state), '--attempt', 'r1/2', '--input', str(request),
                        check=True, env=self.env())
        self.assertEqual(self.check(), [])


class AutopilotCardHold(GateRepo):
    """A session that ran a confirmed autopilot card is held until the card records one terminal state with evidence."""
    STATES = ('delivered', 'delivered-local', 'merged', 'waiting-on-user', 'paused-allowance', 'paused-by-user',
              'blocked')

    def card(self, slug='run', phase='refine', **fields):
        """A card of `slug` whose publish probe passed, as `phase` demands of dispatch and pr."""
        fields = {'publish-probe': 'ok 2026-11-27T09:00:00Z acme/widgets', **fields}
        return support.run_card(self.repo / f'.scratch/{slug}/autopilot.md', slug, phase=phase, **fields)

    def gap(self, path):
        return (f"{path}: this session's autopilot run has no terminal state or no evidence; record "
                "a terminal state only when the run has actually ended. Otherwise continue its phase "
                "or arm a wake and keep `terminal:` empty. An actual end records exactly one of "
                f"{', '.join(f'`{state}`' for state in self.STATES)} and `evidence:` in the card's "
                "State; `paused-by-user` requires the user's explicit `--pause`")

    def refused_delivery(self, path, problem):
        """The card's delivery gap for a refused ticket file, including its repair advice."""
        return [f"{path}: this session's autopilot run records `terminal: merged` while its workstream is not "
                f"delivered: it cannot be checked: {problem}; finish what it names, or record the terminal state that fits"]

    def named_command(self, gap):
        """The command a gap names in backticks, as argv run by this interpreter."""
        argv = shlex.split(re.search(r'`(python3 [^`]+)`', gap)[1])
        return [sys.executable, '-B', *argv[1:]]

    def test_a_scratch_cwd_holds_for_a_nested_checkouts_owned_card(self):
        # Rule: a T3 scratch directory is not a repository; the checkouts under its .scratch are, and a card this
        # session owns there holds the stop like one in the cwd's own repository. A directory under .scratch that is
        # not a checkout is not walked for cards.
        scratch = (Path(self.tmp.name) / 'scratch').resolve()
        nested = scratch / '.scratch/darling-a1'
        nested.mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', str(nested)], check=True)
        path = support.run_card(nested / '.scratch/oracle-ios-arm/autopilot.md', 'oracle-ios-arm', phase='refine',
                                session='01a27e39')
        self.assertEqual(self.check(cwd=scratch, session='01a27e39'), [self.gap(path)])
        self.assertEqual(self.check(cwd=scratch, session='01a27d37'), [])
        self.assertEqual(self.stop(cwd=scratch, session='01a27e39')['decision'], 'block')
        stray = scratch / '.scratch/unrelated/.scratch/other/autopilot.md'
        support.run_card(stray, 'other', phase='refine', session='01a27e39')
        self.assertEqual(self.check(cwd=scratch, session='01a27e39'), [self.gap(path)])

    def test_an_owned_legacy_run_holds_every_stop_until_it_records_an_end(self):
        # Rule: an owned run with no recorded end holds every stop, past the bound on other gaps, on every host that
        # speaks the Stop protocol; recording an end with evidence releases it.
        gate = support.load_script(HOOK)
        path = self.card(session='host-1')
        stops = [self.stop(session='host-1', host=host, active=True)
                 for host in ('claude', 'codex') * (gate.MAX_HOLDS + 1)]
        self.assertEqual([(stop or {}).get('decision') for stop in stops], ['block'] * 2 * (gate.MAX_HOLDS + 1))
        self.assertEqual([self.gap(path) in stop['reason'] for stop in stops], [True] * 2 * (gate.MAX_HOLDS + 1))
        self.assertEqual([stop.get('systemMessage') for stop in stops], [None] * 2 * (gate.MAX_HOLDS + 1))
        self.card(session='host-1', terminal='blocked', evidence='the simulator build fails')
        self.assertIsNone(self.stop(session='host-1', active=True))

    def test_pi_continues_an_owned_legacy_run_at_every_completed_settle(self):
        # Rule: on Pi the same run keeps the agent working after each completed turn, however many came before.
        gate = support.load_script(HOOK)
        path = self.card(session='pi-1')
        results = self.pi(f"""
const settles = [];
for (let n = 0; n < {gate.MAX_HOLDS + 3}; n++) {{
  settles.push(await handlers.agent_before_settle(
    {{ type: 'agent_before_settle', outcome: 'completed', entries: [], continue: false }}, ctx) ?? null);
}}
console.log(JSON.stringify(settles));
""")
        self.assertEqual([(result or {}).get('continue') for result in results], [True] * (gate.MAX_HOLDS + 3))
        self.assertEqual([self.gap(path) in result['entries'][0]['content'] for result in results],
                         [True] * (gate.MAX_HOLDS + 3))

    def test_a_scratch_cwd_checks_the_worktree_with_a_separate_git_dir(self):
        scratch = (Path(self.tmp.name) / 'scratch').resolve()
        repo = scratch / '.scratch/project'
        repo.mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', '--separate-git-dir', str(scratch / 'metadata'), str(repo)], check=True)
        path = support.run_card(repo / '.scratch/run/autopilot.md', 'run', phase='refine', session='host-1')
        self.assertEqual(self.check(cwd=scratch, session='host-1'), [self.gap(path)])

    def test_a_scratch_cwd_does_not_scan_the_metadata_parent(self):
        scratch = (Path(self.tmp.name) / 'scratch').resolve()
        repo = scratch / '.scratch/project'
        repo.mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', '--separate-git-dir', str(scratch / 'metadata'), str(repo)], check=True)
        support.run_card(scratch / '.scratch/stray/autopilot.md', 'stray', phase='refine', session='host-1')
        self.assertEqual(self.check(cwd=scratch, session='host-1'), [])
        self.card(session='host-1')
        other = scratch / '.scratch/other'
        support.git(scratch, 'init', '-q', '--separate-git-dir', str(self.repo / 'metadata'), str(other))
        self.assertEqual(self.check(cwd=scratch, session='host-1'), [])

    def test_a_scratch_cwd_checks_the_main_repo_of_a_linked_checkout(self):
        scratch = (Path(self.tmp.name) / 'scratch').resolve()
        repo = scratch / '.scratch/project'
        repo.parent.mkdir(parents=True)
        support.git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'start')
        support.git(self.repo, 'worktree', 'add', '-q', '--detach', str(repo))
        path = self.card(session='host-1')
        self.assertEqual(self.check(cwd=scratch, session='host-1'), [self.gap(path)])

    def test_a_scratch_cwd_ignores_a_linked_workstream_in_a_checkout(self):
        scratch = (Path(self.tmp.name) / 'scratch').resolve()
        repo = scratch / '.scratch/project'
        (repo / '.scratch').mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        (repo / '.scratch/link').symlink_to(self.card(session='host-1').parent)
        self.assertEqual(self.check(cwd=scratch, session='host-1'), [])

    def test_a_scratch_cwd_leaves_linked_counter_directories_untouched(self):
        gate = support.load_script(HOOK)
        for relative in ('.scratch', '.scratch/holds'):
            with self.subTest(relative=relative):
                scratch = Path(self.tmp.name) / ('scratch-' + Path(relative).name)
                link = scratch / relative
                link.parent.mkdir(parents=True, exist_ok=True)
                target = Path(self.tmp.name) / link.name
                target.mkdir()
                link.symlink_to(target)
                record = scratch / '.scratch/holds/session-host-1.json'
                record.parent.mkdir(exist_ok=True)
                saved = json.dumps({'gaps': ['gap'], 'holds': gate.MAX_HOLDS})
                record.write_text(saved)
                self.assertIsNone(self.stop(cwd=scratch, session='host-1'))
                self.assertTrue(record.exists())
                decisions = [gate.count_hold(scratch, 'host-1', ['gap'])[0] for _ in range(5)]
                self.assertEqual(decisions, [True, True, True, False, False])
                self.assertEqual(record.read_text(), saved)
                self.assertEqual(list(record.parent.iterdir()), [record])
                link.unlink()

    def test_replacing_external_metadata_restarts_only_its_own_count(self):
        cwd = Path(self.tmp.name).resolve() / 'outer'
        repo = cwd / '.scratch/project'
        repo.mkdir(parents=True)
        meta = cwd / 'metadata'
        support.git(repo, 'init', '-q', '--separate-git-dir', str(meta))
        pointer = (repo / '.git').stat()
        other = repo.with_name('other')
        other.mkdir()
        support.git(other, 'init', '-q')
        for checkout in (repo, other):
            bounded_card(checkout / '.scratch/run/autopilot.md', checkout.name)
            stops = [self.stop(cwd=cwd, session=checkout.name) for _ in range(5)]
            self.assertEqual([(stop or {}).get('decision') for stop in stops], ['block'] * 3 + [None, None])
        meta.rename(cwd / 'previous')
        support.git(cwd, '--git-dir', str(meta), 'init', '-q')
        self.assertTrue(os.path.samestat(pointer, (repo / '.git').stat()))
        self.assertIsNone(self.stop(cwd=cwd, session=other.name))
        self.assertEqual((self.stop(cwd=cwd, session=repo.name) or {}).get('decision'), 'block')

    def test_a_rebuilt_checkout_does_not_inherit_a_previous_cards_exhausted_count(self):
        for nested in (False, True):
            with self.subTest(nested=nested):
                cwd = Path(self.tmp.name) / ('outer' if nested else 'direct')
                repo = cwd / '.scratch/project' if nested else cwd
                for generation in range(2):
                    repo.mkdir(parents=True)
                    support.git(repo, 'init', '-q')
                    bounded_card(repo / '.scratch/run/autopilot.md', 'host-1')
                    stops = [self.stop(cwd=cwd, session='host-1') for _ in range(5)]
                    self.assertEqual([(stop or {}).get('decision') for stop in stops],
                                     ['block'] * 3 + [None, None], generation)
                    self.assertIn('gave up', stops[3]['systemMessage'])
                    self.assertIsNone(stops[4])
                    shutil.rmtree(repo)

    def linked_holds(self):
        scratch = Path(self.tmp.name) / 'scratch'
        repo = scratch / '.scratch/project'
        repo.mkdir(parents=True)
        support.git(repo, 'init', '-q')
        card = bounded_card(repo / '.scratch/run/autopilot.md', 'host-1')
        target = scratch / 'external'
        target.mkdir()
        link = scratch / '.scratch/holds'
        link.symlink_to(target)
        return scratch, card, link, target

    def test_switching_counter_links_preserves_the_count_and_a_clean_stop_resets_it(self):
        scratch, card, link, target = self.linked_holds()

        def stop():
            return self.stop(cwd=scratch, session='host-1')

        self.assertEqual([stop()['decision'] for _ in range(3)], ['block'] * 3)
        link.unlink()
        fourth = stop()
        saved = card.read_text()
        card.unlink()
        self.assertIsNone(stop())
        if link.is_dir():
            link.rename(scratch / 'old-holds')
        link.symlink_to(target)
        card.write_text(saved)
        fresh = stop()
        with self.subTest('fourth stop'):
            self.assertIn('gave up holding the stop after 3 holds', fourth.get('systemMessage', ''))
        with self.subTest('after reset'):
            self.assertEqual((fresh or {}).get('decision'), 'block', fresh)
            self.assertNotIn('systemMessage', fresh)
        self.assertEqual(list(target.iterdir()), [])

    def test_the_same_session_counts_identical_gaps_separately_per_checkout(self):
        gate = support.load_script(HOOK)
        other = Path(self.tmp.name) / 'other'
        other.mkdir()
        support.git(other, 'init', '-q')
        for _ in range(gate.MAX_HOLDS):
            self.assertEqual(gate.count_hold(self.repo, 'host-1', ['gap']), (True, None))
        self.assertEqual(gate.count_hold(other, 'host-1', ['gap']), (True, None))
        self.assertFalse(gate.count_hold(self.repo, 'host-1', ['gap'])[0])

    def test_an_occupied_fallback_does_not_prevent_a_stop_decision(self):
        scratch, _, link, target = self.linked_holds()
        occupied = link.parent / '.zloop-holds-1'
        occupied.write_text('untouched')
        self.assertEqual(self.stop(cwd=scratch, session='host-1')['decision'], 'block')
        self.assertEqual(occupied.read_text(), 'untouched')
        self.assertEqual(list(target.iterdir()), [])

    def test_a_tracked_scratch_link_keeps_the_check_head_after_a_clean_stop(self):
        repo = Path(self.tmp.name) / 'linked'
        repo.mkdir()
        support.git(repo, 'init', '-q')
        target = Path(self.tmp.name) / 'external'
        target.mkdir()
        (repo / '.scratch').symlink_to(target)
        support.git(repo, 'add', '.scratch')
        support.git(repo, 'commit', '-qm', 'track scratch link')
        head = support.git(repo, 'rev-parse', 'HEAD')

        def check(name):
            log = Path(self.tmp.name) / name
            result = subprocess.run([sys.executable, str(ROOT / 'scripts/run_check.py'), '--timeout', '10',
                                     '--log', str(log), '--', sys.executable, '-c', 'pass'], cwd=repo,
                                    capture_output=True, text=True, timeout=20, env=self.env())
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(json.loads(result.stdout).get('head'), head)

        check('before.log')
        card = support.run_card(target / 'run/autopilot.md', 'run', phase='refine', session='host-1')
        self.assertEqual(self.stop(cwd=repo, session='host-1')['decision'], 'block')
        card.unlink()
        self.assertIsNone(self.stop(cwd=repo, session='host-1'))
        check('after.log')
        self.assertEqual(support.git(repo, 'status', '--porcelain'), '')

    def test_linked_counter_paths_still_bound_repeated_stops(self):
        gate = support.load_script(HOOK)
        for name in ('holds', 'session-host-1.json', 'session-host-1.json.lock'):
            with self.subTest(name=name):
                scratch = Path(self.tmp.name) / name
                repo = scratch / '.scratch/project'
                repo.mkdir(parents=True)
                support.git(repo, 'init', '-q')
                bounded_card(repo / '.scratch/run/autopilot.md', 'host-1')
                holds = scratch / '.scratch/holds'
                target = scratch / 'external'
                if name == 'holds':
                    target = scratch / '.scratch/.zloop-holds-1'
                    target.mkdir()
                    holds.symlink_to(target)
                else:
                    holds.mkdir()
                    target.write_text('untouched')
                    (holds / name).symlink_to(target)
                stops = [self.stop(cwd=scratch, session='host-1') for _ in range(5)]
                self.assertEqual([(stop or {}).get('decision') for stop in stops], ['block'] * 3 + [None, None])
                self.assertIn('gave up holding the stop after 3 holds', stops[3]['systemMessage'])
                self.assertIsNone(stops[4])
                for _ in range(5):
                    self.assertEqual(gate.count_hold(scratch, 'host-1', [gate.Required('required')]), (True, None))
                self.assertEqual(gate.count_hold(scratch, 'host-1', []), (False, None))
                self.assertEqual(self.stop(cwd=scratch, session='host-1')['decision'], 'block')
                if name == 'holds':
                    self.assertEqual(list(target.iterdir()), [])
                else:
                    self.assertEqual(target.read_text(), 'untouched')
                    self.assertTrue((holds / name).is_symlink())

    def test_a_scratch_cwd_ignores_directory_links_at_each_level(self):
        scratch = (Path(self.tmp.name) / 'scratch').resolve()
        self.card(session='host-1')
        for relative in ('.scratch', '.scratch/link', '.scratch/group/.scratch', '.scratch/group/.scratch/link'):
            with self.subTest(relative=relative):
                link = scratch / relative
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(self.repo.parent if link.name == '.scratch' else self.repo)
                try:
                    self.assertEqual(self.check(cwd=scratch, session='host-1'), [])
                finally:
                    link.unlink()

    def test_a_scratch_cwd_keeps_owned_cards_across_an_unreadable_sibling(self):
        scratch = (Path(self.tmp.name) / 'scratch').resolve()
        blocked = scratch / '.scratch/b/.scratch'
        blocked.mkdir(parents=True)
        paths = []
        for name in ('a', 'c'):
            repo = scratch / '.scratch' / name
            subprocess.run(['git', 'init', '-q', str(repo)], check=True)
            paths.append(support.run_card(repo / '.scratch/run/autopilot.md', 'run', phase='refine', session='host-1'))
        iterdir = Path.iterdir

        def entries(path):
            if path == blocked:
                raise PermissionError(path)
            return iterdir(path)

        gate = support.load_script(HOOK)
        with patch.object(Path, 'iterdir', entries):
            self.assertEqual(gate.gaps(scratch, 'host-1'), ([], [self.gap(path) for path in paths]))

    def test_a_legacy_confirmation_confirm_could_not_have_written_holds_the_stop_until_confirm_records_it(self):
        # Rule: a legacy card this session owns reads as confirmed only through `confirm`; a `confirmed:` line in a
        # shape the card scripts never write holds the stop, even behind a terminal state with evidence, and the command
        # the gap names clears it. A managed card is held to its canonical record instead, where `confirm` cannot reach.
        control = support.load_script('run_control.py')
        levels = {'dispatch-effort': 'medium', 'review-effort': 'low'}
        hand = 'by rule, command /zloop:autopilot --assume add retries'
        for confirmed in (hand, 'yes', '2026-12-01', '2026-12-01 "go" and more', '2026-12-01 by rule ""',
                          '2026-12-01  "go"', '2026-12-01 "go  on"', 'by rule "go"'):
            for managed in (False, True):
                with self.subTest(confirmed=confirmed, managed=managed):
                    path = self.card(confirmed=confirmed, mode='assume', terminal='waiting-on-user', evidence='asked',
                                     board='https://linear.app/team/project/x', **levels)
                    control.location(path).unlink(missing_ok=True)
                    if managed:
                        control.adopt(path, 'confirmed run')
                    gaps = self.check(session='host-1')
                    if managed:
                        self.assertEqual(gaps, [])
                    else:
                        self.assertEqual(len(gaps), 1, gaps)
                        self.assertTrue(gaps[0].startswith(f'{path}: '), gaps[0])
                    self.assertEqual(self.check(session='host-2'), [])
        control.location(path).unlink()
        for session in ('', 'unknown'):  # A card that names no session holds nobody.
            with self.subTest(session=session):
                self.card(confirmed=hand, mode='assume', session=session)
                self.assertEqual(self.check(session='host-1'), [])
        path = self.card(confirmed=hand, mode='assume', terminal='waiting-on-user', evidence='asked',
                         board='https://linear.app/team/project/x', **levels)
        command = self.named_command(self.check(session='host-1')[0])
        self.assertEqual(command[2:5], [str(ROOT / 'scripts/autopilot_card.py'), 'confirm', str(path)])
        done = subprocess.run([*command[:-1], '/zloop:autopilot --assume add retries'], capture_output=True, text=True,
                              timeout=30, env=self.env(PI_SESSION_ID='host-1'))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.check(session='host-1'), [])

    def test_a_live_legacy_run_in_dispatch_or_pr_without_a_passing_publish_probe_holds_the_stop_until_the_probe_passes(self):
        # Rule: a legacy card this session owns reaches dispatch or pr only through `phase`, which demands a passing
        # publish probe; while the run has no terminal state, one in either phase without it holds the stop, and the
        # probe the gap names clears it. An ended run is not held to it: it may have ended before the rule existed, or
        # ended `blocked` on a failed probe, and the probe cannot change an ended run. A managed card is held to its
        # canonical record instead.
        control = support.load_script('run_control.py')
        tracker, path = 'https://linear.app/team/project/x', self.repo / '.scratch/run/autopilot.md'
        ok, failed = 'ok 2026-11-27T09:00:00Z acme/widgets', 'failed 2026-11-27T09:00:00Z no write permission'
        for phase in ('dispatch', 'pr'):
            for probe in (None, '', failed, ok):
                lines = {} if probe is None else {'publish-probe': probe}
                with self.subTest(phase=phase, probe=probe, terminal=''):
                    support.run_card(path, phase=phase, board=tracker, **lines)
                    gaps = self.check(session='host-1')  # A live run is also held for its missing terminal state.
                    self.assertIn(self.gap(path), gaps)
                    held = [gap for gap in gaps if gap != self.gap(path)]
                    self.assertEqual(len(held), probe != ok, gaps)
                    self.assertTrue(all(gap.startswith(f'{path}: ') for gap in held), gaps)
                    self.assertEqual(self.check(session='host-2'), [])
                for terminal in ('waiting-on-user', 'blocked', 'delivered'):
                    with self.subTest(phase=phase, probe=probe, terminal=terminal):
                        support.run_card(path, phase=phase, terminal=terminal, evidence='x', board=tracker, **lines)
                        if terminal == 'delivered':
                            self.assertIn('no review report',self.check(session='host-1')[0])
                        else:
                            self.assertEqual(self.check(session='host-1'), [])
                with self.subTest(phase=phase, probe=probe, managed=True):
                    support.run_card(path, phase=phase, terminal='waiting-on-user', evidence='x', board=tracker, **lines)
                    control.adopt(path, 'confirmed run')
                    self.assertEqual(self.check(session='host-1'), [])
                    control.location(path).unlink()
        for phase in ('align', 'refine'):  # The probe is first demanded at dispatch.
            support.run_card(path, phase=phase, board=tracker)
            self.assertEqual(self.check(session='host-1'), [self.gap(path)], phase)
        # The probe the gap names, against a GitHub origin whose pushes go to a local bare repository and a `gh` that
        # grants write: no network is reached.
        remote, git = self.repo.parent / 'remote.git', ['git', '-C', str(self.repo), '-c', 'user.name=t', '-c', 'user.email=t@t']
        subprocess.run(['git', 'init', '-q', '--bare', str(remote)], check=True)
        for args in (['commit', '-q', '--allow-empty', '-m', 'one'],
                     ['remote', 'add', 'origin', 'https://github.com/acme/widgets.git'],
                     ['config', 'remote.origin.pushurl', str(remote)]):
            subprocess.run([*git, *args], check=True)
        gh = self.bin / 'gh'
        gh.write_text('#!/bin/sh\necho \'{"permissions": {"push": true}}\'\n')
        gh.chmod(0o755)
        support.run_card(path, phase='pr', board=tracker)
        held = [gap for gap in self.check(session='host-1') if gap != self.gap(path)]
        command = self.named_command(held[0])
        self.assertEqual(command[2:], [str(ROOT / 'scripts/publish_probe.py'), str(path)])
        done = subprocess.run(command, capture_output=True, text=True, timeout=60,
                              env=self.env(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1'))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.check(session='host-1'), [self.gap(path)])

    def test_malformed_authority_holds_the_owning_sessions_stop(self):
        path = self.card(**{'confirmed-by': 'relayed()'})
        self.assertEqual(self.check(session='host-1'),
                         [f'{path}: Invalid confirmed-by: expected human or relayed(agent)'])
        self.assertEqual(self.check(session='another-host'), [])

    def test_malformed_authority_keeps_canonical_attribution_in_any_field_order(self):
        # Issue #63: canonical diagnostic attribution must hold active and delivered managed runs across interrupted
        # projections regardless of which authority field fails or the order authority fields appear in the card,
        # while preserving structural checks and strict operational validation.
        control = support.load_script('run_control.py')
        gate = support.load_script(HOOK)
        path = self.card(phase='pr', board='https://tracker.example/project')
        state = control.adopt(path, 'confirmed run')
        original = state['card_text']
        paused = control.fields(original, {'terminal': 'blocked', 'evidence': 'waiting'})
        other_paused = control.fields(paused, {'session': 'host-2'})
        cases = (
            ('delivery-then-confirmed-by', ('delivery: other', 'confirmed-by: other')),
            ('confirmed-by-then-delivery', ('confirmed-by: other', 'delivery: other')),
            ('delivery-then-dup-grant', ('delivery: other', 'grant: confirm', 'grant: merge')),
            ('dup-grant-then-delivery', ('grant: confirm', 'grant: merge', 'delivery: other')),
            ('delivery-only', ('delivery: other',)),
            ('confirmed-by-only', ('confirmed-by: other',)),
        )
        for terminal in ('', 'delivered'):
            base = control.fields(original, {'terminal': terminal, 'evidence': 'PR 1' if terminal else ''})
            for label, lines in cases:
                text = base + ''.join(f'{line}\n' for line in lines)
                for projection, previous in (('absent', None), ('paused', paused), ('active', original),
                                             ('other-owner', other_paused), ('matching', text)):
                    with self.subTest(terminal=terminal, case=label, projection=projection):
                        shutil.rmtree(Path(self.tmp.name) / 'state', ignore_errors=True)
                        record = dict(state, card_text=text)
                        if previous is None:
                            path.unlink(missing_ok=True)
                        else:
                            path.write_text(previous)
                            if previous != text:
                                record['pending_view'] = control.digest(previous)
                        control.write_control(path, record)
                        with self.assertRaises(control.state_files.InvalidAuthority):
                            control.read(path)
                        with self.assertRaises(control.state_files.InvalidAuthority):
                            control.card_fields(path)
                        stops = [self.stop(session='host-1') for _ in range(4)]
                        self.assertEqual([(stop or {}).get('decision') for stop in stops], ['block'] * 4)
                        self.assertIsNone(self.stop(session='host-2'))
                        self.assertRegex(stops[-1]['reason'], r'Invalid (?:confirmed-by|delivery)|Duplicate ')

        # Operational delivery checks (publication and completion) still reject both field orders.
        for lines in (('delivery: other', 'confirmed-by: other'), ('confirmed-by: other', 'delivery: other')):
            text = control.fields(original, {'terminal': 'delivered', 'evidence': 'PR 1'}) + ''.join(f'{line}\n' for line in lines)
            path.write_text(text)
            control.write_control(path, dict(state, card_text=text))
            for flags in (['--delivery'], ['--delivery', '--completion']):
                with self.subTest(operational=lines, flags=flags):
                    result = support.run_cli(TICKETS, '--repo', str(self.repo), 'run', *flags, env=self.env(), timeout=20)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertRegex(result.stderr, r'Invalid (?:confirmed-by|delivery)')

        # A diverged manual edit by another session is still attributed to both sessions (canonical BBBB, manual BAAA),
        # even when the canonical owner's run is a local delivery (the view-only owner must not inherit a local hold).
        for canonical_lines in ('delivery: other\nconfirmed-by: other\n', 'delivery: local\nconfirmed-by: other\n'):
            with self.subTest(diverged_canonical=canonical_lines):
                shutil.rmtree(Path(self.tmp.name) / 'state', ignore_errors=True)
                path.write_text(other_paused)
                control.write_control(path, dict(state, card_text=original + canonical_lines))
                self.assertEqual([(self.stop(session='host-1') or {}).get('decision') for _ in range(4)], ['block'] * 4)
                self.assertEqual([(self.stop(session='host-2') or {}).get('decision') for _ in range(2)], ['block', None])

        # Conflicting duplicate delivery values hold permanently and match local_run_root() regardless of line order.
        for order in (('delivery: local', 'delivery: pr-only'), ('delivery: pr-only', 'delivery: local')):
            with self.subTest(duplicate_delivery=order):
                shutil.rmtree(Path(self.tmp.name) / 'state', ignore_errors=True)
                path.unlink(missing_ok=True)
                control.write_control(path, dict(state, card_text=paused + ''.join(f'{line}\n' for line in order)))
                with self.assertRaisesRegex(control.state_files.InvalidAuthority, 'Duplicate delivery'):
                    control.read(path)
                self.assertEqual([(self.stop(session='host-1') or {}).get('decision') for _ in range(4)], ['block'] * 4)
                control.write_control(path, dict(state, card_text=original + ''.join(f'{line}\n' for line in order)))
                self.assertEqual(gate.local_run_root(self.repo, 'host-1'), self.repo)

        # Diagnostic delivery normalization does not relax pre_grant binding checks on conflicting delivery lines.
        pre_grant = support.load_script('pre_grant.py')
        granted = (original + 'delivery: local\ngrant: local-delivery\ngrant-scope: local\n'
                   'grant-until: 2099-01-01T00:00:00Z\n')
        granted += f'grant-binding: {pre_grant.binding(path, granted)}\n'
        self.assertIsNone(pre_grant.covers(path, granted, 'local-delivery', scope=('local',)))
        tampered = granted.replace('delivery: local\n', 'delivery: pr-only\ndelivery: local\n', 1)
        self.assertIn('does not cover', pre_grant.covers(path, tampered, 'local-delivery', scope=('local',)))
        self.assertEqual(pre_grant.rebound(path, tampered, tampered.replace('host-1', 'host-1, host-2')), {})

        # Isolated duplicate authority fields (including all grant lines) raise InvalidAuthority and keep attribution.
        for key, lines in (
            ('confirmed-by', ('confirmed-by: human', 'confirmed-by: human')),
            ('grant', ('grant: confirm', 'grant: merge')),
            ('grant-scope', ('grant-scope: local', 'grant-scope: acme/widgets main')),
            ('grant-until', ('grant-until: 2027-01-01T00:00:00Z', 'grant-until: 2027-01-02T00:00:00Z')),
            ('grant-binding', ('grant-binding: a', 'grant-binding: b')),
        ):
            with self.subTest(duplicate_key=key):
                shutil.rmtree(Path(self.tmp.name) / 'state', ignore_errors=True)
                path.unlink(missing_ok=True)
                control.write_control(path, dict(state, card_text=original + ''.join(f'{line}\n' for line in lines)))
                with self.assertRaisesRegex(control.state_files.InvalidAuthority, f'Duplicate {key}'):
                    control.read(path)
                stops = [self.stop(session='host-1') for _ in range(4)]
                self.assertEqual([(stop or {}).get('decision') for stop in stops], ['block'] * 4)
                self.assertIn(f'Duplicate {key}', stops[-1]['reason'])

        # A paused canonical run with malformed authority holds once (Unchecked), not forever.
        shutil.rmtree(Path(self.tmp.name) / 'state', ignore_errors=True)
        paused_bad = paused + 'delivery: other\nconfirmed-by: other\n'
        path.unlink(missing_ok=True)
        control.write_control(path, dict(state, card_text=paused_bad))
        self.assertEqual([(self.stop(session='host-1') or {}).get('decision') for _ in range(2)], ['block', None])

        # Structural checks on the control record stay enforced even when authority fields are also malformed.
        for name, corrupt in (
            ('control-mismatch', dict(state, card_text=original.replace(state['run_id'], 'wrong-id') + 'delivery: other\n')),
            ('bad-pending-view', dict(state, card_text=original + 'delivery: other\n', pending_view='not-a-digest')),
            ('bad-schema', dict(state, schema=2, card_text=original + 'delivery: other\n')),
        ):
            with self.subTest(structural=name):
                path.unlink(missing_ok=True)
                control.write_control(path, corrupt)
                self.assertEqual(gate.diagnostic_states(path), ({}, {}))
                with self.assertRaisesRegex(ValueError, 'Unreadable'):
                    control.read(path)

    def test_a_run_in_no_known_phase_or_working_without_its_boards_tickets_holds_the_stop(self):
        # A phase written by hand is held to what `autopilot_card.py phase` checks.
        path = self.card(phase='dispatch (inline)')
        setter = shlex.join(['python3', str(ROOT / 'scripts/autopilot_card.py'), 'phase', str(path), '<phase>'])
        self.assertEqual(self.check(session='host-1'), [
            f"{path}: this session's autopilot run has phase 'dispatch (inline)', none of align, refine, dispatch, pr: "
            f'set it with `{setter}`', self.gap(path)])
        new = shlex.join(['python3', str(ROOT / 'scripts/next_tickets.py'), '--repo', str(self.repo), 'run', '--new',
                          '<title>'])
        for phase in ('dispatch', 'pr'):
            with self.subTest(phase=phase):
                self.card(phase=phase)
                self.assertEqual(self.check(session='host-1'), [
                    f"{path}: this session's autopilot run is in {phase} with no tickets on its local board: write each "
                    f'with `{new}`', self.gap(path)])
        for board in (None, 'jira', 'https://'):
            with self.subTest(board=board):
                self.card(phase='dispatch', board=board)
                self.assertEqual(self.check(session='host-1'), [
                    f"{path}: this session's autopilot run is in dispatch with no board: write `board: local` or the "
                    "tracker's URL in the card's State", self.gap(path)])
        self.card(phase='dispatch', board='https://linear.app/team/project/x')
        self.assertEqual(self.check(session='host-1'), [self.gap(path)])
        # Only a ticket file is a ticket; notes beside them are not.
        (path.parent / 'issues').mkdir()
        (path.parent / 'issues' / 'history.md').write_text('# T1 done\nticket: run/01, in the ledger\n')
        (path.parent / 'issues' / '00-draft.md').write_text('---\nticket: run/00\n')  # Never closed: no ticket.
        self.card(phase='pr')
        self.assertEqual(len(self.check(session='host-1')), 2)
        # A section after the State is not the State.
        self.card(phase='dispatch (inline)')
        path.write_text(path.read_text() + '\n## Notes\nphase: refine\n')
        self.assertIn("has phase 'dispatch (inline)'", self.check(session='host-1')[0])
        (path.parent / 'issues' / '01-task.md').write_text('---\nticket: run/01\nstatus: ready\n---\n')
        self.card(phase='dispatch')
        self.assertEqual(self.check(session='host-1'), [self.gap(path)])
        self.card(phase='dispatch (inline)', session='host-2')
        self.assertEqual(self.check(session='host-1'), [])

    def test_the_templates_unconfirmed_line_is_not_a_confirmation(self):
        for confirmed in ('no | <date> "<the user\'s words>"', 'No', 'no (waiting)'):
            with self.subTest(confirmed=confirmed):
                self.card(confirmed=confirmed)
                self.assertEqual(self.check(session='host-1'), [])

    def test_a_confirmed_card_of_this_session_without_a_terminal_state_or_evidence_holds_the_stop(self):
        # Rule: no run ends silently. Only this session's confirmed card with `terminal:` or `evidence:` empty holds.
        path = self.card()
        self.assertEqual(self.check(session='host-1'), [self.gap(path)])
        self.assertEqual(self.stop(session='host-1')['reason'], f'Stopping now leaves these gaps:\n- {self.gap(path)}\n')
        self.card(terminal='delivered')
        self.assertEqual(self.check(session='host-1'), [self.gap(path)])
        self.card(evidence='abc123')
        self.assertEqual(self.check(session='host-1'), [self.gap(path)])
        self.card(terminal='finished-ish', evidence='abc123')
        self.assertEqual(self.check(session='host-1'), [self.gap(path)])
        for state in self.STATES:  # A tracker holds its own tickets; a local board's delivery is checked below.
            self.card(terminal=state, evidence='abc123', board='https://linear.app/team/project/x')
            if state in ('delivered','delivered-local','merged'):
                self.assertIn('no review report',self.check(session='host-1')[0])
            else:
                self.assertEqual(self.check(session='host-1'), [], state)
        self.card(confirmed='no')
        self.assertEqual(self.check(session='host-1'), [])
        self.card(session='host-2')
        self.assertEqual(self.check(session='host-1'), [])
        self.card(session='host-1')
        self.assertEqual(self.check(), [])
        # Rule: a card names each host session its confirming shell exported; each one is held.
        path = self.card(session='outer-1, host-1')
        self.assertEqual((self.check(session='host-1'), self.check(session='outer-1')), ([self.gap(path)], [self.gap(path)]))
        self.assertEqual((self.check(session='host-2'), self.check(session='host')), ([], []))
        # `confirm` takes a State heading with trailing spaces; the hold reads the same card.
        path.write_text(path.read_text().replace('\n## State\n', '\n## State  \n'))
        self.assertEqual(self.check(session='host-1'), [self.gap(path)])

    def test_a_delivered_terminal_state_holds_the_stop_while_its_workstream_is_not_delivered(self):
        # Delivered, delivered-local and merged are held to the workstream's
        # delivery: its own check problems, its tickets done and the evidence `next_tickets.py --delivery` judges.
        new = shlex.join(['python3', str(ROOT / 'scripts/next_tickets.py'), '--repo', str(self.repo), 'run', '--new',
                          '<title>'])
        path = self.card(terminal='merged', evidence='PR 1 merged', phase='pr')

        def held(problems, terminal='merged'):
            return [f"{path}: this session's autopilot run records `terminal: {terminal}` while its workstream is not "
                    f"delivered: {problems}; finish what it names, or record the terminal state that fits"]
        self.assertEqual(self.check(session='host-1'), held(f'its local board has no tickets: write each with `{new}`'))
        issues = self.repo / '.scratch/run/issues'
        issues.mkdir(parents=True)
        ticket = issues / '01-task.md'
        ticket.write_text('---\nticket: run/01\nstatus: implementing\nblocked_by: []\ntouches: []\ndevices: []\n---\n')
        review = self.repo / '.scratch/run/reports/spec-review.md'
        for terminal in ('delivered', 'delivered-local', 'merged'):
            with self.subTest(terminal=terminal):
                self.card(terminal=terminal, evidence='PR 1 merged', phase='pr')
                self.assertEqual(self.check(session='host-1'),
                                 held(f'tickets not done: run/01 (implementing); no review report at {review}', terminal))
        # A delivered card names its board, or nothing would hold it.
        for board in (None, 'jira', 'Local'):
            with self.subTest(board=board):
                self.card(terminal='merged', evidence='x', phase='pr', board=board)
                self.assertEqual(self.check(session='host-1'), [
                    f"{path}: this session's autopilot run records `terminal: merged` with no board: write "
                    "`board: local` or the tracker's URL in the card's State"])
        self.card(terminal='merged', board='https://linear.app/team/project/x', evidence='x', phase='pr')
        self.assertEqual(self.check(session='host-1'), held(f'no review report at {review}'))
        # Pauses and another session's card are outside this hold.
        for fields in (dict(terminal='blocked'), dict(terminal='waiting-on-user'), dict(terminal='merged', session='host-2')):
            with self.subTest(fields=fields):
                self.card(**{'evidence': 'x', 'phase': 'pr', **fields})
                self.assertEqual(self.check(session='host-1'), [])
        # A workstream that delivered: its ticket done and accepted, reviewed and E2E-passed at main's head.
        git = ['git', '-C', str(self.repo), '-c', 'user.name=t', '-c', 'user.email=t@t']
        subprocess.run([*git, 'checkout', '-q', '-B', 'main'], check=True)
        heads = []
        for message in ('start', 'work'):
            subprocess.run([*git, 'commit', '-q', '--allow-empty', '-m', message], check=True)
            heads.append(subprocess.run([*git, 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip())
        start, head = heads
        accepted = ticket.read_text().replace('status: implementing', f"status: done\naccepted: {'a' * 40}\n"
                                                                       f"accepted_report: {'b' * 64}")
        ticket.write_text(accepted)
        review.parent.mkdir(parents=True, exist_ok=True)
        evidence = (f'---\nworkstream_branch: main\nreview_status: clean\ndocumentation_status: passed\n'
                    f'review_head: {head}\nreview_base: {start}\nreview_diff_base: {start}\ne2e_status: passed\n'
                    f'e2e_head: {head}\nreview_by: review/run/1\ne2e_by: e2e/run/1\n---\n')
        review.write_text(evidence)
        support.collected_attempt(self.repo, 'run', 'review/run/1', review, job='diff-review', head=head)
        support.collected_attempt(self.repo, 'run', 'e2e/run/1', review, job='e2e-gate', head=head)
        (self.repo / '.scratch/crew.md').write_text('# Crew\n- run: builder\n')
        (self.repo / '.scratch/run/reports/dispatch.md').write_text('## Candidate ADRs\n\nNone: a fixture run.\n')
        # The owner's merge settles what the PR listed as unproven; a run that ends `delivered` must prove it, on a
        # tracker's board as on a local one, without asking the tracker.
        self.card(terminal='merged', evidence='PR 1 merged', phase='pr')
        self.assertEqual(self.check(session='host-1'), [])
        missing_proof = held(f'criterion 1 is not proven: Given x, then y. (no reviewer or verifier judged it at {head}); '
                             f"no saved pass of the pull request's checks at {head}: once they pass, run next_tickets.py "
                             f'--repo {self.repo} run --checks-passed <PR URL>', 'delivered')
        for board in ('https://linear.app/team/project/x', 'local'):
            self.card(terminal='delivered', evidence='PR 1', phase='pr', board=board)
            self.assertEqual(self.check(session='host-1'), missing_proof)
        # Another workstream's problem is not this session's to fix, so it holds nothing here; this
        # workstream's own does.
        other = self.repo / '.scratch/other/issues'
        other.mkdir(parents=True)
        support.ticket_file(self.repo, 'other/01', 'done', accepted=False)
        support.ticket_file(self.repo, 'other/02', 'implementing')
        support.ticket_file(self.repo, 'other/03', blocked_by='x')
        self.assertEqual(self.check(session='host-1'), missing_proof)
        # Nor is another workstream's file that cannot be read, as text or at all.
        (other / '04-task.md').write_bytes(b'---\nticket: other/04\nstatus: \xff\n---\n')
        unreadable = other / '05-task.md'
        unreadable.write_text('---\nticket: other/five\n---\n')
        unreadable.chmod(0)
        self.addCleanup(unreadable.chmod, 0o644)
        self.assertEqual(self.check(session='host-1'), missing_proof)
        # A ticket of it waiting on one in another workstream's refused file waits on a ticket the board
        # cannot judge, not on one missing, so leaving that file out makes no problem of its own.
        ours = issues / '02-task.md'
        ours.write_text(accepted.replace('run/01', 'run/02').replace('blocked_by: []', 'blocked_by: [other/03, other/04]'))
        self.assertEqual(self.check(session='host-1'), missing_proof)
        # One it waits on that no file there holds is still missing.
        ours.write_text(accepted.replace('run/01', 'run/02').replace('blocked_by: []', 'blocked_by: [other/99]'))
        self.assertEqual(self.check(session='host-1'), held('run/02: blocked_by other/99 does not exist', 'delivered'))
        ours.unlink()
        # A cycle between this workstream and another is its own.
        ours = issues / '02-task.md'
        ours.write_text(accepted.replace('run/01', 'run/02').replace('blocked_by: []', 'blocked_by: [other/01]'))
        support.ticket_file(self.repo, 'other/01', 'done', blocked_by='run/01')
        cycle = self.check(session='host-1')
        self.assertEqual(len(cycle), 1)
        self.assertRegex(cycle[0], r"while its workstream is not delivered: workstream dependency cycle: "
                                   r"(other -> run -> other|run -> other -> run); finish what it names")
        ours.unlink()
        support.ticket_file(self.repo, 'other/01', 'done')
        # The check names every cycle, so another workstream's cycle hides none of this one's.
        for number, waits in (('01', '02'), ('02', '01')):
            support.ticket_file(self.repo, f'alpha/{number}', 'done', blocked_by=f'alpha/{waits}')
        ours.write_text(accepted.replace('run/01', 'run/02').replace('blocked_by: []', 'blocked_by: [run/02]'))
        cycle = self.check(session='host-1')
        self.assertEqual(len(cycle), 1)
        self.assertIn('while its workstream is not delivered: ticket dependency cycle: run/02 -> run/02; finish', cycle[0])
        # Nor does a cycle sharing an edge with this one, as alpha/01 <- beta/01 <- alpha/01 shares
        # beta/01 <- alpha/01 with alpha/01 <- run/02 <- beta/01 <- alpha/01.
        for name, waits in (('alpha/01', 'beta/01, run/02'), ('alpha/02', ''), ('beta/01', 'alpha/01')):
            support.ticket_file(self.repo, name, 'done', blocked_by=waits)
        ours.write_text(accepted.replace('run/01', 'run/02').replace('blocked_by: []', 'blocked_by: [beta/01]'))
        cycle = self.check(session='host-1')
        self.assertEqual(len(cycle), 1)
        self.assertRegex(cycle[0], r'ticket dependency cycle: [^;]*run/02')
        self.assertRegex(cycle[0], r'workstream dependency cycle: [^;]*run')
        ours.unlink()
        ticket.write_text(accepted.replace(f"accepted: {'a' * 40}\naccepted_report: {'b' * 64}\n", ''))
        self.assertEqual(self.check(session='host-1'), held(
            'run/01: status done with no acceptance; accept it with --accept run/01, or --accept run/01 --delivered-by'
            ' <url> for a merged PR or successful CI run', 'delivered'))
        ticket.write_text(accepted)
        # Deleting its branch after the merge changes nothing while main holds its reviewed and E2E heads.
        review.write_text(evidence.replace('workstream_branch: main', 'workstream_branch: feat/run'))
        self.assertEqual(self.check(session='host-1'), missing_proof)
        subprocess.run([*git, 'reset', '-q', '--hard', start], check=True)
        self.assertIn('not an existing branch', self.check(session='host-1')[0])

    def test_a_ticket_file_that_is_not_text_is_named_not_taken_for_no_tickets(self):
        issues = self.repo / '.scratch/run/issues'
        issues.mkdir(parents=True)
        (issues / '01-task.md').write_bytes(b'\xff---\n')
        path = self.card(terminal='merged', evidence='PR 1 merged', phase='pr')
        self.assertEqual(self.check(session='host-1'), self.refused_delivery(path,
            f"{issues / '01-task.md'}: cannot be read: 'utf-8' codec can't decode byte 0xff in position 0: invalid start "
            'byte'))
        (issues / '01-task.md').write_text('---\nstatus: ready\nblocked_by: []\ntouches: []\ndevices: []\n---\n')
        self.assertEqual(self.check(session='host-1'), self.refused_delivery(path,
            f"{issues / '01-task.md'}: missing ticket front matter"))

    def test_a_refused_ticket_names_its_repair_without_service_retry_advice(self):
        issues = self.repo / '.scratch/run/issues'
        support.ticket_file(self.repo, 'run/one', 'done', path=issues / '01-task.md', accepted=False)
        path = self.card(terminal='merged', evidence='PR 1 merged', phase='pr')
        gaps = self.refused_delivery(path, f"{issues / '01-task.md'}: invalid ticket id 'run/one'")
        self.assertEqual(self.check(session='host-1'), gaps)
        self.assertEqual(self.stop(session='host-1'), {'decision': 'block', 'reason':
            f'Stopping now leaves these gaps:\n- {gaps[0]}\n'})

    def test_a_delivery_that_cannot_be_checked_still_holds_the_stop(self):
        issues = self.repo / '.scratch/run/issues'
        path = self.card(terminal='merged', evidence='PR 1 merged', phase='pr')
        support.ticket_file(self.repo, 'run/01', 'done')
        reports = self.repo / '.scratch/run/reports'
        reports.mkdir(parents=True)
        (reports / 'spec-review.md').write_text('---\nreview_status: clean\ndocumentation_status: passed\n'
                                                'e2e_status: passed\nreview_by: review/run/1\ne2e_by: e2e/run/1\n---\n')
        sqlite3.connect(reports / 'workers.sqlite').close()
        self.assertEqual(self.check(session='host-1'), [
            "could not check delivery of run: "
            "no such table: attempts"])
        for _ in range(4):
            self.assertEqual(self.stop(session='host-1')['decision'],'block')
        unreadable = issues / '02-task.md'
        unreadable.write_text('---\nticket: run/02\n---\n')
        unreadable.chmod(0)
        self.addCleanup(unreadable.chmod, 0o644)
        self.assertEqual(self.check(session='host-1'), self.refused_delivery(path,
            f"{unreadable}: cannot be read: [Errno 13] Permission denied: '{unreadable}'"))

    def test_a_live_worker_with_a_running_wait_lets_the_run_yield_but_a_lost_one_does_not(self):
        # Rule: a yield while a worker of the card's workstream holds a running wait that will wake the host is not an end;
        # the card hold applies again once the wait is lost.
        path = self.card(slug='workstream')
        self.lifecycle('register', 'workstream/01/1', assignment='workstream/01', repo=str(self.repo), worktree=str(self.repo),
                       head='head-1', execution=str(self.execution), runtime='claude', worker='pane-1',
                       native_session='native-1', owned=True,
                       packet=str(support.assignment_file(self.execution.parent, 'ticket')))
        self.lifecycle('startup', 'workstream/01/1', native=str(self.native('workstream/01/1')))
        self.lifecycle('submitted', 'workstream/01/1', evidence=['native.jsonl:2:accepted prompt'])
        pidfile = self.start_wait('workstream/01/1')
        self.assertEqual(self.check(session='host-1'), [])
        self.lose_wait(pidfile)
        self.assertEqual(self.check(session='host-1'), [f'{self.state}: workstream/01/1: wait process lost', self.gap(path)])

    def test_a_native_child_with_recorded_startup_and_an_armed_notified_wait_lets_the_run_yield(self):
        path = self.card(slug='workstream')
        child = self.state.parent / 'child-execution.json'
        child.write_text(json.dumps(dict(json.loads(self.execution.read_text()), native_dispatch=True)))
        self.lifecycle('register', 'workstream/01/1', assignment='workstream/01', repo=str(self.repo), worktree=str(self.repo),
                       head='head-1', execution=str(child), runtime='claude', worker='helper-1',
                       native_session='native-1', owned=True,
                       packet=str(support.assignment_file(self.execution.parent, 'ticket')))
        self.lifecycle('startup', 'workstream/01/1', native=str(self.native('workstream/01/1')))
        pidfile = self.start_wait('workstream/01/1')
        self.assertEqual(self.check(session='host-1'), [])
        self.lose_wait(pidfile)
        self.assertEqual(self.check(session='host-1'), [self.gap(path)])  # The lifecycle names no worker gap for it.

    def test_native_completion_notifications_let_the_run_yield_without_a_terminal_state(self):
        path = self.card(slug='workstream', session='codex-host')
        child = self.state.parent / 'child-execution.json'
        child.write_text(json.dumps(dict(json.loads(self.execution.read_text()), native_dispatch=True, settings={})))
        for runtime in ('pi', 'codex', 'claude'):
            with self.subTest(runtime=runtime):
                attempt = f'workstream/{runtime}/1'
                session = codex_child_session(attempt) if runtime == 'codex' else f'native-{runtime}'
                env = {'CODEX_SESSION_ID': 'codex-host'}
                self.lifecycle('register', attempt, assignment=f'workstream/{runtime}', repo=str(self.repo),
                               worktree=str(self.repo), head='head-1', execution=str(child), runtime=runtime,
                               worker=f'helper-{runtime}', native_session=session, owned=True, env=env,
                               packet=str(support.assignment_file(child.parent, 'ticket')))
                self.assertTrue(self.check(session='codex-host'))  # A launch alone proves no completion channel.
                native = session_record(child.parent / f'{runtime}.jsonl', runtime, session, self.repo,
                                        child=runtime == 'codex')
                self.lifecycle('startup', attempt, native=str(native), env=env)
                self.assertEqual(self.check(session='codex-host'), [])
                self.assertIsNone(self.stop(session='codex-host'))
                self.assertRegex(path.read_text(), r'(?m)^terminal:\s*$')

    def test_a_collected_native_result_needs_continuation_instead_of_another_completion_notice(self):
        path = self.card(slug='workstream')
        child = self.state.parent / 'child-execution.json'
        child.write_text(json.dumps(dict(json.loads(self.execution.read_text()), native_dispatch=True, settings={})))
        attempt = 'workstream/01/1'
        self.lifecycle('register', attempt, assignment='workstream/01', repo=str(self.repo), worktree=str(self.repo),
                       head='head-1', execution=str(child), runtime='pi', worker='helper-1',
                       native_session='native-1', owned=True,
                       packet=str(support.assignment_file(child.parent, 'ticket')))
        self.lifecycle('startup', attempt, native=str(self.native(attempt)))
        report = self.state.parent / 'failed.md'
        report.write_text('Worker failed; continue with recovery.\n')
        self.lifecycle('result', attempt, status='failed', head='head-1', report=str(report), evidence=['worker.log'])
        self.assertEqual(self.check(session='host-1'), [self.gap(path)])

    def test_a_submitted_native_worker_without_a_watcher_does_not_release_the_run(self):
        path = self.card(slug='workstream')
        child = self.state.parent / 'child-execution.json'
        child.write_text(json.dumps(dict(json.loads(self.execution.read_text()), native_dispatch=True, settings={})))
        attempt = 'workstream/01/1'
        self.lifecycle('register', attempt, assignment='workstream/01', repo=str(self.repo), worktree=str(self.repo),
                       head='head-1', execution=str(child), runtime='pi', worker='helper-1',
                       native_session='native-1', owned=True,
                       packet=str(support.assignment_file(child.parent, 'ticket')))
        self.lifecycle('startup', attempt, native=str(self.native(attempt)))
        self.lifecycle('submitted', attempt, evidence=['native.jsonl:2:accepted prompt'])
        self.assertEqual(self.check(session='host-1'), [f'{self.state}: {attempt}: no armed wait', self.gap(path)])


if __name__ == '__main__':
    unittest.main()

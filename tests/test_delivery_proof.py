"""Exercise delivery against a real integrated receipt and retained observations."""
import json
from unittest.mock import patch
import unittest

import support
import test_refresh_report as refresh
import verification as v
import run_control


class Delivery(unittest.TestCase):
    def setUp(self):
        case = refresh.Refresh()
        case.setUp()
        self.addCleanup(case.doCleanups)
        c = self.c = case.c
        c.integrated()
        self.root = c.root
        case.reports = self.reports = c.root/'reports'
        self.card = c.root/'autopilot.md'
        self.card.write_text('## State\nboard: https://tracker.example/project\nphase: pr\n')
        c.source.update(kind='remote')
        hosted = self.root/'hosted.md'
        hosted.write_text(c.ticket.read_text().replace('loads','CI'))
        c.scope['sources'].append(dict(c.source,kind='hosted',ticket='fx',path=hosted.name,
            criteria=v.check_receipts.criteria(hosted)['criteria'],rules=[dict(c.rule,phase='completion')]))
        c.freeze()
        self.snapshot = dict(board='https://tracker.example/project', tickets={'T1':[]},
                             criteria={'T1':c.source['criteria']}, done=['T1'])
        env = patch.dict('os.environ', ZLOOP_NATIVE_BOARD=json.dumps(self.snapshot))
        env.start()
        self.addCleanup(env.stop)
        support.research_fixture(c.root,['T1'])
        binding = run_control.research(c.root,phase='pr')
        c.state.update(ready=binding['decisions'],research_sha256=binding['sha256'])
        self.case = case
        self.render()

    def render(self, code=0):
        self.case.save()
        self.case.approve()
        self.assertEqual(v.run('render',self.root,self.c.head),code)

    def view(self, phase='publication', owner=False):
        return v.delivery(self.root,self.c.head,phase,owner)

    def complete(self):
        c = self.c
        c.state['phase'] = 'completion'
        c.source = c.scope['sources'][1]
        c.add_attempt('2','loaded')
        support.research_fixture(c.root,['T1'])
        self.render()
        self.assertIsNone(run_control.delivery_problem(self.card,completion=True))

    def test_terminal_and_interrupted_transfer(self):
        self.complete()
        original = self.card.read_text()
        report = self.reports/'verification.json'
        for terminal in run_control.ENDED:
            with self.subTest(terminal=terminal):
                evidence = f'feat/fx: {self.c.head} delivery passed' if terminal == 'delivered-local' else 'PR'
                values = run_control.card_fields(self.card)
                self.assertIsNone(run_control.local_delivery_problem(self.card,values,terminal,evidence))
                state = dict(card_text=original+f'terminal: {terminal}\nevidence: {evidence}\n',
                             pending_view=run_control.digest(original))
                saved = report.read_bytes()
                report.unlink()
                try:
                    with self.assertRaisesRegex(ValueError,'delivery verification failed'):
                        run_control.recover(self.card,state)
                    self.assertEqual(self.card.read_text(),original)
                finally:
                    report.write_bytes(saved)

    def add_passing_source(self, source):
        c = self.c
        path = self.root/'different.md'
        path.write_text(c.ticket.read_text().replace('loads','different'))
        c.source = dict(source,path=path.name,criteria=v.check_receipts.criteria(path)['criteria'])
        self.assertNotEqual(c.source['criteria'],source['criteria'])
        c.scope['sources'].append(c.source)
        c.add_attempt('3','loaded')
        support.research_fixture(c.root,['T1'])
        c.scope['sources'].sort(key=v.canonical)
        c.freeze()

    def test_conflicting_remote_criteria(self):
        self.complete()
        c = self.c
        source = c.scope['sources'][0]
        self.add_passing_source(source)
        for reverse in (False, True):
            c.scope['sources'].sort(key=v.canonical,reverse=reverse)
            self.render(code=1)
            report = json.loads((self.reports/'verification.json').read_bytes())
            self.assertEqual([claim['verdict'] for claim in report['claims']], [v.PASS]*3)
            for digest in (source['criteria'],c.source['criteria']):
                snapshot = dict(self.snapshot,criteria={'T1':digest})
                for phase in ('publication','completion'):
                    with self.subTest(reverse=reverse,digest=digest,phase=phase), patch.dict(
                            'os.environ', ZLOOP_NATIVE_BOARD=json.dumps(snapshot)):
                        result = self.view(phase)
                        problem = run_control.delivery_problem(self.card,completion=phase=='completion')
                        self.assertFalse(result['ok'])
                        self.assertTrue(problem)
                        self.assertIn('G1 Conflicting remote ticket criteria',result['gaps'])

    def test_delivery_rechecks_conflicting_frozen_sources(self):
        self.complete()
        c = self.c
        # Keep the passing report fixed so only delivery sees the changed freeze.
        with patch.object(v, 'build', return_value=v.build(self.root,c.head)):
            self.assertTrue(self.view('completion')['ok'])
            self.add_passing_source(c.scope['sources'][0])
            for reverse in (False, True):
                c.scope['sources'].sort(key=v.canonical,reverse=reverse)
                c.freeze()
                self.assertIsNone(v.remote_criteria(c.scope['sources']))
                for phase in ('publication','completion'):
                    with self.subTest(reverse=reverse,phase=phase):
                        result = self.view(phase)
                        self.assertFalse(result['ok'])
                        self.assertEqual(result['gaps'],['Conflicting remote ticket criteria'])

    def test_workstream_sources_can_share_a_slug(self):
        self.complete()
        self.add_passing_source(dict(self.c.source,kind='project'))
        self.render()
        self.assertIsNone(run_control.delivery_problem(self.card,completion=True))

    def test_ticket_proof_cannot_be_optional_or_deferred(self):
        self.complete()
        c = self.c
        ticket = c.scope['sources'][0]
        artifact = self.reports/'evidence/A/1'/c.head/'log'
        self.assertTrue(self.view('completion')['ok'])
        artifact.unlink()
        for change, phase in [(dict(required=False), 'completion'), (dict(phase='completion'), 'publication')]:
            with self.subTest(change=change):
                ticket['rules'] = [dict(c.rule, **change)]
                c.state['phase'] = phase
                c.freeze()
                report = v.resolve(self.root, c.scope, c.state, c.head)
                claim = next(row for row in report['claims'] if row['ticket'] == 'T1')
                self.assertTrue(claim['required'])
                self.assertEqual(claim['phase'], 'publication')
                self.assertEqual(claim['verdict'], v.FAIL)
                self.assertIn('Missing or changed observation', [g['reason'] for g in report['gaps']])
                self.assertEqual(report['verdict'], v.FAIL)
                self.render(code=1)
                self.assertFalse(self.view(phase)['ok'])

    def test_board_reports_missing_independent_binding(self):
        self.complete()
        (self.reports/'review.json').unlink()
        result = support.run_cli(support.script('next_tickets.py'),'--repo',str(self.root.parents[1]),
                                 'fx','--delivery','--completion')
        self.assertEqual(result.returncode,1)
        self.assertIn('G1 Missing independent review or E2E binding',result.stderr)
        self.assertNotIn(str(self.root),result.stderr)

    def test_reject_malformed_tracker_completion(self):
        self.complete()
        for done in ({'T1':False}, 'T1', ['T1','T1'], [], [''], [' '], [1], [None], [[]], ['T2'], None):
            with self.subTest(done=done), patch.dict('os.environ',
                    ZLOOP_NATIVE_BOARD=json.dumps(dict(self.snapshot,done=done))):
                self.assertFalse(self.view('completion')['ok'])
                self.assertTrue(run_control.delivery_problem(self.card,completion=True))

    def test_report_access_authority(self):
        self.complete()
        support.run_card(self.card,board=self.snapshot['board'],phase='pr')
        for managed in (False, True):
            if managed:
                state = run_control.adopt(self.card,'confirmed run')
            original = self.card.read_text()
            self.assertIsNone(run_control.delivery_problem(self.card,completion=True))
            for entries in [('local','remote'),('remote','local'),('local','local'),('other',),('',)]:
                with self.subTest(managed=managed,entries=entries):
                    text = original + ''.join(f'report-access: {entry}\n' for entry in entries)
                    self.card.write_text(text)
                    if managed:
                        run_control.write_control(self.card,dict(state,card_text=text))
                    with self.assertRaisesRegex(ValueError,'report-access'):
                        run_control.card_fields(self.card)
                    self.assertFalse(self.view('completion')['ok'])
                    self.assertTrue(run_control.delivery_problem(self.card,completion=True))
            self.card.write_text(original)

    def failed_probe(self, mutate):
        self.complete()
        self.share()
        self.body = b'wrong bytes'
        self.assertEqual(self.view('completion')['availability'],'owner only')

        def read(size):
            mutate()
            return self.body

        self.open.return_value.__enter__.return_value.read.side_effect = read
        result = self.view('completion',owner=True)
        self.assertFalse(result['ok'])
        self.assertNotIn('link',result)
        self.assertTrue(result['gaps'])

    def test_failed_probe_loses_log(self):
        self.failed_probe(lambda: self.c.log.unlink())

    def test_failed_probe_reopens_research(self):
        self.failed_probe(lambda: support.block_research(self.root))

    def test_board_reports_safe_gaps(self):
        self.complete()
        self.c.log.unlink()
        result = support.run_cli(support.script('next_tickets.py'),'--repo',str(self.root.parents[1]),
                                 'fx','--delivery','--completion')
        self.assertEqual(result.returncode,1)
        self.assertRegex(result.stderr,r'G[0-9]+ Missing or changed observation')
        self.assertNotIn(str(self.root),result.stderr)

    def test_board_filters_private_diagnostics(self):
        import next_tickets as board
        with patch.object(board, 'structural_problems', return_value=[]), \
                patch.object(board, 'review_front_matter', return_value=dict(review_head=self.c.head)), \
                patch.object(board.subprocess, 'run') as check:
            check.return_value.returncode = 1
            check.return_value.stdout = json.dumps(dict(
                gaps=['G1 Missing observation', 'G2 Missing '+str(self.c.log)], link=str(self.root)))
            check.return_value.stderr = str(self.root)
            self.assertEqual(board.delivery_problems('fx'), [
                f'verification failed for completion at {self.c.head}: G1 Missing observation'])

    def test_tracker_completion_rechecks_interrupted_projection(self):
        self.complete()
        self.assertIn('PR-only',run_control.local_delivery_problem(
            self.card,dict(delivery='pr-only'),'delivered-local','PR'))
        original = self.card.read_text()
        state = dict(card_text=original+'terminal: delivered\nevidence: PR\n',
                     pending_view=run_control.digest(original))
        self.c.log.unlink()
        with self.assertRaisesRegex(ValueError,'delivery verification failed'):
            run_control.recover(self.card,state)
        self.assertEqual(self.card.read_text(),original)
        self.assertTrue(run_control.delivery_problem(self.card))

    def test_independent_review_and_e2e(self):
        self.assertTrue(self.view()['ok'])
        original = self.c.report.read_text()
        for field in ('review_by','e2e_by'):
            self.c.report.write_text(original.replace(field,'missing'))
            self.assertFalse(self.view()['ok'])

    def test_reopen_after_acceptance(self):
        self.assertTrue(self.view()['ok'])
        support.block_research(self.root)
        self.render()
        self.assertFalse(self.view()['ok'])

    def test_hosted_phase(self):
        c = self.c
        self.assertTrue(self.view()['ok'])
        self.assertFalse(self.view('completion')['ok'])
        source = c.scope['sources'].pop()
        c.freeze()
        self.render()
        self.assertFalse(self.view()['ok'])
        c.scope['sources'].append(source)
        c.freeze()
        self.render()
        self.assertTrue(self.view()['ok'])
        self.assertFalse(self.view('completion')['ok'])
        c.state['phase'] = 'completion'
        self.case.save()
        self.case.approve()
        self.assertEqual(v.run('render',self.root,c.head),1)
        self.assertFalse(self.view('completion')['ok'])
        c.source = source
        c.add_attempt('2','failed')
        support.research_fixture(c.root,['T1'])
        self.case.save()
        self.case.approve()
        self.assertEqual(v.run('render',self.root,c.head),1)
        self.assertFalse(self.view('completion')['ok'])

    def test_original_receipt_and_git_record(self):
        self.assertTrue(self.view()['ok'])
        gate = v.read((self.reports/'review.json').read_bytes())['integrated']
        record = run_control.state_files.full_gate_records(self.root.parents[1])/(gate['run_id']+'.json')
        saved = record.read_bytes()
        record.unlink()
        self.assertFalse(self.view()['ok'])
        record.write_bytes(saved)
        v.Path(gate['receipt']).rename(self.root/'copy')
        self.assertFalse(self.view()['ok'])

    def test_artifact_loss(self):
        self.assertTrue(self.view()['ok'])
        self.c.log.unlink()
        self.assertFalse(self.view()['ok'])

    def test_brief_read_only(self):
        self.c.log.unlink()
        def snapshot():
            return {p:p.stat().st_mtime_ns for p in self.root.rglob('*')}
        before = snapshot()
        result = self.view(owner=True)
        self.assertTrue(result['gaps'])
        self.assertNotIn('link',result)
        self.assertEqual(before,snapshot())

    def test_authorized_link_and_private_fallback(self):
        self.assertNotIn(str(self.root),json.dumps(self.view()))
        self.assertIn(str(self.root),self.view(owner=True)['link'])
        self.share()
        self.assertEqual(self.view()['link'],self.url)
        self.assertEqual(self.open.call_args.args[0],self.url)
        self.body = b'other'
        self.assertNotIn('link',self.view())

    def share(self):
        self.body = (self.reports/'verification.html').read_bytes()
        self.url = 'https://reports.example/'+v.sha(self.body)
        env = patch.dict('os.environ', ZLOOP_REVIEWER_URL=self.url, ZLOOP_REVIEWER_SHA256=v.sha(self.body))
        env.start()
        self.addCleanup(env.stop)
        opener = patch('urllib.request.OpenerDirector.open')
        self.open = opener.start()
        response = self.open.return_value.__enter__.return_value
        response.read.side_effect = lambda size:self.body
        response.geturl.return_value = self.url
        self.addCleanup(opener.stop)

    def test_remote_mandate(self):
        self.card.write_text(self.card.read_text()+'report-access: remote\n')
        self.assertFalse(self.view()['ok'])
        self.share()
        self.assertTrue(self.view()['ok'])
        self.body = b''
        self.assertFalse(self.view()['ok'])


if __name__ == '__main__':
    unittest.main()

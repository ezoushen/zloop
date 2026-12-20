"""Reconcile expected outcomes independently of the observations returned."""
import hashlib
import importlib.util
import tempfile
import unittest
from pathlib import Path

import test_evidence_contracts as fixtures
import check_receipts

if importlib.util.find_spec('verification'):
    import verification as v
else:
    v = None


class Contract(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ticket = self.root / 'ticket.md'
        self.ticket.write_text('## Acceptance criteria\n- [ ] loads\n      Verify (agent): open\n'
                               '- [ ] saves\n      Verify (user): save\n')

    def test_claim_inventory(self):
        baseline = check_receipts.criteria(self.ticket)
        rows = v.criteria(self.ticket, 'T1') if v else baseline['claims']
        self.assertEqual([r['criterion'] for r in rows], [1, 2])
        self.assertEqual([r['verify'] for r in rows], ['open', 'save'])
        self.assertEqual({r['criteria'] for r in rows}, {baseline['criteria']})

    def fixture(self, kind='standalone'):
        example = fixtures.EvidenceContracts().verified_report()
        self.head = example['head']
        self.rule = {k: example['claims'][0][k] for k in
                     ('authority', 'levels', 'comparison', 'expected', 'rule', 'phase', 'required', 'decision_ids')}
        self.rule.update(assignment='A', decision_ids=[])
        self.ticket.write_text('## Acceptance criteria\n- [ ] loads\n      Verify (agent): open\n')
        self.source = dict(ticket='T1', path='ticket.md', kind=kind, rules=[self.rule],
                           criteria=check_receipts.criteria(self.ticket)['criteria'])
        self.scope = dict(schema=1, slug='case', base=example['base'], sources=[self.source])
        self.state = dict(schema=1, phase='publication', review_head=self.head, e2e_head=self.head,
                          attempts=[], judgments=[], ready=[], research_sha256=v.digest([]))
        self.add_attempt('1', 'loaded')

    def add_attempt(self, number, signal, ordinal=1):
        folder = self.root / 'reports/evidence/A' / number / self.head
        folder.mkdir(parents=True, exist_ok=True)
        self.log = folder / 'log'
        self.log.write_text(signal)
        key = dict(ticket=self.source['ticket'], criteria=self.source['criteria'], criterion=ordinal)
        artifact = dict(role='observation', path='log', media_type='text/plain',
                        sha256=hashlib.sha256(self.log.read_bytes()).hexdigest())
        item = dict(evidence_id='E'+number, level='observation', source='run', observed=signal,
                    artifacts=[artifact], covers=[key], rerun=dict(steps=['open','close','open'], observer='reviewer'))
        attempt = dict(schema=1, assignment='A', attempt=number, head=self.head, base=self.scope['base'],
                       observed_at='2026-12-20T12:00:00Z', items=[item],
                       environment=dict(platform='macOS', tools=['git 2'], input_digests=['c'*64]))
        (folder/'evidence.json').write_bytes(v.canonical(attempt))
        pin = dict(assignment='A', attempt=number, head=self.head, sha256=v.digest(attempt))
        self.state['attempts'].append(pin)
        self.state['judgments'].append(dict(key=key, actor='reviewer', pin=pin, evidence_id='E'+number,
                                            result=signal, disposition='confirmed', digests=[artifact['sha256']]))

    def resolve(self, expected='NOT VERIFIED', head=None):
        report = v.resolve(self.root, self.scope, self.state, head or self.head)
        fixtures.validator('verification-report').validate(report)
        self.assertEqual(report['verdict'], expected, report['gaps'])
        if expected != 'VERIFIED' and self.rule['required']:
            self.assertTrue(report['gaps'])
        return report

    def test_origins_and_unrun(self):
        for kind in ('managed', 'inline', 'remote', 'standalone', 'manual'):
            self.fixture(kind)
            self.resolve('VERIFIED' if kind == 'standalone' else 'NOT VERIFIED')
            self.state.update(attempts=[], judgments=[])
            self.assertIsNone(self.resolve()['claims'][0]['observed'])

    def test_loss_and_drift(self):
        self.fixture()
        self.resolve('VERIFIED')
        self.resolve(head='c'*40)
        self.log.write_text('changed')
        self.resolve()
        self.log.unlink()
        self.resolve()
        self.log.write_text('loaded')
        self.rule['comparison'] = True
        self.resolve()
        self.rule['comparison'] = False
        self.state['attempts'][0]['attempt'] = '2'
        self.resolve()

    def test_conflict_and_judgment(self):
        self.fixture()
        judgment = self.state['judgments'].pop()
        self.resolve('INCONCLUSIVE')
        self.state['judgments'].append(judgment)
        self.add_attempt('2', 'failed')
        self.add_attempt('3', 'loaded')
        self.assertEqual(len(self.resolve()['evidence']), 3)
        self.state['judgments'][1].update(disposition='invalidated', cause='wrong device', replacement='E3')
        self.resolve('VERIFIED')

    def test_extraction_and_join(self):
        self.fixture()
        self.rule.update(authority='extraction', rule='exact-text')
        self.state['judgments'] = []
        self.resolve('VERIFIED')
        self.rule['expected'] = 'other'
        self.resolve()
        self.rule['expected'] = 'loaded'
        self.state['attempts'].clear()
        self.add_attempt('2', 'loaded', 2)
        self.resolve()

    def test_reuse_and_activity(self):
        self.fixture()
        self.state['judgments'][0]['disposition'] = 'ambiguous'
        self.resolve('INCONCLUSIVE')
        target = 'd'*40
        self.state.update(review_head=target, e2e_head=target)
        self.state['judgments'][0].update(disposition='confirmed', target=target, equivalence='same inputs')
        report = self.resolve('VERIFIED', target)
        self.assertEqual(report['evidence'][0]['head'], self.head)
        self.assertEqual(report['claims'][0]['equivalence'], 'same inputs')

    def test_invented_signal_and_readiness(self):
        self.fixture()
        self.state['judgments'][0]['result'] = 'other'
        self.resolve()
        self.state['judgments'][0]['result'] = 'loaded'
        self.rule['decision_ids'] = ['D1']
        self.resolve()
        self.state['ready'] = ['D1']
        self.resolve('VERIFIED')
        self.rule.update(authority='receipt', rule='gate', command=['test'])
        self.resolve()

    def test_omissions_and_orphans(self):
        self.fixture()
        self.add_attempt('2', 'failed')
        self.state['attempts'].pop()
        self.resolve()
        self.state['judgments'].pop()
        self.resolve()
        (self.root/'issues').mkdir()
        (self.root/'issues/02-extra.md').write_text(self.ticket.read_text())
        self.resolve()

    def test_missing_kind_outranks_pending(self):
        self.fixture()
        self.rule.update(levels=['execution','observation'], command=['test'])
        self.state['judgments'].clear()
        self.assertIn('Missing execution', [g['reason'] for g in self.resolve()['gaps']])

    def test_original_digest_alone(self):
        self.fixture()
        self.log.write_text('different')
        self.assertIn('Missing or changed observation', [g['reason'] for g in self.resolve()['gaps']])

    def test_equal_pair(self):
        self.fixture()
        self.rule.update(authority='extraction', rule='equal-bytes', expected='equal', comparison=True)
        self.state['judgments'].clear()
        path = self.log.parent/'evidence.json'
        attempt = v.read(path.read_bytes())
        item = attempt['items'][0]
        item['observed'] = 'equal'
        artifact = item['artifacts'][0]
        artifact['role'] = 'baseline'
        (self.log.parent/'candidate').write_bytes(self.log.read_bytes())
        item['artifacts'].append(dict(artifact, role='candidate', path='candidate'))
        path.write_bytes(v.canonical(attempt))
        self.state['attempts'][0]['sha256'] = v.digest(attempt)
        self.assertEqual(len(self.resolve('VERIFIED')['evidence'][0]['exports']), 1)

    def test_managed_ticket_and_assignment(self):
        import sys
        import test_run_check as runner
        from unittest.mock import patch
        case = runner.RunCheckTests()
        self.addCleanup(case.doCleanups)
        repo, base, claim = case.claim_fixture()
        repo = repo.resolve()
        (repo/'test_value.py').write_text(runner.CLAIMED_TEST)
        red, _ = case.claim_check(repo, claim, 'red', '--phase', 'red')
        head = case.committed_fix(repo)
        green, _ = case.claim_check(repo, claim, 'green', '--phase', 'green')
        revert = case.revert_check(repo, base, claim, 'revert')
        with patch.object(check_receipts, 'problems', wraps=check_receipts.problems) as capture:
            self.assertEqual(case.acceptance(repo, base, claim, head, red, green, revert), [])
            saved = capture.call_args.args[0]
        saved['dispatch_assignment'] = dict(assignment='ticket-1')
        source = repo.parent/'saved'
        source.write_bytes(v.canonical(saved))
        files = dict(log=green, receipt=Path(str(green)+'.summary.json'), source=source)
        row = dict(claim=claim, assignment='ticket-1', path='ticket.md', kind='managed',
                   command=[sys.executable,'-B','-m','unittest','-v','test_value'],
                   criteria=saved['check_receipts']['criteria'])
        item = dict(tdd=dict(claim=claim), rerun=dict(command=row['command'],exit_code=0))
        attempt = dict(attempt='value-1', head=head, base=base, assignment='ticket-1')
        self.assertEqual(v.receipt(repo.parent,row,item,attempt,files),'passed')
        (repo.parent/'other.md').write_bytes((repo.parent/'ticket.md').read_bytes())
        for change in (dict(path='other.md'),dict(assignment='other')):
            with self.assertRaises(ValueError):
                v.receipt(repo.parent,dict(row,**change),item,attempt,files)

    def test_inline_and_storage(self):
        self.fixture()
        self.log.write_text('PASS: example.test\n')
        red = self.log.with_name('red')
        red.write_text('FAIL: example.test\n')
        row = dict(command=['test'], claim='example.test', kind='inline', rule='marker')
        item = dict(rerun=dict(command=['test'],exit_code=0))
        self.assertEqual(v.receipt(self.root,row,item,{},dict(log=self.log,source=red)), 'passed')
        self.assertEqual(v.attempt_folder(dict(assignment='A',attempt='ticket-12/implementation-1',head=self.head)),
                         Path('reports/evidence/A/ticket-12%2Fimplementation-1')/self.head)

    def test_contract_keys(self):
        self.fixture()
        self.scope['sources'] = []
        for kind in ('project','effort','review','e2e','hosted'):
            path = self.root/(kind+'.md')
            path.write_text(self.ticket.read_text().replace('loads',kind))
            self.scope['sources'].append(dict(self.source,kind=kind,path=path.name,ticket='case',
                                              criteria=check_receipts.criteria(path)['criteria']))
        self.assertEqual(len(list(v.inventory(self.root,self.scope))),5)
        self.resolve()

    def start_workstream(self):
        import test_integrated_review_receipt as gate
        import test_next_tickets as board
        self.fixture()
        self.git = gate.IntegratedReviewReceipt()
        self.git.setUp()
        self.addCleanup(self.git.doCleanups)
        repo = self.git.repo
        self.root = repo/'.scratch/fx'
        self.head = self.git.post
        self.root.mkdir(parents=True)
        self.scope.update(slug='fx', base=self.git.git('rev-parse','trunk'))
        self.state.update(attempts=[], judgments=[], review_head=None, e2e_head=None)
        self.board = board.BoardCLI()
        self.board.root = repo

    def integrated(self):
        self.start_workstream()
        self.ticket = self.root/'ticket.md'
        self.ticket.write_text('## Acceptance criteria\n- [ ] loads\n      Verify (agent): open\n')
        self.source.update(kind='review')
        self.state.update(attempts=[], judgments=[], review_head=self.head, e2e_head=self.head)
        self.add_attempt('1','loaded')
        self.freeze()
        self.collect()

    def freeze(self):
        (self.root/'verification-freeze.json').write_bytes(v.canonical(self.scope))

    def collect(self):
        self.git.start('--gate-log',str(self.git.gate()))
        self.report, _ = self.board.deliver('fx','feat/fx',self.scope['base'],self.head)

    def test_independent_binding(self):
        self.integrated()
        self.resolve('VERIFIED')
        for field in ('review_head','e2e_head'):
            self.state[field] = self.git.pre
            self.resolve()
            self.state[field] = self.head
        self.report.write_text(self.report.read_text().replace('clean','findings').replace('passed','not-run'))
        self.resolve()
        self.git.commit('later','changed')
        self.head = self.git.git('rev-parse','HEAD')
        self.collect()
        self.state.update(review_head=self.head,e2e_head=self.head)
        self.state['judgments'][0].update(target=self.head,equivalence='same check')
        self.resolve()

    def test_cross_kind_retirement(self):
        self.fixture()
        self.rule.update(levels=['execution', 'observation'], command=['test'])
        self.add_attempt('2', 'loaded')
        path = self.log.parent/'evidence.json'
        record = v.read(path.read_bytes())
        record['items'][0].update(level='execution', rerun=dict(
            command=['test'], exit_code=0, duration_ms=1, cwd='.', preconditions=[]))
        path.write_bytes(v.canonical(record))
        self.state['attempts'][1]['sha256'] = v.digest(record)
        self.resolve('VERIFIED')
        judgment = self.state['judgments'][1]
        judgment.update(disposition='invalidated', cause='wrong device', replacement='E1')
        reasons = [gap['reason'] for gap in self.resolve()['gaps']]
        self.assertIn('Missing execution', reasons)
        self.assertIn('Missing replacement', reasons)

    def execution(self, code, gate=False):
        path = self.log.parent/'evidence.json'
        record = v.read(path.read_bytes())
        item = record['items'][0]
        item.update(level='execution', rerun=dict(command=self.rule['command'], exit_code=code,
                                                 duration_ms=1, cwd='.', preconditions=[]))
        judge = self.state['judgments'][-1]
        if gate:
            self.git.logs = self.log.parent
            log = self.git.gate()
            summary = v.read(Path(str(log)+'.summary.json').read_bytes())
            item.update(gate=dict(run_id=summary['gate']['run_id']), observed='passed')
            digest = v.sha(log.read_bytes())
            item['artifacts'][0].update(role='log', path=log.name, sha256=digest)
            judge.update(actor='gate', result='passed', digests=[digest])
        path.write_bytes(v.canonical(record))
        self.state['attempts'][-1]['sha256'] = v.digest(record)

    def test_failed_execution_retirement(self):
        self.fixture()
        self.rule.update(levels=['execution'], command=['test'])
        self.execution(1)
        self.resolve()
        self.state['judgments'][0].update(disposition='invalidated', cause='wrong device', replacement='E2')
        self.add_attempt('2', 'loaded')
        self.execution(1)
        self.resolve()
        self.execution(0)
        self.resolve('VERIFIED')

    def test_forward_gate_retirement(self):
        from test_integrated_review_receipt import GATE
        self.integrated()
        self.source.update(kind='project')
        self.rule.update(levels=['execution'], command=GATE, rule='gate', authority='receipt', expected='passed')
        self.freeze()
        self.execution(0, gate=True)
        self.resolve('VERIFIED')
        prior = self.head
        old = self.state['judgments'][0]
        old.update(disposition='invalidated', cause='superseded', replacement='E2')
        self.git.commit('next', 'new revision')
        self.head = self.git.git('rev-parse', 'HEAD')
        self.collect()
        self.state.update(review_head=self.head, e2e_head=self.head)
        self.add_attempt('2', 'passed')
        self.execution(0, gate=True)
        report = self.resolve('VERIFIED')
        self.assertEqual([(p['head'], p['disposition']) for p in report['evidence']],
                         [(prior, 'invalidated'), (self.head, 'confirmed')])
        _, attempt = v.load_attempt(self.root, old['pin'])
        run = attempt['items'][0]['gate']['run_id']
        (v.review_target.state_files.full_gate_records(self.git.repo)/(run+'.json')).unlink()
        self.assertIn('Invalid receipt, extraction or comparison', [g['reason'] for g in self.resolve()['gaps']])

    def test_forward_review_retirement(self):
        self.integrated()
        prior = self.head
        self.git.commit('next', 'new revision')
        self.head = self.git.git('rev-parse', 'HEAD')
        self.collect()
        self.state.update(review_head=self.head, e2e_head=self.head)
        self.state['judgments'][0].update(disposition='invalidated', cause='superseded', replacement='E2')
        self.resolve()
        self.add_attempt('2', 'loaded')
        report = self.resolve('VERIFIED')
        self.assertEqual([p['head'] for p in report['evidence']], [prior, self.head])
        self.assertEqual(report['claims'][0]['adjudication']['head'], self.head)
        self.state['judgments'][0]['actor'] = 'other'
        self.resolve()

    def test_phases(self):
        self.fixture()
        self.rule['required'] = False
        self.resolve()
        self.rule['required'] = True
        self.ticket.write_text(self.ticket.read_text()+'- [ ] hosted\n      Verify (agent): CI\n')
        self.source.update(criteria=check_receipts.criteria(self.ticket)['criteria'],
                           rules=[self.rule, dict(self.rule, phase='completion')])
        self.state.update(attempts=[], judgments=[])
        (self.log.parent/'evidence.json').unlink()
        self.add_attempt('2', 'loaded')
        self.assertIsNone(self.resolve('VERIFIED')['claims'][1]['observed'])
        self.state['phase'] = 'completion'
        self.resolve()
        self.add_attempt('3', 'loaded', 2)
        self.resolve('VERIFIED')


if __name__ == '__main__':
    unittest.main()

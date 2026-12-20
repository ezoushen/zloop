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

    def fixture(self, kind='inline'):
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
        key = dict(ticket='T1', criteria=self.source['criteria'], criterion=ordinal)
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
            self.resolve('VERIFIED')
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

    def test_phases(self):
        self.fixture()
        self.rule['required'] = False
        self.resolve()
        self.rule['required'] = True
        self.ticket.write_text(self.ticket.read_text()+'- [ ] hosted\n      Verify (agent): CI\n')
        self.source.update(criteria=check_receipts.criteria(self.ticket)['criteria'],
                           rules=[self.rule, dict(self.rule, phase='completion')])
        self.state.update(attempts=[], judgments=[])
        self.add_attempt('2', 'loaded')
        self.assertIsNone(self.resolve('VERIFIED')['claims'][1]['observed'])
        self.state['phase'] = 'completion'
        self.resolve()
        self.add_attempt('3', 'loaded', 2)
        self.resolve('VERIFIED')


if __name__ == '__main__':
    unittest.main()

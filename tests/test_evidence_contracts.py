"""Shape checks for evidence and its two views."""
import json
import unittest

from jsonschema import Draft202012Validator

from support import ROOT


def validator(name):
    schema = json.loads((ROOT / 'schemas' / f'{name}.schema.json').read_text())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


class EvidenceContracts(unittest.TestCase):
    def test_an_observation_needs_a_typed_target_and_retained_bytes(self):
        check = validator('evidence')
        item = dict(evidence_id='E1', level='source', source='a:1', observed='reads a',
                    covers=[dict(question_id='Q1', hinge_id='H1', outcome='O1')],
                    artifacts=[dict(path='a', sha256='a'*64, media_type='text/plain', role='source')],
                    rerun=dict(steps=['read a'], observer='reader'))
        attempt = dict(schema=1, assignment='A', attempt='1', base='a'*40, head='b'*40,
                       observed_at='2026-12-20T12:00:00Z', environment=dict(platform='macOS',
                       tools=['git 2'], input_digests=['c'*64]), items=[item])
        check.validate(attempt)
        check.validate(dict(attempt, items=[dict(item, rerun=dict(
            steps=['open', 'close', 'open'], observer='reader'))]))
        for change in [dict(covers=[]), dict(covers=['Q1']), dict(artifacts=[]),
                       dict(artifacts=[dict(item['artifacts'][0], path='../a')]), dict(rerun={})]:
            self.assertFalse(check.is_valid(dict(attempt, items=[dict(item, **change)])))

    def test_ready_pack_requires_support_and_successors_explain_the_change(self):
        check = validator('research-pack')
        pack = dict(schema=1, slug='case', head='a'*40, mode='light', question='Who reads a?',
                    question_id='Q1', scope=['O1'], consumers=[dict(name='client', coverage='all',
                    evidence_ids=['E1'])], facts=[dict(statement='client reads a', evidence_ids=['E1'])],
                    decisions=[], unknowns=[], assumptions=[], gaps=[], input_sha256='b'*64,
                    outcomes=[dict(outcome='O1', state='blocked', blocking_ids=[])])
        check.validate(pack)
        decision = dict(id='D1', kind='decision', source=dict(actor='agent', reference='note1'),
                        scope=['O1'], question_id='Q1', hinge_id='H1', premise='client reads a',
                        choice='keep a', evidence_ids=['E1'], depends_on=[], reopen_if='client changes',
                        kill_if='no readers', adjudication=dict(actor='agent', reference='A1',
                        rationale='client reads a on startup', evidence_ids=['E1']))
        pack.update(decisions=[decision], outcomes=[dict(outcome='O1', state='ready', blocking_ids=[])])
        check.validate(pack)
        self.assertFalse(check.is_valid(dict(pack, facts=[])))
        self.assertFalse(check.is_valid(dict(pack, decisions=[])))
        successor = dict(decision, id='D2', supersedes='D1', why_changed='reader removed',
                         choice='remove a', evidence_ids=['E2'], source=dict(actor='agent', reference='note2'),
                         adjudication=dict(actor='agent', reference='A2', rationale='last reader gone',
                                           evidence_ids=['E2']))
        pack['facts'].append(dict(statement='client stopped reading a', evidence_ids=['E2']))
        pack['decisions'].append(successor)
        check.validate(pack)
        for key in ('supersedes', 'why_changed'):
            with self.subTest(missing=key):
                invalid = successor.copy()
                del invalid[key]
                self.assertFalse(check.is_valid(dict(pack, decisions=[decision, invalid])))

    def verified_report(self):
        claim = dict(ticket='T1', criteria='a'*64, criterion=1, wording='loads', required=True,
                     verify='open', levels=['observation'], expected='loaded', observed='loaded',
                     evidence_ids=['E1'], decision_ids=['D1'], verdict='VERIFIED', gap_ids=[],
                     authority='observer', rule='reviewer', comparison=False, phase='publication',
                     adjudication=dict(reference='A1', actor='reviewer', head='b'*40,
                                       artifact_digests=['e'*64], disposition='confirmed'))
        report = dict(schema=1, slug='case', base='a'*40, head='b'*40, review_head='b'*40,
                      e2e_head='b'*40, input_sha256='c'*64, research_sha256='d'*64,
                      claims=[claim], gaps=[], verdict='VERIFIED', phase='publication')
        proof = dict(evidence_id='E1', assignment='A', attempt='1', base=report['base'],
                     head=report['head'], environment=dict(platform='macOS', tools=['git 2'],
                     input_digests=['c'*64]), level='observation', observed='loaded', source='run',
                     exports=[dict(original_sha256='e'*64, export_sha256='f'*64,
                     approval='reviewer', media_type='image/png')], rerun=['open'], disposition='current')
        return dict(report, evidence=[proof])

    def test_verified_claim_needs_adjudication_and_evidence(self):
        check = validator('verification-report')
        report = self.verified_report()
        check.validate(report)
        claim = report['claims'][0]
        proof = report['evidence'][0]
        for key in ('adjudication', 'evidence_ids'):
            with self.subTest(missing=key):
                invalid = claim.copy()
                del invalid[key]
                self.assertFalse(check.is_valid(dict(report, claims=[invalid])))
        self.assertFalse(check.is_valid(dict(report, claims=[dict(claim, evidence_ids=[])])))
        self.assertFalse(check.is_valid(dict(report, claims=[dict(claim, required=False)])))
        self.assertFalse(check.is_valid(dict(report, claims=[])))
        self.assertFalse(check.is_valid(dict(report, evidence=[])))
        self.assertFalse(check.is_valid(dict(report, evidence=[dict(proof, exports=[])])))

    def test_rerun_can_repeat_a_step_after_an_intervening_action(self):
        report = self.verified_report()
        report['evidence'][0]['rerun'] = ['open', 'close', 'open']
        validator('verification-report').validate(report)

    def test_future_required_claim_alone_cannot_support_publication(self):
        check = validator('verification-report')
        report = self.verified_report()
        report['claims'][0]['phase'] = 'completion'
        check.validate(dict(report, phase='completion'))
        for verdict in ('VERIFIED', 'INCONCLUSIVE'):
            self.assertFalse(check.is_valid(dict(report, verdict=verdict)))

    def test_hosted_proof_is_due_at_completion(self):
        check = validator('verification-report')
        report = self.verified_report()
        hosted = dict(ticket='T1', criteria='a'*64, criterion=2, wording='CI passes', required=True,
                      verify='check CI', levels=['execution'], expected='success', observed=None,
                      evidence_ids=[], decision_ids=['D1'], verdict='NOT VERIFIED', gap_ids=['G1'],
                      authority='receipt', rule='ci-ok', comparison=False, phase='completion')
        report['claims'].append(hosted)
        report['gaps'].append(dict(id='G1', scope=['T1'], reason='pending publication', next_probe='read CI'))
        check.validate(report)
        report['phase'] = 'completion'
        check.validate(dict(report, verdict='NOT VERIFIED'))
        self.assertFalse(check.is_valid(report))
        hosted.update(observed='success', verdict='VERIFIED', gap_ids=[], evidence_ids=['E2'],
                      adjudication=dict(reference='A2', actor='CI', head=report['head'],
                                        artifact_digests=['1'*64], disposition='passed'))
        report['gaps'].clear()
        report['evidence'].append(dict(report['evidence'][0], evidence_id='E2', assignment='CI',
            level='execution', observed='success', source='ci-ok', rerun=['run CI'],
            exports=[dict(original_sha256='1'*64, export_sha256='2'*64,
                          approval='reviewer', media_type='text/plain')]))
        check.validate(report)

    def test_required_publication_failure_counts_in_both_phases(self):
        check = validator('verification-report')
        report = self.verified_report()
        report['claims'][0].update(verdict='NOT VERIFIED', gap_ids=['G2'])
        report['gaps'].append(dict(id='G2', scope=['T1'], reason='stale proof', next_probe='rerun'))
        for phase in ('publication', 'completion'):
            with self.subTest(phase=phase):
                report['phase'] = phase
                check.validate(dict(report, verdict='NOT VERIFIED'))
                self.assertFalse(check.is_valid(report))
                check.validate(dict(report, claims=[dict(report['claims'][0], required=False),
                                                    dict(self.verified_report()['claims'][0], criterion=2)]))


if __name__ == '__main__':
    unittest.main()

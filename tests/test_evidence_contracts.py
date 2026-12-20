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
        for change in [dict(covers=[]), dict(covers=['Q1']), dict(artifacts=[]),
                       dict(artifacts=[dict(item['artifacts'][0], path='../a')]), dict(rerun={})]:
            self.assertFalse(check.is_valid(dict(attempt, items=[dict(item, **change)])))

    def test_an_empty_pack_cannot_be_ready(self):
        check = validator('research-pack')
        pack = dict(schema=1, slug='case', head='a'*40, mode='light', question='Who reads a?',
                    question_id='Q1', scope=['O1'], consumers=[dict(name='client', coverage='all',
                    evidence_ids=['E1'])], facts=[dict(statement='client reads a', evidence_ids=['E1'])],
                    decisions=[], unknowns=[], assumptions=[], gaps=[], input_sha256='b'*64,
                    outcomes=[dict(outcome='O1', state='blocked', blocking_ids=[])])
        check.validate(pack)
        self.assertFalse(check.is_valid(dict(pack, facts=[])))
        pack['outcomes'][0]['state'] = 'ready'
        self.assertFalse(check.is_valid(pack))

    def test_verification_needs_proof_for_at_least_one_required_claim(self):
        check = validator('verification-report')
        claim = dict(ticket='T1', criteria='a'*64, criterion=1, wording='loads', required=True,
                     verify='open', levels=['observation'], expected='loaded', observed=None,
                     evidence_ids=[], decision_ids=['D1'], verdict='NOT VERIFIED', gap_ids=['G1'],
                     authority='observer', rule='reviewer', comparison=False, phase='publication')
        report = dict(schema=1, slug='case', base='a'*40, head='b'*40, review_head=None,
                      e2e_head=None, input_sha256='c'*64, research_sha256='d'*64,
                      claims=[claim], evidence=[], gaps=[dict(id='G1', scope=['T1'],
                      reason='missing', next_probe='open')], verdict='NOT VERIFIED', phase='publication')
        check.validate(report)
        self.assertFalse(check.is_valid(dict(report, verdict='VERIFIED')))
        self.assertFalse(check.is_valid(dict(report, claims=[])))
        claim.update(verdict='VERIFIED', observed='loaded', gap_ids=[])
        self.assertFalse(check.is_valid(report))
        claim.update(evidence_ids=['E1'], adjudication=dict(reference='A1', actor='reviewer',
                     head=report['head'], artifact_digests=['e'*64], disposition='confirmed'))
        proof = dict(evidence_id='E1', assignment='A', attempt='1', base=report['base'],
                     head=report['head'], environment=dict(platform='macOS', tools=['git 2'],
                     input_digests=['c'*64]), level='observation', observed='loaded', source='run',
                     exports=[dict(original_sha256='e'*64, export_sha256='f'*64,
                     approval='reviewer', media_type='image/png')], rerun=['open'], disposition='current')
        report.update(verdict='VERIFIED', gaps=[], evidence=[proof], review_head=report['head'],
                      e2e_head=report['head'])
        check.validate(report)
        self.assertFalse(check.is_valid(dict(report, claims=[dict(claim, required=False)])))
        self.assertFalse(check.is_valid(dict(report, evidence=[dict(proof, exports=[])])))


if __name__ == '__main__':
    unittest.main()

"""Shape checks for evidence and its research pack."""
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


if __name__ == '__main__':
    unittest.main()

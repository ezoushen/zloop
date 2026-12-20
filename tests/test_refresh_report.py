"""Refresh retained proof without dispatching or accepting a supplied verdict."""
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from support import ROOT
import test_claim_inventory as inventory
import verification as v


def invoke_discovered(entry):
    """Use the host's discovered procedure for both direct and model-invocable requests."""
    path = ROOT/'skills/verification/SKILL.md'
    assert entry['id'] == 'verification' and entry.get('autoinvoke') is not False
    discovered = Path(entry['path']).resolve()
    assert discovered in (path.resolve(), path.parent.resolve())
    procedure = path.read_text()
    assert 'verification.py" check' in procedure and 'verification.py" render' in procedure
    case = inventory.Contract()
    case.setUp()
    try:
        case.fixture()
        reports = case.root/'reports'
        for name, data in [('inventory',case.scope),('observations',case.state)]:
            (reports/(name+'.json')).write_bytes(v.canonical(data))
        with patch('subprocess.Popen',side_effect=AssertionError('unexpected worker')):
            assert v.run('render',case.root,case.head) == 1
            assert v.run('check',case.root,case.head) == 1
    finally:
        case.doCleanups()


class Refresh(unittest.TestCase):
    def setUp(self):
        self.c = inventory.Contract()
        self.c.setUp()
        self.addCleanup(self.c.doCleanups)

    def save(self):
        for name, data in [('inventory',self.c.scope),('observations',self.c.state)]:
            (self.reports/(name+'.json')).write_bytes(v.canonical(data))

    def approve(self):
        c = self.c
        report = v.resolve(c.root,c.scope,c.state,c.head)
        folder = self.reports/'exports'
        folder.mkdir(exist_ok=True)
        key = v.sha(b'loaded')
        (folder/key).write_bytes(b'loaded')
        policy = dict(version=1, reviewer='reader', audience='owner', fields=sorted(report),
                      snapshot=v.digest(report), rerun={p['evidence_id']:p['rerun'] for p in report['evidence']},
                      exports={key:dict(sha256=key,media_type='text/plain',adequate=True)})
        (self.reports/'approval.json').write_bytes(v.canonical(policy))

    def cli(self, action, code):
        result = subprocess.run([sys.executable,str(ROOT/'scripts/verification.py'),action,
                                 '--root',str(self.c.root),'--head',self.c.head],capture_output=True,text=True)
        self.assertEqual(result.returncode,code,result.stderr)
        return result.stderr

    def test_partial_then_integrated(self):
        c = self.c
        c.start_workstream()
        self.reports = c.root/'reports'
        c.ticket = c.root/'issues/01-task.md'
        c.ticket.parent.mkdir()
        c.ticket.write_text('---\nticket: fx/01\nstatus: implementing\n---\n## Acceptance criteria\n'
                            '- [ ] loads\n      Verify (agent): open\n- [ ] saves\n      Verify (agent): save\n')
        c.source.update(path='issues/01-task.md', ticket='fx/01', kind='inline',
                        criteria=v.check_receipts.criteria(c.ticket)['criteria'], rules=[c.rule,dict(c.rule)])
        c.freeze()
        c.add_attempt('1','loaded')
        self.save()
        self.approve()
        self.cli('render',1)
        path = self.reports/'verification.json'
        partial = v.read(path.read_bytes())
        self.assertIsNone(partial['review_head'])
        first, second = partial['claims']
        self.assertEqual([first['ticket'], second['ticket']], ['fx/01', 'fx/01'])
        self.assertEqual(first['evidence_ids'], ['E1'])
        self.assertEqual(second['evidence_ids'], [])
        self.assertEqual(second['verdict'], v.FAIL)
        gaps = [g for g in partial['gaps'] if g['id'] in second['gap_ids'] and g['scope'] == ['fx/01']]
        self.assertTrue(any(g['reason'] == 'No retained observation' and 'criterion 2' in g['next_probe']
                            for g in gaps))
        self.assertEqual((first['wording'],first['verdict']),('loads',v.PASS))
        self.assertEqual((second['criterion'],second['wording'],second['verify']),(2,'saves','save'))
        self.assertIn('No retained observation', self.cli('check',1))
        prior = c.head
        c.git.commit('advance','changed')
        c.head = c.git.git('rev-parse','HEAD')
        self.assertNotEqual(prior, c.head)
        c.state['judgments'][0].update(disposition='invalidated', cause='superseded', replacement='E2')
        c.add_attempt('2','loaded')
        c.add_attempt('3','loaded',2)
        c.state.update(review_head=c.head,e2e_head=c.head)
        self.save()
        self.approve()
        self.cli('render',1)
        c.collect()
        self.approve()
        self.cli('render',0)
        final = v.read(path.read_bytes())
        self.assertEqual((final['review_head'], final['e2e_head']), (c.head, c.head))
        self.assertEqual([(p['evidence_id'],p['head'],p['disposition']) for p in final['evidence']],
                         [('E1',prior,'invalidated'),('E2',c.head,'confirmed'),('E3',c.head,'confirmed')])
        self.assertTrue(all(row['adjudication']['head'] == c.head for row in final['claims']))
        binding = self.reports/'review.json'
        original = binding.read_bytes()
        binding.unlink()
        self.cli('check',1)
        altered = v.read(original)
        altered['integrated']['head'] = c.git.pre
        binding.write_bytes(v.canonical(altered))
        self.cli('check',1)
        binding.write_bytes(original)
        self.cli('check',0)
        for field, value in [('required',False),('phase','completion'),('assignment','foreign'),
                             ('expected','invented'),('verdict','VERIFIED'),('ticket','foreign'),
                             ('evidence_url','invented')]:
            previous = c.rule.copy()
            c.rule[field] = value
            self.save()
            result = subprocess.run([sys.executable,str(ROOT/'scripts/verification.py'),'render',
                                     '--root',str(c.root),'--head',c.head],capture_output=True)
            self.assertIn(result.returncode,(1,2))
            c.rule.clear()
            c.rule.update(previous)
        self.save()
        self.cli('render',0)
        before = path.read_bytes()
        c.log.unlink()
        message = self.cli('check',1)
        self.assertIn('stale',message)
        self.assertIn('Missing or changed observation',message)
        self.assertEqual(path.read_bytes(),before)
        self.assertEqual(v.read(before)['verdict'],v.PASS)


if __name__ == '__main__':
    unittest.main()

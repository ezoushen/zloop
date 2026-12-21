import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import research_pack as pack

HEAD = 'a' * 40
SOURCE = dict(actor='agent', reference='review 1')
TARGET = dict(question_id='Q', hinge_id='H', outcome='export')


class Pack(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / 'reports/evidence/research/1' / HEAD
        self.path.mkdir(parents=True)
        self.mapping = self.root / 'alignment.md'
        self.mapping.write_text(json.dumps(dict(outcome='export', decision_ids=['U3'], tickets=[])))
        self.ledger = self.root / 'ledger.md'
        self.ledger.write_text('| X1 | old | prose | none |\n')
        self.finding = dict(question='Can we export?', question_id='Q', mode='light',
                            consumers=[dict(name='cli', coverage='all', evidence_ids=['A'])],
                            facts=[dict(statement='works', evidence_ids=['A'])], gaps=[])
        self.items = []
        self.observe('A', 'works')
        self.choose('U3 (user)', 'A')

    def observe(self, name, value, target=TARGET):
        head = getattr(self, 'head', HEAD)
        (self.path / name).write_text(value)
        digest = hashlib.sha256(value.encode()).hexdigest()
        self.items.append(dict(evidence_id=name, source='file@'+head, observed=value, level='source',
                               artifacts=[dict(path=name, sha256=digest, role='source', media_type='text/plain')],
                               covers=[target], rerun=dict(steps=['read'], observer='agent')))
        attempt = dict(schema=1, assignment='research', attempt='1', head=head, base=head,
                       observed_at='2026-01-01T00:00:00Z', items=self.items,
                       environment=dict(platform='test', tools=['test 1'], input_digests=[digest]))
        (self.path / 'evidence.json').write_text(json.dumps(attempt))
        (self.path / 'finding.json').write_text(json.dumps(self.finding))

    def row(self, name, **fields):
        data = dict(source=SOURCE, scope=['export'], question_id='Q', hinge_id='H',
                    premise='supported', reopen_if='change')
        data.update(fields)
        with self.ledger.open('a') as out:
            print(f'| {name} | use CLI | reason {json.dumps(data)} | other |', file=out)

    def choose(self, name, evidence, **fields):
        data = dict(kind='decision', evidence_ids=[evidence], depends_on=[], kill_if='removed',
                    adjudication=dict(**SOURCE, rationale='observed', evidence_ids=[evidence]))
        if 'supersedes' in fields:
            data['why_changed'] = 'new result'
        data.update(fields)
        self.row(name, **data)

    def build(self):
        return pack.render(self.root, HEAD)

    def refused(self):
        with self.assertRaisesRegex(ValueError, 'export.*next probe'):
            self.build()

    def test_intent_and_direct(self):
        import subprocess
        def invoke(action, code):
            result = subprocess.run([sys.executable, pack.__file__, action, '--root', str(self.root),
                                     '--head', HEAD], capture_output=True, text=True)
            self.assertEqual(result.returncode, code, result.stderr)
            return result.stdout
        invoke('check', 2)
        self.assertEqual(invoke('render', 0), invoke('check', 0))
        self.finding['consumers'].append(dict(name='mobile', coverage='partial', gap='offline', evidence_ids=[]))
        self.observe('B', 'partial')
        blocked = json.loads(invoke('render', 1))['pack']
        self.assertEqual(blocked['gaps'][0]['next_probe'], 'inspect mobile')
        self.finding['consumers'].pop()
        self.row('Q2', kind='unknown', material=True, impact='design', probe='prototype', evidence_ids=['B'])
        self.assertEqual(self.build()['outcomes'][0]['state'], 'blocked')
        self.observe('C', 'prototype passed')
        self.choose('D2', 'C', supersedes='Q2')
        self.assertEqual(self.build()['outcomes'][0]['state'], 'ready')

    def test_consumer_gap_is_scoped(self):
        self.mapping.write_text(self.mapping.read_text()+'\n'+json.dumps(
            dict(outcome='local', decision_ids=['D4'], tickets=[])))
        self.finding['consumers'].append(dict(name='mobile', coverage='partial', gap='offline',
                                              scope=['export'], evidence_ids=[]))
        for group in ('consumers','facts'):
            self.finding[group][0]['evidence_ids'].append('C')
        self.observe('C','works locally',dict(TARGET,outcome='local'))
        self.choose('D4','C',scope=['local'])
        self.assertEqual([o['state'] for o in self.build()['outcomes']], ['blocked','ready'])

    def test_regenerate(self):
        view = self.root / 'reports/research.json'
        self.assertEqual(self.build()['outcomes'][0]['state'], 'ready')
        original = view.read_bytes()
        view.unlink()
        self.build()
        self.assertEqual(view.read_bytes(), original)
        view.write_text('{}')
        with self.assertRaisesRegex(ValueError, 'export.*next probe'):
            pack.check(self.root, HEAD)

    def test_timestamp_is_not_a_deciding_observation(self):
        self.observe('B', 'works')
        self.items[-1]['artifacts'].append(dict(self.items[0]['artifacts'][0], path='time',
            sha256=hashlib.sha256(b'now').hexdigest()))
        (self.path/'time').write_bytes(b'now')
        self.observe('C', 'unrelated')
        self.choose('D2', 'B', supersedes='U3')
        self.refused()

    def test_empty_unknown_does_not_reset_history(self):
        self.row('Q2', kind='unknown', material=True, impact='cost', probe='read', evidence_ids=[])
        self.choose('D2', 'A', supersedes='Q2')
        self.refused()

    def test_alignment_cannot_choose_competing_root(self):
        self.choose('D2', 'A')
        self.ledger.write_text(self.ledger.read_text().replace('D2 | use CLI', 'D2 | reject CLI'))
        self.mapping.write_text(self.mapping.read_text().replace('U3','D2'))
        self.refused()

    def test_unmapped_successor_cannot_support_mapped_decision(self):
        for group in ('facts','consumers'):
            self.finding[group][0]['evidence_ids'] = ['B']
        self.observe('B','other',dict(TARGET,hinge_id='other'))
        self.row('Q9',kind='unknown',hinge_id='other',material=False,impact='minor',probe='read',evidence_ids=[])
        self.choose('D9','B',hinge_id='other',supersedes='Q9')
        self.refused()
        self.mapping.write_text(json.dumps(dict(outcome='export',decision_ids=['Q9'],tickets=[])))
        self.assertEqual(self.build()['outcomes'][0]['state'],'ready')

    def test_only_blocked_outcomes_can_cite_provisional_observations(self):
        for group in ('facts','consumers'):
            self.finding[group][0]['evidence_ids'] = ['B']
        self.observe('B','unresolved')
        self.row('Q9',kind='unknown',material=False,impact='minor',probe='read',evidence_ids=['B'])
        self.mapping.write_text(json.dumps(dict(outcome='export',decision_ids=['U3','Q9'],tickets=[])))
        self.refused()
        self.mapping.write_text(json.dumps(dict(outcome='export',decision_ids=['Q9'],tickets=[])))
        self.assertEqual(self.build()['outcomes'][0]['state'],'blocked')

    def test_exact_citations_and_light_limits(self):
        for group in ('facts','consumers'):
            self.finding[group][0]['evidence_ids'] = ['B']
            self.observe('B','other',dict(TARGET, hinge_id='other'))
            self.refused()
            self.items.pop()
            self.finding[group][0]['evidence_ids'] = ['A']
        self.finding['consumers'][0]['coverage'] = 'partial'
        self.observe('C','extra')
        self.refused()
        self.finding['consumers'][0]['coverage'] = 'all'
        self.observe('D','extra')
        self.mapping.write_text(json.dumps(dict(outcome='export',decision_ids=['U3'],tickets=['a','b','c'])))
        self.refused()

    def test_invalid_inputs(self):
        for path in [self.ledger, self.path/'A', self.path/'evidence.json', self.path/'finding.json']:
            original = path.read_bytes()
            path.unlink()
            self.refused()
            for content in [b'', b'{', b'{"schema":1,"schema":1}']:
                path.write_bytes(content)
                self.refused()
            path.write_bytes(original)
        self.mapping.write_text(self.mapping.read_text()+'\n'+self.mapping.read_text())
        self.refused()

    def test_successors(self):
        self.observe('B', 'works')
        self.choose('D2', 'B', supersedes='U3')
        self.refused()
        self.items.pop()
        self.observe('B', 'changed')
        result = self.build()
        self.assertEqual([r['id'] for r in result['decisions']], ['U3', 'D2'])
        self.assertEqual(result['outcomes'][0]['state'], 'ready')
        self.observe('C', 'conflict')
        self.choose('D3', 'C', supersedes='U3')
        self.assertEqual(self.build()['outcomes'][0]['state'], 'blocked')

    def test_reopen_and_stop(self):
        self.observe('B', 'changed')
        self.row('Q2', kind='unknown', reopens='U3', material=True, impact='export',
                 probe='read again', evidence_ids=['B'])
        self.assertEqual(self.build()['outcomes'][0]['state'], 'reopened')
        self.observe('C', 'removed')
        self.assertEqual(self.build()['outcomes'][0]['state'], 'stopped')

    def test_bad_edges_and_support(self):
        self.observe('B', 'new')
        before = self.ledger.read_bytes()
        for fields in [dict(supersedes='D2'), dict(supersedes='U3', scope=['other']),
                       dict(adjudication={}), dict(hinge_id='other'), dict(depends_on=['D2'])]:
            self.choose('D2', 'B', **fields)
            self.refused()
            self.ledger.write_bytes(before)
        self.choose('D2', 'B', depends_on=['Q2'])
        self.row('Q2', kind='unknown', reopens='D2', material=True, impact='export',
                 probe='read again', evidence_ids=['B'])
        self.refused()

    def test_added_mechanism_needs_a_baseline_and_an_observed_gap(self):
        self.observe('B', 'pulls time out through the host proxy')
        before = self.ledger.read_bytes()
        fence = dict(adds='registry cache behind its own network boundary')
        full = dict(fence, baseline='host proxy, proxy.conf line 3', gap='B')
        for fields, reason in [(fence, 'dependentRequired'),
                               (dict(fence, baseline='host proxy'), 'dependentRequired'),
                               (dict(fence, gap='B'), 'dependentRequired'),
                               (dict(full, adds=' '), 'adds violates pattern'),
                               (dict(full, baseline=' '), 'baseline violates pattern'),
                               (dict(full, baseline='none'), 'baseline violates pattern'),
                               (dict(full, baseline=' none '), 'baseline violates pattern'),
                               (dict(full, gap=' '), 'gap violates pattern'),
                               (dict(full, gap='A'), 'unobserved gap for D2')]:
            self.choose('D2', 'B', **fields)
            with self.assertRaisesRegex(ValueError, reason):
                self.build()
            self.ledger.write_bytes(before)
        # The ledger keeps every row, so a gap outside the row's evidence is refused before it is written.
        row = dict(id='D2', choice='use CLI', source=SOURCE, scope=['export'], question_id='Q', hinge_id='H',
                   premise='supported', reopen_if='change', kind='decision', evidence_ids=['B'], depends_on=[],
                   kill_if='removed', adjudication=dict(**SOURCE, rationale='observed', evidence_ids=['B']))
        with self.assertRaisesRegex(ValueError, 'unobserved gap for D2'):
            pack.append(self.ledger, {**row, **full, 'gap': 'A'})
        self.assertEqual(self.ledger.read_bytes(), before)
        for baseline in (full['baseline'], 'none: searched the repository and host settings for a proxy'):
            pack.append(self.ledger, {**row, **full, 'baseline': baseline})
            self.assertEqual(self.build()['outcomes'][0]['state'], 'ready')
            self.ledger.write_bytes(before)
        # A decision that adds nothing, such as an internal refactor, owes neither field.
        pack.append(self.ledger, row)
        self.assertEqual(self.build()['outcomes'][0]['state'], 'ready')


if __name__ == '__main__':
    unittest.main()

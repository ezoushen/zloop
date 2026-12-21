import json
import unittest
import test_research_pack as fixture
import research_pack as pack
import run_control


class Admission(unittest.TestCase):
    def setUp(self):
        self.case = fixture.Pack()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.root = self.case.root
        self.board = {'A': [], 'B':['A'], 'C':[]}
        self.case.finding['mode'] = 'full'
        for group in ('facts','consumers'):
            self.case.finding[group][0]['evidence_ids'].append('C')
        self.case.observe('C', 'available', dict(fixture.TARGET, outcome='local'))
        self.case.choose('D4', 'C', scope=['local'])
        self.case.mapping.write_text('\n'.join(json.dumps(dict(outcome=o, decision_ids=[key],tickets=ids))
            for o,key,ids in [('export','U3',['A']),('local','D4',['B','C'])]))
        self.case.build()

    def bind(self, name):
        return pack.bind(self.root, fixture.HEAD, self.board, [name])

    def test_empty_or_missing_pack_blocks_cut(self):
        path = self.root/'reports/research.json'
        saved = path.read_bytes()
        def cut():
            return run_control.research(self.root, ['A'], tickets=self.board.copy(), cutting=[])
        from unittest.mock import patch
        with patch.object(run_control, 'research_head', return_value=fixture.HEAD):
            self.assertTrue(cut())
            for data in (None, b'', b'{}'):
                with self.subTest(data=data):
                    path.unlink(missing_ok=True)
                    if data is not None:
                        path.write_bytes(data)
                    with self.assertRaisesRegex(ValueError, 'missing or stale pack'):
                        cut()
            path.write_bytes(saved)
            self.assertTrue(cut())

    def test_transitive_and_disjoint(self):
        before = self.bind('C')
        self.case.row('Q2', kind='unknown', material=True, impact='cost', probe='check', evidence_ids=['A'])
        with self.assertRaises(ValueError):
            self.bind('A')
        self.case.build()
        for name in ('A','B'):
            with self.assertRaisesRegex(ValueError,'Q2'):
                self.bind(name)
        self.assertEqual(before, self.bind('C'))

    def test_scope_changes_and_stale_pins(self):
        before = self.bind('A')
        self.case.choose('D5', 'A')
        self.case.build()
        self.assertNotEqual(before, self.bind('A'))
        self.board['new'] = []
        with self.assertRaises(ValueError):
            self.bind('A')
        with self.assertRaises(ValueError):
            pack.bind(self.root, 'b'*40, self.board, ['A'])

    def test_missing_view_refuses_existing_ticket_and_cut(self):
        import support
        import subprocess
        repo = self.root
        subprocess.run(['git','init','-q',str(repo)], check=True)
        support.ticket_file(repo,'demo/01')
        root = repo/'.scratch/demo'
        support.research_fixture(root, ['demo/01'])
        (root/'reports/research.json').unlink()
        def cli(*args):
            return support.run_cli(support.script('next_tickets.py'), '--repo', str(repo), 'demo', *args)
        self.assertEqual(json.loads(cli().stdout), [])
        for args in [('--set','demo/01','worker=inline'),('--new','Second ticket')]:
            result = cli(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('next probe', result.stderr)

    def test_alignment_transfer(self):
        card = self.root/'autopilot.md'
        card.write_text('## State\nphase: dispatch\n')
        run_control.pack_handoff(card)
        self.case.mapping.unlink()
        self.assertEqual(run_control.verify_handoff(card)['missing'], ['alignment.md'])
        with self.assertRaisesRegex(ValueError, 'alignment'):
            run_control.pack_handoff(card)

    def test_no_repository(self):
        with self.assertRaisesRegex(ValueError,'Git target'):
            run_control.research(self.root,tickets=self.board)

    def test_phases_bind_the_required_scope(self):
        from unittest.mock import patch
        self.case.row('Q2',kind='unknown',material=True,impact='cost',probe='read',evidence_ids=[])
        self.case.build()
        with patch.object(run_control,'research_head',return_value=fixture.HEAD):
            run_control.research(self.root,tickets=self.board,phase='dispatch')
            with self.assertRaisesRegex(ValueError,'Q2'):
                run_control.research(self.root,tickets=self.board,phase='pr')
            self.case.mapping.write_text('\n'.join(json.dumps(dict(entry,tickets=[]))
                for entry in pack.alignment(self.case.mapping.read_text()).values()))
            self.case.build()
            run_control.research(self.root,phase='refine')


if __name__ == '__main__':
    unittest.main()

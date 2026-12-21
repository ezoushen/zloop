from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import research_pack as pack
import run_control as control



class Recovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.card = root/'autopilot.md'
        self.git('init','-q','-b','main')
        self.git('commit','--allow-empty','-qm','initial')
        self.head = self.git('rev-parse','HEAD')
        self.ledger = root/'ledger.md'
        self.ledger.write_bytes(b'## Standing directives\r\n2026-01-01 Keep this.\r\n')
        self.row = dict(id='R1', kind='override', gate='research', action='recover-evidence',
                        probe='read log', head=self.head, authorization_id='grant', reason='lost log',
                        source=dict(actor='user', reference='owner-turn'), scope=['export'],
                        expires_at='2099-01-01T00:00:00Z', evidence_ids=[])
        pack.append(self.ledger, self.row)
        self.grant = dict(self.row, run_id='run', revision=1, status='approved')
        self.grant.pop('id')
        self.event = dict(id='grant', source=dict(kind='user', key='turn', origin=dict(origin='web',item='owner-turn')), recovery=self.grant)
        self.state = dict(run_id='run', revision=1, events=[self.event])
        self.read = patch.object(control, 'read', side_effect=lambda card:self.state)
        self.read.start()
        self.addCleanup(self.read.stop)

    def git(self,*args):
        return subprocess.check_output(['git','-C',str(self.card.parent),'-c','user.name=t',
                                        '-c','user.email=t@t',*args], text=True).strip()

    def consume(self):
        return control.reserve_recovery(self.card, 'R1', self.head, ['export'], 'read log')

    def issue_verified(self):
        import os
        import support
        import time
        self.read.stop()
        support.run_card(self.card, **{'intent-thread':'host-1'})
        control.adopt(self.card, 'confirmed')
        state = control.read(self.card)
        grant = dict(self.grant, run_id=state['run_id'], revision=state['revision']+1)
        words = 'recover-evidence ' + pack.canonical(grant).decode()
        native = self.card.parent/'native.json'
        row = dict(role='user', id='owner-turn', text=words, timestamp=time.time())
        def issue(kind):
            native.write_text(json.dumps(dict(threadId='host-1', messages=[dict(row, origin=dict(kind=kind))])))
            control.authorize_recovery(self.card, 'R1', native, 't3')
        with self.assertRaises(ValueError):
            self.consume()
        with patch.dict(os.environ, T3CODE_THREAD_ID='host-1'), patch.object(
                control.human_intent, 't3_credential', return_value=True), patch.object(
                control.human_intent, 'current_item') as current:
            run = dict(runId='test', requestedAt='2098-01-01T00:00:00Z')
            item = dict(itemId='owner-turn', createdBy='user', creationSource='mcp', visibility='local', text=words)
            current.return_value = run, item
            with self.assertRaises(ValueError):
                issue('agent')
            with self.assertRaises(ValueError):
                issue('human')
            item['creationSource'] = 'web'
            issue('human')
        self.assertEqual(control.read(self.card)['events'][-1]['recovery'], grant)

    def check_workstream_move(self, branch):
        root = self.card.parent/'.scratch/run'
        (root/'reports').mkdir(parents=True)
        if branch != 'feat/run':
            (root/'reports/spec-review.md').write_text(f'---\nworkstream_branch: {branch}\n---\n')
        linked = self.card.parent/'linked'
        self.git('worktree','add','-qb',branch,str(linked),self.head)
        self.ledger = self.ledger.rename(root/'ledger.md')
        self.card = root/'autopilot.md'
        self.issue_verified()
        self.git('-C',str(linked),'commit','--allow-empty','-qm','advance workstream')
        self.assertEqual(self.git('rev-parse','HEAD'),self.head)
        self.assertNotEqual(self.git('rev-parse',branch),self.head)
        with self.assertRaisesRegex(ValueError, 'target'):
            self.consume()
        self.assertFalse(control.read(self.card).get('recovery_uses'))
        self.assertEqual(len(pack.ledger(self.ledger.read_text())),1)

    def test_moved_workstream_does_not_spend_grant(self):
        self.check_workstream_move('feat/run')

    def test_moved_override_does_not_spend_grant(self):
        self.check_workstream_move('custom')

    def test_moved_target_does_not_spend_grant(self):
        self.issue_verified()
        self.git('commit','--allow-empty','-qm','moved')
        with self.assertRaisesRegex(ValueError, 'target'):
            self.consume()
        self.assertFalse(control.read(self.card).get('recovery_uses'))
        self.assertEqual(len(pack.ledger(self.ledger.read_text())),1)

    def test_missing_target_does_not_spend_grant(self):
        self.issue_verified()
        (self.card.parent/'.git').rename(self.card.parent/'offline')
        with self.assertRaisesRegex(ValueError, 'target'):
            self.consume()
        self.assertFalse(control.read(self.card).get('recovery_uses'))

    def test_override_binds_retained_reason(self):
        original = self.ledger.read_text()
        self.ledger.write_text(original.replace('lost log', 'different reason'))
        with self.assertRaisesRegex(ValueError, 'current owner grant'):
            self.consume()
        self.ledger.write_text(original)
        with patch.object(control, 'write_control'):
            self.assertEqual(self.consume(), 'read log')
            with self.assertRaisesRegex(ValueError, 'already reserved'):
                self.consume()
        rows = pack.ledger(self.ledger.read_text())
        self.assertEqual(rows['R1']['reason'], 'lost log')
        self.assertEqual(list(rows.values())[-1]['override_id'], 'R1')

    def test_verified_grant_survives_restart_once(self):
        self.issue_verified()
        with patch.object(pack, 'append', side_effect=OSError):
            with self.assertRaises(OSError):
                self.consume()
        self.assertIn('grant', control.read(self.card)['recovery_uses'])
        self.git('commit','--allow-empty','-qm','after spend')
        with self.assertRaises(ValueError):
            self.consume()
        self.assertEqual(len(pack.ledger(self.ledger.read_text())), 2)

    def test_concurrent_consumers(self):
        def attempt(_):
            try:
                self.consume()
                return True
            except ValueError:
                return False
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(attempt, range(2))), 1)
        self.assertEqual(len(pack.ledger(self.ledger.read_text())), 2)
        self.assertTrue(self.ledger.read_bytes().startswith(b'## Standing directives\r\n2026-01-01 Keep this.\r\n'))

    def test_mismatch(self):
        for change in [dict(status='pending'),dict(status='denied'),dict(run_id='other'),dict(revision=0),
                       dict(head='b'*40),dict(scope=['other']),dict(probe='other'),dict(reason=''),
                       dict(source=dict(actor='agent',reference='owner-turn'))]:
            self.state['events'] = [dict(self.event, recovery=dict(self.grant, **change))]
            with self.assertRaises(ValueError):
                self.consume()

    def test_interruption(self):
        with patch.object(pack, 'append', side_effect=OSError):
            with self.assertRaises(OSError):
                self.consume()
        with self.assertRaises(ValueError):
            self.consume()
        self.assertEqual(len(pack.ledger(self.ledger.read_text())), 2)

    def test_expired_and_missing_reason(self):
        self.ledger.unlink()
        with self.assertRaises(ValueError):
            pack.append(self.ledger, dict(self.row, reason=''))
        self.grant['expires_at'] = '2000-01-01T00:00:00Z'
        pack.append(self.ledger, dict(self.row, expires_at=self.grant['expires_at']))
        with self.assertRaises(ValueError):
            self.consume()

    def test_duplicate(self):
        pack.append(self.ledger,dict(self.row,id='R2'))
        with self.assertRaises(ValueError):
            self.consume()

    def test_concurrent_rows(self):
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(lambda i:pack.append(self.ledger,dict(self.row,id=f'R{i}',authorization_id=str(i))),range(2,10)))
        self.assertEqual(len(pack.ledger(self.ledger.read_text())),9)


if __name__ == '__main__':
    unittest.main()

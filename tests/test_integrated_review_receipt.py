#!/usr/bin/env python3
"""A workstream review binds to the integrated head and the full-gate run on it, through the real CLIs."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from jsonschema import Draft202012Validator

import support

REVIEW = support.script('review_target.py')
RUNNER = support.script('run_check.py')
GATE = [sys.executable, '-c', 'print("full gate ok")']


class IntegratedReviewReceipt(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='zloop gate ')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.repo, self.logs = root / 'repo', root / 'logs'
        self.logs.mkdir()
        self.repo.mkdir()
        self.git('init', '-b', 'trunk')
        self.git('config', 'user.name', 'Gate Test')
        self.git('config', 'user.email', 'gate@example.invalid')
        (self.repo / '.git/info/exclude').write_text('.scratch/\n')
        self.git('remote', 'add', 'origin', 'git@github.com:O/R.git')
        self.commit('base.txt', 'base\n')
        self.git('config', '--local', 'zloop.fullGate', json.dumps(GATE))
        self.git('checkout', '-b', 'feat/fx')
        self.git('checkout', '-b', 'fx/01')
        self.commit('ticket.txt', 'ticket\n')
        self.pre = self.git('rev-parse', 'HEAD')
        self.pre_gate = self.gate()  # The ticket branch's own gate run, before it joins the workstream.
        self.git('checkout', 'feat/fx')
        self.commit('other.txt', 'another ticket\n')
        self.git('checkout', 'fx/01')
        self.git('rebase', 'feat/fx')
        self.git('checkout', 'feat/fx')
        self.git('merge', '--ff-only', 'fx/01')
        self.post = self.git('rev-parse', 'HEAD')

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], text=True).strip()

    def commit(self, name, text):
        (self.repo / name).write_text(text)
        self.git('add', name)
        self.git('commit', '-m', f'add {name}')

    def gate(self, *, full=True, command=GATE):
        """Run a check at the checked-out commit through run_check.py, as the orchestrator runs the gate."""
        log = self.logs / f'check-{len(list(self.logs.iterdir()))}.log'
        subprocess.run([sys.executable, str(RUNNER), '--timeout', '60', '--log', str(log),
                        *(['--gate'] if full else []), '--', *command],
                       cwd=self.repo, capture_output=True, text=True)
        return log

    def start(self, *extra, workstream=True, slug='fx', target='feat/fx', code=0):
        env = {**support.without_host_sessions(support.isolated_env(self.repo)), 'HOME': str(self.repo),
               'CODEX_SESSION_ID': 'gate-session', 'HERDR_PANE_ID': 'w1:p9'}
        result = subprocess.run([sys.executable, str(REVIEW), '--repo', str(self.repo), '--host', 'codex',
                                 target, '--base', 'trunk', *(['--workstream', slug] if workstream else []), *extra],
                                capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout) if code == 0 else result.stderr

    def refused(self, reason, *extra, target='feat/fx'):
        error = self.start(*extra, target=target, code=2)
        self.assertIn(reason, error)
        self.assertFalse((self.repo / '.scratch/fx').exists(), 'a refused start wrote review state')

    def test_requires_passing_receipt_at_rebased_head(self):
        self.assertNotEqual(self.pre, self.post)
        self.assertEqual(self.git('rev-parse', 'feat/fx'), self.post)
        # `nobranch` has no feat/nobranch: the review cannot be bound, with or without a receipt.
        for extra in ((), ('--gate-log', str(self.pre_gate))):
            error = self.start(*extra, slug='nobranch', code=2)
            self.assertIn('no local integrated branch feat/nobranch', error)
            self.assertFalse((self.repo / '.scratch/nobranch').exists(), 'a refused start wrote review state')
        self.refused('requires --gate-log')
        self.refused('cannot read', '--gate-log', str(self.logs / 'absent.log'))
        self.refused(f'ran at {self.pre}, not the integrated head {self.post}', '--gate-log', str(self.pre_gate))
        self.refused('not a full-gate run', '--gate-log', str(self.gate(full=False)))
        self.refused('exited 3', '--gate-log',
                     str(self.gate(command=[sys.executable, '-c', 'raise SystemExit(3)'])))
        (self.repo / 'dirty.txt').write_text('uncommitted\n')
        self.refused('recorded no clean commit', '--gate-log', str(self.gate()))
        (self.repo / 'dirty.txt').unlink()

        good = self.gate()
        self.git('branch', 'other', self.pre)
        self.refused('does not match the integrated branch', '--gate-log', str(good), target='other')
        tampered = self.gate()
        tampered.write_text('full gate ok, edited afterwards\n')
        self.refused('log changed since the gate ran', '--gate-log', str(tampered))

        accepted = self.start('--gate-log', str(good))
        binding = json.loads(Path(accepted['binding']).read_text())
        receipt = json.loads(Path(f'{good}.summary.json').read_text())
        self.assertEqual(binding['integrated'], dict(
            branch='feat/fx', head=self.post, receipt=f'{good}.summary.json', command=GATE, cwd=str(self.repo),
            log_sha256=hashlib.sha256(good.read_bytes()).hexdigest(), run_id=receipt['gate']['run_id']))
        self.assertEqual(binding['resolution']['head'], self.post)
        Draft202012Validator(json.loads((support.ROOT / 'schemas/gate-receipt.schema.json').read_text())).validate(receipt)

        self.commit('later.txt', 'a change after the gate\n')
        later = self.git('rev-parse', 'HEAD')
        stale = self.start('--gate-log', str(good), code=2)
        self.assertIn(f'ran at {self.post}, not the integrated head {later}', stale)
        self.start('--gate-log', str(self.gate()))
        refreshed = json.loads(Path(accepted['binding']).read_text())
        self.assertEqual(refreshed['integrated']['head'], later)

    def test_standalone_review_needs_no_receipt(self):
        accepted = self.start(workstream=False)
        self.assertNotIn('integrated', json.loads(Path(accepted['binding']).read_text()))
        self.start('--gate-log', str(self.pre_gate), workstream=False, code=2)

    def test_review_refuses_a_noop_or_a_self_authored_gate_receipt(self):
        noop = self.gate(command=['true'])
        self.refused('does not match the configured full gate', '--gate-log', str(noop))
        good = self.gate()
        summary = Path(f'{good}.summary.json')
        data = json.loads(summary.read_text())
        good.write_text('edited output with a matching digest in the sidecar\n')
        data['gate']['log_sha256'] = hashlib.sha256(good.read_bytes()).hexdigest()
        summary.write_text(json.dumps(data))
        self.refused('no matching runner record', '--gate-log', str(good))
        data['gate']['run_id'] = 'f' * 32
        summary.write_text(json.dumps(data))
        self.refused('no matching runner record', '--gate-log', str(good))

    def test_full_gate_runs_only_from_the_selected_worktree_root(self):
        (self.repo / 'sub').mkdir()
        self.commit('sub/gate.sh', 'echo sub-check; exit 0\n')
        self.commit('gate.sh', 'echo root-gate; exit 1\n')
        self.git('config', '--local', 'zloop.fullGate', '["sh", "gate.sh"]')
        head = self.git('rev-parse', 'HEAD')

        def check(directory, name, *options):
            log = self.logs / f'{name}.log'
            result = subprocess.run([sys.executable, str(RUNNER), '--timeout', '60', '--log', str(log),
                                     *options, '--', 'sh', 'gate.sh'], cwd=directory, capture_output=True, text=True)
            return result, log

        failing, log = check(self.repo, 'root', '--gate')
        self.assertEqual(failing.returncode, 1, failing.stderr)
        self.assertEqual(log.read_text().strip(), 'root-gate')
        focused, log = check(self.repo / 'sub', 'focused')
        self.assertEqual(focused.returncode, 0, focused.stderr)
        self.assertEqual(log.read_text().strip(), 'sub-check')
        self.assertEqual(json.loads(focused.stdout)['head'], head)
        refused, log = check(self.repo / 'sub', 'sub-gate', '--gate')
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn('worktree root', refused.stderr)
        self.assertFalse(log.exists())
        self.refused('cannot read', '--gate-log', str(log))


if __name__ == '__main__':
    unittest.main()

"""A remote-free autopilot run through the real board and Stop hook."""
import json
import os
import shutil
import subprocess
import sys
import unittest

import support
import state_files
from gate_case import GateRepo
from t3_intent_fixture import T3Read


class LocalDelivery(GateRepo):
    def setUp(self):
        super().setUp()
        (self.repo/'.git/info/exclude').write_text('.scratch/\n')
        self.calls = self.bin / 'network'
        for name in ('gh', 'ssh', 'git'):
            stub = self.bin / name
            guard = ''
            if name == 'git':
                guard = f'case " $* " in *" push "*|*" fetch "*|*" pull "*) ;; *) exec "{shutil.which("git")}" "$@";; esac\n'
            stub.write_text(f'#!/bin/sh\n{guard}echo "$0 $*" >> "{self.calls}"\nexit 1\n')
            stub.chmod(0o700)
        self.environment = self.env(None, CODEX_SESSION_ID='host-1', GIT_CONFIG_GLOBAL=os.devnull,
                                    GIT_CONFIG_NOSYSTEM='1')
        self.work = self.repo / '.scratch/run'
        self.card = support.run_card(self.work / 'autopilot.md', confirmed='no', session='', phase='align',
                                     mode='full', **{'dispatch-effort': 'medium', 'review-effort': 'high'})
        self.git('checkout', '-qB', 'main')
        self.git('commit', '--allow-empty', '-m', 'base')
        self.base = self.git('rev-parse', 'HEAD')
        self.git('switch', '-c', 'feat/run')
        support.research_fixture(self.work, ['run/01'])
        ticket = support.ticket_file(self.repo, 'run/01', worker='')
        ticket.write_text(ticket.read_text()+'## Acceptance criteria\n- [ ] add note\n      Verify (agent): inspect note\n')

    def command(self, *args, code=0):
        result = subprocess.run(args, cwd=self.repo, env=self.environment, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def git(self, *args):
        return self.command('git', '-c', 'user.name=t', '-c', 'user.email=t@t', *args).stdout.strip()

    def cli(self, script, *args, code=0):
        result = self.command(sys.executable, support.script(script + '.py'), *args, code=code)
        return result.stderr if code else result.stdout

    def confirm(self, *options):
        host = T3Read(self, self.bin, self.environment)
        args = host.command(support.script('autopilot_card.py'), 'confirm', str(self.card), '--words', 'go', *options)
        host.accept(self.command(*args, code=2), 'go')
        self.command(*args)

    def test_wake_only_covers_an_active_run(self):
        self.confirm()
        self.cli('autopilot_card', 'phase', self.card, 'refine')
        self.cli('publish_probe', self.card)
        self.cli('autopilot_card', 'phase', self.card, 'dispatch')
        worker = support.attempt_row(self.repo, execution_snapshot={'native_dispatch': True}, startup_evidence=True)
        support.write_attempts(self.work / 'reports/workers.sqlite', [worker])
        self.assertIsNone(self.stop(session='host-1'))
        self.git('remote', 'add', 'late', 'unused')
        for _ in range(5):
            self.assertEqual((self.stop(session='host-1') or {}).get('decision'), 'block')
        self.git('remote', 'remove', 'late')
        active = self.card.read_text()
        ended = active.replace('terminal:', 'terminal: delivered-local')
        confirmation = state_files.state_fields(active)['confirmed']
        for text in (active, ended):
            self.card.write_text(text.replace(f'confirmed: {confirmation}', 'confirmed: no'))
            self.assertEqual((self.stop(session='host-1') or {}).get('decision'), 'block')
        self.card.write_text(ended)
        self.assertEqual((self.stop(session='host-1') or {}).get('decision'), 'block')

    def retain_delivery(self, head):
        import test_refresh_report as refresh
        import run_control
        import verification as v
        case = refresh.Refresh()
        case.setUp()
        self.addCleanup(case.doCleanups)
        c = case.c
        c.fixture()
        c.root, c.head = self.work, head
        case.reports = self.work/'reports'
        ticket = next((self.work/'issues').glob('*.md'))
        c.source.update(kind='inline',ticket='run/01',path=str(ticket.relative_to(self.work)),
                        criteria=v.check_receipts.criteria(ticket)['criteria'])
        c.scope.update(slug='run',base=self.base)
        c.state.update(attempts=[],judgments=[])
        c.add_attempt('1','loaded')
        support.research_fixture(self.work,['run/01'])
        binding = run_control.research(self.work,phase='pr')
        c.state.update(phase='completion',review_head=head,e2e_head=head,
                       ready=binding['decisions'],research_sha256=binding['sha256'])
        c.freeze()
        command = [sys.executable,'-c','print("checked")']
        self.git('config','--local','zloop.fullGate',json.dumps(command))
        log = case.reports/'gate.log'
        self.cli('run_check','--timeout','60','--log',log,'--gate','--',*command)
        gate = v.review_target.integrated_binding(self.repo,'run',dict(head=head),log)
        (case.reports/'review.json').write_bytes(v.canonical(dict(integrated=gate,resolution=dict(head=head),
                                                    report=str(case.reports/'spec-review.md'))))
        case.save()
        case.approve()
        self.assertEqual(v.run('render',self.work,head),0)

    def prepare_local_delivery(self):
        self.confirm()
        self.cli('autopilot_card', 'phase', self.card, 'refine')
        self.cli('publish_probe', self.card)
        self.cli('autopilot_card', 'phase', self.card, 'dispatch')
        for _ in range(5):
            self.assertEqual((self.stop(session='host-1') or {}).get('decision'), 'block')
        self.assertFalse(any('publish probe' in gap for gap in self.check(session='host-1')))
        board = ('next_tickets', '--repo', self.repo, 'run')
        self.cli(*board, '--set', 'run/01', 'status=implementing', 'worker=inline')
        (self.repo / 'note').write_text('delivered\n')
        self.git('add', 'note')
        self.git('commit', '-m', 'add note')
        head = self.git('rev-parse', 'HEAD')
        reports = self.work / 'reports'
        reports.mkdir(exist_ok=True)
        (reports / '01.md').write_text(f'base: {self.base}\nbranch: feat/run\n## Implemented\n'
                                       f'- Commit: {head}\n- [x] add note\n')
        support.research_fixture(self.work, ['run/01'])
        self.cli(*board, '--accept', 'run/01')
        self.cli(*board, '--set', 'run/01', 'status=done')
        target = json.loads(self.cli('review_target', 'feat/run', '--repo', self.repo, '--base', self.base, '--resolve'))
        self.assertEqual((target['diff_base'], target['head'], target['files']), (self.base, head, ['note']))
        self.assertIn('no review report', self.cli(*board, '--delivery', code=1))
        (self.work.parent / 'crew.md').write_text('# Crew\n- run: builder\n')
        (reports / 'dispatch.md').write_text('## Candidate ADRs\n\nNone: fixture change.\n')
        review = reports / 'spec-review.md'
        review.write_text(f'---\nworkstream_branch: feat/run\nreview_status: clean\ndocumentation_status: passed\n'
                          f'review_head: {head}\nreview_base: {self.base}\nreview_diff_base: {self.base}\n'
                          f'e2e_status: passed\ne2e_head: {head}\nreview_by: review/run/1\ne2e_by: e2e/run/1\n---\n')
        for job, attempt in [('diff-review', 'review/run/1'), ('e2e-gate', 'e2e/run/1')]:
            support.collected_attempt(self.repo, 'run', attempt, review, job=job, head=head)
        self.retain_delivery(head)
        self.cli('autopilot_card', 'phase', self.card, 'pr')
        self.cli(*board, '--delivery')
        return board, head, reports, review

    def test_local_recovery_requires_current_report(self):
        import run_control
        board, head, reports, _ = self.prepare_local_delivery()
        evidence = f'feat/run: {head} delivery passed'
        self.cli(*board,'--delivery','--local-evidence',evidence)
        original = self.card.read_text()
        ended = run_control.fields(original,dict(terminal='delivered-local',evidence=evidence))
        state = dict(card_text=ended,pending_view=run_control.digest(original))
        self.assertIsNone(run_control.local_delivery_problem(
            self.card, state_files.state_fields(ended), 'delivered-local', evidence))
        (reports/'verification.json').unlink()
        with self.assertRaisesRegex(ValueError,'local delivery verification failed'):
            run_control.recover(self.card,state)
        self.assertEqual(self.card.read_text(),original)

    def test_local_flow(self):
        board, head, reports, review = self.prepare_local_delivery()
        live = self.card.read_text()
        for wrong in ('other: ' + head + ' delivery passed', f'feat/run: {self.base} delivery passed',
                      f'feat/run: {head} delivery failed'):
            self.assertIn('local delivery evidence', self.cli(*board, '--delivery', '--local-evidence', wrong, code=1))
            ended = live.replace('terminal:', 'terminal: delivered-local').replace('evidence:', 'evidence: ' + wrong)
            self.card.write_text(ended)
            self.assertEqual(self.stop(session='host-1')['decision'], 'block')
            self.cli('run_control', 'adopt', self.card, '--source', 'confirmation', code=2)
        self.git('branch', '-f', 'main', head)
        self.git('switch', 'main')
        self.git('branch', '-D', 'feat/run')
        self.card.write_text(live.replace('terminal:', 'terminal: delivered-local').replace(
            'evidence:', f'evidence: feat/run: {head} delivery passed'))
        self.assertIn('not an existing branch', self.cli(*board, '--delivery', code=1))
        self.assertIn('not an existing branch', self.cli(*board, '--delivery', '--local-evidence',
                                                       f'feat/run: {head} delivery passed', code=1))
        self.assertIn('not an existing branch', self.stop(session='host-1')['reason'])
        self.cli('run_control', 'adopt', self.card, '--source', 'confirmation', code=2)
        self.git('switch', '-c', 'feat/run')
        self.git('branch', '-f', 'main', self.base)
        self.card.write_text(live)
        state = json.loads(self.cli('run_control', 'adopt', self.card, '--source', 'confirmed card'))
        (reports / 'dispatch.md').rename(reports / 'pending.md')
        refused = self.cli('run_control', 'end', self.card, '--expect', str(state['revision']), '--request-id', 'early',
                           '--terminal', 'delivered-local', '--source', 'feat/run', '--reason', f'{head} delivery passed',
                           code=2)
        self.assertIn('local delivery verification failed', refused)
        self.assertIn('--local-evidence', refused)
        (reports / 'pending.md').rename(reports / 'dispatch.md')
        self.cli('run_control', 'end', self.card, '--expect', str(state['revision']), '--request-id', 'bad',
                 '--terminal', 'delivered-local', '--source', 'feat/run', '--reason', f'{self.base} delivery passed', code=2)
        result = self.cli('run_control', 'end', self.card, '--expect', str(state['revision']), '--request-id', 'end',
                          '--terminal', 'delivered-local', '--source', 'feat/run', '--reason', f'{head} delivery passed')
        self.assertEqual(json.loads(result)['terminal'], 'delivered-local')
        self.assertIsNone(self.stop(session='host-1'))
        verified = review.read_bytes()
        review.write_bytes(b'\xff')
        for _ in range(5):
            self.assertEqual((self.stop(session='host-1') or {}).get('decision'), 'block')
        projection = self.card.read_bytes()
        self.card.write_bytes(projection + b'\n')
        for _ in range(5):
            self.assertEqual((self.stop(session='host-1') or {}).get('decision'), 'block')
        self.card.write_bytes(projection)
        review.write_bytes(verified)
        self.assertIsNone(self.stop(session='host-1'))
        self.git('remote', 'add', 'late', 'unused')
        self.assertIn('local publish probe', self.stop(session='host-1')['reason'])
        self.assertEqual(self.git('rev-parse', 'feat/run'), head)
        self.assertIn(f'evidence: feat/run: {head} delivery passed', self.card.read_text())
        self.assertFalse(self.calls.exists(), self.calls.read_text() if self.calls.exists() else '')

    def change_decision(self, original, receipt, changes):
        # Keep the fixture receipt consistent so each policy refusal must stand on its own.
        text = original
        for key, value in changes.items():
            if key == 'delivery':
                text += f'delivery: {value}\n'
            else:
                before = receipt['binding'][key]
                self.assertIn(f'{key}: {before}\n', text)
                text = text.replace(f'{key}: {before}\n', f'{key}: {value}\n')
        self.card.write_text(text)
        updated = dict(receipt, binding={**receipt['binding'], **changes})
        self.card.with_name('local-confirmation.json').write_text(json.dumps(updated))

    def test_only_human_local_cards_pass(self):
        self.confirm()
        original = self.card.read_text()
        path = self.card.with_name('local-confirmation.json')
        receipt = json.loads(path.read_text())
        path.unlink()
        self.cli('publish_probe', self.card, code=1)
        for changes in ({'mode': 'assume'}, {'confirmation-item': ''}, {'intent-thread': ''},
                        {'confirmed': 'no'}, {'confirmed': '2026-10-27 by rule "go"'},
                        {'board': 'https://example.org'}, {'delivery': 'pr-only'}, {'confirmed-by': 'relayed(A)'},
                        {'confirmed-by': f'attested(chat:confirm:{"a"*64}:1:{"b"*32})'}):
            with self.subTest(changes=changes):
                self.change_decision(original, receipt, changes)
                self.cli('publish_probe', self.card, code=1)

    def test_direct_with_native_confirmation(self):
        support.run_card(self.card, confirmed='no', session='', phase='align', mode='direct',
                         **{'dispatch-effort': 'medium', 'review-effort': 'low'})
        self.confirm('--confirmed-by', 'human')
        self.cli('publish_probe', self.card)
        self.cli('autopilot_card', 'phase', self.card, 'dispatch')

    def test_no_remote_is_a_positive_git_result(self):
        self.confirm()
        for name, url in [('other', 'https://github.com/acme/widgets'), ('origin', 'git@gitlab.com:a/b'),
                          ('origin', 'git@alias:a/b'), ('origin', 'https://github.com/a/b/tree/main'),
                          ('origin', str(self.bin / 'bare.git'))]:
            with self.subTest(url=url):
                self.git('remote', 'add', name, url)
                self.cli('publish_probe', self.card, code=1)
                self.git('remote', 'remove', name)
        self.assertTrue(state_files.local_checkout(self.card))
        nested = self.repo / 'child/.scratch/run/autopilot.md'
        nested.parent.mkdir(parents=True)
        nested.write_text(self.card.read_text())
        self.assertFalse(state_files.local_checkout(nested))
        self.cli('publish_probe', nested, code=1)
        self.git('init', '-q', 'child')
        self.assertFalse(state_files.local_checkout(nested))
        self.cli('publish_probe', nested, code=1)
        wrapper = self.bin / 'git'
        original = wrapper.read_text()
        for query in ('remote', 'remote get-url origin'):
            with self.subTest(query=query):
                fail = f'#!/bin/sh\n[ "$*" = "{query}" ] && exit 128\n'
                wrapper.write_text(original.replace('#!/bin/sh\n', fail))
                self.cli('publish_probe', self.card, code=1)

    def test_new_confirmation_needs_a_probe_before_any_delivery(self):
        self.confirm()
        original = self.card.read_text()
        for terminal in ('delivered-local', 'delivered', 'merged'):
            self.card.write_text(original.replace('terminal:', f'terminal: {terminal}').replace('evidence:', 'evidence: x'))
            self.assertIn('local publish probe', self.stop(session='host-1')['reason'])
            self.cli('run_control', 'adopt', self.card, '--source', 'confirmation', code=2)
        self.card.write_text(original)
        self.cli('run_control', 'adopt', self.card, '--source', 'confirmation')
        reason = self.cli('run_control', 'end', self.card, '--expect', '1', '--terminal', 'delivered-local',
                          '--source', 'other', '--reason', 'bad', '--request-id', 'unprobed', code=2)
        self.assertIn('local publish probe', reason)

    def test_failed_first_probe_cannot_end_or_adopt_as_delivered(self):
        wrapper = self.bin / 'git'
        original = wrapper.read_text()
        wrapper.write_text(original.replace('#!/bin/sh\n', '#!/bin/sh\n[ "$*" = remote ] && exit 128\n'))
        self.confirm()
        self.cli('publish_probe', self.card, code=1)
        wrapper.write_text(original)
        failed = self.card.read_text()
        self.cli('autopilot_card', 'phase', self.card, 'dispatch', code=1)
        self.card.write_text(failed.replace('terminal:', 'terminal: delivered-local').replace('evidence:', 'evidence: x'))
        self.assertIn('local publish probe', self.stop(session='host-1')['reason'])
        self.cli('run_control', 'adopt', self.card, '--source', 'confirmation', code=2)

        self.card.write_text(failed)
        self.cli('publish_probe', self.card)
        self.cli('autopilot_card', 'phase', self.card, 'dispatch')

    def test_local_result_is_rechecked_at_phase_stop_and_adoption(self):
        self.confirm()
        self.cli('publish_probe', self.card)
        self.cli('autopilot_card', 'phase', self.card, 'dispatch')
        original = self.card.read_text()
        for old, new in [('board: local', 'board: https://example.org'), ('mode: full', 'mode: assume'),
                         ('confirmed-by: human', 'confirmed-by: relayed(A)'), ('session:', 'delivery: pr-only\nsession:'),
                         ('Z local\n', 'Z locl\n'), ('Z local\n', 'Z\n'),
                         ('Z local\n', 'Z local-route\n'), ('Z local\n', 'Z local extra\n'), ('publish-probe: ok ', 'publish-probe: ok bad ')]:
            with self.subTest(new=new):
                self.card.write_text(original.replace(old, new))
                self.cli('autopilot_card', 'phase', self.card, 'pr', code=1)
                self.assertIn('local publish probe', ' '.join(self.check(session='host-1')))
                self.cli('run_control', 'adopt', self.card, '--source', 'confirmation', code=2)
        self.card.write_text(original.replace('confirmation-item: fixture-item-1', 'confirmation-item: unrelated'))
        self.cli('publish_probe', self.card, code=1)
        self.card.write_text(original)
        self.git('remote', 'add', 'other', 'unused')
        self.cli('autopilot_card', 'phase', self.card, 'pr', code=1)
        self.assertIn('local publish probe', ' '.join(self.check(session='host-1')))

    def test_separate_git_directory_preserves_the_local_hold(self):
        self.confirm()
        self.cli('publish_probe', self.card)
        self.cli('autopilot_card', 'phase', self.card, 'dispatch')
        self.git('init', '-q', '--separate-git-dir', self.repo.parent / 'metadata.git')
        self.assertFalse(state_files.local_checkout(self.card))
        self.assertIn('local publish probe', self.stop(session='host-1')['reason'])
        self.cli('publish_probe', self.card, code=1)
        original = self.card.read_text()
        self.card.write_text(original + 'confirmed-by: human\n')
        self.assertIn('Duplicate confirmed-by', self.stop(session='host-1')['reason'])
        self.card.write_text(original)
        self.cli('run_control', 'adopt', self.card, '--source', 'confirmation', code=2)

    def test_managed_checkout_layout_change_requires_reconciliation(self):
        self.confirm()
        self.cli('publish_probe', self.card)
        self.cli('autopilot_card', 'phase', self.card, 'dispatch')
        self.cli('run_control', 'adopt', self.card, '--source', 'confirmation')
        self.git('init', '-q', '--separate-git-dir', self.repo.parent / 'metadata.git')
        self.assertIn('local publish probe', self.stop(session='host-1')['reason'])
        (self.work / 'autopilot-control.json').unlink()
        for _ in range(5):
            self.assertIn('control record is missing', self.stop(session='host-1')['reason'])

    def test_git_discovery_failure_keeps_only_the_owners_local_hold(self):
        self.confirm()
        self.cli('publish_probe', self.card)
        self.cli('autopilot_card', 'phase', self.card, 'dispatch')
        wrapper = self.bin / 'git'
        wrapper.write_text('#!/bin/sh\necho "fatal: unable to read index" >&2\nexit 128\n')
        for _ in range(5):
            self.assertEqual((self.stop(session='host-1', cwd=self.work) or {}).get('decision'), 'block')
        self.assertEqual(self.stop(session='other')['decision'], 'block')
        self.assertNotIn('decision', self.stop(session='other') or {})

    def test_local_terminal_must_match_in_both_control_modes(self):
        self.confirm()
        self.cli('publish_probe', self.card)
        self.cli('autopilot_card', 'phase', self.card, 'dispatch')
        original = self.card.read_text()
        for terminal in ('delivered', 'merged'):
            self.card.write_text(original.replace('terminal:', f'terminal: {terminal}').replace('evidence:', 'evidence: x'))
            self.assertIn('requires delivered-local', ' '.join(self.check(session='host-1')))
            self.cli('run_control', 'adopt', self.card, '--source', 'confirmation', code=2)
        self.card.write_text(original)
        self.cli('run_control', 'adopt', self.card, '--source', 'confirmation')
        for terminal in ('delivered', 'merged'):
            reason = self.cli('run_control', 'end', self.card, '--terminal', terminal, '--expect', '1',
                              '--source', 'host', '--reason', 'done', '--request-id', terminal, code=2)
            self.assertIn('requires delivered-local', reason)
        self.git('remote', 'add', 'other', 'unused')
        self.assertIn('local publish probe', ' '.join(self.check(session='host-1')))
        self.cli('autopilot_card', 'phase', self.card, 'pr', code=1)
        self.cli('run_control', 'end', self.card, '--terminal', 'delivered-local', '--expect', '1',
                 '--source', 'host', '--reason', 'done', '--request-id', 'local', code=2)

        self.cli('publish_probe', self.card, code=1)
        reason = self.cli('run_control', 'end', self.card, '--terminal', 'delivered', '--expect', '2',
                          '--source', 'host', '--reason', 'no PR', '--request-id', 'after-failure', code=2)
        self.assertIn('local publish probe', reason)

    def test_managed_probe_uses_the_canonical_card_during_projection_recovery(self):
        self.confirm()
        self.cli('run_control', 'adopt', self.card, '--source', 'confirmation')
        self.card.unlink()
        self.cli('publish_probe', self.card)
        self.assertIn('publish-route: local', self.card.read_text())

    def explicit_local_card(self, mode='full'):
        """A card that chooses `delivery: local` in a checkout whose origin is GitHub."""
        support.run_card(self.card, confirmed='no', session='', phase='align', mode=mode, delivery='local',
                         **{'dispatch-effort': 'medium', 'review-effort': 'high'})
        self.git('remote', 'add', 'origin', 'git@github.com:acme/widgets.git')

    def test_delivery_field_accepts_only_pr_only_and_local(self):
        # Rule: a run chooses its delivery once, as pr-only or local; anything else is refused.
        for value in ('pr-only', 'local'):
            self.assertEqual(state_files.state_fields(f'## State\ndelivery: {value}\n')['delivery'], value)
        for text in ('## State\ndelivery: remote\n', '## State\ndelivery: local\ndelivery: local\n'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                state_files.state_fields(text)

    def test_explicit_local_delivery_with_a_github_remote(self):
        # Rule: an explicit, human-confirmed `delivery: local` is local with a GitHub origin and probes no network.
        self.explicit_local_card()
        self.confirm()
        receipt = json.loads(self.card.with_name('local-confirmation.json').read_text())
        self.assertEqual(receipt['binding']['delivery'], 'local')
        self.assertTrue(state_files.local_eligible(self.card, state_files.state_fields(self.card.read_text())))
        self.assertRegex(self.cli('publish_probe', self.card), r'publish-probe: ok \S+Z local\n')
        fields = state_files.state_fields(self.card.read_text())
        self.assertEqual(fields['publish-route'], 'local')
        self.assertFalse(self.calls.exists(), self.calls.read_text() if self.calls.exists() else '')
        self.cli('autopilot_card', 'phase', self.card, 'dispatch')

        # The automatic route still needs zero remotes, and a failed GitHub probe never becomes local.
        live = self.card.read_text()
        automatic = live.replace('delivery: local\n', '')
        self.card.write_text(automatic)
        self.card.with_name('local-confirmation.json').write_text(json.dumps(
            dict(receipt, binding=dict(receipt['binding'], delivery=''))))
        self.assertFalse(state_files.local_eligible(self.card, state_files.state_fields(automatic)))
        self.assertNotRegex(self.cli('publish_probe', self.card, code=1), r'ok \S+ local')
        self.assertTrue(self.calls.exists())

        # A pr-only card is never local, whatever its receipt says, and cannot end delivered-local.
        unprobed = ''.join(line for line in live.splitlines(keepends=True) if not line.startswith('publish-'))
        self.card.write_text(unprobed.replace('delivery: local', 'delivery: pr-only'))
        self.card.with_name('local-confirmation.json').write_text(json.dumps(
            dict(receipt, binding=dict(receipt['binding'], delivery='pr-only'))))
        self.assertFalse(state_files.local_eligible(self.card, state_files.state_fields(self.card.read_text())))
        state = json.loads(self.cli('run_control', 'adopt', self.card, '--source', 'confirmed card'))
        reason = self.cli('run_control', 'end', self.card, '--expect', str(state['revision']), '--request-id', 'pr-only',
                          '--terminal', 'delivered-local', '--source', 'feat/run', '--reason', 'no PR', code=2)
        self.assertIn('PR-only delivery requires a pull request', reason)
        (self.work / 'autopilot-control.json').unlink()

        # A linked worktree is never the primary checkout, even with a matching receipt.
        self.card.write_text(live)
        self.card.with_name('local-confirmation.json').write_text(json.dumps(receipt))
        self.git('worktree', 'add', '-q', '--detach', str(self.repo.parent / 'linked'))
        linked = self.repo.parent / 'linked/.scratch/run/autopilot.md'
        linked.parent.mkdir(parents=True)
        linked.write_text(live)
        linked.with_name('local-confirmation.json').write_text(json.dumps(
            dict(receipt, binding=dict(receipt['binding'], card=str(linked.resolve())))))
        self.assertFalse(state_files.local_eligible(linked, state_files.state_fields(live)))

    def test_explicit_local_delivery_rejects_a_previous_github_probe(self):
        self.explicit_local_card()
        with self.card.open('a') as card:
            card.write('publish-probe: ok 2026-12-17T00:00:00Z acme/widgets\n')
        self.confirm()

        for phase in ('dispatch', 'pr'):
            with self.subTest(phase=phase):
                reason = self.cli('autopilot_card', 'phase', self.card, phase, code=1)
                self.assertIn('local publish probe has not passed', reason)
        self.cli('publish_probe', self.card)
        self.cli('autopilot_card', 'phase', self.card, 'dispatch')
        self.assertIn('delivery verification failed', self.cli('autopilot_card','phase',self.card,'pr',code=1))
        self.assertFalse(self.calls.exists())

    def test_unconfirmed_explicit_local_card_fails_the_probe_offline(self):
        # Rule: `delivery: local` without a valid human confirmation fails the probe, never downgrades and stays offline.
        for mode in ('full', 'assume'):
            with self.subTest(mode=mode):
                self.explicit_local_card(mode=mode)
                try:
                    probed = self.command(sys.executable, support.script('publish_probe.py'), self.card, code=1).stdout
                finally:
                    self.git('remote', 'remove', 'origin')
                self.assertRegex(probed, r'publish-probe: failed \S+Z delivery: local needs a human-confirmed local board')
                self.assertNotIn('publish-route:', self.card.read_text())
                self.assertFalse(self.calls.exists(), self.calls.read_text() if self.calls.exists() else '')
        self.explicit_local_card(mode='assume')
        assumed = self.card.read_bytes()
        refused = self.cli('autopilot_card', 'confirm', self.card, '--words', 'go', '--confirmed-by', 'human', code=1)
        self.assertIn('delivery: local', refused)
        self.assertEqual(self.card.read_bytes(), assumed)

    def test_only_human_confirmation_binds_explicit_local_delivery(self):
        # Rule: only a person's native confirmation can choose local delivery; other sources are refused unchanged.
        self.explicit_local_card(mode='assume')
        assumed = self.card.read_bytes()
        refused = self.cli('autopilot_card', 'confirm', self.card, '--words', 'autopilot go --assume', code=1)
        self.assertIn('delivery: local', refused)
        self.assertEqual(self.card.read_bytes(), assumed)
        self.git('remote', 'remove', 'origin')
        self.explicit_local_card()
        full = self.card.read_bytes()
        refused = self.cli('autopilot_card', 'confirm', self.card, '--words', 'go', '--confirmed-by',
                           'relayed(Agent)', code=1)
        self.assertIn('delivery: local', refused)
        self.assertEqual(self.card.read_bytes(), full)
        refused = self.cli('autopilot_card', 'confirm', self.card, '--words', 'go',
                           '--attestation=proof.json', code=2)
        self.assertIn('unrecognized arguments: --attestation', refused)
        self.assertEqual(self.card.read_bytes(), full)
        self.confirm()
        self.cli('publish_probe', self.card)
        confirmed = self.card.read_text()
        self.card.write_text(confirmed.replace('delivery: local', 'delivery: pr-only'))
        self.assertFalse(state_files.local_eligible(self.card, state_files.state_fields(self.card.read_text())))
        self.cli('autopilot_card', 'phase', self.card, 'dispatch', code=1)
        self.card.write_text(confirmed.replace('delivery: local\n', ''))
        self.cli('autopilot_card', 'phase', self.card, 'dispatch', code=1)
        # Cards that do not choose local delivery keep the pr-only write.
        support.run_card(self.card, confirmed='no', session='', phase='align', mode='assume',
                         **{'dispatch-effort': 'medium', 'review-effort': 'high'})
        self.cli('autopilot_card', 'confirm', self.card, '--words', 'autopilot go --assume')
        self.assertEqual(state_files.state_fields(self.card.read_text())['delivery'], 'pr-only')

    def test_explicit_local_delivery_ends_delivered_local_at_the_reviewed_head(self):
        # Rule: with a remote, the explicit local route ends delivered-local only at the reviewed local head.
        self.explicit_local_card()
        self.confirm()
        self.cli('autopilot_card', 'phase', self.card, 'refine')
        self.cli('autopilot_card', 'phase', self.card, 'dispatch', code=1)
        self.cli('publish_probe', self.card)
        self.cli('autopilot_card', 'phase', self.card, 'dispatch')
        board = ('next_tickets', '--repo', self.repo, 'run')
        self.cli(*board, '--set', 'run/01', 'status=implementing', 'worker=inline')
        (self.repo / 'note').write_text('delivered\n')
        self.git('add', 'note')
        self.git('commit', '-m', 'add note')
        head = self.git('rev-parse', 'HEAD')
        reports = self.work / 'reports'
        reports.mkdir(exist_ok=True)
        (reports / '01.md').write_text(f'base: {self.base}\nbranch: feat/run\n## Implemented\n'
                                       f'- Commit: {head}\n- [x] add note\n')
        support.research_fixture(self.work, ['run/01'])
        self.cli(*board, '--accept', 'run/01')
        self.cli(*board, '--set', 'run/01', 'status=done')
        target = json.loads(self.cli('review_target', 'feat/run', '--repo', self.repo, '--base', self.base, '--resolve'))
        self.assertEqual((target['diff_base'], target['head'], target['files']), (self.base, head, ['note']))
        (self.work.parent / 'crew.md').write_text('# Crew\n- run: builder\n')
        (reports / 'dispatch.md').write_text('## Candidate ADRs\n\nNone: fixture change.\n')
        review = reports / 'spec-review.md'
        review.write_text(f'---\nworkstream_branch: feat/run\nreview_status: clean\ndocumentation_status: passed\n'
                          f'review_head: {head}\nreview_base: {self.base}\nreview_diff_base: {self.base}\n'
                          f'e2e_status: passed\ne2e_head: {head}\nreview_by: review/run/1\ne2e_by: e2e/run/1\n---\n')
        for job, attempt in [('diff-review', 'review/run/1'), ('e2e-gate', 'e2e/run/1')]:
            support.collected_attempt(self.repo, 'run', attempt, review, job=job, head=head)
        self.retain_delivery(head)
        self.cli('autopilot_card', 'phase', self.card, 'pr')
        evidence = f'feat/run: {head} delivery passed'
        self.cli(*board, '--delivery', '--local-evidence', evidence)
        live = self.card.read_text()
        state = json.loads(self.cli('run_control', 'adopt', self.card, '--source', 'confirmed card'))
        for terminal in ('delivered', 'merged'):
            reason = self.cli('run_control', 'end', self.card, '--terminal', terminal, '--expect', str(state['revision']),
                              '--source', 'feat/run', '--reason', 'done', '--request-id', terminal, code=2)
            self.assertIn('requires delivered-local', reason)
        self.git('commit', '--allow-empty', '-m', 'after review')
        self.assertIn(f'review_head: {head} is stale', self.cli(*board, '--delivery', '--local-evidence', evidence, code=1))
        self.cli('run_control', 'end', self.card, '--expect', str(state['revision']), '--request-id', 'moved',
                 '--terminal', 'delivered-local', '--source', 'feat/run', '--reason', f'{head} delivery passed', code=2)
        self.git('reset', '-q', '--hard', head)
        result = self.cli('run_control', 'end', self.card, '--expect', str(state['revision']), '--request-id', 'end',
                          '--terminal', 'delivered-local', '--source', 'feat/run', '--reason', f'{head} delivery passed')
        self.assertEqual(json.loads(result)['terminal'], 'delivered-local')
        self.assertIn(f'evidence: {evidence}', self.card.read_text())
        self.assertFalse(self.calls.exists(), self.calls.read_text() if self.calls.exists() else '')
        self.assertNotEqual(live, self.card.read_text())

    def test_managed_pr_only_cannot_recover_as_local(self):
        self.confirm()
        receipt = json.loads(self.card.with_name('local-confirmation.json').read_text())
        self.change_decision(self.card.read_text(), receipt, {'delivery': 'pr-only'})
        self.cli('run_control', 'adopt', self.card, '--source', 'confirmation')
        self.card.unlink()
        self.cli('publish_probe', self.card, code=1)
        self.assertIn('delivery: pr-only', self.card.read_text())


if __name__ == '__main__':
    unittest.main()

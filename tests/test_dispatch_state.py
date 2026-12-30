#!/usr/bin/env python3
"""Managed dispatch checks routing provenance, known work and justified serialization."""
import copy
from contextlib import closing
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import support


class DispatchFixture:
    def setUp(self, **card_fields):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.card = support.run_card(self.repo / '.scratch/run/autopilot.md', phase='dispatch',
                                     **{'intent-thread': 'host-1', **card_fields})
        self.control = support.load_script('run_control.py')
        self.control.adopt(self.card, 'approved independent tasks; configured provider pool', allow_resume=True)
        self.dispatch = support.load_script('dispatch_state.py')
        self.git('init', '-q', '-b', 'main')
        with (self.repo / '.git/info/exclude').open('a') as excludes:
            excludes.write('\n.scratch/\n.worktrees/\n')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'base', '--allow-empty')
        support.research_fixture(self.card.parent, ['run/01', 'run/02'])
        support.ticket_file(self.repo, 'run/01', touches='a')
        support.ticket_file(self.repo, 'run/02', touches='b')
        self.items = [self.item('a'), self.item('b')]
        self.proof = self.repo / 'capacity.txt'
        self.proof.write_text('native status reconciled: two free account slots; no other reservations\n')
        self.request = dict(assignments=self.items, launch=['a/1', 'b/1'], deferred={},
                            capacity=dict(limit=2, evidence=[str(self.proof)]),
                            decomposition='two approved independent file changes', integration_owner='host-1')

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def item(self, name):
        worktree = self.repo / '.worktrees' / name
        self.git('worktree', 'add', '-q', '--detach', str(worktree), 'HEAD')
        packet = self.repo / f'{name}.txt'
        route = self.repo / f'{name}.json'
        complete = support.assignment_file(worktree, 'ticket', attempt=f'{name}/1').read_text().replace('ticket: fx/01', 'ticket: run/02' if name == 'b' else 'ticket: run/01')
        packet.write_text(f'assignment: {name}  attempt: {name}/1\ndispatch_card: {self.card}\n'
                          f'execution: {route}\n{complete}\nchange {name}.txt\n')
        execution = dict(host='pi', agent='builder', job='ticket', native_dispatch=True,
                         executor='native', settings={}, model_mode='inherit', route_source='native-default')
        routed = self.dispatch.issue_route(self.card, self.repo, f'{name}/1', packet, worktree, execution, [])
        route.write_text(json.dumps(routed))
        return dict(assignment=name, attempt=f'{name}/1', job='ticket', packet=str(packet),
                    execution=str(route), worktree=str(worktree), depends_on=[], touches=[name])

    def plan(self, request=None):
        return self.dispatch.plan(self.card, request or self.request,
                                  expected_revision=self.control.read(self.card)['revision'])

    def check(self, name='a', **kwargs):
        item = next(row for row in self.items if row['assignment'] == name)
        return self.dispatch.check(self.card, f'{name}/1', json.loads(Path(item['execution']).read_text()),
                                   item['packet'], item['worktree'], **kwargs)

    def lifecycle(self, action, data=None, *args):
        state = self.card.parent / 'reports/workers.sqlite'
        command = [action, '--state', str(state), *args]
        if data is not None:
            request = self.card.parent / 'request.json'
            request.write_text(json.dumps(data))
            command += ['--input', str(request)]
        return support.run_cli(support.script('worker_lifecycle.py'), *command,
                               env=dict(support.without_host_sessions(), CODEX_SESSION_ID=getattr(self, 'registering_host', 'host-1'),
                                        XDG_STATE_HOME=str(self.repo / '.scratch/state')))

    def registration(self, item):
        name = item['assignment']
        return dict(kind='register', attempt=item['attempt'], assignment=name, repo=str(self.repo),
                    worktree=item['worktree'], head=self.git('rev-parse','HEAD'), execution=item['execution'], runtime='pi',
                    worker=f'worker-{name}', native_session=f'native-{name}', owned=True, packet=item['packet'])


    def takeover(self, env, revision, request, *, session='host-1'):
        """Take the run over with the command the user typed just now in `session`'s native record."""
        import datetime
        native = self.repo / f'typed-{session}.json'
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
        native.write_text('\n'.join(map(json.dumps, [
            {'type': 'session_meta', 'payload': {'id': session}},
            {'type': 'response_item', 'timestamp': stamp,
             'payload': {'role': 'user', 'content': 'autopilot --take-over'}}])))
        command = [sys.executable, '-B', str(support.SCRIPTS / 'run_control.py'), 'resume', str(self.card), '--expect',
                   str(revision), '--request-id', request, '--reason', 'reconciled', '--native', str(native),
                   '--runtime', 'codex']
        return subprocess.run(command, env=env, capture_output=True, text=True, timeout=10)

    def t3_routes(self):
        """Re-route both assignments to a T3 worker and plan them; each launch then carries its startup probe."""
        probes = {}
        for item in self.items:
            execution = json.loads(Path(item['execution']).read_text())
            execution.update(executor_type='t3', native_dispatch=False, target_runtime='codex',
                             settings=dict(provider='codex', model='sol'))
            routed = self.dispatch.issue_route(self.card, self.repo, item['attempt'], Path(item['packet']),
                                              Path(item['worktree']), execution, [])
            Path(item['execution']).write_text(json.dumps(routed))
            probes[item['assignment']] = self.dispatch.startup_probe(self.card, item['execution'], routed['dispatch'])
        self.plan()
        return probes

    def assert_registers_claimed(self, item):
        """Register the launched thread as the lifecycle does, with only T3's answer about the thread stood in."""
        import transport_t3
        import worker_lifecycle as life
        db = life.connect(self.card.parent / 'reports/workers.sqlite')
        self.addCleanup(db.close)
        thread = f'th-{item["assignment"]}'
        answer = (0, {'thread': {'threadId': thread, 'status': 'completed'}})
        with patch.object(transport_t3, 't3_show', return_value=answer), \
                patch.dict(os.environ, support.without_host_sessions(), clear=True), \
                patch.dict(os.environ, CODEX_SESSION_ID='host-1'):
            os.environ.pop('T3CODE_CLI_PATH', None)
            life.record(db, dict(self.registration(item), runtime='t3', native_session=thread, t3=dict(thread=thread)))
        status = self.lifecycle('status', None, '--attempt', item['attempt'])
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertNotIn('unclaimed-launch', json.loads(status.stdout)['attempts'][0]['attention'])


class ManagedDispatch(DispatchFixture, unittest.TestCase):

    def test_native_board_is_read_again_under_guard(self):
        url = 'https://tracker.example/run'
        card = self.card
        state = self.control.read(card)
        before = state['card_text']
        state['card_text'] = before.replace('board: local','board: '+url)
        self.control.save(card,state,before)
        for path in (card.parent/'issues').glob('*.md'):
            path.unlink()
        native = dict(board=url,tickets={'run/01':[],'run/02':[]})
        with patch.dict(os.environ,ZLOOP_NATIVE_BOARD=json.dumps(native)):
            self.plan()
            self.check()
            native['tickets']['run/01'].append('run/02')
            os.environ['ZLOOP_NATIVE_BOARD'] = json.dumps(native)
            with self.assertRaisesRegex(ValueError,'Research changed'):
                self.check()

    def test_workstream_ref_moves_without_main_checkout(self):
        root = self.card.parent
        base = self.git('rev-parse','HEAD')
        self.control.research(root,['run/01'])
        linked = self.repo/'.worktrees/run'
        self.git('worktree','add','-qb','feat/run',str(linked),base)
        self.git('-C',str(linked),'-c','user.name=t','-c','user.email=t@t',
                 'commit','--allow-empty','-qm','workstream moves')
        self.assertEqual(self.git('rev-parse','HEAD'),base)
        self.assertEqual(self.control.research_head(root),self.git('rev-parse','feat/run'))
        with self.assertRaisesRegex(ValueError,'finding'):
            self.control.research(root,['run/01'])
        self.git('branch','custom',base)
        (root/'reports/spec-review.md').write_text('---\nworkstream_branch: custom\n---\n')
        self.assertEqual(self.control.research_head(root),base)
        self.control.research(root,['run/01'])

    def test_metadata_and_target_drift(self):
        import research_pack
        root = self.card.parent
        (root/'issues/note.md').write_text('---\ntitle: historical\n---\n')
        self.plan()
        path = next(root.glob('reports/evidence/*/*/*/evidence.json'))
        data = json.loads(path.read_text())
        data['environment']['platform'] = 'other'
        path.write_text(json.dumps(data))
        research_pack.render(root, data['head'])
        with self.assertRaisesRegex(ValueError, 'Research changed'):
            self.check()
        self.git('-c','user.name=t','-c','user.email=t@t','commit','--allow-empty','-qm','new target')
        with self.assertRaisesRegex(ValueError, 'finding'):
            self.plan()

    def test_research_drift_before_admission(self):
        self.plan()
        path = self.card.parent/'alignment.md'
        path.write_text(path.read_text().replace('run/01','run/03'))
        with self.assertRaisesRegex(ValueError, 'stale'):
            self.check()

    def test_a_writer_checkouts_common_directory_is_read_once_a_process(self):
        # Rule: a worktree root's Git common directory is read once a process, however many writers name it; a path
        # that is not a worktree root is refused each time it is asked.
        dispatch = support.load_script('dispatch_state.py', 'dispatch_state_common')
        inside = self.repo / 'inside'
        inside.mkdir()
        with patch.object(subprocess, 'run', wraps=subprocess.run) as run:
            self.assertEqual({dispatch.common_dir(self.repo) for _ in range(3)}, {str((self.repo / '.git').resolve())})
            self.assertEqual(run.call_count, 1)
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, 'Writer path must be its worktree root'):
                    dispatch.common_dir(inside)
            self.assertEqual(run.call_count, 3)

    def test_inspection_reports_current_gaps_without_changing_admission(self):
        self.plan()
        before = {str(p): p.read_bytes() for p in self.card.parent.rglob('*') if p.is_file()}
        status = self.dispatch.inspect(self.card)
        self.assertEqual(status['revision'], self.control.read(self.card)['revision'])
        self.assertEqual(status['known_unfinished'], ['ticket:a', 'ticket:b', 'ticket:run/01', 'ticket:run/02'])
        self.assertEqual(status['batch']['launch'], ['a/1', 'b/1'])
        self.assertEqual(len(status['gaps']), 2)
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.card.parent.rglob('*') if p.is_file()})
        execution = Path(self.items[0]['execution'])
        routed = json.loads(execution.read_text())
        execution.write_text(json.dumps(dict(routed, settings=dict(model='substituted'))))
        self.assertTrue(any('Resolved route was changed' in gap for gap in self.dispatch.inspect(self.card)['gaps']))
        execution.write_text(json.dumps(routed))
        self.proof.write_text('capacity changed\n')
        self.assertIn('Dispatch state changed', self.dispatch.inspect(self.card)['gaps'][0])
        with self.assertRaisesRegex(ValueError, 'Dispatch state changed'):
            self.check()

    VERIFY = ('      Expected evidence: one passing test per file.\n'
              '      Verify (code): `python -m unittest tests/test_value.py tests/test_new.py` expects passing tests.\n'
              '      Test claim: test_new.NewTest.test_new\n'
              '      Test file: tests/test_new.py\n')

    def frozen_ticket(self, verify=VERIFY, *, existing_test='tests/test_value.py', planned=True):
        """A local ticket naming `tests/test_value.py` and a new `tests/test_new.py`, committed at the base of worker
        a's worktree and then planned."""
        support.ticket_file(self.repo, 'run/02', touches='b')
        ticket = support.ticket_file(self.repo, 'run/01')
        with ticket.open('a') as output:
            output.write('## Acceptance criteria\n- [ ] The product exposes its value.\n' + verify)
        (self.repo / 'tests').mkdir()
        (self.repo / existing_test).write_text(
            'import unittest\nfrom product import value\n'
            'class ValueTest(unittest.TestCase):\n'
            '    def test_old(self): self.assertEqual(value, 1)\n')
        (self.repo / 'product.py').write_text('value = 1\n')
        self.git('add', 'product.py', 'tests')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'product base')
        support.research_fixture(self.card.parent, ['run/01','run/02'])
        base = self.git('rev-parse', 'HEAD')
        item = self.items[0]
        subprocess.run(['git', '-C', item['worktree'], 'checkout', '-q', '--detach', base], check=True)
        packet, execution = Path(item['packet']), Path(item['execution'])
        packet.write_text(packet.read_text().replace('ticket: run/01', f'ticket: {ticket}'))
        execution.write_text(json.dumps(self.dispatch.issue_route(
            self.card, self.repo, item['attempt'], packet, item['worktree'], json.loads(execution.read_text()), [])))
        item['assignment'] = 'run/01'
        if planned:
            self.plan()
        return ticket, Path(item['worktree']), base

    def commit_in(self, worktree, message, files=()):
        for name, text in dict(files).items():
            path = worktree / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        subprocess.run(['git', '-C', str(worktree), 'add', '-A'], check=True)
        subprocess.run(['git', '-C', str(worktree), '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', message,
                        '--allow-empty'], check=True)
        return subprocess.check_output(['git', '-C', str(worktree), 'rev-parse', 'HEAD'], text=True).strip()

    def freeze_verdict(self, head):
        """The scripted verification's exit code and findings for the dispatched attempt a/1 at `head`."""
        verdict = subprocess.run([sys.executable, str(support.script('dispatch_state.py')), 'verify-freeze', '--card',
                                  str(self.card), '--attempt', 'a/1', '--head', head], capture_output=True, text=True)
        return verdict.returncode, json.loads(verdict.stdout)['problems'] if verdict.stdout else verdict.stderr

    def test_acceptance_freeze_refuses_contract_or_test_edits(self):
        from jsonschema import Draft202012Validator
        ticket, worktree, base = self.frozen_ticket()
        freeze = json.loads(self.dispatch.location(self.card).read_text())['freezes']['a/1']
        Draft202012Validator(json.loads((support.ROOT / 'schemas/acceptance-freeze.schema.json').read_text())).validate(freeze)
        self.assertEqual(freeze['base'], base)
        self.assertEqual([(entry['path'], entry['blob'] is not None) for check in freeze['checks'] for entry in check['tests']],
                         [('tests/test_new.py', False), ('tests/test_value.py', True)])
        original = (worktree / 'tests/test_value.py').read_text()
        new_test = 'import unittest\nfrom product import value\nclass NewTest(unittest.TestCase):\n' \
                   '    def test_new(self): self.assertEqual(value, 2)\n'
        legitimate = self.commit_in(worktree, 'implement', {
            'product.py': 'value = 2\n', 'tests/test_new.py': new_test, 'tests/test_other.py': 'import unittest\n'})
        self.assertEqual(self.freeze_verdict(legitimate), (0, []))
        for name, files, reason in (
                ('appended statement', {'tests/test_value.py': original + 'extra = 1\n'}, 'test_value.py changed'),
                ('weakened test', {'tests/test_value.py': original.replace('assertEqual(value, 1)', 'pass')},
                 'test_value.py changed')):
            head = self.commit_in(worktree, name, files)
            code, problems = self.freeze_verdict(head)
            self.assertEqual(code, 1, name)
            self.assertRegex(' '.join(problems), reason, name)
            subprocess.run(['git', '-C', str(worktree), 'reset', '-q', '--hard', legitimate], check=True)
        (worktree / 'tests/test_value.py').chmod(0o755)
        self.assertEqual(self.freeze_verdict(self.commit_in(worktree, 'mode'))[0], 1)
        subprocess.run(['git', '-C', str(worktree), 'reset', '-q', '--hard', legitimate], check=True)
        subprocess.run(['git', '-C', str(worktree), 'rm', '-q', 'tests/test_value.py'], check=True)
        removed = self.commit_in(worktree, 'remove')
        self.assertRegex(' '.join(self.freeze_verdict(removed)[1]), 'test_value.py was removed or renamed')
        subprocess.run(['git', '-C', str(worktree), 'reset', '-q', '--hard', legitimate], check=True)
        subprocess.run(['git', '-C', str(worktree), 'mv', 'tests/test_value.py', 'tests/test_renamed.py'], check=True)
        self.assertEqual(self.freeze_verdict(self.commit_in(worktree, 'rename'))[0], 1)
        unrelated = subprocess.check_output(['git', '-C', str(worktree), 'commit-tree', f'{legitimate}^{{tree}}',
                                             '-m', 'unrelated'], text=True,
                                            env=dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t',
                                                     GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@t')).strip()
        self.assertRegex(' '.join(self.freeze_verdict(unrelated)[1]), 'not based on the frozen base')
        text = ticket.read_text()
        for change in ('python -m unittest', 'expects passing tests', 'one passing test per file', 'test_new.NewTest'):
            ticket.write_text(text.replace(change, 'true #'))
            code, problems = self.freeze_verdict(legitimate)
            self.assertEqual(code, 1, change)
            self.assertRegex(' '.join(problems), 'command or expected evidence', change)
        ticket.write_text(text)
        self.assertEqual(self.freeze_verdict(legitimate), (0, []))

    def test_pytest_selectors_protect_existing_files_but_allow_new_files(self):
        _, worktree, _ = self.frozen_ticket(
            '      Verify (code): `pytest "tests/test_value.py::ValueTest::test_old" tests/test_new.py::test_new`\n'
            '      Test file: tests/test_new.py\n')
        added = self.commit_in(worktree, 'new test', {'tests/test_new.py': 'def test_new(): assert True\n'})
        self.assertEqual(self.freeze_verdict(added), (0, []))
        changed = self.commit_in(worktree, 'weaken old test', {'tests/test_value.py': 'def test_old(): pass\n'})
        self.assertEqual(self.freeze_verdict(changed), (1, ['tests/test_value.py changed since dispatch']))

    def test_literal_hash_in_a_pytest_selector_seals_the_tracked_file(self):
        path = 'tests/test_value#1.py'
        _, worktree, _ = self.frozen_ticket(
            f'      Verify (code): `pytest {path}::ValueTest::test_old tests/test_new.py::test_new # tests/test_comment.py`\n'
            '      Test file: tests/test_new.py\n',
            existing_test=path)
        saved = json.loads(self.dispatch.location(self.card).read_text())['freezes']['a/1']['checks'][0]['tests']
        self.assertEqual([(entry['path'], entry['blob'] is not None) for entry in saved],
                         [('tests/test_new.py', False), (path, True)])
        added = self.commit_in(worktree, 'add a test', {'tests/test_new.py': 'def test_new(): assert True\n'})
        self.assertEqual(self.freeze_verdict(added), (0, []))
        changed = self.commit_in(worktree, 'weaken existing test', {path: 'def test_old(): pass\n'})
        self.assertEqual(self.freeze_verdict(changed), (1, [f'{path} changed since dispatch']))

    def test_pytest_parent_components_need_an_explicit_normalized_test_file(self):
        ticket, worktree, _ = self.frozen_ticket(
            '      Verify (code): `pytest tests/../tests/test_value.py::ValueTest::test_old`\n', planned=False)
        with self.assertRaisesRegex(ValueError, 'declare Test file: tests/test_value.py'):
            self.plan()
        with ticket.open('a') as output:
            output.write('      Test file: tests/test_value.py\n')
        self.plan()
        changed = self.commit_in(worktree, 'weaken existing test', {'tests/test_value.py': 'def test_old(): pass\n'})
        self.assertEqual(self.freeze_verdict(changed), (1, ['tests/test_value.py changed since dispatch']))

    def test_pytest_after_cd_needs_explicit_paths_from_the_worktree_root(self):
        ticket, worktree, _ = self.frozen_ticket(
            '      Verify (code): `cd tests && pytest test_value.py::ValueTest::test_old test_new.py::test_new`\n',
            planned=False)
        original = ticket.read_text()
        for files in ('', '      Test file: tests/test_other.py\n', '      Test file: tests/../tests/test_value.py\n'):
            with self.subTest(files=files):
                ticket.write_text(original + files)
                with self.assertRaisesRegex(ValueError, 'criterion 1:.*declare Test file:'):
                    self.plan()
        ticket.write_text(original + '      Test file: tests/test_value.py\n      Test file: tests/test_new.py\n')
        with self.assertRaisesRegex(ValueError, 'criterion 1: declare one repo-relative Test file'):
            self.plan()
        ticket.write_text(original + '      Test file: tests/test_new.py\n')
        self.plan()
        saved = json.loads(self.dispatch.location(self.card).read_text())['freezes']['a/1']['checks'][0]['tests']
        self.assertEqual([(entry['path'], entry['blob'] is not None) for entry in saved],
                         [('tests/test_new.py', False), ('tests/test_value.py', True)])
        added = self.commit_in(worktree, 'add new test', {'tests/test_new.py': 'def test_new(): assert True\n'})
        self.assertEqual(self.freeze_verdict(added), (0, []))
        changed = self.commit_in(worktree, 'weaken existing test', {'tests/test_value.py': 'def test_old(): pass\n'})
        self.assertEqual(self.freeze_verdict(changed), (1, ['tests/test_value.py changed since dispatch']))

    def test_a_freeze_reads_each_named_path_at_its_base_once(self):
        # Rule: sealing reads each named test path's tree entry at the base once, whether its contract already
        # checked that the base holds it or not.
        ticket, worktree, base = self.frozen_ticket(planned=False)
        freeze = support.load_script('acceptance_freeze.py', 'acceptance_freeze_once')
        with patch.object(subprocess, 'run', wraps=subprocess.run) as run:
            sealed = freeze.freeze(ticket, worktree)
        self.assertEqual(sorted(call.args[0][-1] for call in run.call_args_list if 'ls-tree' in call.args[0]),
                         ['tests/test_new.py', 'tests/test_value.py'])
        self.assertEqual([(entry['path'], entry['blob'] is not None) for check in sealed['checks']
                          for entry in check['tests']], [('tests/test_new.py', False), ('tests/test_value.py', True)])

    def test_freeze_detects_cd_after_assignments_and_adjacent_operators(self):
        command = 'cd tests && pytest test_value.py::ValueTest::test_old test_new.py::test_new'
        verify = '      Verify (code): `{}`\n'
        ticket, worktree, _ = self.frozen_ticket(verify.format('CDPATH= ' + command), planned=False)
        first = ticket.read_text()
        second = first.replace('CDPATH= ' + command, f'true &&({command})')
        for text in (first, second):
            with self.subTest(command=text.split('Verify (code): ')[1].strip()):
                ticket.write_text(text)
                with self.assertRaisesRegex(ValueError, 'criterion 1:.*declare Test file:'):
                    self.plan()
        declared = '      Test file: tests/test_new.py\n'
        ticket.write_text(first + declared + '- [ ] Same checks in a subshell.\n'
                          + verify.format(f'true &&({command})') + declared)
        self.plan()
        added = self.commit_in(worktree, 'add named test', {'tests/test_new.py': 'def test_new(): assert True\n'})
        self.assertEqual(self.freeze_verdict(added), (0, []))
        changed = self.commit_in(worktree, 'weaken existing test', {'tests/test_value.py': 'def test_old(): pass\n'})
        self.assertEqual(self.freeze_verdict(changed), (1, ['tests/test_value.py changed since dispatch']))

    def test_cd_after_or_or_pipe_leaves_the_directory_unknown(self):
        # Rule: a cd joined by || may not run, and one in a pipeline runs in a subshell, so neither fixes the directory
        # of the && step after it: the directory is unknown, so plan refuses the command even with a declared Test file.
        freeze = support.load_script('acceptance_freeze.py', 'acceptance_freeze_or')
        for command in ('true || cd tests && pytest test_x.py', 'true | cd tests && pytest test_x.py'):
            with self.subTest(command=command):
                self.assertEqual(list(freeze.commands_with_directory(command, 1)),
                                 [(['true'], ''), (['pytest', 'test_x.py'], None)])
        self.assertEqual(list(freeze.commands_with_directory('true && cd tests && pytest test_x.py', 1)),
                         [(['true'], ''), (['pytest', 'test_x.py'], 'tests')])
        self.assertEqual(list(freeze.commands_with_directory('(true || cd a) && cd tests && pytest test_x.py', 1)),
                         [(['true'], ''), (['pytest', 'test_x.py'], 'tests')])
        ticket, _, _ = self.frozen_ticket('      Verify (code): `true || cd tests && pytest test_value.py`\n'
                                          '      Test file: tests/test_value.py\n', planned=False)
        with self.assertRaisesRegex(ValueError, 'criterion 1: cannot resolve the working directory'):
            self.plan()

    def test_freeze_detects_cd_after_redirections_and_command_options(self):
        verify = '      Verify (code): `{} cd tests && pytest test_value.py::ValueTest::test_old`\n'
        prefixes = ('2>/dev/null', '>/dev/null', 'command -p', '2>/dev/null command -p --',
                    'command builtin', 'builtin command -p')
        ticket, worktree, _ = self.frozen_ticket(verify.format(prefixes[0]), planned=False)
        original = ticket.read_text().split('      Verify (code):', 1)[0]
        for prefix in prefixes:
            with self.subTest(prefix=prefix):
                ticket.write_text(original + verify.format(prefix))
                with self.assertRaisesRegex(ValueError, 'declare Test file: tests/test_value.py'):
                    self.plan()
        declared = '      Test file: tests/test_value.py\n'
        criteria = ['- [ ] Verify the tracked test.\n' + verify.format(prefix) + declared for prefix in prefixes]
        ticket.write_text(original.rsplit('- [ ]', 1)[0] + ''.join(criteria))
        self.plan()
        checks = json.loads(self.dispatch.location(self.card).read_text())['freezes']['a/1']['checks']
        self.assertEqual([[(test['path'], bool(test['blob'])) for test in check['tests']] for check in checks],
                         [[('tests/test_value.py', True)]] * len(prefixes))
        changed = self.commit_in(worktree, 'weaken existing test', {'tests/test_value.py': 'def test_old(): pass\n'})
        self.assertEqual(self.freeze_verdict(changed), (1, ['tests/test_value.py changed since dispatch']))

    def test_dispatch_refuses_unresolved_shell_checks(self):
        pytest = 'pytest test_value.py::ValueTest::test_old'
        verify = '      Verify (code): `{}`\n'
        ticket, worktree, _ = self.frozen_ticket(verify.format(f'pushd tests && {pytest}'), planned=False)
        original = ticket.read_text().split('      Verify (code):', 1)[0]
        for command, reason in (
            (f'pushd tests && {pytest}', 'cannot resolve the working directory'),
            (f'. ./setup.sh && {pytest}', 'cannot resolve the working directory'),
            (f'eval "cd tests" && {pytest}', 'inline shell'),
            (f'sh -c "cd tests && {pytest}"', 'inline shell'),
            (f'/bin/bash -lc "cd tests && {pytest}"', 'inline shell'),
            (f'time cd tests && {pytest}', 'declare Test file: tests/test_value.py'),
        ):
            with self.subTest(command=command):
                ticket.write_text(original + verify.format(command))
                with self.assertRaisesRegex(ValueError, reason):
                    self.plan()
        ticket.write_text(original + verify.format(f'pushd tests && {pytest}') + '      Test file: test_value.py\n')
        with self.assertRaisesRegex(ValueError, 'cannot resolve the working directory'):
            self.plan()
        ticket.write_text(original + verify.format(f'time cd tests && {pytest}') + '      Test file: tests/test_value.py\n')
        self.plan()
        changed = self.commit_in(worktree, 'weaken existing test', {'tests/test_value.py': 'def test_old(): pass\n'})
        self.assertEqual(self.freeze_verdict(changed), (1, ['tests/test_value.py changed since dispatch']))

    def test_test_paths_must_exist_at_the_base_or_be_declared(self):
        ticket, worktree, _ = self.frozen_ticket(
            '      Verify (code): `pytest test_value.py::ValueTest::test_old`\n', planned=False)
        with self.assertRaisesRegex(ValueError, r'test path test_value.py is absent at the assigned base'):
            self.plan()
        ticket.write_text(ticket.read_text().replace('pytest test_value.py', 'pytest tests/test_value.py')
                          + '      Test file: tests/test_new.py\n')
        self.plan()
        added = self.commit_in(worktree, 'add declared test', {'tests/test_new.py': 'def test_new(): assert True\n'})
        self.assertEqual(self.freeze_verdict(added), (0, []))
        changed = self.commit_in(worktree, 'weaken existing test', {'tests/test_value.py': 'def test_old(): pass\n'})
        self.assertEqual(self.freeze_verdict(changed), (1, ['tests/test_value.py changed since dispatch']))

    def test_cd_requires_the_exact_normalized_test_path(self):
        ticket, worktree, _ = self.frozen_ticket(
            '      Verify (code): `cd tests && pytest test_value.py::ValueTest::test_old`\n', planned=False)
        original = ticket.read_text()
        for wrong in ('test_value.py', 'pkg/tests/test_value.py'):
            with self.subTest(wrong=wrong):
                ticket.write_text(original + f'      Test file: {wrong}\n')
                with self.assertRaisesRegex(ValueError, 'criterion 1:.*declare Test file: tests/test_value.py'):
                    self.plan()
        ticket.write_text(original.replace('pytest test_value.py', 'pytest ../tests/test_value.py')
                          + '      Test file: tests/test_value.py\n')
        self.plan()
        changed = self.commit_in(worktree, 'weaken existing test', {'tests/test_value.py': 'def test_old(): pass\n'})
        self.assertEqual(self.freeze_verdict(changed), (1, ['tests/test_value.py changed since dispatch']))

    def test_directory_local_check_without_a_named_test_can_be_planned(self):
        _, _, base = self.frozen_ticket('      Verify (code): `cd tests && python -m compileall -q .`\n')
        check = json.loads(self.dispatch.location(self.card).read_text())['freezes']['a/1']['checks'][0]
        self.assertEqual(check['tests'], [])
        self.assertEqual(self.freeze_verdict(base), (0, []))

    def test_inline_code_is_not_a_test_path(self):
        _, _, base = self.frozen_ticket('      Verify (code): `cd tests && python3 -c "print(1.0)"`\n')
        check = json.loads(self.dispatch.location(self.card).read_text())['freezes']['a/1']['checks'][0]
        self.assertEqual(check['tests'], [])
        self.assertEqual(self.freeze_verdict(base), (0, []))

    def test_unittest_selector_freezes_the_actual_base_module(self):
        ticket, worktree, _ = self.frozen_ticket(
            '      Verify (code): `cd tests && python3 -m unittest test_value.ValueTest.test_old && '
            'python3 -m unittest -- test_value.ValueTest.test_old`\n', planned=False)
        original = ticket.read_text()
        ticket.write_text(original + '      Test file: tests/test_value.ValueTest.test_old\n')
        with self.assertRaisesRegex(ValueError, r'declare Test file: tests/test_value\.py'):
            self.plan()
        ticket.write_text(original + '      Test file: tests/test_value.py\n')
        self.plan()
        check = self.dispatch.frozen(self.card, 'a/1')['checks'][0]
        self.assertEqual([(item['path'], bool(item['blob'])) for item in check['tests']], [('tests/test_value.py', True)])
        changed = self.commit_in(worktree, 'weaken existing test', {'tests/test_value.py': 'def test_old(): pass\n'})
        self.assertEqual(self.freeze_verdict(changed), (1, ['tests/test_value.py changed since dispatch']))

    def test_unittest_can_freeze_a_declared_new_module(self):
        _, worktree, _ = self.frozen_ticket(
            '      Verify (code): `cd tests && python3 -m unittest test_new.NewTest.test_new`\n'
            '      Test file: tests/test_new.py\n')
        check = self.dispatch.frozen(self.card, 'a/1')['checks'][0]
        self.assertEqual(check['tests'], [{'path': 'tests/test_new.py', 'mode': None, 'blob': None}])
        added = self.commit_in(worktree, 'add test module', {'tests/test_new.py': 'def test_new(): assert True\n'})
        self.assertEqual(self.freeze_verdict(added), (0, []))

    def test_unittest_filters_and_combined_python_flags_name_no_file(self):
        _, _, base = self.frozen_ticket(
            '      Verify (code): `cd tests && python3 -m unittest -k ValueTest.test_old && '
            'python3 -Bm unittest -vk X.Y && python3 -Bc "print(1.0)"`\n')
        check = self.dispatch.frozen(self.card, 'a/1')['checks'][0]
        self.assertEqual(check['tests'], [])
        self.assertEqual(self.freeze_verdict(base), (0, []))

    def test_pytest_selection_expression_is_not_a_test_path(self):
        _, worktree, _ = self.frozen_ticket(
            '      Verify (code): `cd tests && pytest -k "foo.bar" test_value.py && '
            'python3 -m pytest test_value.py -m "slow.group"`\n'
            '      Test file: tests/test_value.py\n')
        check = json.loads(self.dispatch.location(self.card).read_text())['freezes']['a/1']['checks'][0]
        self.assertEqual([test['path'] for test in check['tests']], ['tests/test_value.py'])
        changed = self.commit_in(worktree, 'weaken existing test', {'tests/test_value.py': 'def test_old(): pass\n'})
        self.assertEqual(self.freeze_verdict(changed), (1, ['tests/test_value.py changed since dispatch']))

    def test_a_swift_test_filter_is_not_a_test_path(self):
        _, _, base = self.frozen_ticket(
            '      Verify (code): `swift test --filter ValueTests/ValueTests && pytest tests/test_value.py`\n')
        check = self.dispatch.frozen(self.card, 'a/1')['checks'][0]
        self.assertEqual([test['path'] for test in check['tests']], ['tests/test_value.py'])
        self.assertEqual(self.freeze_verdict(base), (0, []))

    def test_plan_refuses_blank_code_verification_without_writing_a_freeze(self):
        self.frozen_ticket('      Verify (agent): Observe the first result.\n'
                           '- [ ] The second result is verified.\n'
                           '      Verify (code):   \t\n', planned=False)
        location = self.dispatch.location(self.card)
        before = location.read_bytes() if location.exists() else None
        with self.assertRaisesRegex(ValueError, r'criterion 2: blank Verify \(code\)'):
            self.plan()
        self.assertEqual(location.read_bytes() if location.exists() else None, before)

    def test_moved_and_retired_worktree_cannot_supply_a_freeze(self):
        ticket, worktree, head = self.frozen_ticket()
        moved = worktree.with_name('relocated')
        self.git('worktree', 'move', str(worktree), str(moved))
        self.assertNotEqual(self.freeze_verdict(head)[0], 0)
        self.git('worktree', 'move', str(moved), str(worktree))
        self.assertEqual(self.freeze_verdict(head), (0, []))
        self.git('worktree', 'remove', '--force', str(worktree))
        self.assertNotEqual(self.freeze_verdict(head)[0], 0)
        self.git('worktree', 'add', '-q', '--detach', str(moved), head)
        fresh = self.dispatch.acceptance_freeze.freeze(ticket, moved)
        self.assertEqual(fresh['criteria'], self.dispatch.frozen(self.card, 'a/1')['criteria'])
        self.assertEqual(self.dispatch.acceptance_freeze.freeze_problems(fresh, head), [])

    def test_freeze_reports_one_diagnostic_per_modified_test(self):
        _, worktree, _ = self.frozen_ticket(
            '      Verify (code): `pytest tests/test_value.py::ValueTest::test_old`\n'
            '- [ ] The second check uses the same file.\n'
            '      Verify (code): `pytest tests/test_value.py`\n')
        changed = self.commit_in(worktree, 'weaken existing test', {'tests/test_value.py': 'def test_old(): pass\n'})
        self.assertEqual(self.freeze_verdict(changed), (1, ['tests/test_value.py changed since dispatch']))
        subprocess.run(['git', '-C', str(worktree), 'rm', '-q', 'tests/test_value.py'], check=True)
        removed = self.commit_in(worktree, 'remove existing test')
        self.assertEqual(self.freeze_verdict(removed), (1, ['tests/test_value.py was removed or renamed since dispatch']))

    def test_inspection_exposes_unplanned_board_work_without_creating_lifecycle_state(self):
        issues = self.card.parent / 'issues'
        issues.mkdir(exist_ok=True)
        (issues / '03-missing.md').write_text('---\nticket: missing\nstatus: todo\nblocked_by: []\ntouches: [api]\n---\n')
        def reports():
            return {p:p.read_bytes() for p in (self.card.parent/'reports').rglob('*') if p.is_file()}
        before = reports()
        status = self.dispatch.inspect(self.card)
        self.assertIn('ticket:missing', status['known_unfinished'])
        self.assertIn('checked dispatch batch', status['gaps'][0])
        self.assertEqual(status['input_template']['capacity']['limit'], None)
        self.assertEqual(status['input_template']['assignments'], [])
        self.assertEqual(reports(), before)
        self.control.transition(self.card, 'blocked', dict(kind='host', reference='capacity unavailable'),
                                'temporary failure', 1, 'block-inspection')
        self.assertEqual(self.dispatch.inspect(self.card)['state']['terminal'], 'blocked')

    def test_incomplete_selection_and_handwritten_inherit_cannot_be_admitted(self):
        item = self.items[0]
        unresolved = dict(status='selection_required', eligible_candidates=['sol', 'sonnet'])
        with self.assertRaisesRegex(ValueError, 'selection_required'):
            self.dispatch.issue_route(self.card, self.repo, 'a/1', Path(item['packet']),
                                      Path(item['worktree']), unresolved, [])
        self.plan()
        forged = json.loads(Path(item['execution']).read_text())
        forged.pop('dispatch')
        with self.assertRaisesRegex(ValueError, 'route receipt'):
            self.dispatch.check(self.card, 'a/1', forged, item['packet'], item['worktree'])

    def test_two_independent_tasks_must_both_be_chosen(self):
        self.request['launch'] = ['a/1']
        with self.assertRaisesRegex(ValueError, 'unexplained'):
            self.plan()
        self.request['deferred'] = {'b/1': dict(kind='capacity')}
        with self.assertRaisesRegex(ValueError, 'capacity'):
            self.plan()

    def test_capacity_one_and_actual_dependency_can_justify_serial_work(self):
        self.request['capacity']['limit'] = 1
        self.request['launch'] = ['a/1']
        self.request['deferred'] = {'b/1': dict(kind='capacity')}
        self.plan()
        self.check()
        self.request['capacity']['limit'] = 2
        self.items[1]['depends_on'] = ['ticket:a']
        self.request['deferred']['b/1'] = dict(kind='dependency', because=['ticket:a'])
        self.plan()
        self.check()

    def test_conflict_requires_a_real_shared_write_area(self):
        self.request['launch'] = ['a/1']
        self.request['deferred'] = {'b/1': dict(kind='conflict', because=['ticket:a'])}
        with self.assertRaisesRegex(ValueError, 'conflict'):
            self.plan()
        self.items[1]['touches'] = ['a']
        self.plan()

    def test_concurrent_writers_cannot_share_a_checkout(self):
        self.items[1]['worktree'] = self.items[0]['worktree']
        item = self.items[1]
        execution = json.loads(Path(item['execution']).read_text())
        routed = self.dispatch.issue_route(self.card, self.repo, item['attempt'], Path(item['packet']),
                                          Path(item['worktree']), execution, [])
        Path(item['execution']).write_text(json.dumps(routed))
        with self.assertRaisesRegex(ValueError, 'worktree|route'):
            self.plan()

    def test_route_is_bound_to_settings_packet_worktree_and_configuration(self):
        self.plan()
        item = self.items[0]
        original = Path(item['execution']).read_text()
        edited = json.loads(original)
        edited['settings'] = {'model': 'unconfigured'}
        Path(item['execution']).write_text(json.dumps(edited))
        with self.assertRaisesRegex(ValueError, 'route'):
            self.check()
        Path(item['execution']).write_text(original)
        Path(item['packet']).write_text('different assignment')
        with self.assertRaisesRegex(ValueError, 'packet|route'):
            self.check()

    def test_configuration_changes_require_routing_again(self):
        config = self.repo / 'executors.json'
        config.write_text('{}')
        item = self.items[0]
        execution = json.loads(Path(item['execution']).read_text())
        execution.pop('dispatch')
        routed = self.dispatch.issue_route(self.card, self.repo, 'a/1', Path(item['packet']),
                                          Path(item['worktree']), execution, [config])
        Path(item['execution']).write_text(json.dumps(routed))
        self.plan()
        config.write_text('{"models":{}}')
        with self.assertRaisesRegex(ValueError, 'configuration'):
            self.check()

    def test_changed_route_requires_a_new_batch_capacity_decision(self):
        self.plan()
        item = self.items[0]
        execution = json.loads(Path(item['execution']).read_text())
        execution['settings'] = {'model': 'another-allowed-route'}
        routed = self.dispatch.issue_route(self.card, self.repo, 'a/1', Path(item['packet']),
                                          Path(item['worktree']), execution, [])
        Path(item['execution']).write_text(json.dumps(routed))
        with self.assertRaisesRegex(ValueError, 're-evaluate'):
            self.check()

    def test_yield_names_every_unlaunched_selection_and_duplicate_launch_is_blocked(self):
        self.plan()
        self.assertIn('b/1', ' '.join(self.dispatch.gaps(self.card)))
        self.check(call_id='call-a')
        self.check(call_id='call-a')  # A retried hook for the same invocation is idempotent.
        with self.assertRaisesRegex(ValueError, 'already'):
            self.check(call_id='second-child')

    def test_known_lifecycle_plan_cannot_be_omitted(self):
        import sqlite3
        state = self.card.parent / 'reports/workers.sqlite'
        state.parent.mkdir(exist_ok=True)
        with closing(sqlite3.connect(state)) as db, db:
            db.execute('CREATE TABLE plans (job TEXT, assignments TEXT)')
            db.execute('CREATE TABLE attempts (id TEXT, data TEXT)')
            db.execute('INSERT INTO plans VALUES (?, ?)', ('ticket', '["a", "b", "forgotten"]'))
        with self.assertRaisesRegex(ValueError, 'forgotten'):
            self.plan()

    def test_board_prerequisite_cannot_be_hidden_by_an_empty_dependency_list(self):
        issues = self.card.parent / 'issues'
        issues.mkdir(exist_ok=True)
        for number, item in enumerate(self.items, 1):
            ticket = f'run/{number:02}'
            item['ticket'] = ticket
            (issues / f'{number:02}-task.md').write_text(f'---\nticket: {ticket}\nstatus: ready\n'
                f'blocked_by: [{"run/01" if number == 2 else ""}]\ntouches: [{item["assignment"]}]\n---\n')
            packet = Path(item['packet'])
            packet.write_text(packet.read_text().replace('ticket: run/01', f'ticket: {ticket}'))
            execution = json.loads(Path(item['execution']).read_text())
            routed = self.dispatch.issue_route(self.card, self.repo, item['attempt'], packet,
                Path(item['worktree']), execution, [])
            Path(item['execution']).write_text(json.dumps(routed))
        with self.assertRaisesRegex(ValueError, 'dependency'):
            self.plan()

    def test_completion_and_resume_invalidate_batch_but_preserve_policy(self):
        import sqlite3
        self.plan()
        policy = copy.deepcopy(self.control.read(self.card)['dispatch_policy'])
        state = self.card.parent / 'reports/workers.sqlite'
        state.parent.mkdir(exist_ok=True)
        with closing(sqlite3.connect(state)) as db, db:
            db.execute('CREATE TABLE plans (job TEXT, assignments TEXT)')
            db.execute('CREATE TABLE attempts (id TEXT, data TEXT)')
            db.execute('INSERT INTO attempts VALUES (?, ?)', ('a/1', json.dumps(dict(
                attempt='a/1', assignment='a', job='ticket', result=dict(status='completed')))))
        with self.assertRaisesRegex(ValueError, 're-evaluate'):
            self.check('b')
        self.assertIn('re-evaluate', ' '.join(self.dispatch.gaps(self.card)))
        paused = self.control.transition(self.card, 'blocked', dict(kind='host', reference='capacity check'),
                                         'temporary failure', 1, 'block')
        resumed = self.takeover(support.without_host_sessions(), paused['revision'], 'resume')
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(self.control.read(self.card)['dispatch_policy'], policy)
        self.assertIn('re-evaluate', ' '.join(self.dispatch.gaps(self.card)))

    def test_legacy_card_keeps_existing_behavior(self):
        other = support.run_card(self.repo / '.scratch/legacy/autopilot.md', phase='dispatch')
        self.assertIsNone(self.dispatch.check(other, 'legacy/1', {}, '', ''))


class NativeAdmission(DispatchFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hook = support.load_script('../hooks/managed_launch.py')

    def event(self, names=('a', 'b'), call='launch-batch'):
        tasks = [dict(agent='worker', task=Path(item['packet']).read_text(), cwd=item['worktree'], worktree=False)
                 for item in self.items if item['assignment'] in names]
        return dict(tool_name='subagent', tool_input=dict(tasks=tasks), session_id='host-1',
                    cwd=str(self.repo), tool_call_id=call)

    def test_antigravity_pre_tool_use_records_t3_claim(self):
        # Rule: Antigravity's own PreToolUse registration and payload claim a managed T3 launch, and refuse an unrouted one.
        probes = self.t3_routes()
        [events] = json.loads((support.ROOT / 'hooks.json').read_text()).values()
        [entry] = events.get('PreToolUse', [None])
        self.assertIsNotNone(entry, 'hooks.json registers no PreToolUse hook')
        [handler] = entry['hooks']

        def run(name, args, step):
            ran = subprocess.run(['sh', '-c', handler['command']], cwd=support.ROOT, capture_output=True, text=True,
                                 check=True, input=json.dumps(dict(
                                     hookEventName='PreToolUse', conversationId='host-1', workspacePaths=[str(self.repo)],
                                     cwd=str(self.repo), stepIdx=step, toolCall=dict(name=name, args=args))))
            return json.loads(ran.stdout)

        def mcp(tool, arguments):
            return 'call_mcp_tool', dict(ServerName='t3-code', ToolName=tool, Arguments=arguments)

        target = dict(providerInstanceId='codex', model='sol')
        refused = run(*mcp('delegate_task', dict(task='unrouted')), 1)
        self.assertEqual(refused.get('decision'), 'deny', refused)
        self.assertIn('dispatch_card:', refused['reason'])
        calls = (mcp('delegate_task', dict(task=probes['a'], isolation='worktree', target=target)),
                 ('mcp_t3-code_t3_thread_launch', dict(title='b', message=probes['b'],
                  modelSelection=dict(instanceId='codex', model='sol'), workspaceStrategy=dict(type='worktree'))))
        for step, ((name, args), item) in enumerate(zip(calls, self.items), 2):
            self.assertRegex(name, entry['matcher'])
            self.assertEqual(run(name, args, step), {})
            self.assert_registers_claimed(item)
        self.assertEqual(run('run_command', dict(CommandLine='git status'), 4), {})

    def test_t3_thread_launch_and_cli_start_record_claim(self):
        # Rule: a linked-environment launch and a shell `t3 thread start` claim their attempt, or are refused.
        probes = self.t3_routes()

        def check(name, data, call):
            ran = subprocess.run([sys.executable, str(support.HOOKS / 'managed_launch.py'), 'check'], check=True,
                                 capture_output=True, text=True, input=json.dumps(dict(
                                     tool_name=name, tool_input=data, session_id='host-1', cwd=str(self.repo),
                                     tool_use_id=call)))
            return json.loads(ran.stdout)

        launch = dict(title='a', message=probes['a'], modelSelection=dict(instanceId='codex', model='other'),
                      workspaceStrategy=dict(type='worktree'))
        self.assertIn('model differs', check('mcp__t3-code__t3_thread_launch', launch, 'one').get('reason', ''))
        launch['modelSelection']['model'] = 'sol'
        self.assertEqual(check('mcp__t3-code__t3_thread_launch', launch, 'one'), dict(block=False))
        self.assert_registers_claimed(self.items[0])

        start = ['t3', 'thread', 'start', str(self.repo), probes['b'], '--title', 'b', '--provider=codex',
                 '--model', 'sol', '--json']
        shared = check('Bash', dict(command=shlex.join(start)), 'two')
        self.assertIn('worktree', shared.get('reason', ''))
        command = 'cd /tmp && env A=1 ' + shlex.join([*start, '--worktree', 'main'])
        self.assertEqual(check('Bash', dict(command=command), 'two'), dict(block=False))
        self.assert_registers_claimed(self.items[1])
        for harmless in ('t3 thread start --help', 'git log --grep "t3 thread start"', 't3 thread send th-1 hello'):
            self.assertEqual(check('Bash', dict(command=harmless), 'three'), dict(block=False), harmless)

        for manifest in (support.HOOKS / 'hooks.json', support.ROOT / 'hosts/codex/hooks.json'):
            matcher, = [entry['matcher'] for entry in json.loads(manifest.read_text())['hooks']['PreToolUse']
                        if any('managed_launch.py' in hook['command'] for hook in entry['hooks'])]
            for name in ('Bash', 'mcp__t3-code__t3_thread_launch'):
                self.assertRegex(name, matcher)

    @unittest.skipUnless(shutil.which('node'), 'Node runs the Pi extension')
    def test_pi_claims_a_shell_and_linked_t3_launch(self):
        # Rule: Pi's extension passes both T3 launch shapes to the admission hook before the tool runs.
        probes = self.t3_routes()
        start = shlex.join(['t3', 'thread', 'start', str(self.repo), probes['b'], '--provider', 'codex', '--model',
                            'sol', '--worktree', 'main'])
        launch = dict(title='a', message=probes['a'], modelSelection=dict(instanceId='codex', model='sol'),
                      workspaceStrategy=dict(type='worktree'))
        calls = [dict(toolName=name, toolCallId=call, input=data) for name, call, data in (
            ('bash', 'call-0', dict(command=start.replace('--model sol', '--model other'))),
            ('mcp__t3-code__t3_thread_launch', 'call-1', launch), ('bash', 'call-2', dict(command=start)))]
        script = f'''
const handlers = [];
(await import({json.dumps((support.ROOT / 'hosts/pi/bootstrap.ts').as_uri())})).default({{
  on: (name, handler) => name === 'tool_call' && handlers.push(handler), registerTool() {{}}, registerCommand() {{}},
  registerShortcut() {{}} }});
const ctx = {{ cwd: {json.dumps(str(self.repo))}, sessionManager: {{ getSessionId: () => 'host-1' }} }};
const refused = [];
for (const call of {json.dumps(calls)}) {{
  let verdict;
  for (const handler of handlers) verdict ??= await handler({{ type: 'tool_call', ...call }}, ctx);
  refused.push(verdict?.reason ?? null);
}}
console.log(JSON.stringify(refused));
'''
        ran = subprocess.run(['node', '--input-type=module', '-e', script], capture_output=True, text=True, timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        refused = json.loads(ran.stdout)
        self.assertIn('model differs', refused[0] or '')
        self.assertEqual(refused[1:], [None, None])
        for item in self.items:
            self.assert_registers_claimed(item)

    def test_tracker_handoff_across_processes(self):
        board = 'https://tracker.example/run'
        state = self.control.read(self.card)
        before = state['card_text']
        state['card_text'] = before.replace('board: local','board: '+board)
        self.control.save(self.card,state,before)
        for path in (self.card.parent/'issues').glob('*.md'):
            path.unlink()
        snapshot = dict(board=board,tickets={'run/01':[],'run/02':[]})
        request = self.repo/'input.json'
        request.write_text(json.dumps(self.request))
        command = [sys.executable,str(support.SCRIPTS/'dispatch_state.py'),'--card',str(self.card),
                   '--input',str(request)]
        subprocess.run(command+['plan','--expected-revision','1'],check=True,capture_output=True,
                       env=dict(os.environ,ZLOOP_NATIVE_BOARD=json.dumps(snapshot)))

        def launch(env=None):
            result = subprocess.run([sys.executable,str(support.HOOKS/'managed_launch.py'),'check'],
                                    input=json.dumps(self.event()),capture_output=True,text=True,check=True,env=env)
            return json.loads(result.stdout)

        def refresh(data=snapshot, attempts=('a/1','b/1')):
            request.write_text(json.dumps(dict(data,attempts=attempts,observed_at=time.time())))
            subprocess.run(command+['refresh'],check=True,capture_output=True)

        self.assertTrue(launch()['block'])
        self.assertTrue(launch(dict(os.environ,ZLOOP_NATIVE_BOARD=json.dumps(snapshot)))['block'])
        with self.assertRaises(subprocess.CalledProcessError):
            refresh(dict(snapshot,board=board+'/wrong'))
        refresh(attempts=['a/1'])
        self.assertTrue(launch()['block'])
        refresh()
        saved = self.dispatch.read(self.card,state)
        saved['refresh']['time'] -= 120
        self.dispatch.save(self.card,saved)
        self.assertTrue(launch()['block'])
        refresh(dict(board=board,tickets={'run/01':['run/02'],'run/02':[]}))
        self.assertIn('Research changed', launch()['reason'])
        refresh()
        self.assertEqual(launch(),dict(block=False))
        self.assertTrue(launch()['block'])
        with self.assertRaises(subprocess.CalledProcessError):
            subprocess.run(command+['refresh'],check=True,capture_output=True)

        env = support.without_host_sessions()
        env.pop('ZLOOP_NATIVE_BOARD', None)
        stop = [sys.executable, str(support.HOOKS/'yield_gate.py'), 'stop', str(self.repo), 'host-1']
        def stopped():
            return json.loads(subprocess.check_output(stop, env=env, text=True))

        with patch.dict(os.environ, env, clear=True):
            denied = self.lifecycle('record', self.registration(self.items[0]))
            self.assertEqual(denied.returncode, 2, denied.stderr)
            self.assertIn('Refresh', denied.stderr)
            for item in self.items:
                with patch.dict(os.environ, ZLOOP_NATIVE_BOARD=json.dumps(snapshot)):
                    registered = self.lifecycle('record', self.registration(item))
                self.assertEqual(registered.returncode, 0, registered.stderr)
                self.verify_startup(item, f"{item['assignment']}.jsonl")
                if item == self.items[0]:
                    pending = stopped()
            gate = self.lifecycle('gate', None, '--stage', 'yield')
            self.assertTrue(json.loads(gate.stdout)['complete'], gate.stderr)
            for _ in range(4):
                result = stopped()
                self.assertFalse(result['hold'], result['missing'])
            self.assertTrue(pending['hold'])
            self.assertIn('b/1: selected ready assignment has not been registered', ' '.join(pending['missing']))

    def test_explicit_tree_equivalence_preserves_registered_binding(self):
        root = self.card.parent
        db = self.registered()
        self.plan(dict(self.request, assignments=[], launch=[], deferred={}))
        original = (root/'reports/research.json').read_bytes()
        self.git('switch','-qc','feat/run')
        def move():
            self.git('-c','user.name=t','-c','user.email=t@t','commit','--allow-empty','-qm','move')
            return [sys.executable,str(support.SCRIPTS/'research_pack.py'),'reassess',
                    '--root',str(root),'--head',self.git('rev-parse','HEAD')]
        command = move()
        with self.assertRaises(ValueError):
            self.check('b', db=db, admitted=True)
        result = subprocess.run(command,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual((root/'reports/research.json').read_bytes(),original)
        self.check('b', db=db, admitted=True)
        (self.repo/'premise').write_text('new input')
        self.git('add','premise')
        result = subprocess.run(move(),capture_output=True,text=True)
        self.assertNotEqual(result.returncode,0)
        with self.assertRaises(ValueError):
            self.check('b', db=db, admitted=True)

    def test_managed_registration_with_no_launch_claim_records_a_gap(self):
        self.plan()
        result = self.lifecycle('record', self.registration(self.items[0]))
        self.assertEqual(result.returncode, 0, result.stderr)
        status = self.lifecycle('status', None, '--attempt', 'a/1')
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn('unclaimed-launch', json.loads(status.stdout)['attempts'][0]['attention'])
        with closing(sqlite3.connect(self.card.parent / 'reports/workers.sqlite')) as db:
            self.assertEqual(db.execute("SELECT attempt FROM events WHERE kind = 'unclaimed-launch'").fetchall(),
                             [('a/1',)])

    def verify_startup(self, item, filename='native.jsonl'):
        attempt = item['attempt']
        registration = self.registration(item)
        native = support.session_record(self.card.parent / filename, 'pi', registration['native_session'],
                                        item['worktree'], model='fixture/model')
        support.user_message(native, 'pi', Path(item['packet']).read_text())
        support.assistant_turn(native, 'pi')
        startup = self.lifecycle('record', dict(kind='startup', attempt=attempt, native=str(native)))
        self.assertEqual(startup.returncode, 0, startup.stderr)
        self.assertTrue(json.loads(startup.stdout)['verified'])
        return native

    def completion(self, item):
        native = self.verify_startup(item)
        report = self.card.parent / 'reports/01.md'
        base = self.git('rev-parse', 'HEAD')
        worktree = item['worktree']
        subprocess.run(['git', '-C', worktree, '-c', 'user.name=t', '-c', 'user.email=t@t',
                        'commit', '-qm', 'work', '--allow-empty'], check=True, capture_output=True)
        head = subprocess.check_output(['git', '-C', worktree, 'rev-parse', 'HEAD'], text=True).strip()
        self.git('branch', 'run/build', head)
        report.write_text(f'base: {base}\nbranch: run/build\n\n## Implemented\nCommit: {head}\n- [x] fixture\n')
        return dict(status='completed', head=head, report=str(report), native=str(native), evidence=['fixture reply'],
                    disposition=dict(kind='retain', reason='review', next_use='review', evidence=['fixture worker']))

    def test_acceptance_and_stop_require_an_audited_exception_for_unclaimed_work(self):
        self.registering_host = 'lifecycle-host'
        self.plan()
        item = self.items[0]
        registration = self.lifecycle('record', self.registration(item))
        self.assertEqual(registration.returncode, 0, registration.stderr)
        request = self.completion(item)
        collected = self.lifecycle('collect', request, '--attempt', 'a/1')
        self.assertEqual(collected.returncode, 0, collected.stderr)
        gate = self.lifecycle('gate', None, '--stage', 'accept', '--attempt', 'a/1', '--revision', request['head'])
        self.assertEqual((gate.returncode, json.loads(gate.stdout)['missing']), (1, ['unclaimed-launch']))
        acceptance = dict(kind='accepted', attempt='a/1', commit=request['head'], evidence=['fixture review'])
        refused = self.lifecycle('record', acceptance)
        self.assertIn('--accept-unclaimed', refused.stderr)
        closure = dict(kind='closed', attempt='a/1', evidence=['fixture child ended'], acceptance=dict(
            decision='accepted', commit=request['head'], evidence=['fixture review']))
        refused = self.lifecycle('record', closure)
        self.assertIn('--accept-unclaimed', refused.stderr)
        stop = [sys.executable, str(support.HOOKS / 'yield_gate.py'), 'stop', str(self.repo), self.registering_host]
        for _ in range(4):
            result = json.loads(subprocess.check_output(stop, text=True))
            self.assertTrue(result['hold'])
            self.assertTrue(any('a/1: unclaimed-launch' in gap for gap in result['missing']))
        reason = 'Host launch hook failed to fire. The retained packet and child record were checked.'
        accepted = self.lifecycle('record', acceptance, '--accept-unclaimed', reason)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        status = json.loads(self.lifecycle('status', None, '--attempt', 'a/1').stdout)
        self.assertEqual(status['attempts'][0]['accepted']['accept_unclaimed'], reason)
        gate = self.lifecycle('gate', None, '--stage', 'accept', '--attempt', 'a/1', '--revision', request['head'])
        self.assertEqual((gate.returncode, json.loads(gate.stdout)['missing']), (0, []))
        result = json.loads(subprocess.check_output(stop, text=True))
        self.assertFalse(any('a/1: unclaimed-launch' in gap for gap in result['missing']))

    def test_declining_unclaimed_work_clears_actionable_status_and_retains_history(self):
        self.plan()
        item = self.items[0]
        registered = self.lifecycle('record', self.registration(item))
        self.assertEqual(registered.returncode, 0, registered.stderr)
        request = self.completion(item)
        collected = self.lifecycle('collect', request, '--attempt', 'a/1')
        self.assertEqual(collected.returncode, 0, collected.stderr)
        declined = self.lifecycle('record', dict(kind='declined', attempt='a/1',
                                                   reason='No launch proof', evidence=['checked child record']))
        self.assertEqual(declined.returncode, 0, declined.stderr)
        status = self.lifecycle('status', None, '--attempt', 'a/1')
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertNotIn('unclaimed-launch', json.loads(status.stdout)['attempts'][0]['attention'])
        gate = self.lifecycle('gate', None, '--stage', 'yield')
        self.assertFalse(any('unclaimed-launch' in gap for gap in json.loads(gate.stdout)['missing']))
        with closing(sqlite3.connect(self.card.parent / 'reports/workers.sqlite')) as db:
            self.assertEqual(db.execute("SELECT attempt FROM events WHERE kind = 'unclaimed-launch'").fetchall(),
                             [('a/1',)])

    def test_collection_refuses_main_checkout_drift_and_can_retry_after_recovery(self):
        self.plan()
        item = self.items[0]
        self.hook.check_event(self.event())
        registration = self.lifecycle('record', self.registration(item))
        self.assertEqual(registration.returncode, 0, registration.stderr)
        request = self.completion(item)
        drift = self.repo / 'unexpected.txt'
        drift.write_text('unexpected main checkout write')
        refused = self.lifecycle('collect', request, '--attempt', 'a/1')
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn('Main checkout Git status changed since registration', refused.stderr)
        status = json.loads(self.lifecycle('status', None, '--attempt', 'a/1').stdout)
        self.assertNotIn('result', status['attempts'][0])
        drift.rename(self.card.parent / 'unexpected.txt')
        collected = self.lifecycle('collect', request, '--attempt', 'a/1')
        self.assertEqual(collected.returncode, 0, collected.stderr)
        replay = self.lifecycle('collect', request, '--attempt', 'a/1')
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertTrue(json.loads(replay.stdout)['result']['already_collected'])

    def claimed_ticket(self, declare=True, claim='test_value.ValueTest.test_wanted', test_file=None, frozen_test=None,
                       verify=None):
        support.ticket_file(self.repo, 'run/02', touches='b')
        ticket = support.ticket_file(self.repo, 'run/01')
        verification = verify or f'Run the value test{frozen_test and f" in `{frozen_test}`"}.'
        with ticket.open('a') as output:
            output.write('## Acceptance criteria\n'
                         '- [ ] The product exposes its expected value.\n'
                         f'      Verify (code): {verification}\n')
            if declare:
                output.write(f'      Test claim: {claim}\n')
            if test_file:
                output.write(f'      Test file: {test_file}\n')
        (self.repo / 'product.py').write_text('value = 1\n')
        if frozen_test:
            (self.repo / frozen_test).parent.mkdir(exist_ok=True)
            (self.repo / frozen_test).write_text('import unittest\nclass Old(unittest.TestCase):\n'
                                                 '    def test_old(self): self.assertEqual(1, 1)\n')
        self.git('add', '-A')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'product base')
        support.research_fixture(self.card.parent, ['run/01','run/02'])
        base = self.git('rev-parse', 'HEAD')
        item = self.items[0]
        worktree = Path(item['worktree'])
        (worktree / 'ticket-assignment.txt').rename(self.card.parent / 'fixture-assignment.txt')
        self.worktree_git(item, 'checkout', '--detach', base)
        execution, packet = Path(item['execution']), Path(item['packet'])
        packet.write_text(packet.read_text().replace('ticket: run/01', f'ticket: {ticket}'))
        execution.write_text(json.dumps(self.dispatch.issue_route(
            self.card, self.repo, item['attempt'], packet, worktree, json.loads(execution.read_text()), [])))
        item['assignment'] = 'run/01'
        self.plan()
        self.hook.check_event(self.event(names=('run/01', 'b')))
        registered = self.lifecycle('record', dict(self.registration(item), head=base))
        self.assertEqual(registered.returncode, 0, registered.stderr)
        return ticket, item, claim, base

    def worktree_git(self, item, *args):
        return subprocess.run(['git', '-C', item['worktree'], *args], capture_output=True, text=True,
                              check=True).stdout.strip()

    def write_claimed_test(self, item):
        (Path(item['worktree']) / 'test_value.py').write_text(
            'import unittest\nfrom product import value\n'
            'class ValueTest(unittest.TestCase):\n'
            '    def test_wanted(self): self.assertEqual(value, 2)\n')

    def phase_check(self, item, claim, phase, state=None, name=None, command=None, output_format='unittest'):
        log = self.card.parent / 'reports' / f'{name or phase}.log'
        state = state or self.card.parent / 'reports/workers.sqlite'
        check = [sys.executable, str(support.script('run_check.py')), '--timeout', '5',
                 '--log', str(log), '--phase', phase, '--claim', claim, '--state', str(state),
                 '--attempt', item['attempt'], '--format', output_format]
        if phase == 'revert':
            check += ['--revert', 'product.py']
        if command is None:
            command = [sys.executable, '-B', '-m', 'unittest', '-v', claim]
        result = subprocess.run([*check, '--', *command],
                                cwd=item['worktree'], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0 if phase == 'green' else 1, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['tdd']['claim'], claim)
        return str(log)

    def revert_check(self, item, claim, base, **options):
        """Record a revert of the fix (product.py back at the base) at the worktree's head, then restore the head."""
        self.worktree_git(item, 'checkout', base, '--', 'product.py')
        log = self.phase_check(item, claim, 'revert', **options)
        self.worktree_git(item, 'checkout', 'HEAD', '--', 'product.py')
        return log

    def fixed_result(self, item, test_file='test_value.py'):
        (Path(item['worktree']) / 'product.py').write_text('value = 2\n')
        self.worktree_git(item, 'add', 'product.py', test_file)
        return self.completion(item)

    def collected_board(self, item, request):
        collected = self.lifecycle('collect', request, '--attempt', item['attempt'])
        self.assertEqual(collected.returncode, 0, collected.stderr)
        return self.board_accept()

    def board_accept(self):
        return support.run_cli(support.script('next_tickets.py'), '--repo', str(self.repo), '--accept', 'run/01')

    def assert_claim_refused(self, item, ticket, request, reason):
        refused = self.collected_board(item, request)
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertIn(reason, refused.stderr)
        self.assertNotIn('accepted:', ticket.read_text())
        lifecycle = self.lifecycle('gate', None, '--stage', 'accept', '--attempt', item['attempt'],
                                   '--revision', request['head'])
        self.assertEqual(lifecycle.returncode, 1, lifecycle.stdout + lifecycle.stderr)
        self.assertIn(reason, lifecycle.stdout)
        accepted = self.lifecycle('record', dict(kind='accepted', attempt=item['attempt'],
                                                commit=request['head'], evidence=['fixture review']))
        self.assertEqual(accepted.returncode, 2, accepted.stdout + accepted.stderr)
        self.assertIn(reason, accepted.stderr)

    def test_managed_board_and_lifecycle_require_a_red_green_pair_for_each_test_claim(self):
        ticket, item, claim, _ = self.claimed_ticket()
        request = self.completion(item)
        self.assert_claim_refused(item, ticket, request, f'{claim}: missing red receipt')

    def test_managed_acceptance_freezes_additional_files_with_a_single_claim_subject(self):
        old_test, new_test = 'tests/test_old.py', 'tests/test_new.py'
        verify = f'cd tests && PYTHONPATH=.. {shlex.quote(sys.executable)} -B -m unittest -v test_old.py test_new.py'
        ticket, item, claim, base = self.claimed_ticket(
            claim='test_new.ValueTest.test_wanted', test_file=new_test, frozen_test=old_test, verify=f'`{verify}`')
        check = self.dispatch.frozen(self.card, item['attempt'])['checks'][0]
        self.assertEqual([(test['path'], bool(test['blob'])) for test in check['tests']],
                         [(new_test, False), (old_test, True)])
        (Path(item['worktree']) / new_test).write_text(
            'import unittest\nfrom product import value\n'
            'class ValueTest(unittest.TestCase):\n'
            '    def test_wanted(self): self.assertEqual(value, 2)\n')
        command = ['sh', '-c', verify]
        red = self.phase_check(item, claim, 'red', command=command)
        request = self.fixed_result(item, test_file=new_test)
        green = self.phase_check(item, claim, 'green', command=command)
        revert = self.revert_check(item, claim, base, command=command)
        request['evidence'] += [red, green, revert]
        accepted = self.collected_board(item, request)
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        self.assertIn(f"accepted: {request['head']}", ticket.read_text())

    def test_managed_acceptance_refuses_an_edited_frozen_test(self):
        ticket, item, claim, _ = self.claimed_ticket(frozen_test='tests/test_old.py')
        self.write_claimed_test(item)
        (Path(item['worktree']) / 'tests/test_old.py').write_text(
            'import unittest\nclass Old(unittest.TestCase):\n    def test_old(self): pass\n')
        self.worktree_git(item, 'add', 'tests/test_old.py')
        request = self.fixed_result(item)
        self.assert_claim_refused(item, ticket, request, 'tests/test_old.py changed since dispatch')

    def test_both_acceptance_writers_recheck_registered_research(self):
        import research_pack
        ticket, item, claim, base = self.claimed_ticket()
        self.write_claimed_test(item)
        red = self.phase_check(item,claim,'red')
        request = self.fixed_result(item)
        request['evidence'] += [red,self.phase_check(item,claim,'green'),self.revert_check(item,claim,base)]
        root = self.card.parent
        path = next(root.glob('reports/evidence/*/*/*/evidence.json'))
        data = json.loads(path.read_text())
        data['environment']['platform'] = 'changed'
        path.write_text(json.dumps(data))
        self.assertEqual(research_pack.render(root,base)['outcomes'][0]['state'],'ready')
        board = self.collected_board(item,request)
        lifecycle = self.lifecycle('record',dict(kind='accepted',attempt=item['attempt'],
                                                 commit=request['head'],evidence=['review']))
        for result in (board,lifecycle):
            self.assertNotEqual(result.returncode,0,result.stdout)
            self.assertIn('Research changed since registration',result.stderr)
        self.assertNotIn('accepted:',ticket.read_text())

    def test_new_receipts_after_restoring_relocated_worker(self):
        ticket, item, claim, base = self.claimed_ticket()
        worktree = Path(item['worktree'])
        moved = worktree.with_name('relocated')
        self.git('worktree','move',str(worktree),str(moved))
        self.git('worktree','move',str(moved),str(worktree))
        self.write_claimed_test(item)
        red = self.phase_check(item,claim,'red')
        request = self.fixed_result(item)
        request['evidence'] += [red,self.phase_check(item,claim,'green'),self.revert_check(item,claim,base)]
        accepted = self.collected_board(item,request)
        self.assertEqual(accepted.returncode,0,accepted.stderr)
        self.assertIn('accepted:',ticket.read_text())

    def test_managed_acceptance_pairs_an_unchanged_unittest_after_a_new_test_file_is_added(self):
        ticket, item, claim, base = self.claimed_ticket()
        self.write_claimed_test(item)
        test = Path(item['worktree']) / 'test_value.py'
        test.write_text(test.read_text() + '\nclass Settings:\n'
                        '    @property\n'
                        '    def test_timeout(self): return 42\n'
                        '    @test_timeout.setter\n'
                        '    def test_timeout(self, timeout): self.timeout = timeout\n')
        red = self.phase_check(item, claim, 'red')
        added = test.with_name('test_new.py')
        added.write_text('import unittest as ut\nfrom product import value\n'
                         'class NewTest(ut.TestCase):\n'
                         '    def test_new(self): self.assertEqual(value, 2)\n')
        self.worktree_git(item, 'add', added.name)
        request = self.fixed_result(item)
        green = self.phase_check(item, claim, 'green')
        request['evidence'] += [red, green, self.revert_check(item, claim, base)]
        accepted = self.collected_board(item, request)
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        self.assertIn(f"accepted: {request['head']}", ticket.read_text())
        gate = self.lifecycle('gate', None, '--stage', 'accept', '--attempt', item['attempt'],
                              '--revision', request['head'])
        self.assertEqual(gate.returncode, 0, gate.stdout + gate.stderr)
        recorded = self.lifecycle('record', dict(kind='accepted', attempt=item['attempt'],
                                                  commit=request['head'], evidence=['fixture review']))
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        with Path(green).open('a') as log:
            log.write('additional output after collection\n')
        invalidated = self.board_accept()
        self.assertEqual(invalidated.returncode, 1, invalidated.stdout + invalidated.stderr)
        self.assertIn(f'{claim}: missing green receipt at accepted head', invalidated.stderr)

    def test_managed_acceptance_refuses_changed_imported_test_support(self):
        ticket, item, claim, _ = self.claimed_ticket()
        test = Path(item['worktree']) / 'test_value.py'
        support = test.with_name('test_support.py')
        support.write_text('expected = 2\n')
        test.write_text('import unittest\nfrom product import value\nfrom test_support import expected\n'
                        'class ValueTest(unittest.TestCase):\n'
                        '    def test_wanted(self): self.assertEqual(value, expected)\n')
        red = self.phase_check(item, claim, 'red')
        self.assertIn('AssertionError: 1 != 2', Path(red).read_text())
        support.write_text('expected = 1\n')
        self.worktree_git(item, 'add', test.name, support.name)
        request = self.completion(item)
        green = self.phase_check(item, claim, 'green')
        request['evidence'] += [red, green]
        self.assert_claim_refused(item, ticket, request, f'{claim}: red and green must run the same test')

    def test_managed_acceptance_refuses_a_rewritten_unittest_method_with_the_same_id(self):
        ticket, item, claim, _ = self.claimed_ticket()
        self.write_claimed_test(item)
        red = self.phase_check(item, claim, 'red')
        test = Path(item['worktree']) / 'test_value.py'
        test.write_text(test.read_text().replace('self.assertEqual(value, 2)', 'self.assertEqual(value, 1)'))
        self.worktree_git(item, 'add', test.name)
        request = self.completion(item)
        green = self.phase_check(item, claim, 'green')
        request['evidence'] += [red, green]
        self.assert_claim_refused(item, ticket, request, f'{claim}: red and green must run the same test')

    def test_managed_acceptance_refuses_a_changed_unittest_expected_value(self):
        ticket, item, claim, _ = self.claimed_ticket()
        test = Path(item['worktree']) / 'test_value.py'
        test.write_text(
            'import unittest\nfrom product import value\n'
            'EXPECTED_VALUE = 2\n'
            'class ValueTest(unittest.TestCase):\n'
            '    def test_wanted(self): self.assertEqual(value, EXPECTED_VALUE)\n')
        red = self.phase_check(item, claim, 'red')
        self.assertIn('AssertionError: 1 != 2', Path(red).read_text())
        test.write_text(test.read_text().replace('EXPECTED_VALUE = 2', 'EXPECTED_VALUE = 1'))
        self.worktree_git(item, 'add', test.name)
        request = self.completion(item)
        green = self.phase_check(item, claim, 'green')
        request['evidence'] += [red, green]
        self.assert_claim_refused(item, ticket, request, f'{claim}: red and green must run the same test')

    def test_managed_acceptance_refuses_a_changed_original_test_named_helper(self):
        ticket, item, claim, _ = self.claimed_ticket()
        test = Path(item['worktree']) / 'test_value.py'
        test.write_text('import unittest\nfrom product import value\n'
                        'class ValueTest(unittest.TestCase):\n'
                        '    def test_expected(self): return 2\n'
                        '    def test_wanted(self): self.assertEqual(value, self.test_expected())\n')
        red = self.phase_check(item, claim, 'red')
        self.assertIn('AssertionError: 1 != 2', Path(red).read_text())
        test.write_text(test.read_text().replace('return 2', 'return 1'))
        self.worktree_git(item, 'add', test.name)
        request = self.completion(item)
        green = self.phase_check(item, claim, 'green')
        request['evidence'] += [red, green]
        self.assert_claim_refused(item, ticket, request, f'{claim}: red and green must run the same test')

    def test_managed_acceptance_refuses_changed_inheritance_in_an_original_test_class(self):
        ticket, item, claim, _ = self.claimed_ticket()
        test = Path(item['worktree']) / 'test_value.py'
        test.write_text('import unittest\nfrom product import value\n'
                        'class WantedTwo:\n'
                        '    def expected(self): return 2\n'
                        'class WantedOne:\n'
                        '    def expected(self): return 1\n'
                        'class Fixture(WantedTwo):\n'
                        '    def test_other(self): pass\n'
                        'class ValueTest(unittest.TestCase):\n'
                        '    def test_wanted(self): self.assertEqual(value, Fixture().expected())\n')
        red = self.phase_check(item, claim, 'red')
        self.assertIn('AssertionError: 1 != 2', Path(red).read_text())
        test.write_text(test.read_text().replace('Fixture(WantedTwo)', 'Fixture(WantedOne)'))
        self.worktree_git(item, 'add', test.name)
        request = self.completion(item)
        green = self.phase_check(item, claim, 'green')
        request['evidence'] += [red, green]
        self.assert_claim_refused(item, ticket, request, f'{claim}: red and green must run the same test')

    def test_managed_acceptance_refuses_a_different_command_for_the_same_test(self):
        ticket, item, claim, _ = self.claimed_ticket()
        self.write_claimed_test(item)
        red = self.phase_check(item, claim, 'red')
        request = self.fixed_result(item)
        green = self.phase_check(item, claim, 'green',
                                 command=[sys.executable, '-B', '-m', 'unittest', '--verbose', claim])
        request['evidence'] += [red, green]
        self.assert_claim_refused(item, ticket, request, f'{claim}: red and green must run the same test')

    def test_managed_acceptance_refuses_reordered_original_unittest_methods(self):
        ticket, item, claim, _ = self.claimed_ticket()
        test = Path(item['worktree']) / 'test_value.py'
        module = ('import unittest\nfrom product import value\n'
                  'expected = 1\n'
                  'def raise_expected(method):\n'
                  '    global expected\n'
                  '    expected = 2\n'
                  '    return method\n'
                  'class ValueTest(unittest.TestCase):\n')
        fixture = '    @raise_expected\n    def test_other(self): pass\n'
        claimed = '    def test_wanted(self, target=expected): self.assertEqual(value, target)\n'
        test.write_text(module + fixture + claimed)
        red = self.phase_check(item, claim, 'red')
        self.assertIn('AssertionError: 1 != 2', Path(red).read_text())
        test.write_text(module + claimed + fixture)
        self.worktree_git(item, 'add', test.name)
        request = self.completion(item)
        green = self.phase_check(item, claim, 'green')
        request['evidence'] += [red, green]
        self.assert_claim_refused(item, ticket, request, f'{claim}: red and green must run the same test')

    def test_managed_acceptance_refuses_moving_setup_past_an_original_test_method(self):
        ticket, item, claim, _ = self.claimed_ticket()
        test = Path(item['worktree']) / 'test_value.py'
        module = ('import unittest\nfrom product import value\n'
                  'expected = 1\n'
                  'def raise_expected(method):\n'
                  '    global expected\n'
                  '    expected = 2\n'
                  '    return method\n'
                  'class ValueTest(unittest.TestCase):\n')
        neighbor = '    @raise_expected\n    def test_other(self): pass\n'
        setup = '    def setUp(self, target=expected): self.target = target\n'
        claim_source = '    def test_wanted(self): self.assertEqual(value, self.target)\n'
        test.write_text(module + neighbor + setup + claim_source)
        red = self.phase_check(item, claim, 'red')
        self.assertIn('AssertionError: 1 != 2', Path(red).read_text())
        test.write_text(module + setup + neighbor + claim_source)
        self.worktree_git(item, 'add', test.name)
        request = self.completion(item)
        green = self.phase_check(item, claim, 'green')
        request['evidence'] += [red, green]
        self.assert_claim_refused(item, ticket, request, f'{claim}: red and green must run the same test')

    def test_managed_acceptance_refuses_a_different_output_format_for_the_same_command(self):
        ticket, item, claim, _ = self.claimed_ticket(test_file='test_value.py')
        self.write_claimed_test(item)
        command = [sys.executable, '-B', '-c',
                   'import subprocess, sys; '
                   'code = subprocess.run([sys.executable, "-B", "-m", "unittest", "-v", sys.argv[1]]).returncode; '
                   'print(("PASS" if code == 0 else "FAIL") + ": " + sys.argv[1]); sys.exit(code)',
                   claim]
        red = self.phase_check(item, claim, 'red', command=command)
        request = self.fixed_result(item)
        green = self.phase_check(item, claim, 'green', command=command, output_format='marker')
        request['evidence'] += [red, green]
        self.assert_claim_refused(item, ticket, request, f'{claim}: red and green must run the same test')

    def write_marker_test(self, item, test_file):
        script = Path(item['worktree']) / test_file
        script.parent.mkdir(parents=True)
        script.write_text('IFS= read -r actual < product.py || exit 2\n'
                          'if [ "$actual" = "value = 2" ]; then\n'
                          '  printf "PASS: %s\\n" "$1"\n'
                          '  exit 0\n'
                          'fi\n'
                          'printf "FAIL: %s\\n" "$1"\n'
                          'exit 1\n')
        return script

    def test_managed_acceptance_refuses_a_rewritten_marker_test_with_the_same_id(self):
        test_file = 'tests/value-check.sh'
        ticket, item, claim, _ = self.claimed_ticket(claim='shell::value matches expected result', test_file=test_file)
        script = self.write_marker_test(item, test_file)
        command = ['sh', test_file, claim]
        red = self.phase_check(item, claim, 'red', command=command, output_format='marker')
        script.write_text(script.read_text().replace('value = 2', 'value = 1'))
        self.worktree_git(item, 'add', test_file)
        request = self.completion(item)
        green = self.phase_check(item, claim, 'green', command=command, output_format='marker')
        request['evidence'] += [red, green]
        self.assert_claim_refused(item, ticket, request, f'{claim}: red and green must run the same test')

    def test_managed_acceptance_accepts_a_claimed_test_in_a_kotlin_source_set(self):
        self.assert_marker_test_accepted('app/src/androidInstrumentedTest/kotlin/ValueTest.kt')

    def test_managed_acceptance_accepts_exact_markers_from_a_shell_test(self):
        self.assert_marker_test_accepted('tests/value-check.sh')

    def assert_marker_test_accepted(self, test_file):
        ticket, item, claim, base = self.claimed_ticket(claim='shell::value matches expected result',
                                                        test_file=test_file)
        self.write_marker_test(item, test_file)
        command = ['sh', test_file, claim]
        red = self.phase_check(item, claim, 'red', command=command, output_format='marker')
        self.assertEqual(Path(red).read_text(), f'FAIL: {claim}\n')
        request = self.fixed_result(item, test_file=test_file)
        green = self.phase_check(item, claim, 'green', command=command, output_format='marker')
        self.assertEqual(Path(green).read_text(), f'PASS: {claim}\n')
        revert = self.revert_check(item, claim, base, command=command, output_format='marker')
        request['evidence'] += [red, green, revert]
        accepted = self.collected_board(item, request)
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        self.assertIn(f"accepted: {request['head']}", ticket.read_text())
        gate = self.lifecycle('gate', None, '--stage', 'accept', '--attempt', item['attempt'],
                              '--revision', request['head'])
        self.assertEqual(gate.returncode, 0, gate.stdout + gate.stderr)

    def test_managed_acceptance_refuses_a_green_at_an_earlier_head(self):
        ticket, item, claim, _ = self.claimed_ticket()
        self.write_claimed_test(item)
        red = self.phase_check(item, claim, 'red')
        request = self.fixed_result(item)
        green = self.phase_check(item, claim, 'green')
        old = request['head']
        self.worktree_git(item, '-c', 'user.name=t', '-c', 'user.email=t@t',
                          'commit', '-qm', 'new candidate', '--allow-empty')
        request['head'] = self.worktree_git(item, 'rev-parse', 'HEAD')
        self.git('branch', '-f', 'run/build', request['head'])
        report = Path(request['report'])
        report.write_text(report.read_text().replace(old, request['head']))
        request['evidence'] += [red, green]
        self.assert_claim_refused(item, ticket, request,
                                  f"{claim}: missing green receipt at accepted head {request['head']}")

    def test_managed_acceptance_refuses_red_recorded_after_green(self):
        ticket, item, claim, base = self.claimed_ticket()
        self.write_claimed_test(item)
        unrelated_red = self.phase_check(item, claim, 'red', name='unrelated-red',
                                         command=[sys.executable, '-B', '-m', 'unittest', '--verbose', claim])
        request = self.fixed_result(item)
        green = self.phase_check(item, claim, 'green')
        self.worktree_git(item, 'checkout', '--detach', base)
        self.write_claimed_test(item)
        red = self.phase_check(item, claim, 'red')
        (Path(item['worktree']) / 'test_value.py').rename(self.card.parent / 'late-test.py')
        self.worktree_git(item, 'checkout', '--detach', request['head'])
        request['evidence'] += [unrelated_red, green, red]
        self.assert_claim_refused(item, ticket, request, f'{claim}: red must finish before green begins')

    def test_managed_acceptance_refuses_a_code_criterion_without_a_declared_test_claim(self):
        ticket, item, _, _ = self.claimed_ticket(declare=False)
        self.assert_claim_refused(item, ticket, self.completion(item),
                                  'code criterion 1: declare one Test claim')

    def test_managed_acceptance_refuses_a_product_file_declared_as_a_test(self):
        ticket, item, _, _ = self.claimed_ticket(test_file='product.py')
        self.assert_claim_refused(item, ticket, self.completion(item),
                                  'code criterion 1: declare one repo-relative Test file in a test location')

    def test_a_test_file_is_declared_by_its_toolchains_folder_or_file_name(self):
        ticket = self.repo / 'ticket.md'
        receipts = support.load_script('check_receipts.py')

        def recognized(path):
            ticket.write_text('## Acceptance criteria\n- [ ] The product exposes its value.\n'
                              f'      Verify (code): Run it.\n      Test claim: value\n      Test file: {path}\n')
            return receipts.criteria(ticket)['test_files'] == {'value': path}

        for path in ('tests/value.sh', 'pkg/value_test.go', 'web/value.spec.ts',
                     'app/src/test/java/ValueTest.java', 'app/src/androidTest/java/ValueTest.kt',
                     'lib/src/commonTest/kotlin/Colours.kt', 'src/iosSimulatorArm64Test/kotlin/ValueTest.kt',
                     'app/src/testPaid/java/ValueTest.kt', 'app/src/androidTestDebug/java/ValueTest.kt',
                     'Tests/ValueTests/Helper.swift', 'ios/App UI Tests/Login.swift', 'Value.Tests/ValueFacts.cs'):
            with self.subTest(recognized=path):
                self.assertTrue(recognized(path))
        for path in ('app/src/main/java/CheckoutScreenWithABTest.kt', 'app/src/main/java/hitTest/Region.kt',
                     'src/ABTest/Variant.ts', 'src/latest/value.ts', 'src/testing/value.ts', 'src/contest/value.ts',
                     'app/src/iosTest', 'app/src/../src/iosTest/ValueTest.kt'):
            with self.subTest(refused=path):
                self.assertFalse(recognized(path))

    def test_managed_acceptance_refuses_a_red_from_another_attempt_identity(self):
        ticket, item, claim, _ = self.claimed_ticket()
        self.write_claimed_test(item)
        state = self.card.parent / 'reports/workers.sqlite'
        with closing(sqlite3.connect(state)) as db:
            saved = json.loads(db.execute('SELECT data FROM attempts WHERE id = ?', (item['attempt'],)).fetchone()[0])
        saved['check_receipts']['identity'] = 'previous-registration'
        other = support.write_attempts(state.with_name('other.sqlite'), [saved])
        red = self.phase_check(item, claim, 'red', state=other, name='other-red')
        request = self.fixed_result(item)
        green = self.phase_check(item, claim, 'green')
        request['evidence'] += [red, green]
        self.assert_claim_refused(item, ticket, request, f'{claim}: missing red receipt')

    def test_board_acceptance_records_the_reason_for_the_returned_attempt(self):
        support.ticket_file(self.repo, 'run/02', touches='b')
        ticket = support.ticket_file(self.repo, 'run/01')
        item = self.items[0]
        execution = Path(item['execution'])
        packet = Path(item['packet'])
        routed = self.dispatch.issue_route(self.card, self.repo, item['attempt'], packet, Path(item['worktree']),
                                          json.loads(execution.read_text()), [])
        execution.write_text(json.dumps(routed))
        self.plan()
        wrong = self.lifecycle('record', dict(self.registration(item),head='head-1'))
        self.assertEqual(wrong.returncode, 2, wrong.stdout)
        self.assertIn('not the assigned base head-1', wrong.stderr)
        registration = self.lifecycle('record', dict(self.registration(item), head=self.worktree_git(item, 'rev-parse', 'HEAD')))
        self.assertEqual(registration.returncode, 0, registration.stderr)
        request = self.completion(item)
        collected = self.lifecycle('collect', request, '--attempt', 'a/1')
        self.assertEqual(collected.returncode, 0, collected.stderr)
        board = [sys.executable, str(support.script('next_tickets.py')), '--repo', str(self.repo), '--accept', 'run/01']
        refused = subprocess.run(board, capture_output=True, text=True)
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertIn('a/1: unclaimed-launch', refused.stderr)
        self.assertNotIn('accepted:', ticket.read_text())
        reason = 'Checked the native child and the packet after recovering the host.'
        accepted = subprocess.run([*board, '--accept-unclaimed', reason], capture_output=True, text=True)
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        self.assertIn(f"accepted: {request['head']}", ticket.read_text())
        replay = subprocess.run(board, capture_output=True, text=True)
        self.assertEqual(replay.returncode, 0, replay.stdout + replay.stderr)
        with closing(sqlite3.connect(self.card.parent / 'reports/workers.sqlite')) as db:
            audits = db.execute("SELECT attempt, payload FROM events WHERE kind = 'accept-unclaimed'").fetchall()
        self.assertEqual([(attempt, json.loads(payload)['reason']) for attempt, payload in audits], [('a/1', reason)])

    def test_rerouting_a_different_packet_cannot_reuse_a_launch_claim(self):
        self.plan()
        self.hook.check_event(self.event())
        a, b = self.items
        packet, execution = Path(a['packet']), Path(a['execution'])
        packet.write_text(packet.read_text() + '\nAdditional work after launch.\n')
        routed = self.dispatch.issue_route(self.card, self.repo, a['attempt'], packet, Path(a['worktree']),
                                          json.loads(execution.read_text()), [])
        execution.write_text(json.dumps(routed))
        self.plan()
        with self.assertRaisesRegex(ValueError, 'Attempt already launched'):
            self.hook.check_event(self.event(names=('a',)))
        self.hook.check_event(self.event(names=('b',)))
        for item in (a, b):
            registered = self.lifecycle('record', self.registration(item))
            self.assertEqual(registered.returncode, 0, registered.stderr)
        raw = self.lifecycle('status')
        self.assertEqual(raw.returncode, 0, raw.stderr)
        first, second = json.loads(raw.stdout)['attempts']
        self.assertIn('unclaimed-launch', first['attention'])
        self.assertNotIn('unclaimed-launch', second['attention'])
        self.assertEqual(second['launch_claim'], dict(assignment='b', call_id='launch-batch',
                         packet_hash={str(Path(b['packet']).resolve()): hashlib.sha256(Path(b['packet']).read_bytes()).hexdigest()}))

    def test_a_claim_cannot_move_to_another_assignment_with_the_same_packet(self):
        self.plan()
        self.hook.check_event(self.event())
        a = self.items[0]
        a['assignment'] = 'renamed-a'
        c = self.item('c')
        c['assignment'] = 'a'
        self.items.append(c)
        self.request['deferred'] = {'c/1': dict(kind='capacity')}
        self.plan()
        registered = self.lifecycle('record', self.registration(a))
        self.assertEqual(registered.returncode, 0, registered.stderr)
        status = self.lifecycle('status', None, '--attempt', 'a/1')
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn('unclaimed-launch', json.loads(status.stdout)['attempts'][0]['attention'])

    def test_each_native_launch_tool_reaches_the_admission_hook(self):
        tools = {
            'Agent': {'prompt': 'missing packet'},
            'Task': {'prompt': 'missing packet'},
            'spawn_agent': {'message': 'missing packet'},
            'collaboration.spawn_agent': {'message': 'missing packet'},
            'mcp__collaboration__spawn_agent': {'message': 'missing packet'},
            'followup_task': {'message': 'missing packet'},
            'collaboration.followup_task': {'message': 'missing packet'},
            'mcp__t3_code__delegate_task': {'task': 'missing packet'},
            'mcp__t3_code_direct__delegate_task': {'task': 'missing packet'},
            'mcp__t3_code__t3_thread_launch': {'message': 'missing packet'},
            'subagent': {'task': 'missing packet'},
        }
        for manifest in (support.HOOKS / 'hooks.json', support.ROOT / 'hosts/codex/hooks.json'):
            hooks = json.loads(manifest.read_text())['hooks']['PreToolUse']
            matcher, = [entry['matcher'] for entry in hooks if any('managed_launch.py' in hook['command']
                                                                  for hook in entry['hooks'])]
            expected = set(tools) if manifest.parent == support.HOOKS else set(tools) - {'Agent', 'Task'}
            names = {*tools, 'AgentStatus', 'respawn_agent', 'mcp__t3_code__task_status'}
            self.assertEqual({name for name in names if re.search(matcher, name)}, expected, manifest)
        pi = (support.ROOT / 'hosts/pi/bootstrap.ts').read_text()
        matcher, = re.findall(r'!/(.+subagent.+)/\.test\(event\.toolName\)\) return', pi)
        self.assertEqual({name for name in names if re.search(matcher, name)},
                         set(tools) - {'Agent', 'Task'})
        for name, data in tools.items():
            with self.subTest(tool=name):
                event = dict(tool_name=name, tool_input=data, session_id='host-1', cwd=str(self.repo))
                check = subprocess.run([sys.executable, str(support.HOOKS / 'managed_launch.py'), 'check'],
                                       input=json.dumps(event), capture_output=True, text=True, check=True)
                self.assertIn('dispatch_card: and execution:', json.loads(check.stdout)['reason'])

    def registered(self):
        import worker_lifecycle as life
        db = life.connect(self.card.parent / 'reports/workers.sqlite')
        self.addCleanup(db.close)
        self.plan()
        with patch.dict('os.environ', CODEX_SESSION_ID='host-1'):
            for item in self.items:
                life.record(db, dict(kind='register', attempt=item['attempt'], assignment=item['assignment'],
                    repo=str(self.repo), worktree=item['worktree'], head=self.git('rev-parse','HEAD'), execution=item['execution'], runtime='pi',
                    worker=f'worker-{item["assignment"]}', native_session=f'native-{item["assignment"]}',
                    owned=True, packet=item['packet']))
        return db

    def test_native_batch_requires_a_plan_and_exact_routed_settings(self):
        with self.assertRaisesRegex(ValueError, 'batch'):
            self.hook.check_event(self.event())
        self.plan()
        wrong = self.event()
        wrong['tool_input']['tasks'][1]['model'] = 'handwritten-inherit-substitution'
        with self.assertRaisesRegex(ValueError, 'substitute'):
            self.hook.check_event(wrong)
        # The invalid second sibling must not consume the first sibling's launch claim.
        self.hook.check_event(self.event())
        with self.assertRaisesRegex(ValueError, 'already'):
            self.hook.check_event(self.event(call='duplicate-batch'))

    def test_unrelated_session_and_unmanaged_helpers_are_unaffected(self):
        event = self.event()
        event['session_id'] = 'another-host'
        event['tool_input'] = dict(task='ordinary helper')
        self.hook.check_event(event)
        event['tool_name'] = 'subagent'
        event['session_id'] = 'host-1'
        event['tool_input'] = dict(action='list', capabilities=True)
        self.hook.check_event(event)

    def test_foreground_calls_cannot_serialize_a_selected_sibling_batch(self):
        self.plan()
        event = self.event(names=('a',))
        event['tool_input']['tasks'][0]['async'] = False
        with self.assertRaisesRegex(ValueError, 'background'):
            self.hook.check_event(event)

    def test_opaque_workflows_cannot_bypass_managed_launch_admission(self):
        self.plan()
        event = self.event()
        event['tool_input'] = dict(workflow='/fixture/workflow.js')
        with self.assertRaisesRegex(ValueError, 'workflow'):
            self.hook.check_event(event)
        event['session_id'] = 'unmanaged-host'
        self.hook.check_event(event)

    def test_t3_probe_uses_the_checked_target_and_provider_thinking_option(self):
        item = self.items[0]
        execution = json.loads(Path(item['execution']).read_text())
        execution.update(executor_type='t3', native_dispatch=False, target_runtime='codex',
                         settings=dict(provider='codex', model='sol', effort='high'))
        routed = self.dispatch.issue_route(self.card, self.repo, item['attempt'], Path(item['packet']),
                                          Path(item['worktree']), execution, [])
        Path(item['execution']).write_text(json.dumps(routed))
        self.request.update(launch=['a/1'], deferred={'b/1': dict(kind='capacity')})
        self.request['capacity']['limit'] = 1
        self.plan()
        task = self.dispatch.startup_probe(self.card, item['execution'], routed['dispatch'])
        event = dict(tool_name='mcp__t3_code__delegate_task', cwd=str(self.repo), session_id='host-1', tool_call_id='probe',
            tool_input=dict(task=task, isolation='worktree', target=dict(providerInstanceId='codex', model='sol',
                options=[dict(id='reasoningEffort', value='low')])) )
        with self.assertRaisesRegex(ValueError, 'thinking'):
            self.hook.check_event(event)
        event['tool_input']['target']['options'][0]['value'] = 'high'
        self.hook.check_event(event)

    def test_paused_run_blocks_launch_but_status_and_policy_remain_readable(self):
        self.plan()
        self.control.transition(self.card, 'blocked', dict(kind='host', reference='provider unavailable'),
                                'provider outage', 1, 'blocked')
        with self.assertRaisesRegex(ValueError, 'blocked'):
            self.hook.check_event(self.event())
        self.assertEqual(self.dispatch.gaps(self.card), [])
        self.assertEqual(self.dispatch.managed(self.card, active=False)['dispatch_policy']['scheduling'],
                         'independent-ready')

    def test_managed_yield_does_not_release_unlaunched_work_after_three_holds(self):
        gate = support.load_script('../hooks/yield_gate.py')
        self.plan()
        required = [gate.Required(gap) for gap in self.dispatch.gaps(self.card)]
        for _ in range(5):
            self.assertEqual(gate.count_hold(self.repo, 'host-1', required), (True, None))

    def test_active_managed_goal_cannot_give_up_between_phases_without_a_wake(self):
        gate = support.load_script('../hooks/yield_gate.py')
        self.control.phase(self.card, self.card.read_text().replace('phase: dispatch', 'phase: align'), 1)
        gaps = gate.unfinished_runs(self.repo, 'host-1', set())
        self.assertTrue(gaps)
        for _ in range(5):
            self.assertTrue(gate.count_hold(self.repo, 'host-1', gaps)[0])

    def test_missing_managed_projection_keeps_run_discoverable_without_writing(self):
        gate = support.load_script('../hooks/yield_gate.py')
        self.card.unlink()
        with self.subTest(reader='dispatch inspection'):
            facts = self.dispatch.inspect(self.card)
            self.assertEqual((facts.get('revision'), facts.get('state', {}).get('phase')), (1, 'dispatch'))
        with self.subTest(reader='native launch admission'):
            with self.assertRaisesRegex(ValueError, 'dispatch_card: and execution:'):
                self.hook.check_event(dict(tool_name='subagent', tool_input=dict(agent='worker', task='unrouted'),
                                           session_id='host-1', cwd=str(self.repo)))
        with self.subTest(reader='yield gate'):
            gaps = gate.unfinished_runs(self.repo, 'host-1', set())
            self.assertIn('has no terminal state', ' '.join(gaps))
            self.assertTrue(gate.count_hold(self.repo, 'host-1', gaps)[0])
        self.assertFalse(self.card.exists())

    def test_handwritten_terminal_cannot_clear_an_active_managed_goal(self):
        gate = support.load_script('../hooks/yield_gate.py')
        self.card.write_text(self.card.read_text().replace('terminal:\n', 'terminal: delivered-local\n'))
        gaps = gate.unfinished_runs(self.repo, 'host-1', set())
        self.assertIn('diverged', ' '.join(gaps))
        for _ in range(5):
            self.assertTrue(gate.count_hold(self.repo, 'host-1', gaps)[0])

    def test_supported_lifecycle_admission_rejects_forgery_and_keeps_valid_batch_metadata(self):
        import worker_lifecycle as life
        state = self.card.parent / 'reports/workers.sqlite'
        db = life.connect(state)
        self.addCleanup(db.close)
        self.plan()
        item = self.items[0]
        registration = dict(kind='register', attempt='a/1', assignment='a', repo=str(self.repo),
            worktree=item['worktree'], head=self.git('rev-parse','HEAD'), execution=item['execution'], runtime='pi',
            worker='worker-a', native_session='native-a', owned=True, packet=item['packet'])
        original = Path(item['execution']).read_text()
        forged = json.loads(original)
        forged.pop('dispatch')
        Path(item['execution']).write_text(json.dumps(forged))
        with patch.dict('os.environ', CODEX_SESSION_ID='host-1'):
            with self.assertRaisesRegex(ValueError, 'route receipt'):
                life.record(db, registration.copy())
            Path(item['execution']).write_text(original)
            life.record(db, registration.copy())
        saved = life.get(db, 'a/1')
        self.assertEqual(saved['dispatch_assignment']['touches'], ['a'])
        self.assertEqual(saved['dispatch_assignment']['assignment'], 'a')

    def test_registered_replan_checks_original_scope(self):
        db = self.registered()
        support.block_research(self.card.parent)
        self.plan(dict(self.request, assignments=[], launch=[], deferred={}))
        with self.assertRaisesRegex(ValueError, 'Q99'):
            self.check('b', db=db, admitted=True)

    def test_blocked_worker_collects_but_cannot_accept(self):
        self.plan()
        self.hook.check_event(self.event())
        item = self.items[0]
        result = self.lifecycle('record', self.registration(item))
        self.assertEqual(result.returncode, 0, result.stderr)
        request = self.completion(item)
        support.block_research(self.card.parent)
        collected = self.lifecycle('collect', request, '--attempt', 'a/1')
        self.assertEqual(collected.returncode, 0, collected.stderr)
        proof = dict(commit=request['head'], evidence=['review'])
        for data in (dict(kind='accepted', **proof), dict(kind='closed', evidence=['ended'],
                                                        acceptance=dict(decision='accepted', **proof))):
            result = self.lifecycle('record', dict(data,attempt='a/1'))
            self.assertIn('Q99', result.stderr)

    def test_registered_pending_work_can_continue_after_a_completion_recheck(self):
        import worker_lifecycle as life
        db = self.registered()
        finished = life.get(db, 'a/1')
        finished['result'] = dict(status='completed')
        support.ticket_file(self.repo,'run/01',status='done')
        with db:
            life.save(db, finished)
        request = dict(self.request, assignments=[], launch=[], deferred={})
        self.plan(request)
        item = self.items[1]
        try:
            admitted = self.dispatch.check(self.card, item['attempt'], json.loads(Path(item['execution']).read_text()),
                                           item['packet'], item['worktree'], db=db, admitted=True)
        except ValueError as error:
            self.fail(f'An unchanged pending admission must continue after re-evaluation: {error}')
        self.assertEqual(admitted['assignment'], 'b')

    def test_failed_active_work_cannot_disappear_from_the_next_pass(self):
        import worker_lifecycle as life
        db = self.registered()
        request = dict(self.request, assignments=[], launch=[], deferred={})
        self.plan(request)
        failed = life.get(db, 'b/1')
        failed['result'] = dict(status='failed')
        with db:
            life.save(db, failed)
        with self.assertRaisesRegex(ValueError, 'ticket:b'):
            self.plan(request)


class RegistrationRouting(DispatchFixture, unittest.TestCase):
    def setUp(self):
        self.hits = []
        self.redirect = None
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                fixture.hits.append(self.path)
                if self.path == '/health' and fixture.redirect:
                    self.send_response(302)
                    self.send_header('Location', fixture.redirect)
                else:
                    self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        def listen():
            server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(thread.join)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            return f'127.0.0.1:{server.server_port}'

        self.allowed, self.denied = listen(), listen()
        super().setUp(**{'deny-hosts': f'[{self.denied}]'})

    def test_registration_rechecks_health_without_following_a_denied_redirect(self):
        config = self.repo / 'executors.json'
        config.write_text(json.dumps(dict(
            capacity={'sol': {'slots': 1, 'health': f'http://{self.allowed}/health'}},
            models={'sol': {'description': 'Local fixture', 'backend': 'sol', 'bindings': [{'runtime': 'pi', 'id': 'sol'}]}},
            transports={'pi': ['subagent']},
            agents={'builder': {'candidates': ['sol']}},
        )))
        item = self.items[0]
        env = dict(os.environ, HERDR_ENV='', ZLOOP_SESSION='', ZLOOP_PROFILE='', ZLOOP_NO_NETWORK='',
                   XDG_STATE_HOME=str(self.repo / '.scratch/state'), CODEX_HOME=str(self.repo / 'codex-home'),
                   no_proxy='*')
        routed = subprocess.run(
            [sys.executable, str(support.script('agent_models.py')), '--repo', str(self.repo),
             '--host', 'pi', '--job', 'ticket', '--candidate', 'sol', '--user-executors', str(config),
             '--dispatch-card', str(self.card), '--assignment-id', item['attempt'],
             '--assignment', item['packet'], '--worktree', item['worktree']],
            capture_output=True, text=True, env=env)
        self.assertEqual(routed.returncode, 0, routed.stderr)
        self.assertEqual(json.loads(routed.stdout)['candidate'], 'sol')
        self.assertEqual(self.hits, ['/health'])
        Path(item['execution']).write_text(routed.stdout)
        self.plan()

        self.redirect = f'http://{self.denied}/denied'
        with patch.dict(os.environ, {'no_proxy': '*'}):
            refused = self.lifecycle('record', self.registration(item))
            self.assertEqual(self.hits, ['/health', '/health'])
            self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
            self.assertIn('Backend sol is unhealthy: excluded-by-mandate', refused.stderr)

            self.redirect = None
            registered = self.lifecycle('record', self.registration(item))
            self.assertEqual(registered.returncode, 0, registered.stderr)
            self.assertEqual(json.loads(registered.stdout)['attempt'], item['attempt'])
            self.assertEqual(self.hits, ['/health', '/health', '/health'])


class ResolverReceipt(DispatchFixture, unittest.TestCase):
    def test_fresh_host_keeps_the_runs_original_session_routing_policy(self):
        import os
        import sys
        item = self.items[0]
        config = self.repo / 'session-policy.json'
        config.write_text(json.dumps(dict(
            models=dict(approved=dict(description='Session model',
                                      bindings=[dict(runtime='pi', id='approved-session-model')])),
            transports=dict(pi=['subagent']),
            agents=dict(builder=dict(model='approved')))))
        base = [sys.executable, '-B', str(support.SCRIPTS / 'agent_models.py'), '--repo', str(self.repo),
                '--host', 'pi', '--job', 'ticket',
                '--user-executors', str(self.repo / 'absent-executors')]
        env = dict(os.environ, ZLOOP_SESSION='fresh-host', HERDR_ENV='', ZLOOP_PROFILE='',
                   XDG_STATE_HOME=str(self.repo / 'state'), CODEX_HOME=str(self.repo / 'codex-home'))
        saved = subprocess.run(base + ['--session', 'host-1', '--save-session', str(config)],
                               capture_output=True, text=True, env=env)
        self.assertEqual(saved.returncode, 0, saved.stdout + saved.stderr)
        takeover_env = dict(support.without_host_sessions(), CODEX_SESSION_ID='fresh-host')
        before = self.card.read_bytes()
        with self.assertRaisesRegex(ValueError, 'cannot change grants, criteria or bound sessions'):
            self.control.transition(self.card, 'blocked', {'kind': 'host', 'reference': 'gate'}, 'blocked', 1,
                                    'change-binding', updates={'session': 'unknown-thread'})
        # A session the run does not bind cannot take it over with its own record, only through one the run binds.
        refused = self.takeover(takeover_env, 1, 'new-host', session='fresh-host')
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn('not bound to this run', refused.stderr)
        self.assertEqual(self.card.read_bytes(), before)
        resumed = self.takeover(takeover_env, 1, 'new-host')
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertIn('session: host-1, fresh-host\n', self.card.read_text())
        routed = subprocess.run(base + ['--dispatch-card', str(self.card), '--assignment-id', item['attempt'],
            '--assignment', item['packet'], '--worktree', item['worktree']], capture_output=True, text=True, env=env)
        self.assertEqual(routed.returncode, 0, routed.stdout + routed.stderr)
        result = json.loads(routed.stdout)
        self.assertEqual(result['settings'].get('model'), 'approved-session-model')
        self.assertEqual(result['session']['id'], 'host-1')

    def test_real_resolver_refuses_selection_required_then_emits_a_bound_allowed_route(self):
        import os
        import sys
        config = self.repo / '.zloop/executors.json'
        config.parent.mkdir()
        config.write_text(json.dumps({
            'models': {name: {'description': name, 'bindings': [{'runtime': 'pi', 'id': name}]}
                       for name in ('sol', 'sonnet')},
            'transports': {'pi': ['subagent']},
            'agents': {'builder': {'candidates': ['sol', 'sonnet']}}}))
        item = self.items[0]
        argv = [sys.executable, '-B', str(support.SCRIPTS / 'agent_models.py'), '--repo', str(self.repo),
                '--host', 'pi', '--job', 'ticket', '--dispatch-card', str(self.card),
                '--assignment-id', 'a/1', '--assignment', item['packet'], '--worktree', item['worktree'],
                '--user-executors', str(self.repo / 'absent-executors')]
        env = dict(os.environ, HERDR_ENV='', ZLOOP_SESSION='', ZLOOP_PROFILE='',
                   XDG_STATE_HOME=str(self.repo / 'state'), CODEX_HOME=str(self.repo / 'codex-home'))
        unresolved = subprocess.run(argv, capture_output=True, text=True, env=env)
        self.assertEqual(unresolved.returncode, 2, unresolved.stdout + unresolved.stderr)
        self.assertIn('selection_required', unresolved.stderr)
        valid = subprocess.run(argv + ['--candidate', 'sol'], capture_output=True, text=True, env=env)
        self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)
        execution = json.loads(valid.stdout)
        self.assertEqual(execution['settings']['model'], 'sol')
        self.assertEqual(execution['dispatch']['attempt'], 'a/1')
        self.assertEqual(execution['dispatch']['packet'], str(Path(item['packet']).resolve()))
        denied = subprocess.run(argv + ['--candidate', 'sol', '--model', 'outside'],
                                capture_output=True, text=True, env=env)
        self.assertEqual(denied.returncode, 2, denied.stdout + denied.stderr)


if __name__ == '__main__':
    unittest.main()

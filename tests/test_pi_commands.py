#!/usr/bin/env python3
"""Pi gets a /zloop:<skill> command for each skill the user types, completing the flags and modes its hint declares."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest

import support
from t3_intent_fixture import T3Read


class PiCommands(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node runs the Pi extension')
    def test_commands_hand_off_as_skill_commands_and_complete_the_hint(self):
        run = subprocess.run(['node', str(support.ROOT / 'tests/test_pi_commands.mjs')], capture_output=True, text=True,
                             timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn('Pi zloop commands: registered, hand off as /skill:, complete the hinted flags and modes: ok',
                      run.stdout)

    @unittest.skipUnless(shutil.which('node'), 'Node runs the Pi extension')
    def test_take_over_binds_the_session_that_settles(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            repo = root / '.scratch/checkout'
            repo.mkdir(parents=True)
            subprocess.run(['git', 'init', '-q', repo], check=True)
            path = support.run_card(repo / '.scratch/run/autopilot.md', session='old, host-1', phase='refine',
                                    **{'intent-thread': 'host-1', 'dispatch-effort': 'medium', 'review-effort': 'low'})
            original = path.read_text()
            env = dict(support.without_host_sessions(), XDG_STATE_HOME=str(root / 'state'), PI_SESSION_ID='stale')
            for name in ('PI_SUBAGENT_CHILD', 'ZLOOP_YIELD_HOOK'):
                env.pop(name, None)
            host = T3Read(self, root, env)
            preview = subprocess.run(host.command(support.script('autopilot_card.py'), 'take-over', path),
                                     env=dict(env, PI_SESSION_ID='current'), capture_output=True, text=True)
            host.accept(preview, 'autopilot --take-over')
            words = host.answer['items'][0]['text']
            # Route only the adapter's take-over through the loopback fixture. Stop uses the real interpreter.
            python = root / 'python3'
            command = shlex.join(host.command(support.script('pi_take_over.py'))[:-1])
            python.write_text(f'#!/bin/sh\ncase "$1" in */pi_take_over.py) exec {command} "$@";; esac\n'
                              f'exec {shlex.quote(shutil.which("python3"))} "$@"\n')
            python.chmod(0o700)
            env['PATH'] = str(root) + os.pathsep + env['PATH']

            def turn(prompt, cwd=root):
                result = subprocess.run(['node', str(support.ROOT / 'tests/pi_take_over.mjs'), prompt],
                                        cwd=cwd, env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                return json.loads(result.stdout)

            host.readback(host.item('/zloop:' + words))
            host.answer['recentRuns'][0]['requestedAt'] = '2000-01-01T00:00:00+00:00'
            self.assertIn('waiting-on-user', turn('/zloop:' + words)['message'])
            self.assertEqual(path.read_text(), original)

            host.readback(host.item(words))
            other = path.parents[1] / 'other/autopilot.md'
            other.parent.mkdir()
            other.write_text(original)
            refusal = turn(words)['message']
            self.assertIn('Found 2 legacy cards bound to this T3 thread', refusal)
            self.assertIn(str(path), refusal)
            self.assertIn(str(other), refusal)
            self.assertEqual(path.read_text(), original)
            self.assertEqual(other.read_text(), original)
            other.unlink()

            for prefix in ('/zloop:', '$', ''):
                path.write_text(original)
                prompt = prefix + words
                if prefix == '/zloop:':
                    prompt = '<skill name="autopilot" location="SKILL.md">body</skill>\n\n' + words.split(' ', 1)[1]
                if prefix == '$':
                    prompt += '\n\n<skill name="autopilot" location="SKILL.md">body</skill>'
                for invalid in (host.item(prefix + words, source='mcp'), host.item(prefix + words + ' extra'),
                                host.item(prefix + words[:-1] + ('0' if words[-1] != '0' else '1'))):
                    host.readback(invalid)
                    refused = turn(prompt)
                    self.assertIn('waiting-on-user', refused['message'])
                    self.assertFalse(refused['hold'])
                    self.assertEqual(path.read_text(), original)
                host.readback(host.item(prefix + words, source='mobile'))
                taken = turn(prompt)
                self.assertIn('Take-over completed', taken['message'])
                self.assertIn('session: current, host-1', path.read_text())
                self.assertIn('take-over-item: fixture-item', path.read_text())
                self.assertTrue(taken['hold'])
                self.assertIn(str(path), taken['reason'])
                self.assertIn('waiting-on-user', turn(prompt)['message'])

            # A Pi session started inside the checkout takes over the same card.
            path.write_text(original)
            host.readback(host.item(words, source='web'))
            self.assertIn('Take-over completed', turn(words, cwd=repo)['message'])
            self.assertIn('session: current, host-1', path.read_text())

    def test_the_gate_takes_a_prefixed_take_over_only_from_the_pi_session(self):
        # Rule: the `$` and `/zloop:` forms of the take-over words pass the intent gate only when the gate runs with the
        # Pi session exported; any other host session needs the exact words.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = support.run_card(root / '.scratch/run/autopilot.md', session='old', phase='refine',
                                    **{'intent-thread': 'host-1', 'dispatch-effort': 'medium', 'review-effort': 'low'})
            original = path.read_text()
            env = dict(support.without_host_sessions(), XDG_STATE_HOME=str(root / 'state'))
            host = T3Read(self, root, env)
            outcomes = []
            for exported, prefix in (('CODEX_SESSION_ID', '$'), ('CODEX_SESSION_ID', '/zloop:'),
                                     ('CODEX_SESSION_ID', ''), ('PI_SESSION_ID', '$'), ('PI_SESSION_ID', '/zloop:')):
                path.write_text(original)
                host.readback(host.item('autopilot --take-over'))  # The typed command, before its challenge.
                gate = dict(env, **{exported: 'current'})
                take_over = host.command(support.script('autopilot_card.py'), 'take-over', path)
                host.accept(subprocess.run(take_over, env=gate, capture_output=True, text=True),
                            'autopilot --take-over')
                words = host.answer['items'][0]['text']
                host.readback(host.item(prefix + words, source='web'))
                result = subprocess.run(take_over, env=gate, capture_output=True, text=True)
                outcomes.append((result.returncode, 'session: current' in path.read_text()))
            self.assertEqual(outcomes, [(2, False), (2, False), (0, True), (0, True), (0, True)])


if __name__ == '__main__':
    unittest.main()

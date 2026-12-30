#!/usr/bin/env python3
"""Taking over an autopilot run card ends the old run's merge grant and keeps its terminal state as history."""
import datetime
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import support
from t3_intent_fixture import T3Read

COMMAND = support.script('autopilot_card.py')
card = support.load_script('autopilot_card.py', 'autopilot_card')
life = support.load_script('worker_lifecycle.py', 'worker_lifecycle')
CARD = """# run — autopilot run card

## Goal
Ship it.

## State
confirmed: 2026-10-25 "go"
session: host-1
intent-thread: host-1
auto-merge: yes
dispatch-effort: low
review-effort: xhigh
phase: pr
terminal: merged
history: waiting-on-user 2026-10-24
evidence: abc123
resume: `autopilot --take-over`
"""


class TakeOver(unittest.TestCase):
    def test_a_repeated_state_key_reads_the_first_line_that_the_writer_edits(self):
        text = '## State\nterminal: delivered\nterminal: blocked\n'
        self.assertEqual(card.field(text, 'terminal'), 'delivered')
        cleared = card.set_field(text, 'terminal', '')
        self.assertEqual(cleared, '## State\nterminal:\nterminal: blocked\n')
        self.assertEqual(card.field(cleared, 'terminal'), '')

    def take_over(self, *flags, card=CARD, sessions=None, code=0, error=None):
        """Take over a copy of `card` from only `sessions` (default: Pi host-2), expecting `code` and optional `error`."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'autopilot.md'
        path.write_text(card)
        env = support.without_host_sessions()
        env.update({'PI_SESSION_ID': 'host-2'} if sessions is None else sessions)
        for name in ('T3CODE_THREAD_ID', 'T3_MCP_URL', 'T3_MCP_BEARER_TOKEN'):
            env.pop(name, None)
        args = ('take-over', str(path), *flags)
        host = T3Read(self, Path(tmp.name), env) if code == 0 else None

        def run():
            command = host.command(COMMAND, *args) if host else [sys.executable, '-B', str(COMMAND), *args]
            return subprocess.run(command, capture_output=True, text=True, timeout=20, env=env)

        if host:
            host.readback(host.item(' '.join(['autopilot --take-over', *flags])))
        result = run()
        self.assertEqual(result.returncode, code, result.stderr)
        if error is not None:
            self.assertIn(error, result.stderr)
        return '\n'.join(line for line in path.read_text().split('\n') if not line.startswith('take-over-item:'))

    def test_legacy_narrow_timed_resume_and_timer_clear(self):
        # Rule: `take-over --timed` needs no grant or command, only a waiting allowance pause in a bound session.
        paused = (CARD.replace('terminal: merged', 'terminal: paused-allowance')
                  .replace('resume:', 'mode: assume\ntimer: job-1\nresume:'))
        bound = {'PI_SESSION_ID': 'host-1'}
        today = datetime.date.today().isoformat()

        def timed(card, *flags, sessions=bound, code=0, error=None):
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            path = Path(tmp.name) / 'autopilot.md'
            path.write_text(card)
            env = support.without_host_sessions()
            env.pop('T3CODE_THREAD_ID', None)
            env.update(sessions)
            result = subprocess.run([sys.executable, '-B', str(COMMAND), 'take-over', str(path), '--timed', *flags],
                                    capture_output=True, text=True, timeout=20, env=env)
            self.assertEqual(result.returncode, code, result.stderr)
            if error is not None:
                self.assertIn(error, result.stderr)
                self.assertEqual(path.read_text(), card)
            return path.read_text()

        self.assertEqual(timed(paused), paused.replace('auto-merge: yes', 'auto-merge: no')
                         .replace('terminal: paused-allowance', 'terminal:').replace('timer: job-1', 'timer:')
                         .replace('history: waiting-on-user 2026-10-24',
                                  f'history: waiting-on-user 2026-10-24; paused-allowance {today}'))
        for terminal in ('paused-by-user', 'waiting-on-user', 'blocked', 'delivered', 'merged', ''):
            timed(paused.replace('terminal: paused-allowance', f'terminal: {terminal}'.rstrip()), code=2,
                  error='not paused-allowance')
        timed(paused.replace('timer: job-1', 'timer:'), code=2, error='no `timer:`')
        timed(paused, sessions={'PI_SESSION_ID': 'host-2'}, code=2, error='does not bind')
        for flags in (('--auto-merge',), ('--effort', 'high'), ('--review-effort', 'low'), ('--merge-base', 'main')):
            timed(paused, *flags, code=2, error='--timed takes no')
        self.assertIn('\ntimer:\n', self.take_over(card=paused))  # An ordinary take-over drops the timer too.

    def test_legacy_take_over_refuses_a_new_merge_grant_and_preserves_history(self):
        self.assertEqual(self.take_over('--auto-merge', code=2, error='requires a managed run'), CARD)
        today = datetime.date.today().isoformat()
        self.assertEqual(self.take_over(), CARD.replace('auto-merge: yes', 'auto-merge: no')
                         .replace('session: host-1', 'session: host-2, host-1')
                         .replace('terminal: merged', 'terminal:')
                         .replace('history: waiting-on-user 2026-10-24',
                                  f'history: waiting-on-user 2026-10-24; merged {today}'))

    def typed_take_over(self, text, *flags, written_after=False, **item):
        """Take over a copy of CARD from Pi session host-2 in T3, whose current turn a message `text` started (with
        `item`'s fields); with `written_after` the card last changed after that turn was requested. Returns the result, the
        card's text without its take-over item, and that item."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'autopilot.md'
        path.write_text(CARD)
        env = support.without_host_sessions()
        env['PI_SESSION_ID'] = 'host-2'
        host = T3Read(self, Path(tmp.name), env)
        host.readback(host.item(text, **{'source': 'mobile', 'item': 'typed-take-over', **item}))
        if written_after:
            later = time.time() + 60
            os.utime(path, (later, later))
        result = subprocess.run(host.command(COMMAND, 'take-over', str(path), *flags), env=env,
                                capture_output=True, text=True, timeout=20)
        lines = path.read_text().split('\n')
        items = [line for line in lines if line.startswith('take-over-item:')]
        return result, '\n'.join(line for line in lines if line not in items), items

    def test_in_t3_the_take_over_a_person_types_in_the_app_takes_the_run_over_without_a_code(self):
        # Rule: where the session holds T3's credential, the user's typed take-over that started the current T3 turn,
        # sent from the T3 app after the card last changed, takes a legacy run over; its instructions may follow.
        result, text, items = self.typed_take_over('$autopilot --take-over Make the simulator smoother')
        self.assertEqual(result.returncode, 0, result.stderr)
        today = datetime.date.today().isoformat()
        self.assertEqual(text, CARD.replace('auto-merge: yes', 'auto-merge: no')
                         .replace('session: host-1', 'session: host-2, host-1')
                         .replace('terminal: merged', 'terminal:')
                         .replace('history: waiting-on-user 2026-10-24',
                                  f'history: waiting-on-user 2026-10-24; merged {today}'))
        self.assertEqual(items, ['take-over-item: typed-take-over'])

    def test_in_t3_no_other_message_takes_the_run_over_and_no_code_is_offered(self):
        # Rule: a message an agent or a tool sent, a text that is no take-over, or a take-over typed before the card last
        # changed takes nothing over; the user is asked to type the command, never to paste a code.
        person = 'a person did not start the current T3 turn from the T3 app with that command'
        for text, item, written_after, reason in (
                ('$autopilot --take-over', dict(source='mcp', author='agent'), False, person),
                ('$autopilot --take-over', dict(source='provider'), False, person),
                ('$autopilot make the simulator smoother', {}, False, person),
                ('autopilot --take-over is how the run comes back', {}, False, person),
                ('$autopilot --take-over', {}, True, "the command came before the card's last change")):
            with self.subTest(text=text, item=item, written_after=written_after):
                result, card_text, items = self.typed_take_over(text, written_after=written_after, **item)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stderr, f'waiting-on-user: the typed command could not be traced to a person '
                                                f'in T3 ({reason}). The user types it in the bound T3 conversation\n')
                self.assertEqual((card_text, items), (CARD, []))

    def test_an_interrupted_take_over_leaves_the_card_whole(self):
        # Rule: the card holds the unfinished run at stop; a write cut short must not leave it empty.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'autopilot.md'
        path.write_text(CARD)
        env = support.without_host_sessions()
        env['PI_SESSION_ID'] = 'host-2'
        host = T3Read(self, Path(tmp.name), env)
        argv = ['autopilot_card.py', 'take-over', str(path)]
        host.readback(host.item('autopilot --take-over'))
        with (host.trust(), patch.object(sys, 'argv', argv), patch.dict(os.environ, env, clear=True),
              patch('os.replace', side_effect=OSError('interrupted')), self.assertRaises(OSError)):
            card.main()
        self.assertEqual(path.read_text(), CARD)
        self.assertFalse(list(path.parent.glob('*.tmp')))

    def test_a_goal_that_quotes_state_lines_is_left_alone(self):
        # Rule: the State section is the card's state; the same words in the Goal are prose, never edited.
        example = ('Ship it. A take-over sets:\n```\nterminal: merged\nhistory: none\nauto-merge: yes\n'
                   'dispatch-effort: low\nreview-effort: high\n```\n')
        goal = CARD.replace('Ship it.\n', example)
        text = self.take_over(card=goal)
        self.assertEqual(text.split('## State')[0], goal.split('## State')[0])
        self.assertIn('\nauto-merge: no\n', text.split('## State')[1])

    def test_a_card_with_state_lines_only_outside_the_state_section_is_refused(self):
        # Rule: a line the State section lacks is not found in the Goal either.
        without = CARD.replace('## State', '## Notes')
        self.assertEqual(self.take_over(card=without, code=1, error='## State'), without)

    def test_a_split_flag_changes_the_level_of_its_own_step(self):
        # Rule: a take-over may set one step's level from its split flag.
        text = self.take_over('--review-effort', 'max')
        self.assertIn('dispatch-effort: low\n', text)
        self.assertIn('review-effort: max\n', text)

    def test_effort_sets_both_levels(self):
        # Rule: `--effort` sets the dispatch and the review levels together.
        text = self.take_over('--effort', 'high')
        self.assertIn('dispatch-effort: high\n', text)
        self.assertIn('review-effort: high\n', text)

    def test_a_split_flag_overrides_effort_for_its_step(self):
        # Rule: the split flag wins over `--effort` for its own step and leaves the other at it.
        text = self.take_over('--effort', 'xhigh', '--dispatch-effort', 'low')
        self.assertIn('dispatch-effort: low\n', text)
        self.assertIn('review-effort: xhigh\n', text)

    def test_the_level_flags_are_the_ones_the_user_typed(self):
        # Rule: a take-over proven by the user's typed command sets the levels that command gave, no others.
        for typed, flags, accepted in (('--effort high', ('--effort', 'high'), True),
                                       ('--effort high', ('--dispatch-effort', 'high', '--review-effort', 'high'), True),
                                       ('--effort high', ('--effort', 'low'), False),
                                       ('--effort high', (), False),
                                       ('', ('--review-effort', 'low'), False)):
            result, text, items = self.typed_take_over(f'autopilot --take-over {typed}'.strip(), *flags)
            self.assertEqual(result.returncode, 0 if accepted else 2, f'{typed} {flags} {result.stderr}')
            if accepted:
                self.assertIn('\ndispatch-effort: high\n', text)
            else:
                self.assertEqual((text, items), (CARD, []), f'{typed} {flags}')

    def test_a_card_level_line_that_is_not_a_level_is_refused(self):
        # Rule: both card level lines must hold one of the five levels, blank or misspelled alike.
        lines = {'dispatch-effort': ('dispatch-effort: low', 'dispatch-effort:'),
                 'review-effort': ('review-effort: xhigh', 'review-effort: hgih')}
        for key, (current, broken) in lines.items():
            with self.subTest(line=broken):
                card = CARD.replace(current, broken)
                self.assertEqual(self.take_over(card=card, code=1, error=key), card)

    def test_a_level_outside_the_five_is_refused_and_changes_nothing(self):
        # Rule: only low, medium, high, xhigh and max are levels; anything else fails without touching the card.
        self.assertEqual(self.take_over('--effort', 'ultra', code=2, error='ultra'), CARD)

    def test_a_card_without_the_level_lines_is_refused(self):
        # Rule: a card always records both levels, so one without those lines has no reader here.
        without = CARD.replace('dispatch-effort: low\n', '').replace('review-effort: xhigh\n', '')
        self.assertEqual(self.take_over(card=without, code=1, error='dispatch-effort'), without)

    def test_a_card_that_never_ended_keeps_its_history_and_clears_its_merge_grant(self):
        open_card = CARD.replace('terminal: merged', 'terminal:').replace('history: waiting-on-user 2026-10-24', 'history:')
        text = self.take_over(card=open_card)
        self.assertEqual(text, open_card.replace('auto-merge: yes', 'auto-merge: no').replace('session: host-1',
                                                                                             'session: host-2, host-1'))

    def test_a_first_ended_state_starts_the_history(self):
        today = datetime.date.today().isoformat()
        first = CARD.replace('history: waiting-on-user 2026-10-24', 'history: <earlier terminal states>')
        self.assertIn(f'history: merged {today}\n', self.take_over(card=first))

    def test_a_take_over_from_a_shell_with_no_host_session_is_refused(self):
        # Rule: a run nobody can tie to a session has no panel and no stop hold.
        self.assertEqual(self.take_over(sessions={}, code=2, error='no host session ID is exported here'), CARD)

    def assert_missing_host(self, **sessions):
        # Rule: a take-over names the current host session; a shell that exports only the T3 thread is refused
        # rather than writing a card no host session can be held by.
        env = support.without_host_sessions()
        env.update(sessions, T3CODE_THREAD_ID='host-1')
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'autopilot.md'
        path.write_text(CARD)
        host = T3Read(self, Path(tmp.name), env)
        result = subprocess.run(host.command(COMMAND, 'take-over', str(path)), capture_output=True, text=True,
                                timeout=20, env=env)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('no host session ID is exported here', result.stderr)
        self.assertEqual(path.read_text(), CARD)

    def test_a_take_over_without_a_host_session_fails_instead_of_writing_only_the_thread(self):
        self.assert_missing_host()

    def test_a_take_over_drops_placeholder_host_sessions(self):
        for value in ('unknown', '   '):
            with self.subTest(value=value):
                self.assert_missing_host(PI_SESSION_ID=value)
                text = self.take_over(sessions={'PI_SESSION_ID': value, 'CODEX_SESSION_ID': 'codex-2'})
                self.assertIn('\nsession: codex-2, host-1\n', text)

    def test_a_take_over_replaces_a_stale_host_session_with_the_current_one(self):
        # Rule: the card names the host session that runs the take-over, not the one that confirmed it earlier.
        stale = CARD.replace('session: host-1', 'session: 01a27d37, host-1')
        text = self.take_over(card=stale, sessions={'PI_SESSION_ID': '01a27e39'})
        self.assertIn('\nsession: 01a27e39, host-1\n', text)
        self.assertNotIn('01a27d37', text)

    def test_a_take_over_names_each_host_session_and_refuses_a_card_without_a_session_line(self):
        # Rule: a take-over names every host session the shell exports, a host started from another host's shell being
        # both, and refuses a card with no `session:` line.
        text = self.take_over(sessions={'CLAUDE_CODE_SESSION_ID': 'claude-1', 'CODEX_SESSION_ID': 'codex-2'})
        self.assertIn('\nsession: claude-1, codex-2, host-1\n', text)
        without = CARD.replace('session: host-1\n', '')
        self.assertEqual(self.take_over(card=without, code=1), without)

    def native_take_over(self, *commands, card=CARD, session='claude-1', thread=None, age=60, code=0, flags=None,
                         moment=None, extra=()):
        """Take over a copy of `card`, last changed `age` seconds ago, from Claude session `session` holding no T3
        credential, hosted by T3 conversation `thread` if given, passing its record in which the user typed each of
        `commands` just now, in order. `moment` is instead the one time, in whole seconds, of both the card's last
        change and the typing. `flags` replaces the `--native <record> --runtime claude` arguments, `extra` follows them. Returns the
        card's text after it and what it printed to stderr."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'autopilot.md'
        path.write_text(card)
        changed = moment or datetime.datetime.now().timestamp() - age
        os.utime(path, (changed, changed))
        typed = datetime.datetime.fromtimestamp(moment, datetime.timezone.utc) if moment else \
            datetime.datetime.now(datetime.timezone.utc)
        stamp = typed.isoformat()
        record = Path(tmp.name) / 'claude.jsonl'
        record.write_text(''.join(json.dumps({'type': 'user', 'sessionId': session, 'timestamp': stamp,
                                              'message': {'role': 'user', 'content': command}}) + '\n'
                                  for command in commands))
        env = support.without_host_sessions()
        env['CLAUDE_CODE_SESSION_ID'] = session
        for name in ('T3CODE_THREAD_ID', 'T3_MCP_URL', 'T3_MCP_BEARER_TOKEN'):
            env.pop(name, None)
        if thread:
            env['T3CODE_THREAD_ID'] = thread
        flags = ('--native', str(record), '--runtime', 'claude') if flags is None else flags
        result = subprocess.run([sys.executable, '-B', str(COMMAND), 'take-over', str(path), *flags, *extra],
                                capture_output=True, text=True, timeout=20, env=env)
        self.assertEqual(result.returncode, code, result.stderr)
        return path.read_text(), result.stderr

    def test_without_a_t3_credential_the_typed_take_over_in_the_sessions_record_takes_a_legacy_card_over(self):
        # Rule: where T3 cannot say who sent a message, the take-over the user typed in a session the card binds,
        # after the card last changed, is the proof; the card then names the host session that runs it.
        today = datetime.date.today().isoformat()
        typed = ('<command-message>zloop:autopilot</command-message>\n<command-name>/zloop:autopilot</command-name>\n'
                 '<command-args>--take-over</command-args>')
        text, _ = self.native_take_over('fix the typo', typed, session='host-1')
        taken, item = text.rsplit('take-over-item: ', 1)
        self.assertEqual(taken, CARD.replace('auto-merge: yes', 'auto-merge: no').replace('terminal: merged', 'terminal:')
                         .replace('history: waiting-on-user 2026-10-24',
                                  f'history: waiting-on-user 2026-10-24; merged {today}'))
        self.assertRegex(item, r'\Anative:[0-9a-f]{64}\n\Z')
        # A new host session in the T3 conversation the card binds takes it over and replaces the old one.
        text, _ = self.native_take_over('/zloop:autopilot --take-over', thread='host-1')
        self.assertIn('\nsession: claude-1, host-1\n', text)

    def test_the_level_flags_are_the_ones_the_sessions_record_shows_typed(self):
        # Rule: a take-over proven by the session's record sets the levels the typed command gave, no others.
        for typed, flags, accepted in (('--effort high', ('--effort', 'high'), True),
                                       ('--effort high', ('--effort', 'low'), False),
                                       ('--effort high', (), False),
                                       ('', ('--review-effort', 'low'), False)):
            with self.subTest(typed=typed, flags=flags):
                text, error = self.native_take_over(f'/zloop:autopilot --take-over {typed}'.strip(), thread='host-1',
                                                    code=0 if accepted else 2, extra=flags)
                if accepted:
                    self.assertIn('\ndispatch-effort: high\nreview-effort: high\n', text)
                else:
                    self.assertEqual(text, CARD)
                    self.assertIn("the level flags passed here are not the typed command's", error)

    def test_a_take_over_nobody_typed_here_after_the_card_changed_takes_nothing_over(self):
        # Rule: the latest autopilot command the user typed in a bound session decides, and only one typed after
        # the card last changed; anything else leaves the card as it was, waiting on the user with no code to paste.
        take_over = '/zloop:autopilot --take-over'
        for name, commands, options, reason in (
                ('never typed', ('continue the run',), {'thread': 'host-1'},
                 'No recent explicit user command --take-over in the bound native record'),
                ('a later command starts another run', (take_over, '/zloop:autopilot fix the typo'), {'thread': 'host-1'},
                 'No recent explicit user command --take-over in the bound native record'),
                ('typed before the card changed', (take_over,), {'thread': 'host-1', 'age': -60},
                 'No recent explicit user command --take-over in the bound native record'),
                ('typed the moment the card changed', (take_over,), {'thread': 'host-1', 'moment': 1797000000},
                 'No recent explicit user command --take-over in the bound native record'),
                ('a later command grants a merge without taking over',
                 (take_over, '/zloop:autopilot fix the typo --auto-merge'), {'thread': 'host-1'},
                 'the latest typed autopilot command does not take a run over'),
                ('a session the card does not bind', (take_over,), {},
                 'neither this session nor its T3 conversation is one the card binds; confirm a fresh run card here'),
                ('no record passed', (take_over,), {'thread': 'host-1', 'flags': ()},
                 'this session holds no T3 credential, so its own conversation record is the proof: pass it as '
                 '--native with its --runtime')):
            with self.subTest(name):
                text, error = self.native_take_over(*commands, code=2, **options)
                self.assertEqual(text, CARD)
                self.assertIn(f'waiting-on-user: human intent for take-over: {reason}. To pass, the user types '
                              '`autopilot --take-over` in this session', error)
                self.assertNotIn('zloop-intent', error)


DRAFT = """# run — autopilot run card

## Goal
Ship it. The user wrote:
session: theirs, quoted, not this card's

## Acceptance criteria
- [ ] Given x, then y.
      Verify (agent): read it

## State
confirmed: no
session: <each host session ID this shell exports, comma-separated; `confirm` and `take-over` rewrite it>
auto-merge: no
mode: full
board: local
dispatch-effort: medium
review-effort: high
phase: refine
terminal:
history:
evidence:
timer:
resume: `autopilot --take-over`
"""
UNNAMED = 'session: <each host session ID this shell exports, comma-separated; `confirm` and `take-over` rewrite it>'
OK_PROBE = 'publish-probe: ok 2026-11-27T09:00:00Z acme/widgets'



class Confirm(unittest.TestCase):
    def test_external_reviewer_intake_requires_evidence_outside_the_review_pool(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / '.zloop').mkdir()
            route = {'models': {'opus': {'description': 'Reviewer', 'roles': ['reviewer'],
                                         'bindings': [{'runtime': 'codex', 'id': 'test/opus'}]}},
                     'transports': {'codex': ['subagent']}}
            config = repo / '.zloop/executors.json'
            config.write_text(json.dumps(route))

            def intake(name, *args):
                return subprocess.run([sys.executable, str(COMMAND.with_name('reviewer_intake.py')),
                                       '--repo', tmp, '--host', 'codex', name, *args],
                                      env=dict(support.isolated_env(repo), HOME=tmp, ZLOOP_SESSION=''),
                                      text=True, capture_output=True)

            evidence = 'Written verdict on the exact head SHA'
            external = intake('Heimdallr', '--evidence', evidence)
            self.assertEqual(external.returncode, 0, external.stderr)
            self.assertIn('External reviewer: Heimdallr', external.stdout)
            self.assertIn(evidence, external.stdout)
            refused = intake('Heimdallr')
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn('--evidence', refused.stderr)
            self.assertIn('candidate: opus', intake('opus').stdout)
            route['jobs'] = {'diff-review': {'model': 'opus'}}
            config.write_text(json.dumps(route))
            self.assertIn('pin: opus', intake('opus').stdout)

            route['models']['opus']['bindings'][0]['runtime'] = 'pi'
            route['transports'] = {'pi': ['subagent']}
            config.write_text(json.dumps(route))
            external = intake('Heimdallr', '--evidence', evidence)
            self.assertEqual(external.returncode, 0, external.stderr)
            self.assertIn('External reviewer: Heimdallr', external.stdout)
            self.assertIn(evidence, external.stdout)
            self.assertNotEqual(intake('Heimdallr').returncode, 0)
            self.assertNotEqual(intake('opus', '--evidence', evidence).returncode, 0)
            config.write_text('{')
            self.assertNotEqual(intake('Heimdallr', '--evidence', evidence).returncode, 0)

    def confirm(self, *args, card=DRAFT, sessions=None, code=0, scratch=None):
        """Run `confirm` on a copy of `card` at `.scratch/run/autopilot.md`, beside the files `scratch` maps from their
        path under `.scratch` to their text, from a shell exporting only `sessions` (a SESSIONS name to its value); the
        card's text after it, and what it printed to stderr."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / '.scratch/run/autopilot.md'
        path.parent.mkdir(parents=True)
        path.write_text(card)
        for name, text in (scratch or {}).items():
            (Path(tmp.name) / '.scratch' / name).write_text(text)
        env = support.without_host_sessions()
        env.update(sessions or {})
        for name in ('T3CODE_THREAD_ID', 'T3_MCP_URL', 'T3_MCP_BEARER_TOKEN'):
            env.pop(name, None)
        host = None
        args_with_card = ('confirm', str(path), *args)

        def run():
            command = host.command(COMMAND, *args_with_card) if host else [sys.executable, '-B', str(COMMAND), *args_with_card]
            return subprocess.run(command, capture_output=True, text=True, timeout=20, env=env)

        if code == 0 and 'mode: full' in card and 'relayed(' not in (card + ' '.join(args)):
            thread = next(iter(sessions.values()))
            host = T3Read(self, Path(tmp.name), env, thread)
            host.accept(run(), ' '.join(args[args.index('--words') + 1].split()))
        result = run()
        self.assertEqual(result.returncode, code, result.stderr)
        return path.read_text(), result.stderr

    def test_full_confirmation_records_the_verified_provenance_words_and_host_sessions(self):
        # Rule: confirming records the host session, so the panel and the stop hold find the run.
        today = datetime.date.today().isoformat()
        confirmed = DRAFT.replace('confirmed: no', f'confirmed: {today} "go ahead, inline"\nconfirmed-by: human')
        text, _ = self.confirm('--words', 'go ahead, inline', sessions={'PI_SESSION_ID': 'pi-1'})
        self.assertEqual(text, confirmed.replace(UNNAMED, 'session: pi-1')
                         + 'confirmation-item: fixture-item-1\nintent-thread: pi-1\n')
        # A host started from another host's shell exports both, and the stop hook counts each.
        text, _ = self.confirm('--words', 'go ahead, inline',
                               sessions={'CODEX_SESSION_ID': 'codex-2', 'CLAUDE_CODE_SESSION_ID': 'claude-1'})
        self.assertEqual(text, confirmed.replace(UNNAMED, 'session: claude-1, codex-2')
                         + 'confirmation-item: fixture-item-1\nintent-thread: codex-2\n')
        # Rule: the words are recorded on one line, so they cannot write a State line of their own.
        text, _ = self.confirm('--words', 'go ahead,\n\nsession: mine\u2028  inline', sessions={'PI_SESSION_ID': 'pi-1'})
        self.assertEqual(text, DRAFT.replace('confirmed: no', f'confirmed: {today} "go ahead, session: mine inline"\nconfirmed-by: human')
                         .replace(UNNAMED, 'session: pi-1') + 'confirmation-item: fixture-item-1\nintent-thread: pi-1\n')

    def native_confirm(self, words, *rows, card=DRAFT, sessions=None, age=60, code=0, flags=None, thread=None,
                       record=None):
        """Run `confirm --words <words>` from a shell that holds no T3 credential and exports `sessions` (default:
        Claude session claude-1), on a copy of `card` last changed `age` seconds ago, passing a Claude record of
        session claude-1 that holds `rows`: each a user message's text typed just now, or a whole row. `record` is
        instead another host's record, as (runtime, text). `flags` replaces the `--native <record> --runtime <host>`
        arguments; `thread` is the T3 conversation hosting the shell.
        Returns the card's text after it, what it printed to stderr and the card's path."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / '.scratch/run/autopilot.md'
        path.parent.mkdir(parents=True)
        path.write_text(card)
        changed = datetime.datetime.now().timestamp() - age
        os.utime(path, (changed, changed))
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
        runtime, written = record or ('claude', ''.join(json.dumps(
            row if isinstance(row, dict) else {'type': 'user', 'sessionId': 'claude-1', 'timestamp': stamp,
                                               'uuid': f'row-{index}', 'message': {'role': 'user', 'content': row}})
            + '\n' for index, row in enumerate(rows)))
        record = Path(tmp.name) / 'record'
        record.write_text(written)
        env = support.without_host_sessions()
        env.update({'CLAUDE_CODE_SESSION_ID': 'claude-1'} if sessions is None else sessions)
        for name in ('T3CODE_THREAD_ID', 'T3_MCP_URL', 'T3_MCP_BEARER_TOKEN'):
            env.pop(name, None)
        if thread is not None:
            env['T3CODE_THREAD_ID'] = thread
        flags = ('--native', str(record), '--runtime', runtime) if flags is None else flags
        result = subprocess.run([sys.executable, '-B', str(COMMAND), 'confirm', str(path), '--words', words, *flags],
                                capture_output=True, text=True, timeout=20, env=env)
        self.assertEqual(result.returncode, code, result.stderr)
        return path.read_text(), result.stderr, path

    def test_without_a_t3_credential_the_users_own_message_in_the_sessions_record_confirms_a_full_card(self):
        # Rule: where T3 cannot say who sent a message, the session's own conversation record is the proof: a user
        # message equal to the words, typed after the card last changed, confirms the card with nothing pasted.
        today = datetime.date.today().isoformat()
        text, _, path = self.native_confirm('Confirm the card', 'draft the card', 'Confirm the\n  card')
        confirmed, item = text.rsplit('confirmation-item: ', 1)
        self.assertEqual(confirmed, DRAFT.replace('confirmed: no', f'confirmed: {today} "Confirm the card"\nconfirmed-by: human')
                         .replace(UNNAMED, 'session: claude-1'))
        self.assertRegex(item, r'\Anative:[0-9a-f]{64}\n\Z')
        # Outside a T3 conversation the card binds none, so no local receipt claims one.
        self.assertFalse(path.with_name('local-confirmation.json').exists())
        # A host that records who wrote each row marks the user's typing as a human's: that is theirs.
        typed = {'type': 'user', 'sessionId': 'claude-1', 'origin': {'kind': 'human'},
                 'timestamp': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                 'message': {'role': 'user', 'content': 'Confirm the card'}}
        self.assertIn('\nconfirmed-by: human\n', self.native_confirm('Confirm the card', typed)[0])

    def test_a_message_that_is_not_the_users_own_newer_than_the_card_confirms_nothing(self):
        # Rule: only the user's own message counts, exactly the words and typed after the card last changed; anything
        # else leaves the card unconfirmed and is refused as waiting on the user, with no code to paste. What the
        # host or T3 marks as not typed by the user is not theirs, even quoted whole as the words.
        said = 'Confirm the card'
        row = {'type': 'user', 'sessionId': 'claude-1', 'timestamp': datetime.datetime.now(datetime.timezone.utc).isoformat(),
               'message': {'role': 'user', 'content': said}}
        agent = '[T3 Code: the agent in T3 thread "mcp:1" sent this message, not the user.]\n\nConfirm the card'
        tool = "[T3 Code: this message came through T3 Code's tools, not from the user typing in this chat.]\n\nConfirm the card"
        never = 'no message the user typed in this session is exactly those words'
        hosts = 'CLAUDE_CODE_SESSION_ID, CODEX_SESSION_ID, PI_SESSION_ID, OPENCODE_SESSION_ID, ANTIGRAVITY_CONVERSATION_ID'
        needs = 'this session holds no T3 credential, so its own conversation record is the proof: pass it as --native with its --runtime'
        for name, words, rows, options, reason in (
                ('other words', said, ('draft the card', 'Confirm the card, but first rename it'), {}, never),
                ("a message T3 delivered for an agent", agent, (agent,), {}, never),
                ("a message T3 delivered for a tool", tool, (tool,), {}, never),
                ("a delivered message after the host's own text", '<system-reminder>note</system-reminder> ' + agent,
                 ('<system-reminder>note</system-reminder>\n' + agent,), {}, never),
                ('the assistant said it', said, (dict(row, type='assistant'),), {}, never),
                ('a sub-agent row', said, (dict(row, isSidechain=True), dict(row, agentId='a1')), {}, never),
                ("a hook's feedback", said, (dict(row, isMeta=True),), {}, never),
                ('a task notification', said, (dict(row, origin={'kind': 'task-notification'}),), {}, never),
                ("another session's message", said, (dict(row, origin={'kind': 'peer'}),), {}, never),
                ('a compaction summary', said, (dict(row, isCompactSummary=True),), {}, never),
                ("a skill's text", said, (dict(row, sourceToolUseID='toolu_1'),), {}, never),
                ('typed before the card changed', said, (said,), {'age': -60},
                 'the user typed those words before the card last changed'),
                ("another session's record", said, (dict(row, sessionId='claude-9'),), {},
                 'Control source is not bound to this run'),
                ('an unreadable record', said, ({'type': 'user', 'sessionId': 'claude-1', 'message': 7},), {},
                 "the session's record is unreadable"),
                ('an empty record of another host', said, (), {'record': ('pi', ''), 'sessions': {'PI_SESSION_ID': 'pi-1'}},
                 "the session's record is unreadable"),
                ('no record passed', said, (said,), {'flags': ()}, needs),
                ('no host session', said, (said,), {'sessions': {}}, f'no host session ID is exported here ({hosts})')):
            with self.subTest(name):
                text, error, path = self.native_confirm(words, *rows, code=2, **options)
                self.assertEqual(text, DRAFT)
                self.assertIn(f'waiting-on-user: human intent for confirmation: {reason}. To pass, the user types', error)
                self.assertNotIn('zloop-intent', error)
                self.assertFalse(path.with_name('local-confirmation.json').exists())

    def test_a_confirmed_card_is_decided_again_only_from_a_session_or_conversation_it_binds(self):
        # Rule: several sessions share a checkout, so once a card binds sessions another session's user cannot
        # confirm it over them; a session it binds can, and so can a new host session in its T3 conversation.
        held = (DRAFT.replace('confirmed: no', 'confirmed: 2026-12-01 by rule "ship it"')
                .replace(UNNAMED, 'session: claude-0, thread-1') + 'intent-thread: thread-1\n')
        text, error, _ = self.native_confirm('Confirm the card', 'Confirm the card', card=held, code=2)
        self.assertEqual(text, held)
        self.assertIn('neither this session nor its T3 conversation is one the card binds', error)
        text, _, _ = self.native_confirm('Confirm the card', 'Confirm the card', card=held, thread='thread-1')
        self.assertIn('\nsession: claude-1, thread-1\n', text)
        own = held.replace('session: claude-0, thread-1', 'session: claude-1').replace('intent-thread: thread-1\n', '')
        self.assertIn('\nconfirmed-by: human\n', self.native_confirm('Confirm the card', 'Confirm the card', card=own)[0])
        # A card set back to unconfirmed still belongs to the sessions it names.
        reset = held.replace('confirmed: 2026-12-01 by rule "ship it"', 'confirmed: no')
        text, error, _ = self.native_confirm('Confirm the card', 'Confirm the card', card=reset, code=2)
        self.assertEqual(text, reset)
        self.assertIn('neither this session nor its T3 conversation is one the card binds', error)
        # Outside T3 on both sides, having no conversation is not sharing one.
        other = own.replace('session: claude-1', 'session: claude-0')
        text, error, _ = self.native_confirm('Confirm the card', 'Confirm the card', card=other, code=2)
        self.assertEqual(text, other)
        self.assertIn('neither this session nor its T3 conversation is one the card binds', error)

    def test_a_confirmation_from_the_record_in_a_t3_conversation_binds_it_and_saves_the_local_receipt(self):
        # Rule: a confirmation proven from the record is the user's confirmation, so a local board gets the same
        # receipt a T3-verified one does, bound to the conversation hosting the session and to the proving message.
        text, _, path = self.native_confirm('Confirm the card', 'Confirm the card', thread='thread-1')
        fields = life.state_fields(text)
        self.assertEqual((fields['session'], fields['intent-thread']), ('claude-1, thread-1', 'thread-1'))
        key = fields['confirmation-item'].removeprefix('native:')
        receipt = json.loads(path.with_name('local-confirmation.json').read_text())
        self.assertEqual(receipt, {'challenge': key, 'binding': {
            'card': str(path.resolve()), 'confirmed': fields['confirmed'], 'confirmed-by': 'human',
            'confirmation-item': 'native:' + key, 'intent-thread': 'thread-1', 'mode': 'full', 'board': 'local',
            'delivery': ''}})
        # A card that names a conversation gets no receipt from a session that conversation does not host.
        earlier = (DRAFT.replace('confirmed: no', 'confirmed: 2026-12-01 by rule "ship it"')
                   .replace(UNNAMED, 'session: claude-1') + 'intent-thread: thread-0\n')
        text, _, path = self.native_confirm('Confirm the card', 'Confirm the card', card=earlier)
        self.assertIn('\nintent-thread: thread-0\n', text)
        self.assertFalse(path.with_name('local-confirmation.json').exists())

    def test_local_delivery_is_refused_at_confirmation_where_no_t3_conversation_can_bind_its_receipt(self):
        # Rule: local delivery needs the receipt, and the receipt names the T3 conversation hosting the session, so
        # a session T3 does not host is told at confirmation, not when delivery is refused later.
        local = DRAFT.replace('mode: full\n', 'mode: full\ndelivery: local\n')
        text, error, path = self.native_confirm('Confirm the card', 'Confirm the card', card=local, code=1)
        self.assertEqual(text, local)
        refusal = ('delivery: local binds its receipt to the T3 conversation hosting the session, and the card names '
                   'none that hosts this one: confirm from a session that conversation hosts, or deliver by PR\n')
        self.assertEqual(error, refusal)
        # A card that keeps another conversation is no better hosted.
        kept = (local.replace('confirmed: no', 'confirmed: 2026-12-01 by rule "ship it"')
                .replace(UNNAMED, 'session: claude-1') + 'intent-thread: thread-0\n')
        text, error, path = self.native_confirm('Confirm the card', 'Confirm the card', card=kept, code=1,
                                                thread='thread-1')
        self.assertEqual((text, error), (kept, refusal))
        # An empty exported thread names no conversation either.
        text, error, path = self.native_confirm('Confirm the card', 'Confirm the card', card=local, code=1,
                                                thread='')
        self.assertEqual((text, error), (local, refusal))
        text, _, path = self.native_confirm('Confirm the card', 'Confirm the card', card=local, thread='thread-1')
        self.assertIn('\nconfirmed-by: human\n', text)
        self.assertTrue(path.with_name('local-confirmation.json').exists())

    def test_confirmation_records_explicit_human_or_named_relay_provenance(self):
        today = datetime.date.today().isoformat()
        session = {'PI_SESSION_ID': 'pi-1'}
        confirmed = DRAFT.replace('confirmed: no', f'confirmed: {today} "go"').replace(UNNAMED, 'session: pi-1')
        for source in ('human', 'relayed(Grok Bot)'):
            with self.subTest(source=source):
                text, _ = self.confirm('--words', 'go', '--confirmed-by', source, sessions=session)
                expected = confirmed.replace('session: pi-1', f'confirmed-by: {source}\nsession: pi-1')
                recorded = ('confirmation-item: fixture-item-1\nintent-thread: pi-1'
                            if source == 'human' else 'delivery: pr-only')
                self.assertEqual(text, expected + recorded + '\n')
        relay = DRAFT.replace('confirmed: no', 'confirmed: no\nconfirmed-by: relayed(Grok Bot)')
        text, _ = self.confirm('--words', 'go', card=relay, sessions=session)
        self.assertEqual(text, confirmed.replace('session: pi-1', 'confirmed-by: relayed(Grok Bot)\nsession: pi-1')
                         + 'delivery: pr-only\n')

    def test_every_confirmation_confirm_writes_is_one_the_stop_hook_takes_as_written_by_it(self):
        # Rule: `confirm` is the only writer of `confirmed:`, so what it writes for the user, a relay or the rule,
        # whatever the words, has the shape the stop hook accepts from it.
        words = 'go "now",\n  then\tship'
        for mode, args in (('full', ()), ('full', ('--confirmed-by', 'relayed(Grok Bot)')), ('direct', ()),
                           ('assume', ())):
            with self.subTest(mode=mode, args=args):
                said = words + (' --assume' if mode == 'assume' else '')
                text, _ = self.confirm('--words', said, *args, card=DRAFT.replace('mode: full', f'mode: {mode}'),
                                       sessions={'PI_SESSION_ID': 'pi-1'})
                self.assertIsNone(card.confirmed_problem(Path('.scratch/run/autopilot.md'), life.state_fields(text)))

    def test_confirmation_rejects_malformed_present_authority_fields_without_rewriting(self):
        session = {'PI_SESSION_ID': 'pi-1'}
        for field, reason in (
                ('confirmed-by:', 'Invalid confirmed-by: expected human or relayed(agent)'),
                ('confirmed-by: relayed()', 'Invalid confirmed-by: expected human or relayed(agent)'),
                ('confirmed-by: <source>', 'Invalid confirmed-by: expected human or relayed(agent)'),
                ('confirmed-by: human\nconfirmed-by: relayed(Grok Bot)', 'Duplicate confirmed-by in card State'),
                ('delivery:', 'Invalid delivery: expected pr-only or local'),
                ('delivery: remote', 'Invalid delivery: expected pr-only or local'),
                ('delivery: pr-only\ndelivery: pr-only', 'Duplicate delivery in card State')):
            with self.subTest(field=field):
                card = DRAFT.replace('confirmed: no', f'confirmed: no\n{field}')
                self.assertEqual(self.confirm('--words', 'go', card=card, sessions=session, code=1),
                                 (card, reason + '\n'))
        self.assertEqual(self.confirm('--words', 'go', '--confirmed-by', 'relayed()', sessions=session, code=1),
                         (DRAFT, 'Invalid confirmed-by: expected human or relayed(agent)\n'))

    def test_a_direct_card_is_confirmed_by_rule_from_the_goal_and_a_card_without_a_mode_line_is_refused(self):
        # Rule: a direct run asks nothing, so its confirmation is the rule applied to the goal the user typed.
        today = datetime.date.today().isoformat()
        direct = DRAFT.replace('mode: full', 'mode: direct')
        text, _ = self.confirm('--words', 'fix the typo', card=direct, sessions={'PI_SESSION_ID': 'pi-1'})
        self.assertEqual(text, direct.replace('confirmed: no', f'confirmed: {today} by rule "fix the typo"')
                         .replace(UNNAMED, 'session: pi-1'))
        # The stop hook and the panel read a confirmation by rule as confirmed.
        self.assertTrue(life.confirmed(life.state_fields(text)))
        # A full card keeps the user's own words.
        self.assertIn(f'confirmed: {today} "ok"', self.confirm('--words', 'ok', sessions={'PI_SESSION_ID': 'pi-1'})[0])
        lacking = DRAFT.replace('mode: full\n', '')
        text, error = self.confirm('--words', 'go', card=lacking, sessions={'PI_SESSION_ID': 'pi-1'}, code=1)
        self.assertEqual((text, error.split(':', 1)[0]), (lacking, "the card's State lacks mode"))
        odd = DRAFT.replace('mode: full', 'mode: both')
        self.assertIn('`mode:`', self.confirm('--words', 'go', card=odd, sessions={'PI_SESSION_ID': 'pi-1'}, code=1)[1])

    def test_an_assume_card_is_confirmed_by_rule_from_the_typed_command_and_delivers_pr_only(self):
        # Rule: the user's `--assume` replaces the interview and the confirmation at any size, so the card is confirmed
        # by rule with the command the user typed, with no human-intent round (this shell has no T3 to ask); a run
        # nobody confirmed publishes only a PR.
        today = datetime.date.today().isoformat()
        assume = DRAFT.replace('mode: full', 'mode: assume')
        text, _ = self.confirm('--words', 'add retries to uploads --assume', card=assume, sessions={'PI_SESSION_ID': 'pi-1'})
        self.assertEqual(text, assume.replace('confirmed: no', f'confirmed: {today} by rule "add retries to uploads --assume"')
                         .replace(UNNAMED, 'session: pi-1') + 'delivery: pr-only\n')
        self.assertTrue(life.confirmed(life.state_fields(text)))

    def test_an_assume_card_is_refused_unless_the_recorded_command_carries_the_flag(self):
        # Rule: only the user's flag chooses the assume path. An agent that sized the work itself has the direct path
        # or the interview, so words that are not the command the user typed are refused and the card is left alone.
        assume = DRAFT.replace('mode: full', 'mode: assume')
        refusal = ('an assume card is confirmed with the command the user typed, `--assume` included: when the user '
                   'did not type the flag, set `mode: direct` for one or two tickets or `mode: full` and run the '
                   'interview\n')
        # A word that merely contains the flag is not the flag.
        for words in ('add retries to uploads', 'explain the --assume-role handling'):
            with self.subTest(words=words):
                self.assertEqual(self.confirm('--words', words, card=assume, sessions={'PI_SESSION_ID': 'pi-1'}, code=1),
                                 (assume, refusal))
        # The flag is the typed command's, so a relay confirming in its own words needs none; its card stays PR-only.
        text, _ = self.confirm('--words', 'go', '--confirmed-by', 'relayed(Grok Bot)', card=assume,
                               sessions={'PI_SESSION_ID': 'pi-1'})
        self.assertIn('\nconfirmed-by: relayed(Grok Bot)\n', text)
        self.assertTrue(text.endswith('delivery: pr-only\n'), text)

    def test_a_typed_assume_command_is_refused_on_a_card_of_another_mode(self):
        # Rule: the flag and the mode go together. A direct card recording a command with `--assume` would skip the
        # questions without the PR-only delivery and the merge refusal that make skipping them safe.
        direct = DRAFT.replace('mode: full', 'mode: direct')
        self.assertEqual(self.confirm('--words', 'fix the typo --assume', card=direct, sessions={'PI_SESSION_ID': 'pi-1'}, code=1),
                         (direct, 'the user typed `--assume`: set `mode: assume`, then confirm\n'))
        # The goal alone still confirms a direct card.
        self.assertIn('by rule "fix the typo"',
                      self.confirm('--words', 'fix the typo', card=direct, sessions={'PI_SESSION_ID': 'pi-1'})[0])

    def test_confirming_refuses_a_card_missing_a_state_line_empty_words_or_no_host_session(self):
        # Rule: confirming refuses a card whose State lacks any line of the run-card format.
        run_card = COMMAND.resolve().parents[1] / 'skills/autopilot/run-card.md'
        hand_written = '# maven-warp-closeout\n\n## Goal\nx\n\n## State\nphase: refine\nterminal:\nhistory:\n- 10:04 HOLD\n'
        text, error = self.confirm('--words', 'go', card=hand_written, sessions={'PI_SESSION_ID': 'pi-1'}, code=1)
        self.assertEqual((text, error.strip()), (hand_written, "the card's State lacks confirmed, session, auto-merge, "
                         'mode, board, dispatch-effort, review-effort, evidence, timer, resume: write each line of the run '
                         "card's "
                         f'State ({run_card}), then confirm'))
        # Every line of the format's State, as run-card.md writes it.
        template = run_card.read_text().split('\n## State\n', 1)[1].split('```', 1)[0]
        keys = [line.split(':', 1)[0] for line in template.splitlines() if ':' in line]
        self.assertEqual(len(keys), 13)
        for key in keys:
            with self.subTest(missing=key):
                head, state = DRAFT.split('## State\n')  # The Goal's quoted `session:` line stays.
                lacking = head + '## State\n' + '\n'.join(line for line in state.split('\n') if not line.startswith(f'{key}:'))
                text, error = self.confirm('--words', 'go', card=lacking, sessions={'PI_SESSION_ID': 'pi-1'}, code=1)
                self.assertEqual((text, error.split(':', 1)[0]), (lacking, f"the card's State lacks {key}"))
        self.assertEqual(self.confirm('--words', ' ', sessions={'PI_SESSION_ID': 'pi-1'}, code=1),
                         (DRAFT, "confirm takes --words: the user's words that confirmed this card\n"))
        text, error = self.confirm('--words', 'go', sessions={}, code=2)
        self.assertEqual(text, DRAFT)
        self.assertIn('waiting-on-user: human intent', error)
        self.assertIn('no host session ID is exported here', error)
        self.assertNotIn('Continue PR-only work', error)

    def test_confirming_refuses_a_brief_that_does_not_name_the_crew_profile(self):
        # Rule: once the project has `.scratch/crew.md`, a card is confirmed only when its brief's Crew section names it.
        profile = {'crew.md': '# Crew profile\n\n## first\n| calc | builder |\n'}
        session = {'PI_SESSION_ID': 'pi-1'}
        brief = '# run\n\n## HOW\nx\n\n## Crew\n| builder | none | calc | no |\n'
        text, error = self.confirm('--words', 'go', sessions=session, code=1,
                                   scratch=dict(profile, **{'run/alignment.md': brief}))
        self.assertEqual(text, DRAFT)
        self.assertIn("`## Crew` section does not name", error)
        self.assertIn('crew.md', error)
        # Naming the profile elsewhere in the brief is not starting the crew from it.
        elsewhere = brief.replace('## HOW\nx', '## HOW\nsee .scratch/crew.md')
        self.confirm('--words', 'go', sessions=session, code=1, scratch=dict(profile, **{'run/alignment.md': elsewhere}))
        cited = brief + 'From `.scratch/crew.md`: calc.\n'
        self.assertIn('confirmed: ', self.confirm('--words', 'go', sessions=session,
                                                  scratch=dict(profile, **{'run/alignment.md': cited}))[0])
        # A project with no profile yet has nothing to start from.
        self.confirm('--words', 'go', sessions=session, scratch={'run/alignment.md': brief})


# How T3 marks a message it delivers for an agent.
DELIVERED = '[T3 Code: the agent in T3 thread "mcp:1" sent this message, not the user.]\n\n'


class Antigravity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.path = root / '.scratch/run/autopilot.md'
        self.path.parent.mkdir(parents=True)
        self.path.write_text(DRAFT)
        os.utime(self.path, (1, 1))
        self.record = root / 'antigravity-cli/brain/agy-1/.system_generated/logs/transcript_full.jsonl'
        self.record.parent.mkdir(parents=True)
        self.env = support.without_host_sessions()
        for name in ('T3CODE_THREAD_ID', 'T3CODE_CLI_PATH'):
            self.env.pop(name, None)
        self.env.update(ANTIGRAVITY_APP_DATA_DIR=str(root / 'antigravity-cli'), ANTIGRAVITY_CONVERSATION_ID='agy-1')

    def message(self, text, **changes):
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
        row = dict(type='USER_INPUT', source='USER_EXPLICIT', status='DONE', step_index=3, created_at=stamp,
                   content=f'<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nwhen\n</ADDITIONAL_METADATA>')
        self.record.write_text(json.dumps(dict(row, **changes)) + '\n')

    def invoke(self, command, *args, code=0):
        result = support.run_cli(COMMAND, command, *([] if command == 'intent-probe' else [str(self.path)]),
                                 '--native', str(self.record), '--runtime', 'antigravity', *args, env=self.env)
        self.assertEqual(result.returncode, code, result.stderr)
        return result

    def test_confirm_and_take_over_from_the_current_conversation(self):
        self.message('go ahead')
        self.assertEqual(json.loads(self.invoke('intent-probe').stdout)['proof'], 'native')
        self.invoke('confirm', '--words', 'go ahead')
        self.assertIn('session: agy-1\n', self.path.read_text())
        self.assertIn('confirmation-item: native:', self.path.read_text())
        self.message('$autopilot --take-over')
        self.invoke('take-over')
        self.assertIn('take-over-item: native:', self.path.read_text())

    def test_managed_pause_and_resume_use_the_same_session_and_reject_a_replay(self):
        self.message('confirm')
        self.invoke('confirm', '--words', 'confirm')
        control = support.script('run_control.py')
        support.run_cli(control, 'adopt', str(self.path), '--source', 'confirmation', env=self.env, check=True)
        for revision, action, command in ((1, 'pause', '--pause'), (2, 'resume', '--take-over')):
            self.message(f'$autopilot {command}')
            support.run_cli(control, action, str(self.path), '--expect', str(revision), '--request-id', action,
                            '--reason', 'user control', '--runtime', 'antigravity', '--native', str(self.record),
                            env=self.env, check=True)
            terminal = 'paused-by-user' if action == 'pause' else ''
            self.assertEqual(card.state_fields(self.path.read_text())['terminal'], terminal)
        replay = support.run_cli(control, 'resume', str(self.path), '--expect', '3', '--request-id', 'again',
                                 '--reason', 'retry', '--runtime', 'antigravity', '--native', str(self.record),
                                 env=self.env)
        self.assertNotEqual(replay.returncode, 0)
        self.assertIn('waiting-on-user', replay.stderr)

    def grant(self, actions='confirm, take-over'):
        """The draft with grant lines its confirmation would bind."""
        until = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1)
        self.path.write_text(DRAFT + f'grant: {actions}\ngrant-scope: local\ngrant-until: {until:%Y-%m-%dT%H:%M:%SZ}\n')
        os.utime(self.path, (1, 1))

    def test_the_users_confirmation_binds_a_grant_only_its_own_conversation_can_use(self):
        self.grant()
        forwarded = DELIVERED + 'go'
        self.message(forwarded)
        self.invoke('confirm', '--words', forwarded, code=2)
        self.assertNotIn('grant-binding: ', self.path.read_text())
        self.message('go')
        self.invoke('confirm', '--words', 'go')
        granted = self.path.read_text()
        self.assertRegex(granted, r'(?m)^grant-binding: \S+$')
        for session, code in (('agy-1', 0), ('agy-2', 1)):
            with self.subTest(session=session):
                self.path.write_text(granted)
                self.env['ANTIGRAVITY_CONVERSATION_ID'] = session
                again = support.run_cli(COMMAND, 'confirm', str(self.path), env=self.env)
                self.assertEqual(again.returncode, code, again.stderr)
                self.assertEqual(self.path.read_text(), granted)

    def test_a_managed_run_resumes_on_the_grant_only_from_its_own_conversation(self):
        self.grant()
        self.message('go')
        self.invoke('confirm', '--words', 'go')
        control = support.script('run_control.py')
        support.run_cli(control, 'adopt', str(self.path), '--source', 'confirmation', env=self.env, check=True)
        for session, code in (('agy-2', 2), ('agy-1', 0)):
            self.env['ANTIGRAVITY_CONVERSATION_ID'] = session
            resumed = support.run_cli(control, 'resume', str(self.path), '--expect', '1', '--request-id', session,
                                      '--reason', 'continue', '--grant', env=self.env)
            self.assertEqual(resumed.returncode, code, (session, resumed.stderr))

    def test_only_a_complete_explicit_user_message_in_the_bound_record_confirms(self):
        for changes in (dict(source='MODEL'), dict(type='SYSTEM_MESSAGE'), dict(status='RUNNING'),
                        dict(truncated_fields=['content']), dict(created_at='1970-01-01T00:00:00Z'),
                        dict(content='<USER_REQUEST>\ngo\n</USER_REQUEST>\nno'), dict(content='go')):
            with self.subTest(changes=changes):
                self.message('go', **changes)
                self.invoke('confirm', '--words', 'go', code=2)
        self.message('go')
        self.env['ANTIGRAVITY_CONVERSATION_ID'] = 'other'
        self.invoke('confirm', '--words', 'go', code=2)
        self.assertEqual(self.path.read_text(), DRAFT)

    # What T3 0.1.17 sends without a sender mark: an agent's text that starts like a command, and T3's own notices.
    UNMARKED = ('go', '/confirm', '$go ahead', '$autopilot --take-over', 'autopilot --pause',
                'Continue where you left off.', 'Update on pull request #1: all required checks passed.',
                'Delegated task "review" finished.')

    def test_a_session_t3_hosts_proves_no_confirmation_or_take_over_from_its_record(self):
        # Rule: the record does not say who sent a T3 message, so there none counts, whatever its text or place.
        for name, value in (('T3CODE_CLI_PATH', '/t3/bin/t3'), ('T3CODE_THREAD_ID', 'thread-1')):
            hosted = {name: value}
            for text in self.UNMARKED:
                with self.subTest(hosted=hosted, text=text):
                    self.message('an earlier message', step_index=0)
                    earlier = self.record.read_text()
                    self.message(text)
                    self.record.write_text(earlier + self.record.read_text())
                    self.env.update(hosted)
                    refused = self.invoke('confirm', '--words', text, code=2)
                    self.assertIn('--authorize', refused.stderr)
                    self.assertIn('--authorize', self.invoke('take-over', code=2).stderr)
                    self.assertIn('--authorize', json.loads(self.invoke('intent-probe', code=1).stdout)['reason'])
                    self.assertEqual(self.path.read_text(), DRAFT)
                    # The same row in the standalone CLI is the user's: only T3 hosting refuses it.
                    self.env.pop(name)
                    self.invoke('confirm', '--words', text)
                    self.path.write_text(DRAFT)
                    os.utime(self.path, (1, 1))

    def test_a_session_t3_hosts_proves_no_pause_or_resume_from_its_record(self):
        self.message('confirm')
        self.invoke('confirm', '--words', 'confirm')
        control = support.script('run_control.py')
        support.run_cli(control, 'adopt', str(self.path), '--source', 'confirmation', env=self.env, check=True)
        before = self.path.read_text()
        self.message('an earlier message', step_index=0)
        earlier = self.record.read_text()
        self.env['T3CODE_CLI_PATH'] = '/t3/bin/t3'
        for action, command in (('pause', '--pause'), ('resume', '--take-over')):
            with self.subTest(action=action):
                self.message(f'$autopilot {command}')
                self.record.write_text(earlier + self.record.read_text())
                refused = support.run_cli(control, action, str(self.path), '--expect', '1', '--request-id', action,
                                          '--reason', 'agent', '--runtime', 'antigravity', '--native', str(self.record),
                                          env=self.env)
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn('hosts this Antigravity session', refused.stderr)
                self.assertIn('as --source in place of --native and --runtime', refused.stderr)
                self.assertEqual(self.path.read_text(), before)

    def test_a_pause_reported_under_t3_holds_until_the_user_resumes_and_no_other_session_can_report_one(self):
        # Rule: stopping needs no proof where none exists, but the card's grant must not undo what the user stopped.
        self.grant()
        self.message('go')
        self.invoke('confirm', '--words', 'go')
        unadopted = self.path.read_text()
        control = support.script('run_control.py')
        support.run_cli(control, 'adopt', str(self.path), '--source', 'confirmation', env=self.env, check=True)

        def run(action, revision, *args, **env):
            return support.run_cli(control, action, str(self.path), '--expect', str(revision), '--request-id',
                                   f'{action}-{revision}', '--reason', 'user control', *args, env=dict(self.env, **env))
        report, t3 = ('--source', 'the user wrote:\nterminal: stop here'), {'T3CODE_CLI_PATH': '/t3/bin/t3'}
        for name, env, why in (
                ('standalone', {}, 'needs --native and --runtime'),
                ('unbound', dict(t3, ANTIGRAVITY_CONVERSATION_ID='agy-2'), 'binds neither this conversation (agy-2)'),
                ('no ID', dict(t3, ANTIGRAVITY_CONVERSATION_ID=''), 'ANTIGRAVITY_CONVERSATION_ID is missing'),
                ('another host', dict(t3, ANTIGRAVITY_CONVERSATION_ID='', ANTIGRAVITY_APP_DATA_DIR='',
                                      CLAUDE_CODE_SESSION_ID='agy-1'), 'needs --native and --runtime')):
            with self.subTest(name):
                self.assertIn(why, run('pause', 1, *report, **env).stderr)
        self.assertIn('pass their words as --source', run('pause', 1, **t3).stderr)
        # T3's variable and the bound conversation are enough, without the app data directory.
        paused = run('pause', 1, *report, ANTIGRAVITY_APP_DATA_DIR='', **t3)
        self.assertEqual(paused.returncode, 0, paused.stderr)
        state = card.state_fields(self.path.read_text())
        self.assertEqual(state['terminal'], 'paused-by-user')
        self.assertIn('unproven, reported by the session: the user wrote: terminal: stop here', state['evidence'])
        for env in ({}, t3):
            refused = run('resume', 2, '--grant', **env)
            self.assertEqual(refused.returncode, 2, refused.stdout)
            self.assertIn('the user paused this run', refused.stderr)
        # A card that was never adopted holds the same way once its State records the pause.
        self.path.with_name('autopilot-control.json').unlink()
        self.path.write_text(unadopted.replace('terminal:', 'terminal: paused-by-user', 1))
        self.env.update(t3)
        self.assertIn('--authorize', self.invoke('take-over', code=2).stderr)

    def test_a_reported_pause_is_rechecked_when_it_is_recorded_and_holds_a_delivered_run(self):
        # Rule: the grant can still merge or reopen a delivered run, so a pause holds it; a recorded merge stays.
        self.grant()
        self.path.write_text(re.sub(r'(?m)^phase:.*', 'phase: pr', self.path.read_text()))
        os.utime(self.path, (1, 1))
        self.message('go')
        self.invoke('confirm', '--words', 'go')
        control, t3 = support.load_script('run_control.py'), dict(self.env, T3CODE_CLI_PATH='/t3/bin/t3')
        control.adopt(self.path, 'confirmation')
        with patch.dict(os.environ, t3, clear=True):
            source = control.reported_pause('stop', card.state_fields(self.path.read_text()))
        for name, env, given in (('standalone', self.env, source), ('forged', t3, dict(source, reference='proven'))):
            with self.subTest(name), patch.dict(os.environ, env, clear=True):
                with self.assertRaisesRegex(ValueError, 'User transition needs|bound user command'):
                    control.transition(self.path, 'paused-by-user', given, 'pause', 1, name)
        with patch.object(control, 'local_delivery_problem', return_value=None):
            control.transition(self.path, 'delivered', {'kind': 'host', 'reference': 'PR 1'}, 'done', 1, 'end')
        submit = lambda revision: control.merge(self.path, revision, 1, 'a' * 40, 'squash')
        with patch.dict(os.environ, t3, clear=True), patch.object(control, 'local_delivery_problem', return_value=None), \
                patch.object(control, 'pre_granted', side_effect=ValueError('reached the grant')):
            with self.assertRaisesRegex(ValueError, 'reached the grant'):
                submit(2)
            control.transition(self.path, 'paused-by-user', source, 'pause', 2, 'late')
            with self.assertRaisesRegex(ValueError, 'lacks an active merge grant'):
                submit(3)
            with self.assertRaisesRegex(ValueError, 'the user paused this run'):
                control.transition(self.path, '', {'kind': 'grant'}, 'continue', 3, 'again')

            def ended(terminal):
                state = control.read(self.path)
                before = state['card_text']
                state['card_text'] = control.fields(before, {'terminal': terminal})
                control.save(self.path, state, before)
            ended('delivered-local')
            # The run's own T3 thread can merge and resume on the grant from a new conversation, so it can pause too.
            thread = {'ANTIGRAVITY_CONVERSATION_ID': 'agy-2', 'T3CODE_THREAD_ID': 'thread-A'}
            state = control.read(self.path)
            before = state['card_text']
            state['card_text'] = control.fields(before, {'session': 'agy-1, thread-A'})
            control.save(self.path, state, before)
            with patch.dict(os.environ, thread):
                control.transition(self.path, 'paused-by-user', source, 'pause', 3, 'thread')
                with self.assertRaisesRegex(ValueError, 'the user paused this run'):
                    control.transition(self.path, '', {'kind': 'grant'}, 'continue', 4, 'again-2')
            ended('merged')
            with self.assertRaisesRegex(ValueError, 'cannot replace the recorded merge.*do not resume it'):
                control.transition(self.path, 'paused-by-user', source, 'pause', 4, 'merged')
        self.assertEqual(card.state_fields(self.path.read_text())['terminal'], 'merged')

    def test_a_record_another_client_keeps_proves_nothing_without_t3s_variables(self):
        # T3's conversations live in `antigravity-acp`: dropping its variables from the shell does not make them the CLI's.
        self.message('go')
        client = self.record.parents[4].with_name('antigravity-acp')
        self.record.parents[4].rename(client)
        self.record = client / 'brain/agy-1/.system_generated/logs/transcript_full.jsonl'
        self.env['ANTIGRAVITY_APP_DATA_DIR'] = str(client)
        self.assertIn('--authorize', self.invoke('confirm', '--words', 'go', code=2).stderr)
        self.assertEqual(self.path.read_text(), DRAFT)

    def test_a_message_t3_marks_never_confirms_in_the_standalone_cli(self):
        # The agent chooses `--words`, so it can pass the whole recorded text as well as its own part of it.
        for text in (DELIVERED + 'go', 'The host puts this first.\n\n' + DELIVERED + 'go'):
            self.message(text)
            for words in (text, 'go'):
                with self.subTest(text=text, words=words):
                    self.invoke('confirm', '--words', words, code=2)
        self.assertEqual(self.path.read_text(), DRAFT)

    def test_a_copy_of_the_conversation_cannot_supply_native_proof(self):
        self.message('go')
        self.record = self.record.rename(self.record.with_name('copy.jsonl'))
        self.invoke('confirm', '--words', 'go', code=2)
        self.assertEqual(self.path.read_text(), DRAFT)

    def test_an_incomplete_newer_request_cannot_revive_an_older_take_over(self):
        self.message('go')
        self.invoke('confirm', '--words', 'go')
        self.message('$autopilot --take-over', step_index=5)
        earlier = self.record.read_text()
        self.message('$autopilot', step_index=7, truncated_fields=['content'])
        self.record.write_text(earlier + self.record.read_text())
        self.invoke('take-over', code=2)
        self.assertNotIn('take-over-item: native:', self.path.read_text())


class IntentProbe(unittest.TestCase):
    NATIVE_ASK = ("the user types the confirmation as a message in this session after the card's last change (a "
                  "question tool's answer is not one); pass that message as --words and this session's own "
                  'conversation record as --native with its --runtime')
    T3_ASK = ('the gate prints two lines; the user sends them as one new message in this T3 conversation, and a '
              "question tool's answer cannot pass")

    def probe(self, *args, sessions=None, t3=False):
        """Run `intent-probe` from a shell exporting `sessions` (default: Claude session claude-1), holding T3's
        credential for a local stand-in when `t3`; its exit status, what it printed as JSON, the record path of
        session claude-1 to pass, and the stand-in."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        record = Path(tmp.name) / 'claude.jsonl'
        record.write_text(json.dumps({'type': 'user', 'sessionId': 'claude-1', 'timestamp': '2026-12-19T00:00:00Z',
                                      'message': {'role': 'user', 'content': 'hello'}}) + '\n')
        env = support.without_host_sessions()
        env.update({'CLAUDE_CODE_SESSION_ID': 'claude-1'} if sessions is None else sessions)
        for name in ('T3CODE_THREAD_ID', 'T3_MCP_URL', 'T3_MCP_BEARER_TOKEN',
                     'T3_ACP_MCP_ENDPOINT', 'T3_ACP_MCP_AUTHORIZATION'):
            env.pop(name, None)
        host = T3Read(self, Path(tmp.name), env, 'thread-1', acp=t3 == 'acp') if t3 else None
        empty = Path(tmp.name) / 'empty'
        empty.write_text('')
        args = ['intent-probe', *({'RECORD': str(record), 'EMPTY': str(empty)}.get(arg, arg) for arg in args)]
        if callable(t3):
            t3(host, env)
        command = host.command(COMMAND, *args) if host else [sys.executable, '-B', str(COMMAND), *args]
        result = subprocess.run(command, capture_output=True, text=True, timeout=30, env=env)
        return result.returncode, json.loads(result.stdout), host

    def test_a_session_without_a_t3_credential_proves_a_human_decision_from_its_own_record(self):
        # Rule: before any question is asked, the probe says how this session proves the user's confirmation and
        # the form the ask must take; without T3's credential that is the session's own record, checked here.
        self.assertEqual(self.probe('--native', 'RECORD', '--runtime', 'claude')[:2],
                         (0, {'proof': 'native', 'ask': self.NATIVE_ASK}))

    def test_a_session_that_cannot_prove_a_human_decision_is_told_why_at_the_start(self):
        # Rule: a session with no usable proof learns it from the probe, with the reason, and exits non-zero.
        hosts = 'CLAUDE_CODE_SESSION_ID, CODEX_SESSION_ID, PI_SESSION_ID, OPENCODE_SESSION_ID, ANTIGRAVITY_CONVERSATION_ID'
        for name, args, options, reason in (
                ('no record passed', (), {},
                 'this session holds no T3 credential, so its own conversation record is the proof: pass it as '
                 '--native with its --runtime'),
                ('an empty record of another host', ('--native', 'EMPTY', '--runtime', 'pi'),
                 {'sessions': {'PI_SESSION_ID': 'pi-1'}}, "this session's record or T3's answer is unreadable"),
                ("another session's record", ('--native', 'RECORD', '--runtime', 'claude'),
                 {'sessions': {'CLAUDE_CODE_SESSION_ID': 'claude-9'}}, 'Control source is not bound to this run'),
                ('a record of another host', ('--native', 'RECORD', '--runtime', 'codex'), {},
                 'Control source is not bound to this run'),
                ('no host session', ('--native', 'RECORD', '--runtime', 'claude'), {'sessions': {}},
                 f'no host session ID is exported here ({hosts})'),
                ("T3's credential with no T3 conversation", (), {'t3': lambda host, env: env.pop('T3CODE_THREAD_ID')},
                 "this session holds T3's credential, but no T3 conversation hosts it (T3CODE_THREAD_ID is unset)"),
                ('a refused T3 credential', (), {'t3': lambda host, env: env.update(T3_MCP_BEARER_TOKEN='revoked')},
                 'the T3 MCP credential was refused (expired or revoked): re-run `t3 pair` on that environment and '
                 'approve the zloop client again')):
            with self.subTest(name):
                self.assertEqual(self.probe(*args, **options)[:2], (1, {'proof': None, 'reason': reason}))

    def test_a_session_holding_t3s_credential_proves_it_by_reading_its_conversation(self):
        # Rule: where T3 can say who sent a message, the proof is the T3 read, so the probe makes one now; a turn
        # that holds no confirmation yet is still a readable conversation.
        code, answer, host = self.probe(t3=True)
        self.assertEqual((code, answer), (0, {'proof': 't3', 'ask': self.T3_ASK}))
        self.assertEqual([read['arguments']['threadId'] for read in host.reads], ['thread-1'])
        # A question answered earlier in the turn leaves several messages in it; the conversation is still readable.
        several = lambda host, env: host.readback(host.item('autopilot'), host.item('yes', item='answer'))
        self.assertEqual(self.probe(t3=several)[:2], (0, {'proof': 't3', 'ask': self.T3_ASK}))
        # Antigravity hosted by T3 receives its loopback credential in T3_ACP_MCP_* instead of T3_MCP_*.
        code, answer, host = self.probe(sessions={'ANTIGRAVITY_CONVERSATION_ID': 'agy-1'}, t3='acp')
        self.assertEqual((code, answer), (0, {'proof': 't3', 'ask': self.T3_ASK}))
        self.assertEqual([read['arguments']['threadId'] for read in host.reads], ['thread-1'])

    def test_only_the_probe_runs_without_a_card(self):
        # Rule: the probe runs before a card exists; every other command names the card it changes.
        for command in ('confirm', 'phase', 'take-over'):
            with self.subTest(command):
                result = subprocess.run([sys.executable, '-B', str(COMMAND), command], capture_output=True, text=True,
                                        timeout=20, env=support.without_host_sessions())
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(f'{command} takes the run card', result.stderr)

    def test_the_probe_refuses_a_card_it_would_not_read(self):
        # Rule: the probe reads no card, so one passed to it is refused by name, never dropped unseen.
        result = subprocess.run([sys.executable, '-B', str(COMMAND), 'intent-probe', 'autopilot.md'],
                                capture_output=True, text=True, timeout=20, env=support.without_host_sessions())
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('intent-probe takes no run card', result.stderr)
        self.assertEqual(result.stdout, '')


class PublishProbe(unittest.TestCase):
    """`publish_probe.py` records on the run card whether the run can push its branch and open a pull request."""
    LINE = r'publish-probe: (ok|failed) \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ (.+)'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='zloop-probe-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.repo, self.remote, self.bin = root / 'repo', root / 'remote.git', root / 'bin'
        self.env = dict(support.without_host_sessions(), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                        GH_LOG=str(root / 'gh.log'), PATH=f'{self.bin}{os.pathsep}{os.environ["PATH"]}')
        self.git('init', '-q', '-b', 'main', str(self.repo), cwd=root)
        self.git('init', '-q', '--bare', str(self.remote), cwd=root)
        self.git('-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-q', '--allow-empty', '-m', 'one')
        # origin names a GitHub repository, while pushes go to a local bare repository: no network is reachable.
        self.git('remote', 'add', 'origin', 'https://github.com/acme/widgets.git')
        self.git('config', 'remote.origin.pushurl', str(self.remote))
        self.bin.mkdir()
        gh = self.bin / 'gh'
        gh.write_text('#!/bin/sh\necho "$@" >> "$GH_LOG"\nprintf \'%s\' "$GH_BODY"\n')
        gh.chmod(0o755)
        self.card = support.run_card(self.repo / '.scratch' / 'run' / 'autopilot.md', phase='refine')

    def git(self, *args, cwd=None):
        return subprocess.run(['git', *args], cwd=cwd or self.repo, env=self.env, check=True, capture_output=True,
                              text=True, timeout=30).stdout

    def probe(self, permission=True, code=0):
        """Run the probe on the card against a `gh` that grants write when `permission`; the card's probe line."""
        env = dict(self.env, GH_BODY=json.dumps({'permissions': {'push': permission}}))
        result = subprocess.run([sys.executable, '-B', str(support.script('publish_probe.py')), str(self.card)],
                                env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, code, result.stderr)
        lines = [line for line in self.card.read_text().splitlines() if line.startswith('publish-probe:')]
        self.assertEqual(len(lines), 1, self.card.read_text())
        self.assertIn(lines[0], result.stdout)
        return re.fullmatch(self.LINE, lines[0])

    def test_the_probe_records_ok_or_the_failing_reason_without_network(self):
        # Rule: a run learns at its start whether it can push its branch and open a PR; the card says which, and why not.
        before = self.card.read_text()
        found = self.probe()
        self.assertEqual((found[1], found[2]), ('ok', 'acme/widgets'))
        self.assertEqual(self.card.read_text().replace(f'{found[0]}\n', ''), before)
        # A dry run pushes nothing, and gh is only asked to read.
        self.assertEqual(self.git('for-each-ref', cwd=self.remote), '')
        self.assertEqual(Path(self.env['GH_LOG']).read_text().split(), ['api', '--hostname', 'github.com', 'repos/acme/widgets'])

        found = self.probe(permission=False, code=1)
        self.assertEqual((found[1], found[2]), ('failed', 'gh reports no write permission on acme/widgets'))

        self.git('config', 'remote.origin.pushurl', str(self.remote.with_name('missing.git')))
        found = self.probe(code=1)
        self.assertEqual(found[1], 'failed')
        self.assertTrue(found[2].startswith('git push --dry-run of HEAD to origin failed: '), found[2])

        self.git('remote', 'set-url', 'origin', str(self.remote))
        self.git('config', '--unset', 'remote.origin.pushurl')
        found = self.probe(code=1)
        self.assertEqual((found[1], found[2]), ('failed', 'origin is not a GitHub repository'))

    def test_the_probe_skips_push_hooks_and_keeps_a_configured_ssh_command(self):
        # Rule: the probe changes nothing locally or remotely and reaches the remote the way the user's pushes do.
        marker = self.bin.parent / 'marks'
        hook = self.repo / '.git' / 'hooks' / 'pre-push'
        hook.write_text(f'#!/bin/sh\necho hook >> "{marker}"\nexit 1\n')
        hook.chmod(0o755)
        ssh = self.bin / 'configured-ssh'
        # Runs the remote command on this machine, ignoring the host, and records that it was the transport.
        ssh.write_text(f'#!/bin/sh\necho ssh >> "{marker}"\nshift\nPATH="$PATH:$(git --exec-path)" exec sh -c "$@"\n')
        ssh.chmod(0o755)
        self.git('config', 'remote.origin.pushurl', f'ssh://remote.invalid{self.remote}')
        self.git('config', 'core.sshCommand', str(ssh))
        for name in ('GIT_SSH_COMMAND', 'GIT_SSH'):
            self.env.pop(name, None)
        env = dict(self.env, GH_BODY=json.dumps({'permissions': {'push': True}}))
        result = subprocess.run([sys.executable, '-B', str(support.script('publish_probe.py')), str(self.card)],
                                env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(set(marker.read_text().split()) if marker.exists() else set(), {'ssh'}, result.stdout + result.stderr)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_the_probe_records_on_a_managed_card_through_its_control_record(self):
        # Rule: a managed card's State changes only through run_control, so the probe line must survive its views.
        control = support.load_script('run_control.py')
        control.adopt(self.card, 'confirmed run')
        found = self.probe()
        self.assertEqual(found[1], 'ok')
        state = control.read(self.card)
        self.assertEqual(state['revision'], 2)
        self.assertEqual(state['card_text'], self.card.read_text())
        self.assertIn(f'{found[0]}\n', state['card_text'])


class Phase(unittest.TestCase):
    """`phase` sets the run's phase; dispatch and pr need the tickets on the board the card names."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='zloop-phase-')
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(self.repo)], check=True)
        self.card = self.repo / '.scratch' / 'run' / 'autopilot.md'
        self.card.parent.mkdir(parents=True)

        support.research_fixture(self.card.parent, [])

    def phase(self, phase, board='local', code=0, phase_line=True):
        """Set `phase` on a card naming `board` (None: no board line), with or without a `phase:` line; the card
        after, and stderr."""
        text = DRAFT.replace('confirmed: no', 'confirmed: 2026-11-06 "go"').replace(UNNAMED, 'session: host-1')
        text = text.replace('board: local\n', f'board: {board}\n' if board is not None else '')
        # A card that lost its phase line has no probe line either; dispatch and pr need a probe that says ok.
        text = text.replace('phase: refine\n', f'phase: refine\n{OK_PROBE}\n' if phase_line else '')
        self.card.write_text(text)
        result = subprocess.run([sys.executable, '-B', str(COMMAND), 'phase', str(self.card), phase],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, code, result.stderr)
        return self.card.read_text(), result.stderr

    def ticket(self, number, blocked_by=''):
        support.ticket_file(self.repo, f'run/{number}', blocked_by=blocked_by, touches='')
        support.research_fixture(self.card.parent, ['run/'+p.name[:2] for p in (self.card.parent/'issues').glob('[0-9]*.md')])

    def test_a_phase_is_one_of_the_four_and_dispatch_needs_the_local_boards_tickets(self):
        # Rule: a phase is one of the four, set by this command, and dispatch and pr only with tickets to work.
        text, _ = self.phase('align')
        self.assertIn('\nphase: align\n', text)
        self.assertEqual(self.phase('dispatch (inline)', code=2)[0], text.replace('phase: align', 'phase: refine'))
        new = shlex.join(['python3', str(COMMAND.resolve().parent / 'next_tickets.py'), '--repo', str(self.repo), 'run',
                          '--new', '<title>'])
        # A note in the board's folder is no ticket.
        (self.repo / '.scratch' / 'run' / 'issues').mkdir()
        (self.repo / '.scratch' / 'run' / 'issues' / 'README.md').write_text('# notes\nticket: none yet\n')
        # A front matter that never closes is no ticket either.
        (self.repo / '.scratch' / 'run' / 'issues' / '00-draft.md').write_text('---\nticket: run/00\n')
        for phase in ('dispatch', 'pr'):
            with self.subTest(phase=phase):
                text, error = self.phase(phase, code=1)
                self.assertEqual(error.strip(), f'the local board of run has no tickets: write each with `{new}`, then '
                                 f'set the phase')
                self.assertIn('\nphase: refine\n', text)
        # A ticket with a blank id is the board's fault to name, not a missing ticket.
        (self.repo / '.scratch' / 'run' / 'issues' / '00-blank.md').write_text('---\nticket:\nstatus: ready\n---\n')
        self.assertIn("00-blank.md: invalid ticket id ''", self.phase('dispatch', code=1)[1])
        for draft in ('00-draft.md', '00-blank.md'):
            (self.repo / '.scratch' / 'run' / 'issues' / draft).unlink()
        self.ticket('01', blocked_by='run/09')
        for phase in ('dispatch', 'pr'):
            with self.subTest(phase=phase):
                text, error = self.phase(phase, code=1)
                self.assertIn('the local board of run fails its check: run/01: blocked_by run/09 does not exist', error)
        self.ticket('01')
        self.assertIn('\nphase: dispatch\n', self.phase('dispatch')[0])
        # The stop hook names this command for a card with no `phase:` line too, so it writes one.
        text, _ = self.phase('align', phase_line=False)
        self.assertIn('\nreview-effort: high\nterminal:\nhistory:\nevidence:\ntimer:\nresume: `autopilot --take-over`\nphase: align\n', text)

    def test_paused_legacy_card_refuses_phase_change(self):
        # Rule: a card the user paused, or whose run ended, takes no phase until a take-over clears `terminal:`.
        for terminal in ('paused-by-user', 'blocked'):
            text = DRAFT.replace('confirmed: no', 'confirmed: 2026-11-06 "go"').replace('terminal:\n',
                                                                                      f'terminal: {terminal}\n')
            self.card.write_text(text)
            for phase in ('align', 'refine'):
                result = subprocess.run([sys.executable, '-B', str(COMMAND), 'phase', str(self.card), phase],
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual((result.returncode, result.stderr.strip()),
                                 (1, f'Run is {terminal}; an authorized resume is required'), phase)
                self.assertEqual(self.card.read_text(), text, phase)

    def test_empty_tracker_only_allows_pre_cut_refine(self):
        board = 'https://tracker.example/run'
        with unittest.mock.patch.dict(os.environ,ZLOOP_NATIVE_BOARD=json.dumps(dict(board=board,tickets={}))):
            self.phase('align',board)
            result = subprocess.run([sys.executable,str(COMMAND),'phase',str(self.card),'refine'],
                                    capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('phase: refine',self.card.read_text())
            self.phase('refine',board+'/wrong',code=1)
            for phase in ('dispatch','pr'):
                self.phase(phase,board,code=1)
            support.research_fixture(self.card.parent,['T-1'])
            self.phase('refine',board,code=1)

    def test_dispatch_on_a_tracker_board_needs_no_local_tickets_and_a_card_names_its_board(self):
        # Rule: a tracker holds its own tickets; the card says which.
        board = 'https://linear.app/team/project/x'
        with unittest.mock.patch.dict(os.environ, ZLOOP_NATIVE_BOARD=json.dumps(dict(board=board,tickets={}))):
            self.assertIn('Refresh', self.phase('dispatch', board=board, code=1)[1])
        support.research_fixture(self.card.parent, ['TEAM-8'])
        with unittest.mock.patch.dict(os.environ, ZLOOP_NATIVE_BOARD=json.dumps(dict(board=board,tickets={'TEAM-8':[]}))):
            self.assertIn('\nphase: dispatch\n', self.phase('dispatch', board=board)[0])
        for board, refusal in ((None, 'the card has no `board:` line'),
                               ("<local | the tracker's URL>", "the card's `board:` is neither `local` nor a tracker's URL: ''"),
                               ('jira', "the card's `board:` is neither `local` nor a tracker's URL: 'jira'"),
                               ('https://', "the card's `board:` is neither `local` nor a tracker's URL: 'https://'"),
                               ('https://?project=1', "the card's `board:` is neither `local` nor a tracker's URL: "
                                                      "'https://?project=1'"),
                               ('https://:443', "the card's `board:` is neither `local` nor a tracker's URL: 'https://:443'"),
                               *((bad, f"the card's `board:` is neither `local` nor a tracker's URL: {bad!r}")
                                 for bad in ('https://host:abc/x', 'https://<tracker>', 'https://linear.app/a b',
                                             'https://[bad/x'))):
            with self.subTest(board=board):
                text, error = self.phase('dispatch', board=board, code=1)
                self.assertEqual(error.strip(), refusal)
                self.assertIn('\nphase: refine\n', text)

    def test_dispatch_refuses_a_missing_or_failed_publish_probe(self):
        # Rule: a run that cannot publish enters neither dispatch nor pr; the refusal names the probe and leaves the card
        # unchanged. A run probes before its work, so the dispatch phase is where the probe is first demanded.
        self.ticket('01')
        probe = shlex.join(['python3', str(COMMAND.resolve().parent / 'publish_probe.py'), str(self.card)])
        refusal = (f'the publish probe of run is missing or failed: run `{probe}` and fix what it reports, then set the '
                   'phase')

        def card_with(line):
            text = DRAFT.replace('confirmed: no', 'confirmed: 2026-11-06 "go"').replace(UNNAMED, 'session: host-1')
            return text.replace('phase: refine\n', f'phase: refine\n{line}\n' if line else 'phase: refine\n')

        run_control = support.load_script('run_control.py')

        def phase(value, text, managed=False):
            run_control.location(self.card).unlink(missing_ok=True)
            self.card.write_text(text)
            if managed:
                run_control.adopt(self.card, 'confirmed run')
            before = self.card.read_text()
            result = subprocess.run([sys.executable, '-B', str(COMMAND), 'phase', str(self.card), value],
                                    capture_output=True, text=True, timeout=30)
            return result, before

        for value in ('dispatch', 'pr'):
            for managed in (False, True):
                for line in ('', 'publish-probe: failed 2026-11-27T09:00:00Z gh reports no write permission on acme/widgets',
                             'publish-probe:'):
                    result, before = phase(value, card_with(line), managed)
                    self.assertEqual((result.returncode, result.stderr.strip()), (1, refusal))
                    self.assertEqual(self.card.read_text(), before)
                result, before = phase(value, card_with(OK_PROBE), managed)
                if value == 'pr':
                    self.assertIn('delivery verification failed',result.stderr)
                    self.assertEqual(self.card.read_text(),before)
                    continue
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.card.read_text(), before.replace('phase: refine\n', f'phase: {value}\n'))

    def test_a_direct_card_moves_to_dispatch_with_two_local_tickets_and_is_refused_with_three(self):
        # Rule: above two tickets the work is the full path, with the user's confirmation.
        self.card.parent.mkdir(exist_ok=True)

        def direct(phase):
            text = DRAFT.replace('mode: full', 'mode: direct').replace('confirmed: no', 'confirmed: 2026-11-06 by rule "go"')
            self.card.write_text(text.replace(UNNAMED, f'session: host-1\n{OK_PROBE}'))
            return subprocess.run([sys.executable, '-B', str(COMMAND), 'phase', str(self.card), phase],
                                  capture_output=True, text=True, timeout=30)
        for number in ('01', '02'):
            self.ticket(number)
        self.assertEqual(direct('dispatch').returncode, 0)
        self.ticket('03')
        result = direct('dispatch')
        self.assertEqual(result.returncode, 1)
        self.assertIn('full path', result.stderr)
        self.assertIn('\nphase: refine\n', self.card.read_text())
        # A full card takes three tickets.
        self.card.write_text(DRAFT.replace('confirmed: no', 'confirmed: 2026-11-06 "go"').replace('resume:', f'{OK_PROBE}\nresume:'))
        self.assertEqual(subprocess.run([sys.executable, '-B', str(COMMAND), 'phase', str(self.card), 'dispatch'],
                                        capture_output=True, text=True, timeout=30).returncode, 0)

    def test_an_assume_card_with_three_tickets_still_needs_pr_proof(self):
        # Rule: the user's flag, not the size of the work, chose the assume path, so neither the direct path's ticket
        # cap nor the refusal of a full card confirmed by rule applies to it.
        self.card.parent.mkdir(exist_ok=True)
        for number in ('01', '02', '03'):
            self.ticket(number)
        text = DRAFT.replace('mode: full', 'mode: assume').replace('confirmed: no', 'confirmed: 2026-12-01 by rule "go --assume"')
        self.card.write_text(text.replace(UNNAMED, f'session: host-1\n{OK_PROBE}'))
        for phase in ('dispatch', 'pr'):
            with self.subTest(phase=phase):
                result = subprocess.run([sys.executable, '-B', str(COMMAND), 'phase', str(self.card), phase],
                                        capture_output=True, text=True, timeout=30)
                if phase == 'pr':
                    self.assertIn('delivery verification failed', result.stderr)
                    self.assertIn('phase: dispatch', self.card.read_text())
                    continue
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f'\nphase: {phase}\n', self.card.read_text())

    def human_confirm(self, words):
        env = dict(support.without_host_sessions(), PI_SESSION_ID='host-1')
        host = T3Read(self, self.card.parent, env)
        command = host.command(COMMAND, 'confirm', self.card, '--words', words)
        host.accept(subprocess.run(command, env=env, capture_output=True, text=True, timeout=30), words)
        subprocess.run(command, env=env, check=True, capture_output=True, text=True, timeout=30)

    def test_a_full_card_confirmed_by_rule_is_refused_dispatch_and_pr_until_the_user_confirms_it(self):
        # Rule: a full card confirmed by rule, as a direct card switched by hand would be, enters neither dispatch nor
        # pr until the user's own confirmation is recorded.
        self.card.parent.mkdir(exist_ok=True)
        self.ticket('01')
        by_rule = DRAFT.replace('mode: full', 'mode: direct').replace('confirmed: no', 'confirmed: 2026-11-06 by rule "go"')
        self.card.write_text(by_rule.replace(UNNAMED, 'session: host-1\nintent-thread: host-1\n' + OK_PROBE))

        def run(command, *args):
            return subprocess.run([sys.executable, '-B', str(COMMAND), command, str(self.card), *args],
                                  capture_output=True, text=True, timeout=30)
        self.assertEqual(run('phase', 'dispatch').returncode, 0)
        self.card.write_text(self.card.read_text().replace('mode: direct', 'mode: full'))
        for phase in ('dispatch', 'pr'):
            with self.subTest(phase=phase):
                result = run('phase', phase)
                self.assertEqual(result.returncode, 1)
                self.assertIn('confirm --words', result.stderr)
        self.assertIn('\nphase: dispatch\n', self.card.read_text())
        # The user's own confirmation, recorded by the command, clears it.
        self.human_confirm('ok')
        self.assertIn('delivery verification failed', run('phase', 'pr').stderr)

    def test_a_full_card_the_user_confirmed_in_words_that_say_by_rule_is_not_taken_for_a_confirmation_by_rule(self):
        # Rule: only the form `confirm` writes for a direct card is a confirmation by rule; the user's own words
        # are recorded verbatim and may contain the phrase.
        self.card.parent.mkdir(exist_ok=True)
        self.ticket('01')
        self.card.write_text(DRAFT.replace(UNNAMED, f'session: host-1\n{OK_PROBE}'))
        self.human_confirm('yes, go by rule of thumb')
        result = subprocess.run([sys.executable, '-B', str(COMMAND), 'phase', str(self.card), 'dispatch'],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
